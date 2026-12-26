"""runkit-compare fields: what do these logs say. Medians, spread and conditions of named numbers over many logs, by group.

  runkit-compare fields [--json] --field F [--field F2 ...] [--adapter A.json] [--line RE ...] [--group RE] [--base NAME]
                        [--after RE [--window S:E]] [--last N] [--where COND ...] [--require RE ...] [--forbid RE ...] PATH...
      Every PATH is a log, a run folder of runkit-experiment (its run.json names the log and the arm), or the --out folder of an
      experiment (all its runs). A quoted glob works too.
      --field F      a NAME=NUMBER of the log; or A/B, A*B, A+B, A-B of two of them, taken sample by sample
      --line RE      only lines that match are read; the first --line makes the samples, the values of the others are carried on
                     to the next sample (a clock printed on a line of its own). Without --line: every line that has a wanted
                     name. Named groups (?P<gpu_ms>...) name numbers of a log that has no NAME=NUMBER
      --adapter A    take samples, ready line, window and `require` from an experiment adapter
      --after RE     count only samples after the first line that matches; --window S:E: seconds S to E after it
      --last N       only the last N samples of each log
      --where COND   only samples with NAME>NUMBER, <, >=, <= or =
      --require RE   a log without such a line is left out and named; --forbid RE: a log with one
      --group RE     group 1 of RE on the path is the group; default: the arm of a run folder, else all logs are one group
      --base NAME    the group the others are compared with (default: the first)
A log that holds `disturbs=WHAT` (a timer or probe that changes the order or the cost of what it measures, for example disturbs=order,cost:4%) is
compared only with logs that say the same, and never with a plain run: refused, exit 78. --disturbed-ok REASON shows the medians, not the comparison.
One log is one unit: its median. A group shows the median of its logs and their lowest and highest. Two groups are compared from two logs a
side on: beyond = every log of one side is above every log of the other; this says that they are apart, not that it is proven
(with n logs a side the chance of that by luck is printed). A judged A/B is `runkit-experiment`.
Exit: 0 answered | 78 refused | 2 usage | 3 nothing to answer from (no log, no sample, a field in none)."""
import glob, json, math, os, re, sys

import runkit_experiment as E
from runkit_decide import median

NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
COND = re.compile(r"^([\w.]+)\s*(>=|<=|>|<|=)\s*(%s)$" % NUM)
OPS = {">": lambda a, b: a > b, "<": lambda a, b: a < b, ">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b, "=": lambda a, b: a == b}
CLOCK = re.compile(r"^\W*(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?)|\bt=(%s)\b|^\[\s*(\d+\.\d+)\]" % NUM)


class Usage(Exception):
    pass


def options(a):
    o = {"field": [], "line": [], "where": [], "require": [], "forbid": []}
    paths, i = [], 0
    while i < len(a):
        k = a[i][2:]
        if a[i] == "--json":
            o["json"] = True
        elif a[i].startswith("--") and k in ("field", "line", "where", "require", "forbid", "adapter", "group", "base", "after", "window", "last", "disturbed-ok"):
            i += 1
            if i >= len(a):
                raise Usage("--%s needs a value" % k)
            if isinstance(o.get(k), list):
                o[k].append(a[i])
            else:
                o[k] = a[i]
        elif a[i].startswith("-"):
            raise Usage("unknown option %s" % a[i])
        else:
            paths.append(a[i])
        i += 1
    if not o["field"] or not paths:
        raise Usage("--field and at least one PATH are needed")
    return o, paths


def split_field(f):
    m = re.match(r"^([A-Za-z_][\w.]*)(?:([/*+-])([A-Za-z_][\w.]*))?$", f)
    if not m:
        raise Usage("--field %r is NAME, or two names with one of / * + -" % f)
    return m.group(1), m.group(2), m.group(3)


def logs_of(paths, group):
    """[(name, group, log path or None, why not)]"""
    out = []
    for p in [q for x in paths for q in (sorted(glob.glob(os.path.expanduser(x))) or [os.path.expanduser(x)])]:
        runs = os.path.join(p, "runs")
        dirs = [os.path.join(runs, d) for d in sorted(os.listdir(runs))] if os.path.isdir(runs) else [p]
        for d in dirs:
            log, arm, why = d, "all", None
            if os.path.isdir(d):
                rj = os.path.join(d, "run.json")
                if os.path.isfile(rj):
                    with open(rj) as f:
                        r = json.load(f)
                    log, arm = r.get("log"), r.get("arm", "all")
                    if r.get("verdict") not in (None, "PASS"):
                        why = "its run is %s: %s" % (r["verdict"], "; ".join(r.get("reasons") or [])[:200])
                else:
                    log, why = None, "a folder without run.json: name the log itself"
            if group:
                m = re.search(group, d)
                arm = m.group(1) if m and m.groups() else None
                if arm is None:
                    why = why or "--group does not match its path"
            if not why and not (log and os.path.isfile(log)):
                why = "no such log"
            out.append((d, arm, log, why))
    return out


def number(x):
    m = re.match(r"^" + NUM, x)
    return float(m.group(0)) if m else None


def samples(lines, names, rxs):
    """[(time or None, {name: number})]: a sample is a line with one of the wanted names (or that matches the first --line)."""
    out, carried = [], {}
    pair = re.compile(r"(?<![\w.])(%s)=\"?(%s)" % ("|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)), NUM))
    for l in lines:
        hit = None
        for i, rx in enumerate(rxs):
            hit = rx.search(l)
            if hit:
                break
        if rxs and not hit:
            continue
        got = {k: float(v) for k, v in pair.findall(l)}
        if hit:
            got.update({k: number(v) for k, v in hit.groupdict().items() if v is not None and number(v) is not None})
        if not got:
            continue
        if rxs and i > 0:
            carried.update(got)
            continue
        m = CLOCK.search(l)
        t = E.program_time(next(x for x in m.groups() if x).replace(",", ".")) if m else None
        out.append((t, dict(carried, **got)))
    return out


def disturbs(log):
    """What the log says that its own measuring changed, as a set of words ("" = it says nothing)."""
    out = set()
    with open(log, errors="replace") as f:
        for l in f:
            for m in re.findall(r"\bdisturbs=([\w:.,%+-]+)", l) if "disturbs=" in l else ():
                out |= {x.split(":")[0] for x in m.split(",") if x and x not in ("none", "nothing")}
    return ",".join(sorted(out))


def read(log, o, names, ad):
    """(rows of numbers, text why there are none)"""
    with open(log, errors="replace") as f:
        lines = [E.ANSI.sub("", l.rstrip("\n")) for l in f]
    if ad:
        bad = E.require_missing(ad["require"], lines)
        if bad:
            return None, "condition not met: " + "; ".join(bad)[:300]
    for r in o["require"]:
        if not any(re.search(r, l) for l in lines):
            return None, "no line matches %s" % r
    for r in o["forbid"]:
        hit = next((l for l in lines if re.search(r, l)), None)
        if hit:
            return None, "it has the line %r" % hit[:160]
    if ad:
        t = E.Tail(log, ad)
        for l in lines:
            t.add(l, 0.0)
        w = E.world_t(t, ad.get("world_ready"))
        if w is None:
            return None, "the ready event %s never came" % ad.get("world_ready")
        lo, hi = window(o) if o.get("window") else (float(ad["window"]["start_s"]), float(ad["window"]["end_s"]))
        rows = [{k: E.R.num(s.get(k)) for k in names} for s in E.cut(t.samples, w + lo, w + hi)]
        rows = [{k: v for k, v in r.items() if v is not None} for r in rows]
    else:
        start = 0
        t0 = None
        if o.get("after"):
            start = next((i for i, l in enumerate(lines) if re.search(o["after"], l)), None)
            if start is None:
                return None, "no line matches --after %s" % o["after"]
            m = CLOCK.search(lines[start])
            t0 = E.program_time(next(x for x in m.groups() if x).replace(",", ".")) if m else None
        got = samples(lines[start:], names, [re.compile(x) for x in o["line"]])
        if o.get("window"):
            if t0 is None:
                t0 = next((t for t, _ in got if t is not None), None)
            if t0 is None or any(t is None for t, _ in got):
                return None, "--window needs a time on each sample line (a clock time, t=SECONDS or [SECONDS])"
            lo, hi = window(o)
            got = [(t, r) for t, r in got if t0 + lo <= t < t0 + hi]
        rows = [r for _, r in got]
    for c in o["where"]:
        k, op, v = COND.match(c).groups()
        rows = [r for r in rows if k in r and OPS[op](r[k], float(v))]
    if o.get("last"):
        rows = rows[-int(o["last"]):]
    return rows, None if rows else "no sample is left"


def window(o):
    m = re.match(r"^(%s):(%s)$" % (NUM, NUM), o["window"])
    if not m:
        raise Usage("--window is S:E in seconds")
    return float(m.group(1)), float(m.group(2))


def value(row, f):
    a, op, b = f
    if a not in row or b and b not in row:
        return None
    if not op:
        return row[a]
    x, y = row[a], row[b]
    return None if op == "/" and y == 0 else {"/": lambda: x / y, "*": lambda: x * y, "+": lambda: x + y, "-": lambda: x - y}[op]()


def answer(o, paths):
    fields = [(f, split_field(f)) for f in o["field"]]
    for c in o["where"]:
        if not COND.match(c):
            raise Usage("--where %r is NAME>NUMBER, with <, >=, <= or =" % c)
    names = {x for _, (a, _, b) in fields for x in (a, b) if x} | {COND.match(c).group(1) for c in o["where"]}
    ad = E.load_adapter(o["adapter"]) if o.get("adapter") else None
    if ad and (o["line"] or o.get("after")):
        raise Usage("--adapter already says which lines and from when: leave out --line and --after")
    logs, left = [], []
    for name, arm, log, why in logs_of(paths, o.get("group")):
        rows = None
        if not why:
            rows, why = read(log, o, names, ad)
        if why:
            left.append({"log": name, "group": arm, "why": why})
            continue
        r = {"log": name, "group": arm, "samples": len(rows), "disturbs": disturbs(log), "median": {}, "low": {}, "high": {}}
        for f, spec in fields:
            v = [x for x in (value(row, spec) for row in rows) if x is not None]
            if v:
                r["median"][f], r["low"][f], r["high"][f] = median(v), min(v), max(v)
        if not r["median"]:
            left.append({"log": name, "group": arm, "why": "no sample has the wanted fields"})
            continue
        logs.append(r)
    order = []
    for r in logs:
        if r["group"] not in order:
            order.append(r["group"])
    base = o.get("base") or (order[0] if order else None)
    if o.get("base") and base not in order:
        raise Usage("--base %s is no group (groups: %s)" % (base, ", ".join(order) or "none"))
    groups = []
    for g in [base] + [x for x in order if x != base] if order else []:
        row = {"group": g, "logs": sum(r["group"] == g for r in logs), "samples": sum(r["samples"] for r in logs if r["group"] == g), "fields": {}}
        for f, _ in fields:
            v = [r["median"][f] for r in logs if r["group"] == g and f in r["median"]]
            if v:
                row["fields"][f] = {"median": median(v), "low": min(v), "high": max(v), "logs": len(v)}
        groups.append(row)
    said = sorted({r["disturbs"] for r in logs})
    refused = None
    if len(said) > 1:
        refused = "some logs were made by a measuring that changes what it measures (%s), others not or in another way: %s" % (
            "; ".join(x for x in said if x), "; ".join("%s: %s" % (os.path.basename(os.path.dirname(r["log"])) + "/" + os.path.basename(r["log"]), r["disturbs"] or "nothing") for r in logs[:6]))
    pairs = []
    for g in groups[1:] if not refused else []:
        for f, _ in fields:
            b, c = groups[0]["fields"].get(f), g["fields"].get(f)
            if not b or not c:
                continue
            p = {"field": f, "base": base, "group": g["group"], "delta": c["median"] - b["median"], "delta_pct": 100.0 * (c["median"] - b["median"]) / b["median"] if b["median"] else None}
            if min(b["logs"], c["logs"]) < 2:
                p["apart"] = "not known: one log on a side shows no spread"
            else:
                p["apart"] = "beyond" if c["low"] > b["high"] or c["high"] < b["low"] else "inside the spread"
                p["by_luck"] = 2.0 / math.comb(b["logs"] + c["logs"], b["logs"])
            pairs.append(p)
    return {"format": "runkit.compare-fields", "version": 1, "refused": refused, "groups": groups if not refused or o.get("disturbed-ok") else [], "compared": pairs, "logs": logs, "left_out": left}


def main(a):
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if a else 2
    try:
        o, paths = options(a)
        r = answer(o, paths)
    except Usage as x:
        print("runkit-compare fields: %s" % x, file=sys.stderr)
        return 2
    except re.error as x:
        print("runkit-compare fields: bad expression: %s" % x, file=sys.stderr)
        return 2
    except E.EngineError as x:
        print("runkit-compare fields: %s" % x, file=sys.stderr)
        return x.code
    if r["refused"] and not o.get("disturbed-ok"):
        print(json.dumps(r) if o.get("json") else "REFUSED " + r["refused"])
        return 78
    if o.get("json"):
        print(json.dumps(r))
        return 0 if r["groups"] else 3
    for g in r["groups"]:
        for f, v in g["fields"].items():
            print("%-16s %-20s %10.4g   lowest %.4g highest %.4g   (logs %d, samples %d)" % (g["group"], f, v["median"], v["low"], v["high"], v["logs"], g["samples"]))
    for p in r["compared"]:
        print("%s against %s, %s: %+.4g%s, %s%s" % (p["group"], p["base"], p["field"], p["delta"], " (%+.1f %%)" % p["delta_pct"] if p["delta_pct"] is not None else "", p["apart"],
                                                 "; by luck %.2g" % p["by_luck"] if "by_luck" in p else ""))
    for x in r["left_out"]:
        print("LEFT OUT %s: %s" % (x["log"], x["why"]))
    if not r["groups"]:
        print("runkit-compare fields: nothing to answer from", file=sys.stderr)
        return 3
    return 0
