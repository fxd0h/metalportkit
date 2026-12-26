"""The proofs of an adapter's guards: before a condition may judge a run, it has judged logs whose answer is known. Stdlib only.

A condition once read a line about the program's LAST start: it refused a good run, and would have let a wrong one pass. So every entry of
`require`, every effect counter of a switch that an arm sets, and `gpu_errors` needs logs of real runs that it must let through and at least one
that it must refuse. They are judged here by the functions that judge a run (runkit_experiment.guard_*), so that what is proven is what decides.

Proofs file (adapter key "proofs"; its logs lie beside it): first line `# runkit.proofs 1`, header `guard kind log sha256 note`, TAB-separated.
  guard  require:NAME | effect:SWITCH | gpu_errors      kind  good (it must let the log through) | bad (it must refuse it)
"""
import hashlib
import json
import os
import re
import shutil

import runkit_experiment as E

MAGIC = "# runkit.proofs 1"
HEADER = ["guard", "kind", "log", "sha256", "note"]


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def read(path):
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    if not lines or lines[0].strip() != MAGIC or len(lines) < 2 or lines[1].split("\t") != HEADER:
        raise E.EngineError("proofs %s: the first line is '%s', the second the header %s (TABs)" % (path, MAGIC, " ".join(HEADER)), 3)
    rows = []
    for n, l in enumerate(lines[2:], 3):
        if not l.strip() or l.startswith("#"):
            continue
        c = l.split("\t") + [""]
        if len(c) < 5 or c[1] not in ("good", "bad"):
            raise E.EngineError("proofs %s line %d: want guard, good or bad, log, sha256, note" % (path, n), 3)
        rows.append(dict(zip(HEADER, c), path=os.path.join(os.path.dirname(os.path.abspath(path)), c[2])))
    return rows


def guards_of(a, registry, switches):
    """The names of all guards that will judge a run with these switches."""
    return ["require:" + c["name"] for c in a.get("require") or []] + (["gpu_errors"] if a.get("gpu_errors") else []) + \
        ["effect:" + s for s in sorted(switches) if registry.get(s) is not None and registry.get(s).effects]


def refusals(a, registry, guard, tail, world):
    """Why this guard refuses the log, as texts, one for each thing it looks at ("" = that one lets it through). Judged as a run is."""
    kind, _, name = guard.partition(":")
    if kind == "require":
        c = next(c for c in a["require"] if c["name"] == name)
        return ["; ".join(E.guard_require([c], tail, world, a))]
    if kind == "gpu_errors":
        n, first = E.gpu_errors(a["gpu_errors"], tail.samples, [l for _, _, l in tail.lines])
        return ["%d GPU error(s), first: %s" % (n, first) if n else ""]
    if world is None:
        return ["the ready event never came: no effect can be read"] * len(registry.get(name).effects)
    until = world + float(a["effect_deadline_s"])
    return ["" if e["ok"] else "effect %s is 0 (%s%s)" % (e["effect"], e["how"], elsewhere(e["effect"], tail, world, until)) for e in
            E.guard_effects(registry, [(name, x) for x in registry.get(name).effects], tail, world, until)]


def elsewhere(spec, tail, world, until):
    """Where the effect is, when it is in the log and not between the ready event and the deadline."""
    one = lambda lines, samples: E.R.eval_effect(spec, samples, [l for _, _, l in lines])[1]
    late = next((x[1] for i, x in enumerate(tail.lines) if x[1] is not None and x[1] > until and spec.startswith("log:") and one([x], [])), None)
    if late is None and not spec.startswith("log:"):
        late = next((s["t"] for i, s in enumerate(tail.samples) if s["t"] > until and one([], [x for x in tail.samples if world <= x["t"] <= s["t"]])), None)
    if late is not None:
        return "; it IS there, but %.0f s after the ready event, and the deadline is %.0f s: too late, not missing" % (late - world, until - world)
    if spec.startswith("log:") and any(x[1] is not None and x[1] < world and one([x], []) for x in tail.lines):
        return "; it is there only BEFORE the ready event"
    return ""


MADE = "MADE UP: "


def made_up(a):
    """The switches whose good proof is a made-up line and nothing else."""
    if not a.get("proofs") or not os.path.isfile(a["proofs"]):
        return []
    rows = [r for r in read(a["proofs"]) if r["guard"].startswith("effect:") and r["kind"] == "good"]
    return sorted({r["guard"][7:] for r in rows if r["note"].startswith(MADE)} - {r["guard"][7:] for r in rows if not r["note"].startswith(MADE)})


def check(a, registry, switches):
    """[{guard, ok, why, good, bad}] for every guard. ok only with a good and a bad log, whole and unchanged, each judged as it must be."""
    want = guards_of(a, registry, switches)
    if not want:
        return []
    path = a.get("proofs")
    rows = read(path) if path and os.path.isfile(path) else []
    seen, out = {}, []

    def log(r):
        if r["path"] not in seen:
            if not os.path.isfile(r["path"]):
                seen[r["path"]] = "the log is not there"
            elif sha(r["path"]) != r["sha256"]:
                seen[r["path"]] = "the log is not the one that was proven (its sha256 differs)"
            else:
                t = E.parse_log_file(r["path"], a)
                seen[r["path"]] = (t, E.world_t(t, a.get("world_ready"))) if t.samples else "the log holds no sample"
        return seen[r["path"]]
    for g in want:
        mine, why = [r for r in rows if r["guard"] == g], []
        refused = None                                   # for each thing the guard looks at: was it seen to refuse?
        for r in mine:
            x = log(r)
            if isinstance(x, str) and not (x.endswith("no sample") and r["kind"] == "bad"):
                why.append("%s %s: %s" % (r["kind"], r["log"], x))
                continue
            if isinstance(x, str):
                why.append("bad %s: %s, any guard would refuse it, so it proves nothing" % (r["log"], x))
                continue
            got = refusals(a, registry, g, *x)
            if r["kind"] == "good":
                why += ["it REFUSES the good log %s: %s" % (r["log"], t) for t in got if t]
            else:
                refused = [p or bool(t) for p, t in zip(refused or [False] * len(got), got)]
                if not any(got):
                    why.append("it LETS THROUGH the bad log %s%s" % (r["log"], " (%s)" % r["note"] if r["note"] else ""))
        n = {k: sum(r["kind"] == k for r in mine) for k in ("good", "bad")}
        why += ["no %s log: it was never seen to %s" % (k, "let a run through" if k == "good" else "refuse one") for k in ("good", "bad") if not n[k]]
        if n["bad"] and refused and not all(refused) and any(refused):
            e = registry.get(g.partition(":")[2]).effects
            why.append("no bad log for %s" % ", ".join(str(x) for x, r in zip(e, refused) if not r))
        s = g.partition(":")[2]
        out.append({"guard": g, "ok": not why, "why": "; ".join(why), "good": n["good"], "bad": n["bad"], "made_up": sum(r["note"].startswith(MADE) for r in mine),
                    "arrived_only": g.startswith("effect:") and all(E.R.arrived_only(s, e) for e in registry.get(s).effects)})
    return out


def add(a, registry, run, kind, guard, note="", made=None, after=None):
    """Take a finished run (its folder, or a log) as a proof: the log is copied beside the proofs file and a row is written. -> (row, guards)"""
    path = a.get("proofs")
    if not path:
        raise E.EngineError('the adapter names no proofs file: add "proofs": "proofs/proofs.tsv" (relative to the adapter)', 2)
    log, arm = run, {}
    if os.path.isdir(run):
        with open(os.path.join(run, "run.json")) as f:
            r = json.load(f)
        log, arm = r.get("log"), E.R.env_file(os.path.join(run, "arm.env")) if os.path.isfile(os.path.join(run, "arm.env")) else {}
    if not log or not os.path.isfile(log):
        raise E.EngineError("%s has no log to take (%s)" % (run, log or "none in run.json"), 3)
    known = guards_of(a, registry, [s.name for s in registry.by_name.values()])
    if guard == "all":
        if kind == "bad":
            raise E.EngineError("a bad log is bad for one thing: name the guard it must be refused by (%s)" % ", ".join(known), 2)
        guards = guards_of(a, registry, [n for n in arm if registry.get(n) is not None and registry.get(n).on(arm)])
    else:
        guards = [g for g in known if g == guard or g.partition(":")[2] == guard]
    if len(guards) != 1 and guard != "all" or not guards:
        raise E.EngineError("no guard %r; there are: %s" % (guard, ", ".join(known) or "none"), 2)
    rows = read(path) if os.path.isfile(path) else []
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    if made is not None:                                # a line nobody has seen yet, put into a copy of a real log
        if not after or guard == "all":
            raise E.EngineError("--made LINE needs --after REGEX (the line it is put behind) and one guard", 2)
        with open(log, errors="replace") as f:
            lines = f.read().split("\n")
        at = next((i for i, l in enumerate(lines) if re.search(after, E.ANSI.sub("", l))), None)
        if at is None:
            raise E.EngineError("--after %s matches no line of %s" % (after, log), 3)
        lines.insert(at + 1, made)
        log = os.path.join(d, "made-%s.part" % hashlib.sha256("\n".join(lines).encode()).hexdigest()[:8])
        with open(log, "w") as f:
            f.write("\n".join(lines))
        note = MADE + repr(made)[:120] + (" " + note if note else "")
    digest = sha(log)
    name = next((r["log"] for r in rows if r["sha256"] == digest), None)
    if name is None:
        name = "%s-%s.log" % (re.sub(r"[^A-Za-z0-9._-]+", "-", os.path.basename(run.rstrip("/")).rsplit(".log", 1)[0]), digest[:8])
        shutil.copyfile(log, os.path.join(d, name))
    if made is not None:
        os.remove(log)
    else:                                               # a real log takes the place of a made-up one
        gone = [r for r in rows if r["guard"] in guards and r["kind"] == kind and r["note"].startswith(MADE)]
        if gone:
            rows = [r for r in rows if r not in gone]
            with open(path, "w", encoding="utf-8") as f:
                f.write(MAGIC + "\n" + "\t".join(HEADER) + "\n" + "".join("\t".join(r[k] for k in HEADER) + "\n" for r in rows))
    new = [g for g in guards if not any(r["guard"] == g and r["kind"] == kind and r["sha256"] == digest for r in rows)]
    fresh = not os.path.isfile(path)
    with open(path, "a", encoding="utf-8") as f:
        if fresh:
            f.write(MAGIC + "\n" + "\t".join(HEADER) + "\n")
        for g in new:
            f.write("\t".join([g, kind, name, digest, " ".join(note.split())]) + "\n")
    return name, guards
