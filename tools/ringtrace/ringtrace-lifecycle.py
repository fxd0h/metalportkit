#!/usr/bin/env python3
"""Follow objects (requests, jobs, loads) through the stages of their life in a ringtrace file, and name the ones
that never completed and the stage where each one stopped.

  ringtrace-lifecycle.py FILE.rtr.zst --spec SPEC.json [--json OUT] [--grace 2] [--max 40] [--self-test]

The program records one ring event per stage (any ids, any thread); a JSON spec says how each event finds its
object, which keys it binds for later stages and which attributes it carries:

  {"stages": [
     {"stage": "issued",   "id": 4608, "new": true, "bind": {"dest": "a"}, "attrs": {"slot": "b&0xffff"}},
     {"stage": "enqueued", "id": 4609, "find": {"dest": "b"}, "new": true, "unbind": ["dest"],
                           "bind": {"req": "a&0xffffffff"}},
     {"stage": "landed",   "id": 4611, "find": {"req": "a"}},
     {"stage": "signalled","id": 4612, "find": {"req": "a"}, "bind": {"token": "b"}},
     {"stage": "seen",     "id": 4613, "find_all": {"token": "a"}},
     {"stage": "done",     "id": 4614, "find_all_attr": {"slot": "a&0xffff"}, "require": "seen"}],
   "final": {"default": "seen", "when": {"issued": "done"}},
   "pause": {"id": 4615},                       optional: a=1 pause, a=0 resume (records between are missing)
   "marks": [{"id": 4616, "find": {"req": "a"}, "label": "injected"}]}   optional: tag objects (positive controls)

Expressions: `a` or `b`, optionally `>>N` then `&MASK` (e.g. `b>>16&0xff`). `find` looks a key up among the bindings
(the latest object bound to that value); with `new` an event that finds nothing starts a new object. `find_all`
takes every object bound to the value; `find_all_attr` every object whose attribute has the value and that has
reached `require` but not this stage yet. An object's final stage is `final.when[<stage it reached>]` or the
default. An object counts as NEVER COMPLETED when its last stage is not its final one and it started more than
`--grace` seconds before the trace ends; one whose next record could have fallen in a pause (the pause began before it stopped or within
`--window` seconds after, default 5), or any object while the producer dropped
records (a ring that dropped records and carried the stage it waits for; any ring with drops and no lifecycle record
at all; --global-drops: any drop) is `unknown`, never `never completed`.
Output: objects per last stage, never-completed objects with their keys, attributes and age, stage-to-stage
latencies (p50/p90/max ms), events that found no object, and each mark with whether it was reported.
Needs `zstd` and numpy (as ringtrace-read.py).
"""
import argparse, importlib.util, json, os, re, sys

HERE = os.path.dirname(os.path.realpath(__file__))
_spec = importlib.util.spec_from_file_location("ringtrace_read", os.path.join(HERE, "ringtrace-read.py"))
rr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rr)

EXPR = re.compile(r"^\s*([ab])\s*(?:>>\s*(\d+))?\s*(?:&\s*(0x[0-9a-fA-F]+|\d+))?\s*$")


def expr(text):
    m = EXPR.match(str(text))
    if not m:
        sys.exit("spec: expression %r not understood (a|b [>>N] [&MASK])" % text)
    field, shift, mask = m.group(1), int(m.group(2) or 0), int(m.group(3), 0) if m.group(3) else None

    def f(a, b):
        v = (a if field == "a" else b) >> shift
        return v & mask if mask is not None else v
    return f


class Spec:
    def __init__(self, d):
        self.stages = []
        self.by_id = {}
        for i, s in enumerate(d["stages"]):
            st = dict(name=s["stage"], index=i, id=int(s["id"]) if not isinstance(s["id"], str) else int(s["id"], 0),
                      new=bool(s.get("new")), require=s.get("require"),
                      find={k: expr(v) for k, v in s.get("find", {}).items()},
                      find_all={k: expr(v) for k, v in s.get("find_all", {}).items()},
                      find_all_attr={k: expr(v) for k, v in s.get("find_all_attr", {}).items()},
                      bind={k: expr(v) for k, v in s.get("bind", {}).items()},
                      unbind=list(s.get("unbind", [])),
                      attrs={k: expr(v) for k, v in s.get("attrs", {}).items()})
            self.stages.append(st)
            self.by_id.setdefault(st["id"], []).append(st)
        names = [s["name"] for s in self.stages]
        fin = d.get("final", {})
        self.final_default = fin.get("default", names[-1])
        self.final_when = fin.get("when", {})
        for n in [self.final_default, *self.final_when, *self.final_when.values()]:
            if n not in names:
                sys.exit("spec: final names unknown stage %r" % n)
        self.order = {n: i for i, n in enumerate(names)}
        p = d.get("pause")
        self.pause_id = int(p["id"]) if p else None
        self.marks = [dict(id=int(m["id"]), find={k: expr(v) for k, v in m["find"].items()}, label=m["label"])
                      for m in d.get("marks", [])]
        self.mark_ids = {m["id"]: m for m in self.marks}

    def final(self, obj):
        for st, fin in self.final_when.items():
            if st in obj["t"]:
                return fin
        return self.final_default


def run(events, spec, freq, t_end, drops, grace_s, pauses_out=None, window_s=5.0):
    """events: iterable of (ts, id, a, b) sorted by ts. Returns the report dict."""
    objs = []
    binds = {}          # (key, value) -> obj index (latest)
    multi = {}          # (key, value) -> [obj index] (find_all)
    by_attr = {}        # (attr, value) -> [obj index]
    unmatched = {}
    pauses = []         # [start_ts, end_ts or None]
    marked = []         # (label, obj index or None)
    for ts, ident, a, b in events:
        if spec.pause_id is not None and ident == spec.pause_id:
            if a == 1:
                pauses.append([ts, None])
            elif pauses and pauses[-1][1] is None:
                pauses[-1][1] = ts
            continue
        m = spec.mark_ids.get(ident)
        if m:
            hit = None
            for k, f in m["find"].items():
                hit = binds.get((k, f(a, b)))
            if hit is not None:
                objs[hit]["marks"].append(m["label"])
            marked.append((m["label"], hit))
            continue
        for st in spec.by_id.get(ident, ()):
            targets = []
            for k, f in st["find"].items():
                o = binds.get((k, f(a, b)))
                if o is not None:
                    targets = [o]
            for k, f in st["find_all"].items():
                targets += [o for o in multi.pop((k, f(a, b)), []) if st["name"] not in objs[o]["t"]]
            for k, f in st["find_all_attr"].items():
                lst = by_attr.get((k, f(a, b)), [])
                keep = []
                for o in lst:
                    ob = objs[o]
                    if st["name"] in ob["t"]:
                        continue
                    if st["require"] is None or st["require"] in ob["t"]:
                        targets.append(o)
                    else:
                        keep.append(o)
                by_attr[(k, f(a, b))] = keep
            if not targets and st["new"]:
                objs.append(dict(t={}, keys={}, attrs={}, marks=[], first=ts))
                targets = [len(objs) - 1]
            if not targets:
                unmatched[st["name"]] = unmatched.get(st["name"], 0) + 1
                continue
            for o in targets:
                ob = objs[o]
                ob["t"].setdefault(st["name"], ts)
                for k in st["unbind"]:
                    v = ob["keys"].get(k)
                    if v is not None and binds.get((k, v)) == o:
                        del binds[(k, v)]
                for k, f in st["bind"].items():
                    v = f(a, b)
                    ob["keys"][k] = v
                    binds[(k, v)] = o
                    multi.setdefault((k, v), []).append(o)
                for k, f in st["attrs"].items():
                    v = f(a, b)
                    if k not in ob["attrs"]:
                        ob["attrs"][k] = v
                        by_attr.setdefault((k, v), []).append(o)
    to_s = lambda t: t / freq
    grace = grace_s * freq
    window = window_s * freq
    last_counts, never, unknown = {}, [], 0
    lat = {}
    names = [s["name"] for s in spec.stages]
    for i, ob in enumerate(objs):
        reached = sorted(ob["t"], key=lambda n: spec.order[n])
        last = reached[-1]
        fin = spec.final(ob)
        last_counts[last] = last_counts.get(last, 0) + 1
        seq = [n for n in names if n in ob["t"]]
        for x, y in zip(seq, seq[1:]):
            lat.setdefault("%s->%s" % (x, y), []).append((ob["t"][y] - ob["t"][x]) / freq * 1e3)
        done = spec.order[last] >= spec.order[fin] and fin in ob["t"]
        ob["complete"] = done
        if done:
            continue
        end_seen = max(ob["t"].values())
        # Its next record could have fallen in a pause that began before it stopped, or within `window` after.
        in_pause = any(s <= end_seen + window and (e is None or e >= ob["first"]) for s, e in pauses)
        young = t_end - ob["first"] < grace
        if young:
            continue
        lossy = bool(drops) if not isinstance(drops, (set, frozenset)) else any(
            n in drops for n in names if spec.order[last] < spec.order[n] <= spec.order[fin])
        if in_pause or lossy:
            unknown += 1
            ob["unknown"] = True
            continue
        missing = [n for n in names if spec.order[last] < spec.order[n] <= spec.order[fin]]
        never.append(dict(obj=i, last=last, final=fin, missing_next=missing[0] if missing else None,
                          age_s=round(to_s(t_end - ob["first"]), 3), keys=ob["keys"], attrs=ob["attrs"],
                          marks=ob["marks"]))
    def pct(v, q):
        v = sorted(v)
        return v[min(len(v) - 1, int(q * len(v)))]
    latency = {k: dict(n=len(v), p50=round(pct(v, .5), 3), p90=round(pct(v, .9), 3), max=round(max(v), 3))
               for k, v in lat.items()}
    never_ids = {n["obj"] for n in never}
    marks = {}
    for label, o in marked:
        m = marks.setdefault(label, dict(marked=0, found=0, reported_never_completed=0, completed=0, unknown=0))
        m["marked"] += 1
        if o is None:
            continue
        m["found"] += 1
        if o in never_ids:
            m["reported_never_completed"] += 1
        elif objs[o].get("complete"):
            m["completed"] += 1
        else:
            m["unknown"] += 1
    if pauses_out is not None:
        pauses_out.extend(pauses)
    return dict(objects=len(objs), last_stage=last_counts, never_completed=len(never), unknown=unknown,
                never=never, latency_ms=latency, unmatched_events=unmatched, marks=marks, pauses=len(pauses),
                drops=drops if not isinstance(drops, (set, frozenset)) else len(drops))


def report(r, mx):
    out = ["objects=%d never_completed=%d unknown=%d pauses=%d drops=%d" % (
        r["objects"], r["never_completed"], r["unknown"], r["pauses"], r["drops"])]
    if r.get("lossy_stages") is not None:
        out.append("ring drops: rings that lost records carried stages %s (an object whose next stage is one of them is "
                   "unknown; dropping rings: %s)" % (",".join(r["lossy_stages"]) or "none", r["drop_rings"]))
    elif r["drops"]:
        out.append("DROPS: the producer lost records; nothing is called never completed (unknown instead)")
    out.append("last stage: " + " ".join("%s=%d" % kv for kv in sorted(r["last_stage"].items(), key=lambda kv: -kv[1])))
    for k, v in r["latency_ms"].items():
        out.append("latency %s n=%d p50=%.3f p90=%.3f max=%.3f ms" % (k, v["n"], v["p50"], v["p90"], v["max"]))
    if r["unmatched_events"]:
        out.append("events with no object: " + " ".join("%s=%d" % kv for kv in r["unmatched_events"].items()))
    by_stop = {}
    for n in r["never"]:
        by_stop[n["last"]] = by_stop.get(n["last"], 0) + 1
    if by_stop:
        out.append("never completed, by the stage they stopped after: " +
                   " ".join("%s=%d" % kv for kv in sorted(by_stop.items(), key=lambda kv: -kv[1])))
    for n in r["never"][:mx]:
        out.append("NEVER COMPLETED obj=%d stopped after %s (next %s, final %s) age %.3f s keys=%s attrs=%s%s" % (
            n["obj"], n["last"], n["missing_next"], n["final"], n["age_s"],
            ",".join("%s=%#x" % kv for kv in n["keys"].items()), ",".join("%s=%d" % kv for kv in n["attrs"].items()),
            (" marks=" + ",".join(n["marks"])) if n["marks"] else ""))
    if len(r["never"]) > mx:
        out.append("... %d more (--max)" % (len(r["never"]) - mx))
    for label, m in r["marks"].items():
        out.append("mark %s: marked %d found %d reported never completed %d completed %d unknown %d" % (
            label, m["marked"], m["found"], m["reported_never_completed"], m["completed"], m["unknown"]))
    return "\n".join(out)


def self_test():
    spec = Spec({"stages": [
        {"stage": "issued", "id": 10, "new": True, "bind": {"dest": "a"}, "attrs": {"slot": "b&0xffff"}},
        {"stage": "enqueued", "id": 11, "find": {"dest": "b"}, "new": True, "unbind": ["dest"], "bind": {"req": "a&0xffffffff"}},
        {"stage": "landed", "id": 12, "find": {"req": "a"}},
        {"stage": "signalled", "id": 13, "find": {"req": "a"}, "bind": {"token": "b"}},
        {"stage": "seen", "id": 14, "find_all": {"token": "a"}},
        {"stage": "done", "id": 15, "find_all_attr": {"slot": "a&0xffff"}, "require": "seen"}],
        "final": {"default": "seen", "when": {"issued": "done"}}, "pause": {"id": 16},
        "marks": [{"id": 17, "find": {"req": "a"}, "label": "dropped"}]})
    F = 1000
    ev = [(0, 10, 0x100, 7), (1, 11, 1, 0x100), (2, 12, 1, 0), (3, 13, 1, 5), (4, 14, 5, 0), (5, 15, 7, 0),  # full
          (6, 11, 2, 0x999), (7, 12, 2, 0), (8, 13, 2, 6), (9, 14, 6, 0),                                    # plain read
          (10, 10, 0x100, 8), (11, 11, 3, 0x100), (12, 12, 3, 0), (12, 17, 3, 0),                            # dropped
          (3000, 16, 1, 0), (3001, 11, 4, 0x5), (3002, 16, 0, 0),                                                # paused
          (3003, 15, 99, 0)]                                                                                   # no object
    r = run(ev, spec, F, 10000, 0, 1.0, window_s=1.0)
    assert r["objects"] == 4, r
    assert r["never_completed"] == 1 and r["never"][0]["last"] == "landed" and r["never"][0]["missing_next"] == "signalled", r
    assert r["never"][0]["marks"] == ["dropped"] and r["marks"]["dropped"]["reported_never_completed"] == 1, r
    assert r["unknown"] == 1, r
    assert r["last_stage"] == {"done": 1, "seen": 1, "landed": 1, "enqueued": 1}, r
    assert r["unmatched_events"] == {"done": 1}, r
    r2 = run(ev, spec, F, 10000, 3, 1.0, window_s=1.0)
    assert r2["never_completed"] == 0 and r2["unknown"] == 2, r2
    print("self-test PASS")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", nargs="?")
    ap.add_argument("--spec")
    ap.add_argument("--json")
    ap.add_argument("--grace", type=float, default=2.0, help="seconds before the trace end an object must have started")
    ap.add_argument("--window", type=float, default=5.0,
                    help="an object stopped this long (s) before a pause began is never completed, not unknown")
    ap.add_argument("--max", type=int, default=40)
    ap.add_argument("--counts", help="stage=N,...: the producer's exact record counts; a stage the trace holds all of is not lossy")
    ap.add_argument("--global-drops", action="store_true", help="any drop makes every claim unknown (old rule)")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        self_test()
        return
    if not (a.file and a.spec):
        ap.error("FILE and --spec are needed")
    spec = Spec(json.load(open(a.spec)))
    data, texts, chunks = rr.load(a.file)
    hdr = rr.kv("".join(texts[0]))
    freq = float(hdr.get("freq", "1e9"))
    r = rr.records(data, chunks, hdr.get("layout", "cols"))
    if r is None:
        sys.exit("no records")
    drops = 0
    ring_drops = {}
    for line in "".join(texts[2]).splitlines():
        if line.startswith("ring="):
            kv = dict(t.split("=", 1) for t in line.split() if "=" in t)
            try:
                ring_drops[int(kv["ring"])] = int(kv.get("drops", 0))
            except ValueError:
                pass
            continue
        for tok in line.split():
            if tok.startswith(("drops=", "total_drops=")):
                try:
                    drops += int(tok.split("=", 1)[1])
                except ValueError:
                    pass
    import numpy as np
    ids = set(spec.by_id) | set(spec.mark_ids) | ({spec.pause_id} if spec.pause_id is not None else set())
    m = np.isin(r["id"], np.array(sorted(ids), dtype=r["id"].dtype))
    ts, ident, aa, bb = r["ts"][m], r["id"][m], r["a"][m], r["b"][m]
    o = np.argsort(ts, kind="stable")
    t0 = int(r["ts"].min())
    t_end = int(r["ts"].max()) - t0
    events = ((int(ts[i]) - t0, int(ident[i]), int(aa[i]), int(bb[i])) for i in o)
    # Per ring: a ring that lost records can only have lost the stages its thread writes. The stages seen on a
    # dropping ring are lossy; a dropping ring with no lifecycle record at all makes every stage lossy.
    lossy = None
    bad = sorted(k for k, v in ring_drops.items() if v > 0)
    if ring_drops and not a.global_drops:
        lossy = set()
        stage_of = {st["id"]: st["name"] for st in spec.stages}
        for ring in bad:
            on_ring = set(np.unique(ident[r["ring"][m] == ring]).tolist())
            if not on_ring & set(stage_of):
                lossy = {st["name"] for st in spec.stages}
                break
            lossy |= {stage_of[i] for i in on_ring if i in stage_of}
    # --counts stage=N (the producer's own exact count of that stage's records): a stage whose records in the trace
    # number exactly N lost none, whatever the rings dropped.
    proven = {}
    for item in filter(None, (a.counts or "").split(",")):
        name, n = item.split("=", 1)
        st = next((x for x in spec.stages if x["name"] == name.strip()), None)
        if st is None:
            sys.exit("--counts: no stage %r" % name)
        have = int((ident == st["id"]).sum())
        proven[st["name"]] = (have, int(n))
        if lossy is not None and have == int(n):
            lossy.discard(st["name"])
    rep = run(events, spec, freq, t_end, lossy if lossy is not None else drops, a.grace, window_s=a.window)
    rep["counts_checked"] = {k: dict(trace=v[0], producer=v[1], complete=v[0] == v[1]) for k, v in proven.items()}
    if lossy is not None:
        rep["lossy_stages"] = sorted(lossy, key=lambda n: spec.order[n])
        rep["drop_rings"] = ",".join("%d:%d" % (k, ring_drops[k]) for k in bad) or "none"
    rep["trace_s"] = round(t_end / freq, 3)
    print("trace %.3f s, %d lifecycle records" % (rep["trace_s"], int(m.sum())))
    for k, v in rep.get("counts_checked", {}).items():
        print("counts %s: trace %d producer %d%s" % (k, v["trace"], v["producer"], " complete" if v["complete"] else " INCOMPLETE"))
    print(report(rep, a.max))
    if a.json:
        json.dump(rep, open(a.json, "w"), indent=1)


if __name__ == "__main__":
    main()
