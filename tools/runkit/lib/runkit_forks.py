"""runkit-switches forks: which switches does another tree of the same program have on, and we have not?

  runkit-switches forks --ours DIR --theirs DIR [--prefix A_[,B_]] [--their-prefix C_[,D_]] [--ext .rs,.sh] [--all] [--json]
      Reads both source trees (or one file each, such as two launchers) and prints one line per switch that stands differently:
        TAKE?    on there; off here, or not here at all: look at these first
        VALUE    a default value on both sides, and not the same one
        MISSING  not here, and off or not known there
        UNKNOWN  here too, but read by other words, and what one side does by itself cannot be told: open the places it names
      With --all also OURS (only here), OFF-THERE (on here, off there) and SAME. A switch we renamed is found when the prefixes
      are given in pairs: --prefix OUR_ --their-prefix THEIR_ compares OUR_FAST with THEIR_FAST.
      The default is read from the line of the reader and the two after it (unwrap_or(true), == "1", getenv("MPK_X", "0"), ${X:-1}, X=1 in a script). A
      script that sets a switch wins over the reader in the program. Folders and files named test or tests are left out. This is reading, not running: every line names its places.
Exit: 0 nothing to take | 1 a TAKE? or VALUE line | 2 usage | 3 a tree is missing or names no such switch."""
import json, os, re, sys

SKIP = (".git", "target", "node_modules", "__pycache__", "test", "tests")     # what a test sets is no default
SCRIPT = (".sh", ".bash", ".zsh", ".env", ".command", "")
COMMENT = re.compile(r"^\s*(?://|#(?!\s*(?:if|define|include))|\*|/\*|--\s)")
OFF = ("", "0", "false", "off", "no", "none", "null", "nil")
ON = ("1", "true", "on", "yes")
READ = re.compile(r"env|flag|switch|option|setting|config", re.I)
# (what follows the name, what an unset switch does then); the first that fits
AFTER = [(re.compile(p), v) for p, v in (
    (r"unwrap_or\(\s*\"?([\w.\-]+)\"?\s*\)", None), (r"map_or\(\s*(true|false)\b", None),
    (r"map_or_else\(\s*\|\|\s*(true|false)\b", None),
    (r"is_none_or\(", "1"), (r"!=\s*(?:Ok|Some)\(\"0\"", "1"), (r"==\s*(?:Ok|Some)\(\"1\"", "0"),
    (r"is_(?:some|ok)_and\(|\.is_(?:ok|some)\(\)", "0"), (r"\.is_(?:err|none)\(\)", "1"),
    (r"^\"?\]?\s*,\s*@?\"?([\w.\-]*)\"?\s*\)", None), (r"^\"?\)\s*or\s+\"?([\w.\-]+)\"?", None),
    (r"^\"\)\s*(?:!=|==)\s*(?:NULL|nil|nullptr|None)\b", "0"), (r"^\"\)\s*(?:&&|\)|\?)", "0"))]


def state(v):
    return "?" if v is None else "off" if v.lower() in OFF else "on" if v.lower() in ON else "value"


def set_in_script(line, name):
    """The value a script gives the switch by itself, or None."""
    m = re.search(r"\$\{%s:?[-=]([^}]*)\}" % name, line) or re.search(r"(?:^|[\s;&|(])(?:export\s+)?%s=(\"[^\"]*\"|'[^']*'|[^\s;&|)]*)" % name, line)
    # a helper of the script: `default NAME 1`
    m = m or re.search(r"(?:^|[;&{]|\bthen|\belse|\bdo)\s*(?!echo|printf|unset|read|local|grep|test)[A-Za-z_]\w*\s+%s\s+(\"[^\"]*\"|'[^']*'|[^\s;&|)}]+)" % name, line)
    v = m and m.group(1).strip("\"'")
    m = v and re.match(r"^\$\{%s:?[-=]([^}]*)\}?$" % name, v)
    v = m.group(1) if m else v
    return None if v is None or "$" in v else v


def in_program(text, at):
    """What an unset switch does, from the text after its name in the reading expression, or None."""
    rest = text[at:]
    rest = rest[:rest.index(";")] if ";" in rest else rest
    for rx, v in AFTER:
        m = rx.search(rest)
        if m:
            v = v if v is not None else m.group(1)
            return None if v == "_" or re.match(r"^[A-Z][A-Z0-9_]+$", v) else v         # a pattern or a constant, no value
    return None


def scan(root, prefixes, ext):
    """name without its prefix -> dict(name, value, state, at)"""
    rx = re.compile(r"(?<![A-Za-z0-9_])(%s)([A-Z0-9][A-Z0-9_]*)" % "|".join(re.escape(p) for p in prefixes))
    found = {}
    files = [root] if os.path.isfile(root) else (os.path.join(r, f) for r, ds, fs in os.walk(root) if not ds.sort() and not prune(ds) for f in sorted(fs))
    for p in files:
        e = os.path.splitext(p)[1]
        if p != root and re.search(r"(?:^|_)tests?\.\w+$", os.path.basename(p)):
            continue
        if p != root and not p.endswith(ext) and e not in (".env", ".command"):
            continue
        try:
            with open(p, encoding="utf8", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError as x:
            sys.stderr.write("runkit-switches forks: %s\n" % x)
            continue
        for i, l in enumerate(lines):
            if COMMENT.match(l):
                continue
            for m in rx.finditer(l):
                text = " ".join([l] + [x.strip() for x in lines[i + 1:i + 3]])
                script = e in SCRIPT
                v = set_in_script(l, m.group(0)) if script else in_program(text, m.end())
                # best: a script that sets it; then a reader whose default can be read; then any reader; then any place
                rank = 3 if script and v is not None else 2 if v is not None else 1 if READ.search(l) else 0
                old = found.get(m.group(2))
                if old is None or rank > old["rank"]:
                    found[m.group(2)] = dict(name=m.group(0), value=v, state=state(v), at="%s:%d" % (os.path.relpath(p, root) if p != root else os.path.basename(p), i + 1), rank=rank,
                                               text=re.sub(r"\s+", " ", (l if script else text)[m.end():]).strip())
    return found


def prune(ds):
    ds[:] = [d for d in ds if d not in SKIP]
    return False


def compare(ours, theirs):
    out = []
    for k in sorted(set(ours) | set(theirs)):
        a, b = ours.get(k), theirs.get(k)
        if b is None:
            kind = "OURS"
        elif a is None:
            kind = "TAKE?" if b["state"] in ("on", "value") else "MISSING"
        elif "?" in (a["state"], b["state"]):
            kind = "SAME" if a["text"] == b["text"] else "UNKNOWN"      # read by the same words: the same default, whatever it is
        elif a["state"] == b["state"]:
            kind = "SAME" if a["state"] != "value" or a["value"] == b["value"] else "VALUE"
        elif a["state"] == "off":
            kind = "TAKE?"
        else:
            kind = "OFF-THERE" if b["state"] == "off" else "VALUE"
        out.append(dict(kind=kind, name=(a or b)["name"], ours=a, theirs=b))
    order = ["TAKE?", "VALUE", "MISSING", "UNKNOWN", "OFF-THERE", "OURS", "SAME"]
    return sorted(out, key=lambda r: order.index(r["kind"]))


def main(argv, prefix, ext):
    o, i = {"--prefix": prefix, "--ext": ",".join(ext), "--their-prefix": "", "--ours": "", "--theirs": ""}, 0
    flags = {"--all": False, "--json": False}
    while i < len(argv):
        if argv[i] in flags:
            flags[argv[i]] = True
        elif argv[i] in o and i + 1 < len(argv):
            i += 1
            o[argv[i - 1]] = argv[i]
        else:
            print(__doc__)
            return 0 if argv[i] in ("-h", "--help") else 2
        i += 1
    if not o["--ours"] or not o["--theirs"]:
        print(__doc__)
        return 2
    split = lambda s: [x for x in s.split(",") if x]
    mine, them, trees = split(o["--prefix"]), split(o["--their-prefix"]), []
    for root, pre in ((o["--ours"], mine), (o["--theirs"], them or mine)):
        found = scan(root, pre, tuple(split(o["--ext"]))) if os.path.exists(root) else {}
        if not found:
            sys.stderr.write("runkit-switches forks: no switch with prefix %s in %s\n" % (",".join(pre), root))
            return 3
        trees.append(found)
    rows = compare(*trees)
    n = {k: sum(r["kind"] == k for r in rows) for k in ("TAKE?", "VALUE", "MISSING", "UNKNOWN", "OFF-THERE", "OURS", "SAME")}
    if flags["--json"]:
        print(json.dumps(dict(format="runkit.switches-forks", version=1, counts=n, rows=rows)))
    else:
        side = lambda x: "not there" if x is None else "%s%s (%s)" % (x["state"], "" if x["state"] != "value" else " " + x["value"], x["at"])
        for r in rows:
            if flags["--all"] or r["kind"] in ("TAKE?", "VALUE", "MISSING", "UNKNOWN"):
                print("%-9s %s  theirs %s  ours %s" % (r["kind"], r["name"], side(r["theirs"]), side(r["ours"])))
        print("SWITCH-FORKS take=%d value=%d missing=%d unknown=%d off_there=%d ours_only=%d same=%d" % tuple(n[k] for k in ("TAKE?", "VALUE", "MISSING", "UNKNOWN", "OFF-THERE", "OURS", "SAME")))
    return 1 if n["TAKE?"] or n["VALUE"] else 0
