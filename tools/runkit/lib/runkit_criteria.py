"""The criteria of one experiment, written by who asks the question, before the start (`--criteria FILE`, and the column `expect` of the arms table).

{"format": "runkit.experiment-criteria", "version": 1, "reason": TEXT,
 "expect": {ARM: {GUARD: WHY}},                 a guard of `alike` that this arm is meant to change: it is then asked of the base only
 "set": {KEY: {"value": X, "why": TEXT}},       the keys of SET below: measure, smallest effect that matters, pairs, windows, limits
 "require": [{"name", "log", "absent", "where", "why"}],      lines added to the adapter's (each needs its proofs as any other)
 "report": [{"name", "log" | "field", "per", "why"}]}         numbers told per arm beside the measure

The brake: the file is frozen into plan.json with its hash at the start; a limit is made wider than the adapter's only as far as its
`criteria_may` says ({KEY: {"max": N} | {"min": N}}); a series judged again with other criteria than the frozen ones gives at most LEAD."""
import copy
import hashlib
import json
import re

FORMAT = "runkit.experiment-criteria"
# key: (section of the adapter, name, which way is wider: +1 a larger number, -1 a smaller one, 0 no limit)
SET = {"metric": ("metric", None, 0), "clock_max_diff_pct": ("metric", "clock_max_diff_pct", 1), "equiv_pct": ("decision", "equiv_pct", 1),
       "min_n": ("decision", "min_n", -1), "pairs": ("inrun", "pairs", -1), "block_s": ("inrun", "block_s", -1), "settle_s": ("inrun", "settle_s", -1),
       "warm_s": ("inrun", "warm_s", -1), "window_start_s": ("window", "start_s", -1), "window_end_s": ("window", "end_s", -1),
       "max_others_cpu_pct": ("machine", "max_others_cpu_pct", 1), "max_others_gpu_pct": ("machine", "max_others_gpu_pct", 1)}
BASE_STEP_PCT = 5.0      # a base that moves by more than this and stays there has changed


class CriteriaError(ValueError):
    pass


def words(why, where):
    if not isinstance(why, str) or len(why.split()) < 3:
        raise CriteriaError("%s needs a reason in words (why), got %r" % (where, why))


def load(path):
    try:
        with open(path) as f:
            body = json.load(f)
    except (OSError, ValueError) as x:
        raise CriteriaError("criteria %s: %s" % (path, x))
    if not isinstance(body, dict) or body.get("format") != FORMAT:
        raise CriteriaError('criteria %s: "format" must be "%s"' % (path, FORMAT))
    return body


def with_arms(body, arms):
    """The file's body with the `expect` columns of the arms table ("GUARD: WHY; GUARD: WHY") taken in."""
    body = copy.deepcopy(body) if body else {}
    for a in arms or []:
        for part in [p.strip() for p in (a.get("expect") or "").split(";") if p.strip() not in ("", "-")]:
            guard, colon, why = part.partition(":")
            if not colon:
                raise CriteriaError("arms table, arm %s: expect is GUARD: WHY, got %r" % (a["label"], part))
            body.setdefault("expect", {}).setdefault(a["label"], {})[guard.strip()] = why.strip()
    if body and "reason" not in body and set(body) == {"expect"}:
        body["reason"] = "expected changes named in the arms table"
    if body:
        body.setdefault("format", FORMAT)
    return body


def digest(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def apply(adapter, body, labels=None, path=None):
    """A copy of the loaded adapter with the criteria in force, `_criteria` = what the plan and the verdict show. Refuses (CriteriaError)."""
    a = copy.deepcopy(adapter)
    if not body:
        return a
    extra = set(body) - {"format", "version", "reason", "expect", "set", "require", "report"}
    if extra:
        raise CriteriaError("criteria: unknown key(s) %s" % ", ".join(sorted(extra)))
    words(body.get("reason"), 'criteria: "reason"')
    changes, may = [], a.get("criteria_may") or {}
    for key, e in (body.get("set") or {}).items():
        if key not in SET:
            raise CriteriaError("criteria: set.%s is not a setting (%s)" % (key, ", ".join(sorted(SET))))
        if not isinstance(e, dict) or set(e) != {"value", "why"}:
            raise CriteriaError('criteria: set.%s is {"value": ..., "why": TEXT}' % key)
        words(e["why"], "criteria: set.%s" % key)
        section, name, wider = SET[key]
        v = e["value"]
        if key == "metric":
            if not isinstance(v, dict) or not v.get("field") or set(v) - {"field", "unit", "by", "clock"}:
                raise CriteriaError('criteria: set.metric is {"field", "unit", "by", "clock"}')
            old = a["metric"]
            a["metric"] = dict({k: old[k] for k in ("clock", "clock_max_diff_pct") if k in old}, unit="ms", **v) if "unit" not in v else \
                dict({k: old[k] for k in ("clock", "clock_max_diff_pct") if k in old}, **v)
        else:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                raise CriteriaError("criteria: set.%s needs a number" % key)
            if a.get(section) is None:
                raise CriteriaError('criteria: set.%s: the adapter has no "%s"' % (key, section))
            old = a[section].get(name)
            if key == "clock_max_diff_pct" and old is None:
                old = 3.0
            if old is not None and (v - old) * wider > 0:
                bound = (may.get(key) or {}).get("max" if wider > 0 else "min")
                if bound is None or (v - bound) * wider > 0:
                    raise CriteriaError("criteria: set.%s %g is wider than the adapter's %g, and its criteria_may %s" % (
                        key, v, old, "does not name it" if bound is None else "allows no further than %g" % bound))
            a[section][name] = v
        changes.append("%s: %s -> %s (%s)" % (key, json.dumps(old), json.dumps(v), e["why"]))
    guards = {c["name"] for c in a.get("alike") or []}
    a["_expect"] = {}
    for arm, per in (body.get("expect") or {}).items():
        if labels is not None and (arm not in labels or arm == labels[0]):
            raise CriteriaError("criteria: expect names %r, which is %s" % (arm, "the base: it is what the others are held to" if arm in labels else "no arm"))
        for guard, why in per.items():
            if guard not in guards:
                raise CriteriaError("criteria: expect.%s names %r, the adapter has no `alike` guard of that name (%s)" % (arm, guard, ", ".join(sorted(guards)) or "none"))
            words(why, "criteria: expect.%s.%s" % (arm, guard))
            a["_expect"].setdefault(arm, []).append(guard)
            changes.append("arm %s may change %r (%s)" % (arm, guard, why))
    for c in body.get("require") or []:
        words(c.get("why"), "criteria: require %r" % c.get("name"))
        if set(c) - {"name", "log", "absent", "where", "why"} or not c.get("name") or not c.get("log") or c.get("where", "log") not in ("log", "started", "window") \
                or any(x["name"] == c["name"] for x in a.get("require") or []):
            raise CriteriaError('criteria: require is {"name" (a new one), "log", "absent", "where", "why"}, got %r' % c)
        re.compile(c["log"])
        a["require"] = (a.get("require") or []) + [{k: v for k, v in c.items() if k != "why"}]
        changes.append("require %r (%s)" % (c["name"], c["why"]))
    a["_report"] = []
    for c in body.get("report") or []:
        words(c.get("why"), "criteria: report %r" % c.get("name"))
        if set(c) - {"name", "log", "field", "per", "why"} or not c.get("name") or bool(c.get("log")) == bool(c.get("field")):
            raise CriteriaError('criteria: report is {"name", "log" with one number | "field", "per", "why"}, got %r' % c)
        if c.get("log") and re.compile(c["log"]).groups != 1:
            raise CriteriaError("criteria: report %s: log needs one group, the number" % c["name"])
        a["_report"].append({k: v for k, v in c.items() if k != "why"})
    a["_criteria"] = {"sha256": digest(body), "path": path, "body": body, "changes": changes}
    return a


def cap_lead(v, why):
    """A series judged with other criteria than the frozen ones: what would pass is a lead to measure again, not a result."""
    for c in v["comparisons"]:
        if c["verdict"] == "PASS":
            c["verdict"] = "LEAD"
    if v["verdict"] == "PASS":
        v["verdict"] = "LEAD"
    v.setdefault("guards", []).append(why)
    v["unknowns"].append(why)
    v["criteria_after"] = why
    return v


def after_data(plan, given):
    """What was changed after the data were seen, or None. given: the body handed to `judge`, None when none was."""
    frozen = plan.get("criteria")
    if given is None or (frozen and frozen["sha256"] == digest(given)):
        return None
    was = (frozen or {}).get("body") or {}
    keys = sorted(k for k in set(was) | set(given) if was.get(k) != given.get(k) and k not in ("format", "version"))
    return "criteria changed after the data were seen (%s; at the start: %s): at most LEAD, measure again with them frozen" % (
        ", ".join(keys) or "the file", frozen["sha256"][:12] if frozen else "none")


def base_change(blocks, equiv_pct=1.0):
    """The base of an in-run series that moved and did not come back: {"flip", "after", "before", "now", "pct"}, or None."""
    base = [(i, b["value"]) for i, b in enumerate(blocks) if b["arm"] == "base" and b["value"] is not None]
    med = lambda v: sorted(v)[len(v) // 2] if len(v) % 2 else sum(sorted(v)[len(v) // 2 - 1:len(v) // 2 + 1]) / 2.0
    best = None
    for k in range(2, len(base) - 2):
        a, b = [v for _, v in base[:k]], [v for _, v in base[k:]]
        if not (min(b) > max(a) or max(b) < min(a)) or not med(a):
            continue
        pct = 100.0 * (med(b) / med(a) - 1.0)
        if abs(pct) > max(BASE_STEP_PCT, 3.0 * equiv_pct) and (best is None or abs(pct) > abs(best["pct"])):
            i = base[k][0]
            arm = next((x["label"] for x in reversed(blocks[:i]) if x["arm"] != "base"), None)
            best = {"flip": i + 1, "after": arm, "before": round(med(a), 3), "now": round(med(b), 3), "pct": round(pct, 2)}
    return best
