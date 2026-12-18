#!/usr/bin/env python3
"""runkit-cost-drift: flag a per-unit cost that grows while the work stays flat (ms per MiB, ms per item rising across a run).

  runkit-cost-drift LOG --time-re RE --work-re RE [--windows N] [--ratio R]     one row per line where both regexes match (group 1 = number)
  runkit-cost-drift TSV --time-col N --work-col N [--windows N] [--ratio R]     columns are 1-based, header lines (non-numeric) skipped
  runkit-cost-drift --selftest

Rows are split into N equal windows (default 4). Per window: ms/unit = sum(time) / sum(work). Output per window, the slope of
ms/unit over the row index (per window step) and a verdict. DRIFT (exit 1): last window ms/unit >= R x first (default 1.5) while
mean work per row moved by less than 25 percent (the work stayed flat). FLAT (exit 0) otherwise. WORK-VARIES (exit 0): cost grew
but the work did not stay flat, so it is not a drift of the per-unit cost. Exit 2 usage / too few rows.
Cause seen in practice: frame-critical parallel work ran on a background-QoS (utility class) thread pool and was starved once the
main workload filled the performance cores; the fix is to run frame-critical helpers at the frame's QoS class."""
import os, re, sys


def windows(rows, n):
    k = len(rows) // n; out = []
    for i in range(n):
        ch = rows[i * k:(i + 1) * k] if i < n - 1 else rows[i * k:]
        tw = sum(w for _, w in ch)
        out.append((sum(t for t, _ in ch) / tw if tw else float("inf"), tw / len(ch)))
    return out


def slope(ys):
    n = len(ys); mx = (n - 1) / 2; my = sum(ys) / n
    d = sum((i - mx) ** 2 for i in range(n))
    return sum((i - mx) * (y - my) for i, y in enumerate(ys)) / d if d else 0.0


def verdict(rows, n=4, ratio=1.5):
    w = windows(rows, n); cost = [c for c, _ in w]; work = [x for _, x in w]
    grew = cost[0] > 0 and cost[-1] >= ratio * cost[0]
    flat_work = work[0] > 0 and abs(work[-1] - work[0]) <= 0.25 * work[0]
    return ("DRIFT" if grew and flat_work else "WORK-VARIES" if grew else "FLAT"), w, slope(cost)


def read_rows(path, time_re=None, work_re=None, tcol=None, wcol=None):
    rows = []
    for ln in open(path, errors="replace"):
        try:
            if time_re:
                a, b = re.search(time_re, ln), re.search(work_re, ln)
                if a and b: rows.append((float(a.group(1)), float(b.group(1))))
            else:
                f = ln.rstrip("\n").split("\t"); rows.append((float(f[tcol - 1]), float(f[wcol - 1])))
        except (ValueError, IndexError):
            continue
    return rows


def selftest():
    import tempfile
    d = tempfile.mkdtemp(dir=os.environ.get("MPK_RUNKIT_TEST_DIR") or None); bad = []
    flat = ["t=%.2f ms work=%d MiB" % (10 + (i % 3) * 0.1, 5) for i in range(40)]
    drift = ["t=%.2f ms work=%d MiB" % (10 * (1 + i / 13), 5) for i in range(40)]      # about 4x by the end, work flat
    more = ["t=%.2f ms work=%d MiB" % (10 * (1 + i / 13), 5 * (1 + i / 13)) for i in range(40)]  # cost per unit constant
    for name, lines, want in (("flat", flat, "FLAT"), ("drift", drift, "DRIFT"), ("scaling work", more, "FLAT")):
        p = os.path.join(d, name.replace(" ", "_")); open(p, "w").write("\n".join(lines) + "\n")
        v = verdict(read_rows(p, r"t=([\d.]+) ms", r"work=([\d.]+)"))[0]
        if v != want: bad.append("%s: %s != %s" % (name, v, want))
    v, _, s = verdict([(10 + i, 5) for i in range(40)]); 
    if not (v == "DRIFT" and s > 0): bad.append("slope %r %r" % (v, s))
    wv = verdict([(10 * (1 + i / 13), 5 if i < 20 else 1) for i in range(40)])[0]
    if wv != "WORK-VARIES": bad.append("work varies: %s" % wv)
    t = os.path.join(d, "x.tsv"); open(t, "w").write("ms\tmib\n" + "".join("%d\t5\n" % (10 + i) for i in range(40)))
    if verdict(read_rows(t, tcol=1, wcol=2))[0] != "DRIFT": bad.append("tsv")
    for b in bad: print("FAIL", b)
    print("runkit-cost-drift selftest:", "FAIL" if bad else "ok"); return 1 if bad else 0


def main(argv):
    import argparse
    if "--selftest" in argv: return selftest()
    p = argparse.ArgumentParser(prog="runkit-cost-drift", description=__doc__.split("\n")[0])
    p.add_argument("file"); p.add_argument("--time-re"); p.add_argument("--work-re")
    p.add_argument("--time-col", type=int); p.add_argument("--work-col", type=int)
    p.add_argument("--windows", type=int, default=4); p.add_argument("--ratio", type=float, default=1.5)
    o = p.parse_args(argv)
    if not ((o.time_re and o.work_re) or (o.time_col and o.work_col)):
        print("usage: give --time-re and --work-re, or --time-col and --work-col", file=sys.stderr); return 2
    rows = read_rows(o.file, o.time_re, o.work_re, o.time_col, o.work_col)
    if len(rows) < 2 * o.windows:
        print("too few rows: %d (need %d)" % (len(rows), 2 * o.windows), file=sys.stderr); return 2
    v, w, s = verdict(rows, o.windows, o.ratio)
    for i, (c, x) in enumerate(w): print("window %d\tms_per_unit=%.4f\tmean_work=%.3f" % (i + 1, c, x))
    print("slope_per_window=%.4f\tverdict=%s" % (s, v)); return 1 if v == "DRIFT" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
