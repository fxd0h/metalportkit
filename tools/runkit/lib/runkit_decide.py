"""The experiment decision rule: median per arm and a bootstrap confidence interval of the difference of medians.
Stdlib only, Python >= 3.9. Lower is better (the unit is a cost, for example frame time in ms).

decide(base, cand, ...) -> dict with
  decision  FASTER (the whole CI below 0) | SLOWER (the whole CI above 0) | SAME (the whole CI inside +-equiv_pct of
            the base median) | INCONCLUSIVE (none of these) | VOID (n below min_n on either side)
  verdict   PASS (FASTER or SAME) | FAIL (SLOWER) | VOID (VOID or INCONCLUSIVE: not proven)
  delta, delta_pct, ci_lo, ci_hi (of cand - base, same unit), n_base, n_cand, median_base, median_cand
The bootstrap resamples the units of each arm independently (units = per-run medians across runs, or per-block medians
inside one run) with a fixed seed, so the same input gives the same verdict.
"""
import random


def median(xs):
    xs = sorted(xs)
    n = len(xs)
    if n == 0:
        raise ValueError("median of nothing")
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0


def bootstrap_ci(base, cand, resamples=2000, ci=0.95, seed=1):
    rng = random.Random(seed)
    nb, nc = len(base), len(cand)
    ds = []
    for _ in range(resamples):
        b = [base[rng.randrange(nb)] for _ in range(nb)]
        c = [cand[rng.randrange(nc)] for _ in range(nc)]
        ds.append(median(c) - median(b))
    ds.sort()
    lo_i = int((1 - ci) / 2 * resamples)
    hi_i = min(resamples - 1, int((1 + ci) / 2 * resamples) - 1)
    return ds[lo_i], ds[hi_i]


def work_check(base, cand, max_diff_pct):
    """Did the two arms do the same work? base and cand are one work-counter value per unit (draws per frame, items per
    tick...), None where a unit has none. Returns a dict: ok False when the medians differ by more than max_diff_pct of
    the base median, or when a value is missing (not checkable is never "the same"). spread_pct is the largest
    max-min inside one arm, in percent of that arm's median: reported, not judged."""
    out = {"max_diff_pct": max_diff_pct, "ok": False, "spread_pct": None, "diff_pct": None,
           "median_base": None, "median_cand": None}
    missing = [n for n, xs in (("base", base), ("cand", cand)) if not xs or any(x is None for x in xs)]
    if missing:
        out["why"] = "not checkable: no work value for every unit of %s" % " and ".join(missing)
        return out
    mb, mc = median(base), median(cand)
    pct = (lambda d, m: 0.0 if d == 0 else (float("inf") if m == 0 else 100.0 * d / abs(m)))
    diff = pct(abs(mc - mb), mb)
    out.update(median_base=mb, median_cand=mc, diff_pct=diff, ok=diff <= max_diff_pct,
               spread_pct=max(pct(max(xs) - min(xs), median(xs)) for xs in (base, cand)))
    out["why"] = "base %g, candidate %g: %.1f %% apart, limit %g %%" % (mb, mc, diff, max_diff_pct)
    return out


def decide(base, cand, min_n=3, equiv_pct=1.0, resamples=2000, ci=0.95, seed=1):
    out = {"n_base": len(base), "n_cand": len(cand), "min_n": min_n, "ci": ci, "resamples": resamples,
           "equiv_pct": equiv_pct, "seed": seed}
    if len(base) < max(1, min_n) or len(cand) < max(1, min_n):
        out.update(decision="VOID", verdict="VOID", why="n below min_n=%d (base %d, cand %d)" % (min_n, len(base), len(cand)))
        return out
    mb, mc = median(base), median(cand)
    lo, hi = bootstrap_ci(base, cand, resamples, ci, seed)
    eq = abs(mb) * equiv_pct / 100.0
    if hi < 0:
        d = "FASTER"
    elif lo > 0:
        d = "SLOWER"
    elif -eq <= lo and hi <= eq:
        d = "SAME"
    else:
        d = "INCONCLUSIVE"
    out.update(median_base=mb, median_cand=mc, delta=mc - mb, delta_pct=(100.0 * (mc - mb) / mb) if mb else None,
               ci_lo=lo, ci_hi=hi, decision=d,
               verdict={"FASTER": "PASS", "SAME": "PASS", "SLOWER": "FAIL"}.get(d, "VOID"),
               why={"FASTER": "the whole CI is below 0", "SLOWER": "the whole CI is above 0",
                    "SAME": "the whole CI is inside +-%g %% of the base" % equiv_pct,
                    "INCONCLUSIVE": "the CI crosses 0 and leaves the +-%g %% band: more units needed" % equiv_pct}[d])
    return out


def settling(points, t0, t1, tol_pct, bin_s=1.0):
    """Seconds after a change at t0 until a block's value stays inside the noise of the block's end. points: [(t, value)].
    The value is the median of each `bin_s`; the end is the second half of the block; the noise is how far that half strays from its own median, and at
    least tol_pct of it. -> None when the block is too short to tell (under 4 bins with a value)."""
    bins = {}
    for t, v in points:
        if t0 <= t < t1:
            bins.setdefault(int((t - t0) / bin_s), []).append(v)
    rows = [(k, median(v)) for k, v in sorted(bins.items())]
    if len(rows) < 4:
        return None
    end = [v for _, v in rows[len(rows) // 2:]]
    ref = median(end)
    tol = max(max(abs(v - ref) for v in end), abs(ref) * tol_pct / 100.0)
    out = [k for k, v in rows if abs(v - ref) > tol]
    return (out[-1] + 1) * bin_s if out else 0.0
