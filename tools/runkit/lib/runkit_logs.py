"""runkit-compare logs: why did this start die and that one live. Two logs of one program, or many runs sorted into good and bad.

  runkit-compare logs [--json] [--max N] A B
      The first lines that are in one log and not in the other, and the values that differ between them. Times, addresses, ids and
      counts are left out of the comparison of lines, and so are the order and the number of lines. Values are KEY=VALUE,
      a number in a line, an address at the start of a page; object pointers, times and lines said more than four times are not shown.
  runkit-compare logs --runs [--good RE] [--bad RE] [--log GLOB] [--json] [--max N] PATH...
      A number counts by its value and by its size: "0x111000000 or less in 3 of 3 bad and 0 of 20 good runs".
      Every PATH is one run: a log, or a directory whose files that match GLOB (default *.log, at any depth) are read together. A run
      with a line that matches --bad is bad; with --good alone, a run without such a line is bad. A run that fits neither, or
      both, is left out and named. Shows the values and lines that go with bad, best first and then in the order of the log, with the
      chance to see such a split by luck (Fisher) and how many were tried. Only what came before the fault counts: a bad run is read up to
      the line of --bad, a good one as far as it says anything that a bad run said too.
Exit: 0 no difference, or nothing goes with bad | 1 found | 2 usage | 3 cannot judge (no such log, an empty one, no good or no bad run)."""
import collections, fnmatch, functools, json, math, os, re, sys

COLOUR = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
STAMP = re.compile(r"^\W*(?:\d{4}-\d\d-\d\d[T ])?\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?\W*|^\[\s*\d+\.\d+\]\s*")
KV = re.compile(r"(?<![\w.\-])([A-Za-z_][\w.\-]*)=(?:(?=[A-Za-z_][\w.\-]*=)|(\"[^\"]*\"|'[^']*'|[^\s,;)\]}]*))")
UNIT = r"\s?(?:ns|us|µs|ms|s|secs?|seconds?|min|minutes?|h|fps|%|[kMG]?Hz)\b"
TOKEN = re.compile(r"0x[0-9a-fA-F]+|\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b|\b(?=[a-f]*\d)[0-9a-f]{8,}\b|\d+(?:[.,]\d+)*")
TIMED = re.compile(r"^[\d.,]+" + UNIT + "$")
NOISE = re.compile(r"(?:^|[_.\-])(?:time|timestamp|ts|at|date|pid|ppid|tid|thread|id|uuid|seq|ns|us|ms|s|secs?|seconds|elapsed|duration|took|fps)$", re.I)
PATH = re.compile(r"(?<![\w/])~?(?:/[\w.+@%~#-]+){2,}/?")          # a run's own folder is in it: no value, and its numbers do not count
CLOCK = re.compile(r"\b(?:\d{4}-\d\d-\d\d[T ])?\d{1,2}:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?\b|\b\d{4}-\d\d-\d\d\b")
WORD = re.compile(r"([A-Za-z_][\w.\-]*)\W*$")



@functools.lru_cache(maxsize=1 << 18)
def parts(line):
    """A line -> (its text without what changes from run to run, [(name of a value, value)])."""
    line = STAMP.sub("", COLOUR.sub("", line)).strip()
    line = CLOCK.sub("#", PATH.sub(lambda m: re.sub(r"\d+", "#", TOKEN.sub("#", m.group(0))), line))
    vals, n = [], collections.Counter()

    def kv(m):
        if m.group(2) is not None and not NOISE.search(m.group(1)) and not TIMED.match(m.group(2)):
            vals.append((m.group(1), m.group(2).strip("\"'")))
        return " "

    text = KV.sub(kv, line)

    def token(m):
        t, before = m.group(0), WORD.search(text[:m.start()])
        name = re.sub(r"\d+", "#", before.group(1)).strip("-.") if before else "number"
        n[name] += 1
        plain = t.startswith("0x") or re.match(r"^\d+$", t)         # no uuid, digest, 1.25 or 12,5
        if plain and (t.startswith("0x") or not NOISE.search(name)) and not re.match(UNIT, text[m.end():]):
            vals.append((name if n[name] == 1 else "%s#%d" % (name, n[name]), t))
        return "#"

    return re.sub(r"[\s,;]+", " ", TOKEN.sub(token, text)).strip(), vals


class Log(object):
    """The facts of one log: each kind of line at its first place, and the values of its first TIMES occurrences."""
    TIMES = 4

    def __init__(self, lines):
        self.first, self.text, self.count, self.vals, self.n = {}, {}, collections.Counter(), {}, 0
        for self.n, l in enumerate(lines, 1):
            if not l.strip():
                continue
            t, vals = parts(l)
            if not t and not vals:
                continue
            self.count[t] += 1
            if self.count[t] == 1:
                self.first[t], self.text[t] = self.n, STAMP.sub("", COLOUR.sub("", l)).strip()[:200]
            for name, v in vals if self.count[t] <= self.TIMES else ():
                self.vals.setdefault((t, name, self.count[t]), v)


def files(path, glob):
    if not os.path.isdir(path):
        return [path]
    return sorted(os.path.join(r, f) for r, _, fs in os.walk(path) for f in fs if fnmatch.fnmatch(f, glob))


def lines_of(path, glob="*.log"):
    out = []
    for f in files(path, glob):
        with open(f, encoding="utf8", errors="replace") as h:
            out += h.read().splitlines()
    return out


def pointer(v):
    """An address inside a page: an object, new at each start. One at the start of a page says where something was mapped."""
    n = number(v)
    return n is not None and n >= (1 << 24 if v.startswith("0x") else 1 << 32) and n & 0xfff != 0


def number(v):
    return int(v, 16) if re.match(r"^0x[0-9a-fA-F]+$", v) else int(v) if v.isdigit() else None


def two(a, b):
    only = lambda x, y: [dict(line=x.first[t], text=x.text[t]) for t in sorted((t for t in x.first if t not in y.first), key=x.first.get)]
    diff = []
    for k in list(a.vals) + [k for k in b.vals if k not in a.vals]:
        x, y = a.vals.get(k), b.vals.get(k)
        if k[0] not in a.first or k[0] not in b.first or x == y:
            continue
        if any(v is not None and pointer(v) for v in (x, y)):
            continue
        if a.count[k[0]] != b.count[k[0]] or a.count[k[0]] > Log.TIMES:
            continue                      # said again and again: a measurement, no fact of this start
        diff.append(dict(name=k[1], a=x, b=y, line=a.first[k[0]], text=a.text[k[0]]))
    diff.sort(key=lambda d: d["line"])
    return only(a, b), only(b, a), diff


def luck(bad_with, bad, good_with, good):
    """Fisher's exact test, two-sided: how often chance alone deals a split at least this uneven."""
    n, k = bad + good, bad_with + good_with
    p = lambda i: math.factorial(k) // math.factorial(i) // math.factorial(k - i) * (math.factorial(n - k) // math.factorial(bad - i) // math.factorial(n - k - bad + i))
    here, total = p(bad_with), 0
    for i in range(max(0, bad - (n - k)), min(bad, k) + 1):
        total += p(i) if p(i) <= here else 0
    return total / (math.factorial(n) // math.factorial(bad) // math.factorial(n - bad))


def cut(g, b):
    """The numbers of the good and the bad runs, cut in two where it parts them best -> (bad below, good below, last below, first above,
    chance) or None. Many cuts were tried, so the chance is multiplied by their number."""
    if any(number(v) is None for v in g + b):
        return None
    every, best = sorted({number(v) for v in g + b}), None
    for lo, hi in zip(every, every[1:]):
        bw, gw = sum(number(v) <= lo for v in b), sum(number(v) <= lo for v in g)
        p = luck(bw, len(b), gw, len(g))
        if best is None or p < best[4]:
            best = (bw, gw, lo, hi, p)
    return best and best[:4] + (min(1.0, best[4] * (len(every) - 1)),)


def many(good, bad):
    """-> ([what goes with bad], how many were tried). good and bad are lists of Log."""
    found, tried = [], 0
    runs = good + bad
    for k in {k for r in runs for k in r.vals}:
        g, b = ([r.vals[k] for r in x if k in r.vals] for x in (good, bad))
        if not g or not b:
            continue                      # the line itself is missing on one side: said below, as a line
        # The usual value is the one that most runs share. A value that is new in every run is no usual value of anything.
        usual, share = collections.Counter(g + b).most_common(1)[0]
        tried += 1
        if len(set(g + b)) == 1:
            continue
        at = dict(name=k[1], bad=len(b), good=len(g), line=min(r.first[k[0]] for r in runs if k[0] in r.first), text=next(r.text[k[0]] for r in bad if k in r.vals))
        c = cut(g, b) if len(set(g + b)) > 2 else None
        if c:
            form = hex if (g + b)[0].startswith("0x") else str
            found.append(dict(at, kind="range", bad_below=c[0], good_below=c[1], below=form(c[2]), above=form(c[3]), p=c[4]))
        if share < 2:
            continue
        gw, bw = sum(v != usual for v in g), sum(v != usual for v in b)
        others = collections.Counter(v for v in (b if bw * len(g) >= gw * len(b) else g) if v != usual)
        found.append(dict(at, kind="value", usual=usual, others=[v for v, _ in others.most_common(4)], bad_unusual=bw, good_unusual=gw, p=luck(bw, len(b), gw, len(g))))
    for t in {t for r in runs for t in r.first}:
        gw, bw = sum(t in r.first for r in good), sum(t in r.first for r in bad)
        tried += 1
        if gw + bw < len(runs):
            found.append(dict(kind="line", bad_with=bw, bad=len(bad), good_with=gw, good=len(good), p=luck(bw, len(bad), gw, len(good)),
                              line=min(r.first[t] for r in runs if t in r.first), text=next(r.text[t] for r in runs if t in r.first)))
    found = [f for f in found if f["p"] < 0.5]
    found.sort(key=lambda f: (round(f["p"], 12), f["line"]))
    return found, tried


def until_fault(good, bad, fault):
    """Lines of the good and the bad runs, cut where the bad ones ended: what a program says after the fault, or would have said
    without it, follows from the fault. A good run is cut after the last kind of line that some bad run said too."""
    if fault:
        bad = [r[:next(i for i, l in enumerate(r) if fault.search(COLOUR.sub("", l)))] for r in bad]
    kinds, out = {parts(l)[0] for r in bad for l in r if l.strip()}, []
    for r in good:
        place = {}
        for i, l in enumerate(r):
            if l.strip():
                place.setdefault(parts(l)[0], i)
        out.append(r[:max([i for t, i in place.items() if t in kinds] or [-1]) + 1])
    return out, bad


def main(argv):
    o, pos, i = {"--good": None, "--bad": None, "--log": "*.log", "--max": "12"}, [], 0
    flags = {"--runs": False, "--json": False}
    while i < len(argv):
        if argv[i] in flags:
            flags[argv[i]] = True
        elif argv[i] in o and i + 1 < len(argv):
            o[argv[i]] = argv[i + 1]
            i += 1
        elif argv[i].startswith("-"):
            print(__doc__)
            return 0 if argv[i] in ("-h", "--help") else 2
        else:
            pos.append(argv[i])
        i += 1
    if not o["--max"].isdigit() or (len(pos) != 2 if not flags["--runs"] else not pos or not (o["--good"] or o["--bad"])):
        print(__doc__)
        return 2
    try:
        rx = {k: re.compile(o[k]) for k in ("--good", "--bad") if o[k]}
    except re.error as e:
        sys.stderr.write("runkit-compare logs: %s\n" % e)
        return 2
    top, raw = int(o["--max"]), {}
    try:
        for p in pos:
            raw[p] = lines_of(p, o["--log"])
    except OSError as e:
        sys.stderr.write("runkit-compare logs: %s\n" % e)
        return 3
    empty = [p for p in pos if not any(l.strip() for l in raw[p])]
    if not flags["--runs"]:
        if empty:
            sys.stderr.write("runkit-compare logs: nothing to read in %s\n" % ", ".join(empty))
            return 3
        a, b, diff = two(*(Log(raw[p]) for p in pos))
        if flags["--json"]:
            print(json.dumps(dict(format="runkit.compare-logs", version=1, only_a=a, only_b=b, values=diff)))
        else:
            for name, x in (("A", a), ("B", b)):
                for d in x[:top]:
                    print("ONLY-%s line %d: %s" % (name, d["line"], d["text"]))
                if len(x) > top:
                    print("ONLY-%s ... %d more (--max)" % (name, len(x) - top))
            for d in diff[:top]:
                print("VALUE %s: %s | %s   in: %s" % (d["name"], *("(not there)" if d[k] is None else d[k] or '""' for k in "ab"), d["text"][:100]))
            if len(diff) > top:
                print("VALUE ... %d more (--max)" % (len(diff) - top))
            print("COMPARE-LOGS verdict=%s only_a=%d only_b=%d values=%d" % ("DIFFER" if a or b or diff else "SAME", len(a), len(b), len(diff)))
        return 1 if a or b or diff else 0
    good, bad, out = [], [], list(empty)
    for p in pos:
        if p in empty:
            continue
        hit = {k: any(r.search(COLOUR.sub("", l)) for l in raw[p]) for k, r in rx.items()}
        g, b = hit.get("--good", not hit.get("--bad")), hit.get("--bad", not hit.get("--good"))
        if g == b:
            out.append(p)
        else:
            (good if g else bad).append(raw[p])
    for p in out:
        sys.stderr.write("LEFT-OUT %s: %s\n" % (p, "nothing to read" if p in empty else "neither good nor bad, or both"))
    if not good or not bad:
        print("COMPARE-LOGS verdict=VOID good=%d bad=%d left_out=%d: it takes runs of both kinds" % (len(good), len(bad), len(out)))
        return 3
    good, bad = ([Log(r) for r in x] for x in until_fault(good, bad, rx.get("--bad")))
    found, tried = many(good, bad)
    named = [f for f in found if f["p"] * tried < 0.05]
    if flags["--json"]:
        print(json.dumps(dict(format="runkit.compare-logs-runs", version=1, good=len(good), bad=len(bad), left_out=out, tried=tried, named=len(named), found=found)))
        return 1 if found else 0
    for f in found[:top]:
        if f["kind"] == "range":
            print("VALUE %s is %s or less in %d of %d bad and %d of %d good runs, else %s or more  luck %.2g  in: %s" % (
                f["name"], f["below"], f["bad_below"], f["bad"], f["good_below"], f["good"], f["above"], f["p"], f["text"][:100]))
        elif f["kind"] == "value":
            print("VALUE %s is not the usual %s in %d of %d bad and %d of %d good runs (%s)  luck %.2g  in: %s" % (
                f["name"], f["usual"] or '""', f["bad_unusual"], f["bad"], f["good_unusual"], f["good"], ", ".join(f["others"]), f["p"], f["text"][:100]))
        else:
            print("LINE in %d of %d bad and %d of %d good runs  luck %.2g  line %d: %s" % (f["bad_with"], f["bad"], f["good_with"], f["good"], f["p"], f["line"], f["text"][:140]))
    if len(found) > top:
        print("... %d more (--max)" % (len(found) - top))
    print("COMPARE-LOGS verdict=%s good=%d bad=%d left_out=%d tried=%d found=%d beyond_luck=%d" % (
        "NAMED" if named else "CANDIDATES" if found else "NOTHING", len(good), len(bad), len(out), tried, len(found), len(named)))
    return 1 if found else 0
