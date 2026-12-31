"""The clock and the power state beside a figure. Milliseconds of the GPU are work divided by its clock: the same frame takes 26 ms at 1593 MHz and 44 at 950.
Used by runkit_experiment: a metric `"by": "cycles"` is judged in millions of GPU cycles, and one in ms is refused when its arms had different clocks."""
import re
import time

import runkit_decide as D
import runkit_machine
import runkit_screen


def spec_problem(m):
    """What is wrong with the clock keys of `metric`, or ""."""
    c = m.get("clock", "machine")
    if m.get("by", "time") not in ("time", "cycles"):
        return 'metric.by is "time" or "cycles"'
    if c != "machine" and not (isinstance(c, dict) and set(c) == {"log"}):
        return 'metric.clock is "machine" (the recorder) or {"log": REGEX with the MHz as its group}'
    if isinstance(c, dict):
        try:
            if re.compile(c["log"]).groups != 1:
                return "metric.clock.log needs one group, the MHz"
        except (re.error, TypeError) as x:
            return "metric.clock.log: %s" % x
    d = m.get("clock_max_diff_pct", 3.0)
    if d is not None and (isinstance(d, bool) or not isinstance(d, (int, float)) or d < 0):
        return "metric.clock_max_diff_pct is a number, or null for no check"
    if m.get("by") == "cycles" and m.get("unit", "ms") != "ms":
        return "metric.by cycles needs a field in ms"
    return ""


def name(m):
    return m["field"] + (" in cycles" if m.get("by") == "cycles" else "")


def unit(m):
    return "Mcycles" if m.get("by") == "cycles" else m.get("unit", "")


def from_log(rx, tail, t0, t1):
    """Median MHz of the lines in [t0, t1); with none there, the last one before it when it is at most 15 s old."""
    r = re.compile(rx)
    got = [(t, float(m.group(1))) for _, t, l in tail.lines if t is not None for m in [r.search(l)] if m]
    inside = [v for t, v in got if t0 <= t < t1]
    if inside:
        return D.median(inside)
    before = [v for t, v in got if t0 - 15 <= t < t0]
    return before[-1] if before else None


def attach(res, m, tail, recording=None, wall=None, own=()):
    """Write the GPU's MHz beside every unit of the run (its window, or each block), and turn ms into cycles when the metric asks for it.
    -> why the run cannot be judged, or "". wall(t): program time to wall time, for the recorder."""
    units = res.get("blocks") or ([res["metric"]] if res.get("metric") else [])
    c = m.get("clock", "machine")
    missing = 0
    for u in units:
        if u.get("value") is None:
            continue
        if u.get("mhz") is None:
            if isinstance(c, dict):
                u["mhz"] = from_log(c["log"], tail, *u["window"]) if tail is not None else None
            elif recording and wall:
                s = runkit_machine.summary(recording, wall(u["window"][0]), wall(u["window"][1]), own)
                u["mhz"] = (s.get("mean") or {}).get("gpu.mhz")
            elif not res.get("blocks"):
                u["mhz"] = (((res.get("machine") or {}).get("window") or {}).get("mean") or {}).get("gpu.mhz")
        if m.get("by") == "cycles" and "ms" not in u:
            u["ms"] = u["value"]
            u["value"] = u["ms"] * u["mhz"] / 1000.0 if u["mhz"] else None
            missing += not u["mhz"]
    if missing:
        return "the GPU's clock is not known for %d of %d unit(s), so its cycles are not (metric.clock)" % (missing, len(units))
    return ""


def beside(m, base, cand):
    """({ms, mhz of both sides}, why a verdict in time is refused or ""). base, cand: the units that are compared."""
    med = lambda us, k: D.median([u[k] for u in us if u.get(k) is not None]) if us and all(u.get(k) is not None for u in us) else None
    out = {"base_mhz": med(base, "mhz"), "cand_mhz": med(cand, "mhz")}
    if m.get("by") == "cycles":
        out.update(base_ms=med(base, "ms"), cand_ms=med(cand, "ms"))
        return out, ""
    lim = m.get("clock_max_diff_pct", 3.0)
    a, b = out["base_mhz"], out["cand_mhz"]
    if lim is None or not a or not b or m.get("unit", "ms") != "ms":
        return out, ""
    d = 100.0 * (b - a) / a
    if abs(d) <= lim:
        return out, ""
    return out, "the GPU ran at %.0f MHz for the base and at %.0f for the candidate (%+.1f %%, limit %g): ms do not compare the work. Judge it in cycles: \"by\": \"cycles\" in metric, then `judge`" % (a, b, d, lim)


def before(last_run=None, minutes=10.0):
    """What this Mac did in the minutes before a start: jobs of the queue, and the program's own last run. [text], the longest first."""
    import runkit_jobs as J
    t, rows = time.time(), []
    since = t - minutes * 60
    try:
        for r in J.all_recs():
            a, b = r.get("started_at"), r.get("finished_at") or t
            if a and b > since and (r.get("finished_at") or r.get("state") == "running"):
                rows.append((min(b, t) - max(a, since), "%s (%s)" % (J.what_is(r), r.get("class"))))
    except (OSError, ValueError, KeyError):
        rows.append((0.0, "the job registry could not be read"))
    if last_run:
        a, b = last_run
        if b > since:
            rows.append((b - max(a, since), "the program itself, until %.0f s before" % (t - b)))
    return ["%s %.0f s" % (n, s) for s, n in sorted(rows, reverse=True)[:5]]


def state(res):
    """The power state of one run in a line, from its recording and what ran before it."""
    m = (res.get("machine") or {}).get("window") or res.get("machine") or {}
    v = m.get("mean") or {}
    out = ["%s %s" % (("%.0f" % v[k]), t) for k, t in (("gpu.mhz", "MHz GPU"), ("power.system_w", "W system"), ("power.gpu_w", "W GPU"), ("power.cpu_w", "W CPU")) if v.get(k) is not None]
    out += ["%.2f W on the processor by the program" % v["run.energy_w"]] if v.get("run.energy_w") is not None else []
    p = m.get("thermal_pressure")
    if p:
        out.append("pressure " + (", ".join("%s %s" % kv for kv in sorted(p.items())) if isinstance(p, dict) else str(p)))
    if not out:
        out = ["power state not recorded (%s)" % (m.get("unknown") or 'adapter key "machine"')]
    if res.get("screen"):
        out.append(" then ".join(runkit_screen.distinct(res["screen"])))
    b = res.get("before")
    return ", ".join(out) + ("; in the 10 min before: " + ("; ".join(b[:3]) or "nothing of the queue") if b is not None else "")
