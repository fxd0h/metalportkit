"""The decision rule for two sets of runs: what is the difference, and which is the least one that these runs could tell from noise.
Stdlib only, Python >= 3.9. Lower is better (the unit is a cost, for example frame time in ms).

decide(base, cand, ...) -> dict with
  decision  FASTER | SLOWER (told from noise) | SAME (the whole interval inside +-equiv_pct of the base) | CANNOT TELL (none of these) |
            VOID (n below min_n on either side; with one run a side there are only figures)
  verdict   PASS (FASTER or SAME) | FAIL (SLOWER) | VOID (VOID or CANNOT TELL: not proven)
  delta, delta_pct        cand - base, of the means of the units (one run, or one block inside a run, is one unit)
  sees, sees_pct          the least difference that these runs tell from noise at `risk` (1 - ci); a smaller one is never FASTER or SLOWER.
                          None: too few runs, whatever they show
  finds_pct               the true difference that a series like this one finds in 8 of 10
  more                    pairs of runs to add so that a difference as large as the measured one is found in 8 of 10
  ci_lo, ci_hi, n_base, n_cand, median_base, median_cand

A difference counts when two tests agree, because each fails under noise that the other stands:
  Student's t (pooled)    right for few runs when single runs scatter evenly; runs that jump between two levels break it (4 a side: 7 % false)
  all exchanges           how often does a random split of the same values into two such groups lie as far apart? True for any noise, but
                          coarse: 3 against 3 has 20 splits, so its best answer is 10 %. There both groups must lie wholly apart
Fewer than 1/risk splits (2 against 2, 2 against 3) decide nothing: two and two equal runs lie wholly apart in one series of three.
The false rate is measured in test_decide.py over the forms of noise that real runs show. Drift over the series makes the rule more careful, as long
as the arms take turns A B B A; a series that runs all of A first is not protected.
"""
import functools
import itertools
import math
import random

SPLITS = 2000       # up to this many splits all are tried, else this many random ones (fixed seed: one input, one answer)


def median(xs):
    xs = sorted(xs)
    n = len(xs)
    if n == 0:
        raise ValueError("median of nothing")
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0


def _t_cdf(t, df):
    """P(T <= t) of Student's t, whole df (Abramowitz and Stegun 26.7.3 and 26.7.4)."""
    th = math.atan(t / math.sqrt(df))
    c, s = math.cos(th), math.sin(th)
    if df % 2:
        term, tot = c, c if df > 1 else 0.0
        for k in range(3, df - 1, 2):
            term *= c * c * (k - 1) / k
            tot += term
        return 0.5 + (th + s * tot) / math.pi
    term, tot = 1.0, 1.0
    for k in range(2, df - 1, 2):
        term *= c * c * (k - 1) / k
        tot += term
    return 0.5 + s * tot / 2.0


@functools.lru_cache(maxsize=None)
def t_quantile(p, df):
    """The t with P(T <= t) = p, for p > 0.5."""
    lo, hi = 0.0, 1.0
    while _t_cdf(hi, df) < p:
        hi *= 2.0
    for _ in range(60):
        mid = (lo + hi) / 2.0
        lo, hi = (mid, hi) if _t_cdf(mid, df) < p else (lo, mid)
    return hi


@functools.lru_cache(maxsize=32)
def _splits(n, k):
    if math.comb(n + k, n) <= SPLITS:
        return tuple(itertools.combinations(range(n + k), n))
    rng = random.Random(1)
    return (tuple(range(n)),) + tuple(tuple(rng.sample(range(n + k), n)) for _ in range(SPLITS - 1))


def _rare(base, cand, risk):
    """Do at most `risk` of all splits of these values lie as far apart as this one? Where the best answer (wholly apart) is above it: is it that one?"""
    n, k = len(base), len(cand)
    xs = list(base) + list(cand)
    tot = math.fsum(xs)
    gap = lambda s: abs(s / n - (tot - s) / k)
    seen = gap(math.fsum(base))
    tol = 1e-9 * (seen + max(map(abs, xs)) * 1e-3)
    splits = _splits(n, k)
    most = max(risk, 2.0 / math.comb(n + k, n)) * len(splits) + 1e-9
    count = 0
    for idx in splits:
        count += gap(sum(xs[i] for i in idx)) >= seen - tol
        if count > most:
            return False
    return True


def told(base, cand, risk=0.05):
    """Is the difference of the means told from noise? The whole rule; the rest of this file says how far it can see."""
    n, k = len(base), len(cand)
    if min(n, k) < 1 or math.comb(n + k, n) * risk < 1 - 1e-9:
        return False
    mb, mc = math.fsum(base) / n, math.fsum(cand) / k
    ss = math.fsum((x - mb) ** 2 for x in base) + math.fsum((x - mc) ** 2 for x in cand)
    return mb != mc and abs(mc - mb) >= t_quantile(1 - risk / 2, n + k - 2) * math.sqrt(ss / (n + k - 2) * (1.0 / n + 1.0 / k)) and _rare(base, cand, risk)


def noisy(base, cand, risk):
    """Student's half of the rule alone, for a risk shared among many comparisons: is the difference inside the noise? The exchanges of a few runs
    cannot answer a risk that small, whatever the runs show."""
    n, k = len(base), len(cand)
    mb, mc = math.fsum(base) / n, math.fsum(cand) / k
    ss = math.fsum((x - mb) ** 2 for x in base) + math.fsum((x - mc) ** 2 for x in cand)
    return abs(mc - mb) < t_quantile(1 - risk / 2, n + k - 2) * math.sqrt(ss / (n + k - 2) * (1.0 / n + 1.0 / k))


def least(base, cand, risk=0.05):
    """(the least difference of the means that these units tell from noise, its half interval, standard deviation), None each when there are too few."""
    n, k = len(base), len(cand)
    if min(n, k) < 1 or n + k < 3:
        return None, None, None
    mb, mc = math.fsum(base) / n, math.fsum(cand) / k
    sd = math.sqrt((math.fsum((x - mb) ** 2 for x in base) + math.fsum((x - mc) ** 2 for x in cand)) / (n + k - 2))
    if math.comb(n + k, n) * risk < 1 - 1e-9:
        return None, None, sd
    half = t_quantile(1 - risk / 2, n + k - 2) * sd * math.sqrt(1.0 / n + 1.0 / k)
    sign = 1.0 if mc >= mb else -1.0
    at = lambda d: _rare(base, [x - mc + mb + sign * d for x in cand], risk)
    if sd == 0 or at(half):
        return half, half, sd
    lo, hi = half, half * 2.0
    while not at(hi):
        lo, hi = hi, hi * 2.0
    for _ in range(12):
        mid = (lo + hi) / 2.0
        lo, hi = (lo, mid) if at(mid) else (mid, hi)
    return hi, half, sd


def found(n, k, sd, risk=0.05, power=0.8):
    """The true difference that n runs against k find with `power`, when single runs scatter by sd. The exchanges come in steps (4 against 4: 2.9 %, then
    5.7 %), so the step below the risk is what counts; 2 % is added for the approximation (both checked in test_decide.py)."""
    c = math.comb(n + k, n)
    step = max(2, 2 * int(risk * c / 2 + 1e-9)) / c if c <= SPLITS else risk
    return 1.02 * (t_quantile(1 - min(risk, step) / 2, n + k - 2) + t_quantile(power, n + k - 2)) * sd * math.sqrt(1.0 / n + 1.0 / k)


def pairs_for(diff, sd, risk=0.05, power=0.8, most=200):
    """Runs a side so that a true difference `diff` is found with `power`, or None: more than `most`. Never 4: there one tie or one overlap between the
    groups already is no verdict, and values in whole steps have ties (68 % found instead of 80)."""
    for m in range(3, most + 1):
        if math.comb(2 * m, m) * risk >= 1 - 1e-9 and m != 4 and found(m, m, sd, risk, power) <= abs(diff):
            return m
    return None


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


def decide(base, cand, min_n=3, equiv_pct=1.0, ci=0.95, **_):
    """The rule above. Settings of the older rule (resamples, seed) are taken and change nothing."""
    risk = 1.0 - ci
    n, k = len(base), len(cand)
    out = {"n_base": n, "n_cand": k, "min_n": min_n, "ci": ci, "risk": round(risk, 6), "equiv_pct": equiv_pct, "sees": None, "sees_pct": None, "finds_pct": None, "more": None}
    if not n or not k:
        out.update(decision="VOID", verdict="VOID", why="n below min_n=%d (base %d, cand %d)" % (min_n, n, k))
        return out
    mb, mc = math.fsum(base) / n, math.fsum(cand) / k
    d = mc - mb
    pct = lambda x: None if x is None or not mb else 100.0 * x / abs(mb)
    out.update(median_base=median(base), median_cand=median(cand), delta=d, delta_pct=pct(d))
    if min(n, k) < min_n or min(n, k) < 2:
        out.update(decision="VOID", verdict="VOID", why="n below min_n=%d (base %d, cand %d)%s" % (min_n, n, k, ": one run a side shows no noise: figures only, no verdict on speed" if min(n, k) < 2 else ""))
        return out
    sees, half, sd = least(base, cand, risk)
    want = pairs_for(d, sd, risk) if d and sd else None
    out["more"] = max(1, want - min(n, k)) if want else None
    if sees is None:
        out.update(decision="CANNOT TELL", verdict="VOID", why="%d runs against %d tell nothing at a risk of %g %%, whatever they show: %d a side are the least%s" % (
            n, k, 100 * risk, next(m for m in range(2, 99) if math.comb(2 * m, m) * risk >= 1 - 1e-9), measured(out)))
        return out
    yes = told(base, cand, risk)
    sees = min(sees, abs(d)) if yes else max(sees, abs(d))
    out.update(sees=sees, sees_pct=pct(sees), finds_pct=pct(max(found(n, k, sd, risk), sees)), ci_lo=d - half, ci_hi=d + half)
    eq = abs(mb) * equiv_pct / 100.0
    dec = ("FASTER" if d < 0 else "SLOWER") if yes else "SAME" if -eq <= d - half and d + half <= eq else "CANNOT TELL"
    out.update(decision=dec, verdict={"FASTER": "PASS", "SAME": "PASS", "SLOWER": "FAIL"}.get(dec, "VOID"))
    out["why"] = ("told from noise at a risk of %g %%" % (100 * risk) if yes else "the whole interval is inside +-%g %% of the base" % equiv_pct if dec == "SAME" else
                  "not told from noise at a risk of %g %%" % (100 * risk)) + measured(out)
    return out


FIGURES = ("median_base", "median_cand", "delta", "delta_pct", "ci_lo", "ci_hi", "sees", "sees_pct", "finds_pct", "more")     # what a refused comparison must not show


def _p(x):
    return "%.*f %%" % (1 if abs(x) >= 9.95 else 2, abs(x))


def measured(d):
    """" (sees 3 %, measured 1.2 %; 4 more pairs would see it)", the text beside every decision."""
    if d.get("delta_pct") is None:
        rows = ["sees %.4g" % d["sees"]] if d.get("sees") is not None else []
        rows.append("measured %.4g" % abs(d["delta"]))
    else:
        rows = ["sees %s" % _p(d["sees_pct"])] if d.get("sees_pct") is not None else []
        rows.append("measured %s" % _p(d["delta_pct"]))
    small = d.get("sees") is None or abs(d["delta"]) <= d["sees"]
    tail = ""
    if small and d["delta"] and d.get("decision") not in ("FASTER", "SLOWER", "SAME"):
        tail = "; %d more pair%s would see it in 8 of 10 series" % (d["more"], "s" * (d["more"] != 1)) if d.get("more") else "; more than 200 pairs would be needed to see it"
    return " (%s%s)" % (", ".join(rows), tail)


def say(d):
    """One line: the decision with what it could see."""
    if d["decision"] == "VOID":
        return "VOID: " + d["why"]
    return d["decision"] + measured(d)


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
