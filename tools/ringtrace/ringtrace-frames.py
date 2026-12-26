#!/usr/bin/env python3
"""Do frames end evenly, and if not, which step is the uneven one? Reads the frame events of a ringtrace file.

  ringtrace-frames.py FILE                      blocks of 100 frames: even, uneven or mixed; then a table, uneven beside even
  ringtrace-frames.py FILE --line [FRAME]       the time line of ten frames (default: in the most uneven block)
  --from F --to F      only these frames        --gap-ms 15    two neighbours are unlike from this difference on
  --block 100          frames in a block        --frames 10    length of the time line

A mean hides frames that come in pairs, one short and one long: 15 and 55 ms have the mean of an even 35. For every step
of a frame this prints the share of neighbouring intervals that differ by more than --gap-ms, and the rate that the longer
of two neighbours allows ("felt"). The step whose intervals are even while a later one's are not is where the beat starts.

Events (typed, see docs/add-a-probe.md; times in ns of ONE clock, on Apple CLOCK_UPTIME_RAW, that of GPUStartTime):
  frame_present|frame:u32,slot:u32,entry:u64,got:u64,ret:u64      a present: entered, got its picture slot, returned
  gpu_work|frame:u32,lane:u8,kind:u8,n:u16,commit:u64,start:u64,end:u64,seen:u64
        a commit: n buffers, GPU start and end, when the CPU heard of it; kind 0 work, 1 the present's own, 2 copy to the screen
  frame_start|frame:u32,which:u32,at:u64                          optional: the program's own frame counters (which 0, 1)
Exit 0 read, 3 the events are missing or too few.
"""
import argparse, importlib.util, os, re, sys
import numpy as np

_here = os.path.dirname(os.path.realpath(__file__))
_spec = importlib.util.spec_from_file_location("ringtrace_query", os.path.join(_here, "ringtrace-query.py"))
rq = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rq)

STEPS = [("start0", "program's frame counter 0"), ("start1", "program's frame counter 1"), ("commit0", "first commit"), ("entry", "present entered"),
         ("commit1", "last commit"), ("gpu0", "GPU starts the frame"), ("gpu1", "GPU ends the frame"), ("heard", "CPU hears of the end"),
         ("copy1", "copy to the screen ends"), ("cheard", "CPU hears of the copy's end"), ("got", "present got its slot"), ("ret", "present returned")]
SPANS = [("wait", "present waits for a slot", "entry", "got"), ("send", "first commit to last commit", "commit0", "commit1"),
         ("gpu", "GPU, first start to last end", "gpu0", "gpu1"), ("busy", "GPU busy with the frame", None, None),
         ("queue", "last commit to GPU end", "commit1", "gpu1"), ("overlap", "next frame's work began before this end", None, None),
         ("idle", "GPU idle before the frame", None, None), ("cwait", "GPU end to copy sent", "gpu1", "copyc"),
         ("late", "GPU end to copy's start", "gpu1", "copy0"), ("clen", "copy, start to end", "copy0", "copy1"),
         ("chear", "copy's end to CPU hears", "copy1", "cheard"),
         ("back", "CPU hears of a copy to a present that got it", None, None), ("hear", "GPU end to CPU hears", "gpu1", "heard")]


def share(iv, gap):
    """Share of neighbouring intervals more than `gap` apart."""
    return float(np.mean(np.abs(np.diff(iv)) > gap)) if len(iv) > 1 else float("nan")


def felt(iv):
    """Rate a second that the longer of each two neighbours allows (intervals in ms)."""
    return 1000.0 / float(np.mean(np.maximum(iv[1:], iv[:-1]))) if len(iv) > 1 else float("nan")


def union(spans):
    total, end = 0, 0
    for a, b in sorted(spans):
        if b > end:
            total += b - max(a, end)
            end = b
    return total


def events(path):
    """-> {name: columns} of the three events."""
    data, texts, chunks = rq.rr.load(path)
    r = rq.rr.records(data, chunks, rq.rr.kv("".join(texts[0])).get("layout", "cols"))
    out = {}
    if r is None:
        return out
    for sid, (name, fields) in rq.schemas_from(texts[3] + texts[0], None).items():
        if name in ("frame_present", "gpu_work", "frame_start"):
            out[name] = rq.decode(r, sid, fields)[0]
    return out


def frames_of(ev):
    """-> (frame numbers, {step: ns or nan}, {span: ms}), one row a frame that was presented."""
    p, g = ev["frame_present"], ev["gpu_work"]
    order = np.argsort(p["frame"], kind="stable")
    no = p["frame"][order].astype(int)
    keep = np.r_[True, np.diff(no) > 0]
    order, no = order[keep], no[keep]
    row = {f: i for i, f in enumerate(no)}
    t = {k: np.full(len(no), np.nan) for k in [s[0] for s in STEPS] + ["copy0", "copyc", "slot", "n"]}
    for k in ("entry", "got", "ret", "slot"):
        t[k] = p[k][order].astype(float)
    t["n"][:] = 0
    spans, work = {}, [[] for _ in no]
    lo = lambda k, i, v: t[k].__setitem__(i, v if np.isnan(t[k][i]) else min(t[k][i], v))
    hi = lambda k, i, v: t[k].__setitem__(i, v if np.isnan(t[k][i]) else max(t[k][i], v))
    for f, kind, n, c, a, b, seen in zip(*(g[k].tolist() for k in ("frame", "kind", "n", "commit", "start", "end", "seen"))):
        i = row.get(f)
        if i is None or not b > a > 0:
            continue
        if kind == 2:
            lo("copyc", i, c); lo("copy0", i, a); hi("copy1", i, b); hi("cheard", i, seen)
            continue
        t["n"][i] += 1
        lo("commit0", i, c); hi("commit1", i, c); lo("gpu0", i, a); hi("gpu1", i, b); hi("heard", i, seen)
        work[i].append((a, b))
    for key, _, a, b in SPANS:
        if a:
            spans[key] = (t[b] - t[a]) / 1e6
    spans["busy"] = np.array([union(w) / 1e6 if w else np.nan for w in work])
    nxt = np.r_[t["gpu0"][1:], np.nan]
    spans["overlap"] = np.maximum(0, t["gpu1"] - nxt) / 1e6
    spans["idle"] = np.r_[np.nan, np.maximum(0, t["gpu0"][1:] - t["gpu1"][:-1]) / 1e6]
    # the present that waited got the slot of the copy whose end was heard last before it
    done = np.sort(t["cheard"][~np.isnan(t["cheard"])])
    at = np.searchsorted(done, t["got"], side="right") - 1
    spans["back"] = np.where((at >= 0) & (spans["wait"] > 0.5) & (len(done) > 0), (t["got"] - done[np.maximum(at, 0)] if len(done) else np.nan) / 1e6, np.nan)
    return no, t, spans


def intervals(v, no):
    """ms between a frame and the one before it; nan where one is missing."""
    d = np.diff(v) / 1e6
    d[np.diff(no) != 1] = np.nan
    return d


def blocks(no, t, size, gap):
    """[(first row, end row, share, word)]"""
    iv, out = intervals(t["ret"], no), []
    for i in range(0, len(no) - size // 2, size):
        part = iv[i:i + size]
        part = part[~np.isnan(part)]
        s = share(part, gap)
        out.append((i, min(i + size, len(no)), s, "uneven" if s >= 0.6 else "even" if s <= 0.1 else "mixed"))
    return out


def counter(ev, which, t, a, b):
    """The program's own counter while the frames a to b were presented: ms between its steps (its numbers are not ours)."""
    s = ev.get("frame_start")
    if s is None:
        return np.array([])
    at = np.sort(s["at"][s["which"] == which].astype(float))
    return np.diff(at[(at >= t["ret"][a]) & (at <= t["ret"][b - 1])]) / 1e6


def table(ev, no, t, spans, bl, gap, out):
    rows = {w: np.concatenate([np.arange(a, b) for a, b, _, k in bl if k == w] or [np.array([], int)]) for w in ("uneven", "even")}
    out("blocks: " + ", ".join("%d %s" % (sum(1 for b in bl if b[3] == w), w) for w in ("uneven", "even", "mixed")))
    out("%-44s %28s   %28s" % ("", "UNEVEN blocks", "EVEN blocks"))
    out("%-44s %28s   %28s" % ("step: interval from frame to frame", "unlike  short/long ms  felt", "unlike  short/long ms  felt"))
    seen = {}
    for key, words in STEPS:
        iv, cells = np.r_[np.nan, intervals(t[key], no)], []
        for w in ("uneven", "even"):
            sel = [counter(ev, int(key[-1]), t, a, b) if key.startswith("start") else iv[a:b] for a, b, _, k in bl if k == w]
            sel = [x[~np.isnan(x)] for x in sel]
            sel = [x for x in sel if len(x) > 2]
            if not sel:
                cells.append("-")
                continue
            sh = float(np.mean([share(x, gap) for x in sel]))
            one = np.concatenate(sel)
            fe = 1000.0 / float(np.mean(np.concatenate([np.maximum(x[1:], x[:-1]) for x in sel])))
            m = np.median(one)
            cells.append("%5.0f %%  %5.1f /%6.1f  %5.1f" % (100 * sh, np.median(one[one <= m]), np.median(one[one >= m]), fe))
            seen[(key, w)] = sh
        out("%-44s %28s   %28s" % (words, *cells))
    out("")
    out("%-44s %28s   %28s" % ("span in a frame, ms (median)", "before short / before long", "before short / before long"))
    # Of the interval that ENDS with this frame's return: is it a short one or a long one?
    ret = np.r_[np.nan, intervals(t["ret"], no)]
    for key, words, _, _ in SPANS:
        cells = []
        for w in ("uneven", "even"):
            i = rows[w]
            i = i[~np.isnan(ret[i])] if len(i) else i
            if not len(i):
                cells.append("-")
                continue
            m = np.median(ret[i])
            v = spans[key][i]
            a, b = v[ret[i] <= m], v[ret[i] > m]
            med = lambda x: "%.1f" % np.nanmedian(x) if np.any(~np.isnan(x)) else "-"
            cells.append("%s / %s" % (med(a), med(b)))
        out("%-44s %28s   %28s" % (words, *cells))
    un = [n for k, n in STEPS if seen.get((k, "uneven"), 0) >= 0.5]
    ev = [n for k, n in STEPS if seen.get((k, "uneven"), 1) <= 0.2]
    out("")
    out("in the uneven blocks UNEVEN: " + ("; ".join(un) or "none"))
    out("in the uneven blocks EVEN:   " + ("; ".join(ev) or "none"))


def line(no, t, ev, first, count, out):
    i = int(np.searchsorted(no, first))
    j = min(i + count, len(no))
    if j <= i:
        sys.exit("no frame %d in the file" % first)
    zero = np.nanmin([t[k][i] for k in ("commit0", "entry")])
    rows = []
    for k in range(i, j):
        f = no[k]
        ms = lambda key: (t[key][k] - zero) / 1e6
        rows += [(ms("commit0"), "CPU", f, "first commit"), (ms("entry"), "CPU", f, "present entered"),
                 (ms("got"), "CPU", f, "got slot %d after %.1f ms" % (t["slot"][k], (t["got"][k] - t["entry"][k]) / 1e6)),
                 (ms("ret"), "CPU", f, "present returned" + ("" if k == i else ", %.1f ms after the last" % ((t["ret"][k] - t["ret"][k - 1]) / 1e6))),
                 (ms("gpu0"), "GPU", f, "begins"), (ms("gpu1"), "GPU", f, "ENDS (heard %.1f ms later)" % ((t["heard"][k] - t["gpu1"][k]) / 1e6)),
                 (ms("copyc"), "CPU", f, "copy sent"), (ms("copy0"), "GPU", f, "copy begins"), (ms("copy1"), "GPU", f, "copy ENDS (heard %.1f ms later)" % ((t["cheard"][k] - t["copy1"][k]) / 1e6))]
    if "frame_start" in ev:
        s = ev["frame_start"]
        hi = np.nanmax([t["ret"][j - 1], t["gpu1"][j - 1]])
        rows += [((a - zero) / 1e6, "program", int(f), "counter %d" % w) for f, w, a in zip(s["frame"], s["which"], s["at"].astype(float)) if zero <= a <= hi]
    out("%9s  %-7s %7s  what" % ("ms", "who", "frame"))
    for at, who, f, what in sorted(r for r in rows if r[0] == r[0]):
        out("%9.1f  %-7s %7d  %s%s" % (at, who, f, "    " * (f % 2), what))


def whole(path, log, least=1000, slack=100):
    """Does the recording hold the run? The program numbers its frames in its log too: the file must reach the last of them."""
    if not os.path.exists(path):
        print("RECORDING BAD: no file " + path)
        return 1
    data, texts, _ = rq.rr.load(path)
    p = events(path).get("frame_present")
    n, last = (len(p["frame"]), int(p["frame"].max())) if p and len(p["frame"]) else (0, 0)
    drops = sum(int(m) for t in texts[2] for m in re.findall(r"^total_drops=(\d+)", t, re.M))
    told = 0
    for line in open(log, errors="replace"):
        m = re.search(r"\bframe=(\d+)", re.sub(r"\x1b\[[0-9;]*m", "", line))
        told = max(told, int(m.group(1))) if m else told
    why = ["%d presents, %d needed" % (n, least)] * (n < least) + ["%d records dropped" % drops] * (drops > 0) \
        + ["ends at frame %d, the log at %d" % (last, told)] * (last + slack < told) + ["the log names no frame"] * (not told)
    print("RECORDING %s: %s" % ("BAD" if why else "WHOLE", "; ".join(why) or "%d presents, to frame %d of %d" % (n, last, told)))
    return 1 if why else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--line", nargs="?", const=-1, type=int, metavar="FRAME")
    ap.add_argument("--from", dest="lo", type=int, default=0)
    ap.add_argument("--to", dest="hi", type=int, default=1 << 40)
    ap.add_argument("--gap-ms", type=float, default=15.0)
    ap.add_argument("--block", type=int, default=100)
    ap.add_argument("--frames", type=int, default=10)
    ap.add_argument("--whole", metavar="LOG", help="judge the file only: 1000 presents or more, nothing dropped, and to the last 'frame=N' of the program's log; else exit 1")
    a = ap.parse_args()
    if a.whole:
        return whole(a.file, a.whole)
    ev = events(a.file)
    for need in ("frame_present", "gpu_work"):
        if need not in ev or not len(ev[need]["frame"]):
            print("CANNOT READ: no %s event in %s" % (need, a.file))
            return 3
    no, t, spans = frames_of(ev)
    keep = (no >= a.lo) & (no <= a.hi)
    no, t, spans = no[keep], {k: v[keep] for k, v in t.items()}, {k: v[keep] for k, v in spans.items()}
    if len(no) < 20:
        print("CANNOT READ: %d presents, 20 needed" % len(no))
        return 3
    bl = blocks(no, t, a.block, a.gap_ms)
    if a.line is not None:
        first = a.line
        if first < 0:
            w = max(bl, key=lambda b: b[2])
            first = int(no[(w[0] + w[1]) // 2])
        line(no, t, ev, first, a.frames, print)
        return 0
    lost = int(np.isnan(t["gpu1"]).sum())
    print("%d presents (%d to %d), %.1f commits a frame, %d without GPU times" % (len(no), no[0], no[-1], np.mean(t["n"]), lost))
    iv = intervals(t["ret"], no)
    iv = iv[~np.isnan(iv)]
    print("all of them: mean %.1f a second, felt %.1f, %.0f %% of neighbours over %g ms apart" % (1000 / np.mean(iv), felt(iv), 100 * share(iv, a.gap_ms), a.gap_ms))
    run = []
    for b in bl:
        if run and run[-1][3] == b[3]:
            run[-1][1] = b[1]
        else:
            run.append(list(b))
    print("stretches: " + ", ".join("%s %d-%d" % (w, no[i], no[j - 1]) for i, j, _, w in run[:40]) + (" ..." if len(run) > 40 else ""))
    table(ev, no, t, spans, bl, a.gap_ms, print)
    return 0


if __name__ == "__main__":
    sys.exit(main())
