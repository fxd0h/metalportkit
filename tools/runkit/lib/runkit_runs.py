"""runkit-compare runs: two runs side by side, with what differs between them besides the switch under test; and the check of
a report for milliseconds without their clock (`runkit doctor --report`)."""
import fnmatch, json, os, re, sys

import runkit_health as health
import runkit_screen

REFUSED = 78
CLOCK_PCT = 5.0


def matters(conf, name):
    """A condition nobody described counts: only a `cond NAME note` row (NAME may be a shell pattern) takes it out."""
    if not conf:
        return True
    d = conf["conds"].get(name) or next((v for k, v in conf["conds"].items() if fnmatch.fnmatchcase(name, k)), None)
    return d["matters"] if d else True


def clock_of(name):
    return "gpu_mhz" if re.search(r"gpu", name, re.I) else "cpu_mhz"


def compare(a, b, tested, conf):
    ca, cb = a.get("conds") or {}, b.get("conds") or {}
    names = sorted(set(ca) | set(cb) | {k for k, d in (conf or {"conds": {}})["conds"].items() if d["matters"] and not re.search(r"[*?\[]", k)})
    diff, why = [], []
    for k in names:
        x, y = ca.get(k), cb.get(k)
        m = matters(conf, k)
        if x is None and y is None:
            why.append("%s was recorded in neither run" % k)
        elif x != y:
            diff.append(dict(name=k, a=x, b=y, matters=m, under_test=k in tested))
            if m and k not in tested:
                why.append("%s differs: %s against %s" % (k, "not recorded" if x is None else x, "not recorded" if y is None else y))
    if (a.get("scene") or "") != (b.get("scene") or ""):
        why.insert(0, "the scene differs: %s against %s" % (a.get("scene") or "none", b.get("scene") or "none"))
    if a.get("machine") != b.get("machine"):
        why.append("the machine differs: %s against %s" % (a.get("machine"), b.get("machine")))
    sa, sb = a.get("screen"), b.get("screen")
    if (sa or sb) and sa != sb:
        why.insert(0, "THE SCREEN DIFFERS: %s against %s" % (sa or "not recorded", sb or "not recorded"))
    if not ca or not cb:
        why.append("no condition was recorded in %s" % " and ".join(n for n, c in (("A", ca), ("B", cb)) if not c))
    for t in tested:
        if t not in [d["name"] for d in diff]:
            why.append("%s is under test and is the same in both runs" % t)
    if not tested:
        why.append("no --under-test: which difference is the subject is not said")
    for n, r in (("A", a), ("B", b)):
        if r.get("verdict") == "VOID":
            why.append("run %s is VOID (%s)" % (n, "; ".join(r.get("void") or [])))
    rows = []
    na, nb = a.get("numbers") or {}, b.get("numbers") or {}
    for k in sorted(set(na) & set(nb)):
        rows.append(dict(name=k, unit="", a=na[k], b=nb[k]))
    ma, mb = a.get("metrics") or {}, b.get("metrics") or {}
    for k in sorted(set(ma) & set(mb)):
        r = dict(name=k, unit=ma[k]["unit"], a=ma[k]["value"], b=mb[k]["value"])
        if r["unit"] == "ms":
            c = clock_of(k)
            fa, fb = na.get(c), nb.get(c)
            r.update(clock=c, mhz_a=fa, mhz_b=fb)
            if not fa or not fb:
                r["note"] = "no clock: these ms say nothing"
                why.append("%s has no %s in %s" % (k, c, "both runs" if not fa and not fb else "A" if not fa else "B"))
            else:
                r.update(mcycles_a=round(r["a"] * fa / 1000.0, 2), mcycles_b=round(r["b"] * fb / 1000.0, 2))
                if abs(fa - fb) > CLOCK_PCT / 100.0 * max(fa, fb):
                    r["note"] = "the clocks differ: read the cycles, not the ms"
        rows.append(r)
    for r in rows:
        r["change_pct"] = round(100.0 * (r["b"] - r["a"]) / r["a"], 1) if r["a"] else None
        if "mcycles_a" in r and r["mcycles_a"]:
            r["cycles_change_pct"] = round(100.0 * (r["mcycles_b"] - r["mcycles_a"]) / r["mcycles_a"], 1)
    return dict(format="runkit.compare-runs", version=1, verdict="REFUSED" if why else "COMPARABLE", why=why, differ=diff, rows=rows, under_test=sorted(tested))


def show(d):
    for x in d["differ"]:
        print("DIFFERS %-28s %s | %s%s" % (x["name"], x["a"], x["b"], "  (under test)" if x["under_test"] else "" if x["matters"] else "  (note only)"))
    for r in d["rows"]:
        s = "%-18s %g%s -> %g%s" % (r["name"], r["a"], " ms at %s MHz" % (r["mhz_a"] and "%g" % r["mhz_a"] or "?") if r["unit"] == "ms" else " " + r["unit"] if r["unit"] else "",
                                   r["b"], " ms at %s MHz" % (r["mhz_b"] and "%g" % r["mhz_b"] or "?") if r["unit"] == "ms" else " " + r["unit"] if r["unit"] else "")
        if r["change_pct"] is not None and d["verdict"] == "COMPARABLE":
            s += "  %+.1f %%" % r["change_pct"]
            if "cycles_change_pct" in r:
                s += ", cycles %+.1f %%" % r["cycles_change_pct"]
        print(s + ("  [%s]" % r["note"] if r.get("note") else ""))
    for w in d["why"]:
        print("REFUSED %s" % w)
    print("COMPARE-RUNS verdict=%s differ=%d reasons=%d" % (d["verdict"], len(d["differ"]), len(d["why"])))


def screen_of_run(d):
    """{"screen": words} from the run.json of runkit-experiment beside the health.json, else {}."""
    try:
        with open(os.path.join(d, "run.json")) as f:
            return {"screen": " then ".join(runkit_screen.distinct(json.load(f)["screen"]))}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def main(argv):
    """runs [--json] [--config FILE] --under-test NAME[,NAME] A B"""
    try:
        o, pos = health.options(argv, ("--config",), ("--under-test",), ("--json",))
        if len(pos) != 2:
            raise health.BadConfig("runs needs two run directories, A (before) and B (after)")
        try:
            a, b = health.read_run(pos[0]), health.read_run(pos[1])
            for d, r in ((pos[0], a), (pos[1], b)):
                r.update(screen_of_run(d))
        except (OSError, ValueError) as e:
            sys.stderr.write("runkit-compare runs: %s\n" % e)
            return 3
        path = o.get("--config") or a.get("config")
        conf = health.load(path) if o.get("--config") or (path and os.path.exists(path)) else None
    except health.BadConfig as e:
        sys.stderr.write("runkit-compare runs: %s\n" % e)
        return 2
    d = compare(a, b, {x for t in o["--under-test"] for x in t.split(",") if x}, conf)
    print(json.dumps(d, sort_keys=True)) if o.get("--json") else show(d)
    return REFUSED if d["why"] else 0


# ------------------------------------------------------------------ ms without a clock in a report
MS = re.compile(r"(?<![\w.])\d[\d.,]*\s*(?:ms|milliseconds?|milisegundos?)\b(?!\s*/?\s*s\b)", re.I)
CLOCK = re.compile(r"\b(?:MHz|GHz|Mcycles?|cycles?|ciclos)\b", re.I)
SUBJECT = re.compile(r"\b(?:gpu|cpu|frame|frames|pass|shader|draw|dispatch|fps|cuadro|pase)\b", re.I)
HEAD_MS = re.compile(r"\bms\b", re.I)


def report_lines(text):
    """-> [(line number, line)] that give ms of GPU or CPU work with no clock on the line or in the head of its table."""
    out, head = [], None
    lines = text.splitlines()
    for n, l in enumerate(lines, 1):
        if "runkit-report: ok" in l:
            continue
        table = l.lstrip().startswith("|") or l.count("\t") >= 2
        if table and head is None:
            head = l
            if HEAD_MS.search(l) and SUBJECT.search(l) and not CLOCK.search(l):
                out.append((n, l))
            continue
        if not table:
            head = None
        if MS.search(l) and not CLOCK.search(l) and not (head and CLOCK.search(head)) and (SUBJECT.search(l) or (head and SUBJECT.search(head))):
            out.append((n, l))
    return out


def report(paths, mark=False):
    bad = 0
    for p in paths:
        try:
            text = open(p, encoding="utf8", errors="replace").read()
        except OSError as e:
            sys.stderr.write("runkit doctor --report: %s\n" % e)
            return 3
        hits = report_lines(text)
        bad += len(hits)
        if mark:
            at = {n for n, _ in hits}
            for n, l in enumerate(text.splitlines(), 1):
                print(l + (" [NO CLOCK: not comparable]" if n in at else ""))
        else:
            for n, l in hits:
                print("%s:%d: RP001 ms without the clock: %s" % (p, n, l.strip()[:160]))
    out = sys.stderr if mark else sys.stdout
    out.write("DOCTOR report verdict=%s files=%d ms_without_clock=%d\n" % ("FAIL" if bad else "CLEAN", len(paths), bad))
    return 1 if bad else 0
