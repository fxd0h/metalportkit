#!/usr/bin/env python3
"""runkit-ab-read: read an in-run A/B (arms flipped while one process runs) from a flips TSV and a metric log.

  runkit-ab-read --flips FLIPS.tsv --log RUN.log [--key KEY] [--settle S] [--regex RE] [--names a,b,c] [--tzero EPOCH]
  runkit-ab-read --selftest

FLIPS.tsv: lines `epoch<TAB>key<TAB>value` (epoch seconds, fractional ok; `#` comments). The arm after a flip is the
set of current values of the keys (or only KEY's value with --key).
LOG: lines with a leading timestamp (epoch seconds, or ISO `YYYY-MM-DD[T ]HH:MM:SS[.fff]` read as local time, or
`[12.5]` seconds with --tzero) and the metrics matched by --regex (groups = metrics, named by --names; default
`fps=([\\d.]+) frame_ms=([\\d.]+) gpu_ms=([\\d.]+)` and names fps,frame_ms,gpu_ms).
A log line is a sample at its timestamp covering the window of the `--window` seconds before it (default 5: a periodic
summary line). A sample is dropped when its window contains a flip or starts less than settle seconds (default 2) after one,
or when it comes before the first flip. Output: per segment (between flips) and per arm: n, mean, median of each metric;
then ABBA pairing: segments of arm A/B in order, deltas (B-A) of adjacent segments and the ABBA estimate
((B1-A1) + (B2-A2))/2 over each A B B A quartet. The last line says whether the segments of the two arms are told from noise, and the
least difference that so many segments can tell. Exit 0, 3 when nothing was usable."""
import os, re, sys, statistics as st, datetime

import runkit_decide as D

DEF_RE = r"fps=([\d.]+).*?frame_ms=([\d.]+).*?gpu_ms=([\d.]+)"
DEF_NAMES = "fps,frame_ms,gpu_ms"


def parse_ts(s, tzero):
    s = s.strip()
    m = re.match(r"^\[?(\d+(?:\.\d+)?)\]?", s)
    if m and not re.match(r"^\d{4}-\d\d-\d\d", s):
        v = float(m.group(1))
        return v + tzero if v < 1e8 and tzero else v
    m = re.match(r"^(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d(?:\.\d+)?)", s)
    if m:
        t = m.group(2)
        fmt = "%Y-%m-%d %H:%M:%S.%f" if "." in t else "%Y-%m-%d %H:%M:%S"
        return datetime.datetime.strptime(m.group(1) + " " + t, fmt).timestamp()
    return None


def read_flips(text):
    out = []
    for ln in text.splitlines():
        if not ln.strip() or ln.startswith("#"):
            continue
        f = ln.split("\t")
        if len(f) < 3:
            continue
        out.append((float(f[0]), f[1], f[2]))
    out.sort(key=lambda x: x[0])
    return out


def segments(flips, key):
    """[(t0, t1_or_None, arm)] one per flip; state accumulates per key."""
    cur, seg = {}, []
    for t, k, v in flips:
        cur[k] = v
        arm = cur.get(key, "?") if key else ",".join("%s=%s" % (a, cur[a]) for a in sorted(cur))
        if seg:
            seg[-1][1] = t
        seg.append([t, None, arm])
    return seg


def read_samples(text, rx, tzero):
    smp = []
    for ln in text.splitlines():
        t = parse_ts(ln, tzero)
        m = rx.search(ln)
        if t is None or not m:
            continue
        try:
            smp.append((t, [float(g) for g in m.groups()]))
        except ValueError:
            pass
    return smp


def analyse(flips, samples, key=None, settle=2.0, window=5.0):
    segs = segments(flips, key)
    ft = [f[0] for f in flips]
    per = [[] for _ in segs]
    dropped = 0
    for t, vals in samples:
        lo = t - window
        if not ft or t <= ft[0]:
            dropped += 1
            continue
        if any(f < t and lo < f + settle for f in ft):
            dropped += 1  # the window holds a flip, or starts inside its settle time
            continue
        for i, (s0, s1, arm) in enumerate(segs):
            if t > s0 and (s1 is None or t <= s1):
                per[i].append(vals)
                break
    return segs, per, dropped


def summ(rows, nm):
    return {n: (st.mean(r[i] for r in rows), st.median(r[i] for r in rows)) for i, n in enumerate(nm)}


def abba(segs, per, nm, idx=0):
    """Pair adjacent segments of different arms (first two distinct arms named A,B); ABBA quartets over segment medians."""
    live = [(s[2], st.median(r[idx] for r in p)) for s, p in zip(segs, per) if p]
    arms = []
    for a, _ in live:
        if a not in arms:
            arms.append(a)
    res = {"arms": arms[:2], "adjacent": [], "quartets": []}
    if len(arms) < 2:
        return res
    A, B = arms[0], arms[1]
    seq = [(a, v) for a, v in live if a in (A, B)]
    for (a1, v1), (a2, v2) in zip(seq, seq[1:]):
        if a1 != a2:
            res["adjacent"].append(v2 - v1 if (a1, a2) == (A, B) else v1 - v2)  # always B - A
    for i in range(len(seq) - 3):
        q = seq[i:i + 4]
        if [x[0] for x in q] == [A, B, B, A]:
            res["quartets"].append(((q[1][1] - q[0][1]) + (q[2][1] - q[3][1])) / 2)
        elif [x[0] for x in q] == [B, A, A, B]:
            res["quartets"].append(((q[0][1] - q[1][1]) + (q[3][1] - q[2][1])) / 2)
    return res


def report(flips, samples, nm, key, settle, window):
    segs, per, dropped = analyse(flips, samples, key, settle, window)
    out = []
    n_used = sum(len(p) for p in per)
    out.append("# samples used %d dropped %d (settle %.1f s, window %.1f s)" % (n_used, dropped, settle, window))
    out.append("segment\tt0\tarm\tn\t" + "\t".join("%s_mean\t%s_median" % (n, n) for n in nm))
    for i, ((s0, s1, arm), p) in enumerate(zip(segs, per)):
        if p:
            sm = summ(p, nm)
            out.append("%d\t%.1f\t%s\t%d\t%s" % (i, s0, arm, len(p), "\t".join("%.3f\t%.3f" % sm[n] for n in nm)))
        else:
            out.append("%d\t%.1f\t%s\t0\t" % (i, s0, arm))
    arms = {}
    for (s0, s1, arm), p in zip(segs, per):
        arms.setdefault(arm, []).extend(p)
    out.append("arm\tn\t" + "\t".join("%s_mean\t%s_median" % (n, n) for n in nm))
    for arm, p in arms.items():
        if p:
            sm = summ(p, nm)
            out.append("%s\t%d\t%s" % (arm, len(p), "\t".join("%.3f\t%.3f" % sm[n] for n in nm)))
    ab = abba(segs, per, nm)
    if len(ab["arms"]) == 2:
        out.append("abba %s -> %s on %s: adjacent-segment deltas n=%d median %s; ABBA quartets n=%d median %s" % (
            ab["arms"][0], ab["arms"][1], nm[0], len(ab["adjacent"]),
            "%+.3f" % st.median(ab["adjacent"]) if ab["adjacent"] else "n/a",
            len(ab["quartets"]), "%+.3f" % st.median(ab["quartets"]) if ab["quartets"] else "n/a"))
        side = lambda a: [st.median(r[0] for r in p) for s, p in zip(segs, per) if p and s[2] == a]
        d = D.decide(side(ab["arms"][0]), side(ab["arms"][1]), min_n=1)
        word = {"FASTER": "LOWER", "SLOWER": "HIGHER"}.get(d["decision"], d["decision"])          # fps or ms: this reader does not know which is better
        out.append("verdict %s against %s on %s: %s%s" % (ab["arms"][1], ab["arms"][0], nm[0], word, D.say(d)[len(d["decision"]):]))
    return out, n_used


def selftest():
    flips = []
    t = 1000.0
    for k in range(8):  # A B B A A B B A, 30 s each
        flips.append((t + 30 * k, "arm", ("A", "B", "B", "A", "A", "B", "B", "A")[k]))
    lines = []
    for k in range(8):
        v = 20.0 if ("A", "B", "B", "A", "A", "B", "B", "A")[k] == "A" else 30.0
        for s in range(6):  # samples every 5 s, end at t+5(s+1)
            ts = 1000.0 + 30 * k + 5 * (s + 1)
            lines.append("%.1f fps=%.2f frame_ms=%.1f gpu_ms=%.1f" % (ts, v, 1000 / v, 10))
    rx = re.compile(DEF_RE)
    smp = read_samples("\n".join(lines), rx, 0)
    nm = DEF_NAMES.split(",")
    out, n = report(flips, smp, nm, "arm", 2.0, 5.0)
    print("\n".join(out))
    # the window of the first sample after a flip (t0+5) covers t0..t0+5: inside settle -> dropped; the second (t0+10) kept.
    assert n == 8 * 5, n
    A = [l for l in out if l.startswith("A\t")][0]
    B = [l for l in out if l.startswith("B\t")][0]
    assert "\t20.000\t20.000" in A and "\t30.000\t30.000" in B, (A, B)
    assert "ABBA quartets n=" in out[-2] and "+10.000" in out[-2], out[-2]
    assert out[-1].startswith("verdict B against A on fps: HIGHER (sees 0.00 %, measured 50.0 %"), out[-1]
    out, _ = report(flips[:4], smp[:20], nm, "arm", 2.0, 5.0)
    assert "CANNOT TELL (measured 50.0 %" in out[-1], out[-1]               # two segments an arm, as far apart as they are
    out, _ = report(flips[:2], smp[:10], nm, "arm", 2.0, 5.0)
    assert "VOID" in out[-1] and "no verdict on speed" in out[-1], out[-1]
    # a straddling sample is dropped: window (t0-?): sample at flip+1 covers the flip itself
    smp2 = read_samples("1031.0 fps=99 frame_ms=1 gpu_ms=1", rx, 0)
    seg, per, dr = analyse(flips, smp2, "arm", 2.0, 5.0)
    assert dr == 1 and not any(per), (dr, per)
    # ISO timestamp and tzero seconds forms
    assert parse_ts("[12.5] x", 100.0) == 112.5
    assert abs(parse_ts("2026-12-17 10:00:00.5 x", 0) - datetime.datetime(2026, 12, 17, 10, 0, 0, 500000).timestamp()) < 1e-6
    print("selftest ok")


def main(argv):
    if "--selftest" in argv:
        selftest()
        return 0
    if "-h" in argv or "--help" in argv or not argv:
        print(__doc__)
        return 0
    def opt(n, d=None):
        return argv[argv.index(n) + 1] if n in argv else d
    fl, lg = opt("--flips"), opt("--log")
    if not fl or not lg:
        sys.stderr.write("need --flips and --log\n")
        return 2
    rx = re.compile(opt("--regex", DEF_RE))
    nm = opt("--names", DEF_NAMES).split(",")
    if rx.groups != len(nm):
        sys.stderr.write("regex has %d groups, --names has %d\n" % (rx.groups, len(nm)))
        return 2
    flips = read_flips(open(fl, errors="replace").read())
    smp = read_samples(re.sub(r"\x1b\[[0-9;]*m", "", open(lg, errors="replace").read()), rx, float(opt("--tzero", 0)))
    out, n = report(flips, smp, nm, opt("--key"), float(opt("--settle", 2)), float(opt("--window", 5)))
    print("\n".join(out))
    return 0 if n else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
