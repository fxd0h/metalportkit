"""runkit-gpubusy: what a recording says of the GPU's time: what ran at once, how long nothing ran, what ran longest and what it waited behind.

  runkit-gpubusy counters PID|NAME [--seconds S]   what holds the GPU of a running program: busiest unit, empty cores, steps (counters -h)
  runkit-gpubusy X.trace --process NAME [--out DIR] [--json] [--top N] [--from S] [--to S]
      X.trace is an Instruments recording with a Metal System Trace. Two of its tables are exported to DIR (default: X-gpubusy beside
      it) with `xcrun xctrace export`, once; a second call reads them again.
  runkit-gpubusy DIR|INTERVALS.xml --process NAME ...
      tables exported before: metal-gpu-intervals.xml and, for the names, metal-application-encoders-list.xml beside it
--process: the program, by the start of its name. Everything else that uses the GPU is counted apart and said.
--from, --to: seconds of the recording. --frames N: how many frames the program made (default: the recording's own frame numbers, which
count made-up frames too). One interval is one encoder on one channel (Compute, Vertex, Fragment).
  busy       time in which at least one interval of the program ran; idle = the rest of the window, gaps by what stood on both sides
  at once    which channels ran together, and how many compute encoders
  alone      time in which the interval was the only one of the program: a chain in which each waits for the one before is long here
An interval is the time an encoder was on the GPU, not what it cost: two that overlap share the machine. No counter is read here.
Exit: 0 answered | 2 usage | 3 no such table, or the program is not in it | 4 xctrace is missing or failed."""
import collections, json, os, re, subprocess, sys
import xml.etree.ElementTree as ET

INTERVALS, ENCODERS = "metal-gpu-intervals", "metal-application-encoders-list"


class Fail(Exception):
    def __init__(self, text, code):
        Exception.__init__(self, text)
        self.code = code


def rows(path, want):
    """The rows of an exported table as dicts column -> (shown text, raw text), only the wanted columns. Values are written once
    and referred to by id afterwards, also from inside other values, so every id is kept."""
    ids, cols, root = {}, [], None
    for ev, e in ET.iterparse(path, events=("start", "end")):
        if ev == "start":
            root = e if root is None else root
            continue
        if e.tag == "schema":
            cols = [c.findtext("mnemonic") for c in e.findall("col")]
        elif e.tag == "row":
            for c in e.iter():
                if c.get("id"):
                    ids[c.get("id")] = (c.get("fmt"), c.text)
            out = {}
            for k, c in zip(cols, e):
                if k in want:
                    out[k] = ids.get(c.get("ref"), (None, None)) if c.get("ref") else (c.get("fmt"), c.text)
            yield out
            e.clear()
            if len(root):
                for n in root:
                    if n.tag == "node" and len(n) > 1000:
                        del n[1:]


def export(trace, out):
    os.makedirs(out, exist_ok=True)
    for t in (INTERVALS, ENCODERS):
        f = os.path.join(out, t + ".xml")
        if os.path.isfile(f) and os.path.getsize(f):
            continue
        try:
            r = subprocess.run(["xcrun", "xctrace", "export", "--input", trace, "--xpath", '/trace-toc/run[@number="1"]/data/table[@schema="%s"]' % t, "--output", f + ".part"],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        except OSError as x:
            raise Fail("xctrace cannot be started: %s" % x, 4)
        if r.returncode or not os.path.isfile(f + ".part"):
            raise Fail("xctrace export of %s ended with %d: %s" % (t, r.returncode, r.stdout.strip()[-300:]), 4)
        os.rename(f + ".part", f)
    return out


def union(iv):
    """(covered ns, [(start of the gap, length, index before, index after)]) of [(start, end, index)] sorted by start."""
    n, end, last, gaps = 0, None, None, []
    for a, b, i in iv:
        if end is None or a > end:
            if end is not None:
                gaps.append((end, a - end, last, i))
            n += b - a
            end, last = b, i
        elif b > end:
            n += b - end
            end, last = b, i
    return n, gaps


def analyse(path, process, top=15, lo=None, hi=None, frames=None):
    want = ("start", "duration", "channel-name", "process", "frame-number", "cmdbuffer-id", "encoder-id", "state")
    names = {}
    enc = os.path.join(os.path.dirname(path), ENCODERS + ".xml")
    if os.path.isfile(enc):
        for r in rows(enc, ("encoder-id", "encoder-label", "cmdbuffer-label")):
            names[r["encoder-id"][0]] = (r.get("encoder-label") or ("", ""))[0] or ""
    iv, others, seen = [], collections.Counter(), collections.Counter()
    for r in rows(path, want):
        try:
            a, d = int(r["start"][1]), int(r["duration"][1])
        except (KeyError, TypeError, ValueError):
            continue
        if lo is not None and a < lo * 1e9 or hi is not None and a + d > hi * 1e9:
            continue
        p = (r.get("process") or ("",))[0] or "(no name)"
        seen[p] += 1
        if not p.startswith(process):
            others[p] += d
            continue
        g = lambda k: (r.get(k) or ("",))[0] or ""
        iv.append((a, a + d, g("channel-name"), g("encoder-id"), g("cmdbuffer-id"), g("frame-number")))
    if not seen:
        raise Fail("%s holds no GPU interval%s" % (path, " in this window" if lo is not None or hi is not None else ""), 3)
    if not iv:
        raise Fail("no GPU interval of a process that starts with %r; there are: %s" % (process, ", ".join("%s (%d)" % x for x in seen.most_common(8))), 3)
    iv.sort()
    t0, t1 = iv[0][0], max(x[1] for x in iv)
    T = float(t1 - t0) or 1.0
    busy, gaps = union([(a, b, i) for i, (a, b, *_) in enumerate(iv)])
    told = frames
    frames = frames or len({x[5] for x in iv if x[5]})
    label = lambda i: names.get(iv[i][3]) or "(no name)"
    one = lambda i: names.get(iv[i][3]) or "encoder %s" % iv[i][3]
    ms = lambda ns: round(ns / 1e6, 4)
    channels = {}
    for ch in sorted({x[2] for x in iv}):
        x = [(a, b, 0) for a, b, c, *_ in iv if c == ch]
        u, _ = union(x)
        channels[ch] = {"intervals": len(x), "busy_ms": ms(u), "busy_pct": round(100 * u / T, 2), "sum_ms": ms(sum(b - a for a, b, _ in x))}
    # one sweep: which channels run together, how deep compute is, who is alone
    ev = sorted([(a, 1, i) for i, (a, b, *_) in enumerate(iv) if b > a] + [(b, 0, i) for i, (a, b, *_) in enumerate(iv) if b > a])
    live, last = set(), t0
    together, depth, alone = collections.Counter(), collections.Counter(), collections.Counter()
    for t, up, i in ev:
        if t > last:
            together["+".join(sorted({iv[j][2] for j in live})) or "nothing"] += t - last
            depth[sum(iv[j][2] == "Compute" for j in live)] += t - last
            if len(live) == 1:
                j = next(iter(live))
                alone[(iv[j][2], label(j))] += t - last
            last = t
        live.add(i) if up else live.discard(i)
    border = collections.defaultdict(lambda: [0, 0])
    for _, n, i, j in gaps:
        k = "same encoder" if iv[i][3] == iv[j][3] else "same command buffer" if iv[i][4] == iv[j][4] else "between command buffers"
        border[k][0] += 1
        border[k][1] += n
    by = collections.defaultdict(lambda: [0, 0, 0])
    for i, (a, b, ch, *_) in enumerate(iv):
        x = by[(ch, label(i))]
        x[0] += 1
        x[1] += b - a
        x[2] = max(x[2], b - a)
    per = lambda ns: round(ns / 1e6 / frames, 4) if frames else None
    return {"format": "runkit.gpubusy", "version": 1, "process": process, "window_ms": ms(T), "window_s": [round(t0 / 1e9, 4), round(t1 / 1e9, 4)], "intervals": len(iv), "frames": frames, "frames_from": "--frames" if told else "the recording's own frame numbers",
            "busy_ms": ms(busy), "busy_pct": round(100 * busy / T, 2), "idle_ms": ms(T - busy), "gaps": len(gaps),
            "gaps_by_border": {k: {"n": v[0], "ms": ms(v[1])} for k, v in sorted(border.items(), key=lambda x: -x[1][1])},
            "longest_gaps": [{"at_s": round(a / 1e9, 6), "ms": ms(n), "after": one(i), "before": one(j)} for a, n, i, j in sorted(gaps, key=lambda x: -x[1])[:top]],
            "channels": channels, "at_once": {k: {"ms": ms(v), "pct": round(100 * v / T, 2)} for k, v in together.most_common()},
            "compute_depth_pct": {str(k): round(100 * v / T, 2) for k, v in sorted(depth.items())},
            "encoders": [{"channel": k[0], "name": k[1], "n": v[0], "ms": ms(v[1]), "ms_per_frame": per(v[1]), "longest_ms": ms(v[2]), "alone_ms": ms(alone[k])}
                         for k, v in sorted(by.items(), key=lambda x: -x[1][1])[:top]],
            "longest": [{"at_s": round(a / 1e9, 6), "ms": ms(b - a), "channel": ch, "name": one(i)} for i, (a, b, ch, *_) in sorted(enumerate(iv), key=lambda x: x[1][0] - x[1][1])[:top]],
            "alone_pct": round(100 * sum(alone.values()) / T, 2), "alone": [{"channel": k[0], "name": k[1], "ms": ms(v)} for k, v in alone.most_common(top)],
            "named": bool(names), "other_processes_ms": {k: ms(v) for k, v in others.most_common(8)}}


def main(a):
    if a and a[0] == "counters":            # live: what holds the GPU (lib/runkit_gpucounters.py)
        import runkit_gpucounters
        return runkit_gpucounters.main(a[1:])
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if a else 2
    o, pos, i = {}, [], 0
    while i < len(a):
        if a[i] == "--json":
            o["json"] = True
        elif a[i] in ("--process", "--out", "--top", "--from", "--to", "--frames") and i + 1 < len(a):
            o[a[i][2:]] = a[i + 1]
            i += 1
        elif a[i].startswith("-"):
            print("runkit-gpubusy: unknown option %s, or no value for it" % a[i], file=sys.stderr)
            return 2
        else:
            pos.append(a[i])
        i += 1
    if len(pos) != 1 or not o.get("process"):
        print("runkit-gpubusy: one recording and --process NAME are needed", file=sys.stderr)
        return 2
    p = os.path.abspath(pos[0])
    try:
        if not os.path.exists(p):
            raise Fail("no such file: %s" % p, 3)
        if p.endswith(".trace"):
            p = export(p, os.path.abspath(o.get("out") or p[:-6] + "-gpubusy"))
        f = os.path.join(p, INTERVALS + ".xml") if os.path.isdir(p) else p
        if not os.path.isfile(f):
            raise Fail("%s is not there: export the recording first (give the .trace)" % f, 3)
        try:
            r = analyse(f, o["process"], int(o.get("top", 15)), *(float(o[k]) if k in o else None for k in ("from", "to")), frames=int(o["frames"]) if o.get("frames") else None)
        except ET.ParseError as x:
            raise Fail("%s is not a whole XML table: %s" % (f, x), 3)
    except Fail as x:
        print("runkit-gpubusy: %s" % x, file=sys.stderr)
        return x.code
    if o.get("json"):
        print(json.dumps(r))
        return 0
    print("window %.1f ms, %d intervals, %d frames; busy %.1f ms (%.1f %%), idle %.1f ms in %d gaps" % (r["window_ms"], r["intervals"], r["frames"], r["busy_ms"], r["busy_pct"], r["idle_ms"], r["gaps"]))
    for k, v in r["channels"].items():
        print("  %-10s busy %8.1f ms %5.1f %%   intervals %d, sum %.1f ms" % (k, v["busy_ms"], v["busy_pct"], v["intervals"], v["sum_ms"]))
    print("at once: " + ", ".join("%s %.1f %%" % (k, v["pct"]) for k, v in r["at_once"].items()))
    print("compute encoders at once: " + ", ".join("%s: %.1f %%" % x for x in r["compute_depth_pct"].items()))
    print("gaps: " + (", ".join("%s %d, %.2f ms" % (k, v["n"], v["ms"]) for k, v in r["gaps_by_border"].items()) or "none"))
    print("one interval alone: %.1f %% of the window" % r["alone_pct"])
    for e in r["encoders"]:
        print("  %9.2f ms %8s/frame  n %5d  longest %7.3f  alone %8.2f  %-9s %s" % (e["ms"], "%.3f" % e["ms_per_frame"] if e["ms_per_frame"] is not None else "-", e["n"], e["longest_ms"], e["alone_ms"], e["channel"], e["name"]))
    print("longest: " + "; ".join("%.3f ms %s %s" % (x["ms"], x["channel"], x["name"]) for x in r["longest"][:5]))
    if not r["named"]:
        print("NOTE no table of encoder names: %s.xml is not beside the intervals" % ENCODERS)
    if r["other_processes_ms"]:
        print("OTHERS on the GPU: " + ", ".join("%s %.1f ms" % x for x in r["other_processes_ms"].items()))
    return 0
