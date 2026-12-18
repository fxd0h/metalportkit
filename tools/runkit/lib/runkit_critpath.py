#!/usr/bin/env python3
"""runkit-critpath: wait-for chain of a named thread, per frame window, from an xctrace System Trace export.

  runkit-critpath --input thread-state.xml --thread NAME [--frames N | --frame-ms MS] [--depth 3] [--min-ms 0.3]
                  [--window T0,T1] [--format table|tsv]
  runkit-critpath --selftest

Input: the `thread-state` table exported with
  xctrace export --input X.trace --xpath '/trace-toc/run[@number="1"]/data/table[@schema="thread-state"]' --output thread-state.xml
(columns found by mnemonic: start, duration, thread, state, and the column whose mnemonic contains `runnable-by` = the
thread that made this one runnable; id/ref sharing in the XML is resolved), or a flat TSV with the same columns in the order
`start_ns, thread, state, duration_ns, ..., waker` (waker = last column; `--waker-col N` picks another).
Thread names may contain `(0xTID)`; the tid in parentheses identifies a thread, --thread matches the name or tid by substring.

Method: for each Blocked/Idle/Waiting segment of the root in the window, the waker is the made-runnable-by of the Runnable
segment that follows; recurse into the waker over [block start, wake] to the given depth. A segment with no wake (timeout,
trace end) is `timeout/none`. Output: one row per link: depth, thread, how it relates to its parent (waits-on), ms/frame
blocked on that waker (n/frame), and the thread's own run / waiting-for-a-core / blocked split inside the windows, all ms per
frame. Frames: --frames N divides the window by N; --frame-ms MS divides the window length by MS (frames = len/MS).
Caveat: a blocked ms is shown once per link, parents and children overlap by construction (a child's time is part of its
parent's block); do not add rows across depths."""
import bisect, collections, re, sys
import xml.etree.ElementTree as ET

CORE = ("Runnable", "Preempted", "Interrupted")
BLK = ("Blocked", "Idle", "Waiting", "Unknown", "Suspended")
TID = re.compile(r"\((0x[0-9a-fA-F]+)\)")


def load_xml(path):
    cols, ids, rows = [], {}, []
    for ev, el in ET.iterparse(path, events=("end",)):
        if el.tag == "col":
            m = el.find("mnemonic")
            cols.append(m.text if m is not None else el.get("name", ""))
        elif el.tag == "row":
            vals = []
            for c in el:
                if c.get("ref") is not None:
                    c = ids.get(c.get("ref"), c)
                elif c.get("id") is not None:
                    ids[c.get("id")] = c
                vals.append(c)
            rows.append(vals)
            el.clear()
    ci = {n: i for i, n in enumerate(cols)}
    def find(pred):
        for n, i in ci.items():
            if pred(n):
                return i
        return None
    s, d, t = find(lambda n: n == "start"), find(lambda n: n == "duration"), find(lambda n: n == "thread")
    stt = find(lambda n: n in ("state", "thread-state"))
    w = find(lambda n: "runnable-by" in n or n == "waker")
    if None in (s, d, t, stt) or w is None:
        raise SystemExit("critpath: table lacks columns start/duration/thread/state/made-runnable-by (have %s)" % cols)
    def text(c):
        return (c.get("fmt") or (c.text or "")).strip()
    out = []
    for r in rows:
        if max(s, d, t, stt, w) >= len(r):
            continue
        try:
            st0, du = int(r[s].text), int(r[d].text or 0)
        except (TypeError, ValueError):
            continue
        out.append((st0, du, text(r[t]), text(r[stt]), text(r[w])))
    return out


def load_tsv(path, wcol=-1):
    out = []
    for ln in open(path, errors="replace"):
        f = ln.rstrip("\n").split("\t")
        if len(f) < 5 or not f[0].isdigit():
            continue
        out.append((int(f[0]), int(f[3] or 0), f[1], f[2], f[wcol] if len(f) > abs(wcol) else ""))
    return out


class Trace:
    def __init__(self, rows):
        self.segs, self.names = collections.defaultdict(list), {}
        for st0, du, thr, state, wk in rows:
            m = TID.search(thr)
            key = m.group(1) if m else thr
            self.names[key] = thr.split(" (")[0] if m else thr
            w = TID.search(wk) if wk else None
            self.segs[key].append((st0, st0 + du, state, w.group(1) if w else ("ext:" + wk[:40] if wk else None)))
        for v in self.segs.values():
            v.sort()
        self.idx = {k: [s[0] for s in v] for k, v in self.segs.items()}
        self.t0 = min(v[0][0] for v in self.segs.values())
        self.t1 = max(v[-1][1] for v in self.segs.values())

    def find(self, sub):
        c = [k for k in self.segs if sub in k or sub in self.names[k]]
        if not c:
            raise SystemExit("critpath: no thread matches %r" % sub)
        return max(c, key=lambda k: sum(s[1] - s[0] for s in self.segs[k]))  # the busiest match

    def split(self, tid, a, b):
        v = self.segs.get(tid, [])
        i = max(0, bisect.bisect_right(self.idx.get(tid, []), a) - 1)
        run = core = 0
        blks = []
        while i < len(v) and v[i][0] < b:
            s0, s1, state, _ = v[i]
            lo, hi = max(s0, a), min(s1, b)
            if hi > lo:
                if state == "Running":
                    run += hi - lo
                elif state in CORE:
                    core += hi - lo
                elif state in BLK:
                    nx = v[i + 1] if i + 1 < len(v) else None
                    wk = nx[3] if nx and nx[2] == "Runnable" and nx[3] else "timeout/none"
                    blks.append((hi - lo, wk, lo, hi))
            i += 1
        return run, core, blks


def chain(tr, root, wins, nfr, depth, min_ms, parent="", seen=None, lvl=0, rows=None):
    rows = [] if rows is None else rows
    seen = seen or {root}
    run = core = blk = 0
    byw = collections.defaultdict(list)
    for a, b in wins:
        r, c, bl = tr.split(root, a, b)
        run += r; core += c
        for d, wk, lo, hi in bl:
            byw[wk].append((lo, hi, d)); blk += d
    ms = lambda x: x / 1e6 / nfr
    return run, core, blk, byw, ms


def walk(tr, root, wins, nfr, depth, min_ms, rows, lvl=0, waits_ms=None, waits_n=None, parent_wk="", seen=None):
    seen = seen or {root}
    run, core, blk, byw, ms = chain(tr, root, wins, nfr, depth, min_ms)
    rows.append((lvl, tr.names.get(root, root), root, parent_wk, waits_ms, waits_n, ms(run), ms(core), ms(blk)))
    if depth == 0:
        return
    for wk, lst in sorted(byw.items(), key=lambda kv: -sum(x[2] for x in kv[1])):
        d = sum(x[2] for x in lst)
        if ms(d) < min_ms:
            continue
        if wk in tr.segs and wk not in seen:
            walk(tr, wk, [(lo, hi) for lo, hi, _ in lst], nfr, depth - 1, min_ms, rows, lvl + 1, ms(d), len(lst) / nfr, root, seen | {wk})
        else:
            rows.append((lvl + 1, wk if wk.startswith(("timeout", "ext:")) else tr.names.get(wk, wk), wk, root, ms(d), len(lst) / nfr, 0, 0, 0))


def render(rows, fmt):
    hdr = ["depth", "thread", "tid", "waits_on_by", "blocked_ms_f", "wakes_f", "run_ms_f", "core_wait_ms_f", "blocked_total_ms_f"]
    f = lambda x: "" if x is None else ("%.2f" % x if isinstance(x, float) else str(x))
    if fmt == "tsv":
        return "\n".join(["\t".join(hdr)] + ["\t".join(f(x) for x in r) for r in rows])
    out = []
    for lv, nm, tid, par, wms, wn, run, core, blk in rows:
        pre = "  " * lv
        link = ("blocked %6.2f ms/f (%4.1f/f) woken by this" % (wms, wn)) if wms is not None else "root"
        out.append("%s%-24s %-10s %s | run %6.2f core-wait %6.2f blocked %6.2f ms/f" % (pre, nm[:24], tid[:10], link, run, core, blk))
    return "\n".join(out)


def synth():
    """main waits on render (wake), render waits on recorder, recorder runs: 10 frames of 10 ms."""
    rows = []
    for k in range(10):
        t = k * 10_000_000
        rows += [(t, 1_000_000, "main (0x1)", "Running", ""), (t + 1_000_000, 8_000_000, "main (0x1)", "Blocked", ""),
                 (t + 9_000_000, 100_000, "main (0x1)", "Runnable", "render (0x2)"), (t + 9_100_000, 900_000, "main (0x1)", "Running", ""),
                 (t, 1_000_000, "render (0x2)", "Running", ""), (t + 1_000_000, 6_000_000, "render (0x2)", "Blocked", ""),
                 (t + 7_000_000, 100_000, "render (0x2)", "Runnable", "rec (0x3)"), (t + 7_100_000, 1_900_000, "render (0x2)", "Running", ""),
                 (t + 9_000_000, 1_000_000, "render (0x2)", "Blocked", ""),
                 (t + 1_000_000, 6_000_000, "rec (0x3)", "Running", ""), (t + 7_000_000, 3_000_000, "rec (0x3)", "Blocked", "")]
    return rows


def selftest():
    import tempfile, os
    tr = Trace(synth())
    root = tr.find("main")
    rows = []
    walk(tr, root, [(tr.t0, tr.t1)], 10, 3, 0.3, rows)
    print(render(rows, "table"))
    byname = {r[1]: r for r in rows}
    assert abs(byname["render"][4] - 8.0) < 0.01, byname["render"]       # main blocked 8.0 ms/f woken by render
    assert byname["rec"][3] == "0x2" and abs(byname["rec"][4] - 6.0) < 0.01, byname["rec"]  # render blocked 6.0 on rec
    assert abs(byname["rec"][6] - 6.0) < 0.01                             # rec runs 6.0 inside render's block
    # XML path with id/ref sharing
    t = tempfile.mkdtemp(prefix="critpath-selftest-", dir=os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "scratch"))
    x = ["<trace-query-result><node><schema name='thread-state'>"]
    x += ["<col><mnemonic>%s</mnemonic></col>" % m for m in ("start", "duration", "thread", "thread-state", "made-runnable-by")]
    x.append("</schema>")
    seen = set()
    def th(n, i):
        if n in seen:
            return "<thread ref='%d'/>" % i
        seen.add(n)
        return "<thread id='%d' fmt='%s'/>" % (i, n)
    ids = {"main (0x1)": 1, "render (0x2)": 2, "rec (0x3)": 3}
    for st0, du, thr, state, wk in synth():
        w = ("<thread id='%d' fmt='%s'/>" % (90 + int(wk[-2]), wk) if wk else "<sentinel/>")
        x.append("<row><start-time>%d</start-time><duration>%d</duration>%s<thread-state fmt='%s'/>%s</row>" % (st0, du, th(thr, ids[thr]), state, w))
    x.append("</node></trace-query-result>")
    p = os.path.join(t, "ts.xml")
    open(p, "w").write("".join(x))
    tr2 = Trace(load_xml(p))
    rows2 = []
    walk(tr2, tr2.find("main"), [(tr2.t0, tr2.t1)], 10, 3, 0.3, rows2)
    assert [r[1] for r in rows2] == [r[1] for r in rows] and abs(rows2[1][4] - 8.0) < 0.01, rows2
    print("selftest ok")


def main(argv):
    if "--selftest" in argv:
        selftest()
        return 0
    if not argv or "-h" in argv or "--help" in argv:
        print(__doc__)
        return 0
    o = lambda n, d=None: argv[argv.index(n) + 1] if n in argv else d
    p, thr = o("--input"), o("--thread")
    if not p or not thr:
        sys.stderr.write("need --input and --thread\n")
        return 2
    rows = load_tsv(p, int(o("--waker-col", -1))) if p.endswith(".tsv") else load_xml(p)
    tr = Trace(rows)
    a, b = (tr.t0, tr.t1)
    if o("--window"):
        a, b = (int(x) for x in o("--window").split(","))
    nfr = int(o("--frames")) if o("--frames") else max(1, round((b - a) / 1e6 / float(o("--frame-ms", 0) or 0))) if o("--frame-ms") else 1
    out = []
    walk(tr, tr.find(thr), [(a, b)], nfr, int(o("--depth", 3)), float(o("--min-ms", 0.3)), out)
    print("# frames %d, window %.1f ms" % (nfr, (b - a) / 1e6))
    print(render(out, o("--format", "table")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
