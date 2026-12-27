#!/usr/bin/env python3
"""No test result may depend on time passing. Red for:
  sleep-look  a fixed sleep and then a look (the machine may be slower than the number)
  wall        a measured number of seconds that is compared
  cores       a test that asks the scheduler with a faked memory figure but the real number of cores
Instead: wait for a state or an event that must come (the program's looks: MPK_RUNKIT_LOOKS; a limit only against hanging), compare
the order the program recorded, fake the machine. test/timelint.tsv lists what stays, `file TAB line text TAB reason`: a test whose
subject is real time, or one not converted yet (reason starts with OPEN). A row that matches no finding is red: the list only shrinks.
Usage: timelint.py [--list] [--selftest]"""
import collections, glob, os, re, sys

ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".."))
TABLE = os.path.join(ROOT, "tools", "runkit", "test", "timelint.tsv")
FILES = ("tools/*/test/*.sh", "tools/*/test/*.py", "tools/selftest.sh", "tools/test-*.sh", "crates/*/tests/*.rs")
# command position: start of line or after ; & ( then do {  -- not the sleep that is the command of a job (`-- sleep 60`, 'sleep 9')
SLEEP = {".sh": re.compile(r"(?:^\s*|[;&({]\s+|\bthen\s+|\bdo\s+)sleep\s+[\d.$]"),
         ".py": re.compile(r"^\s*(?:.*\b(?:and|or|not)\s+)?(?:not\s+)?time\.sleep\("), ".rs": re.compile(r"thread::sleep\(")}
POLL = re.compile(r"\b(for|while|until)\b.*\bdo\b.*\bsleep\b|\bbreak; sleep\b")
LOOK = {".sh": re.compile(r"(^\s*|[;&|]\s*)(eq|ok)\s|\$\((st|jf)\s|\bgrep -q|\bkill -0\b|\[\s"),
        ".py": re.compile(r"\.state\(|\.rec\(|\.recs\(|\bok\(|\bassert|os\.path\.(exists|getsize)|return\b.*=="),
        ".rs": re.compile(r"assert|try_wait|exists\(\)")}
WALL = re.compile(r"(-le|-ge|-lt|-gt)\b.*\b(el|el2|secs|took|elapsed|dt)\b|\b(el|el2|secs|took|elapsed|dt)\b\}?\"?\s+-(le|ge|lt|gt)\b|"
                  r"time\.(time|monotonic)\(\)\s*-\s*\w+\)?\s*(<|>)=?|\b(took|elapsed|secs|el)\b\s*(<|>)=?\s*[\d.]|\.elapsed\(\)\s*(<|>)")
FAKE = re.compile(r"(MPK_RUNKIT_MEM_FAKE\b|\bmemsize_mb=)")


def findings(path, text):
    ext = os.path.splitext(path)[1]
    lines, out = text.split("\n"), []
    for i, l in enumerate(lines):
        code = l.strip()
        if code.startswith(("#", "//")):
            continue
        if SLEEP[ext].search(l) and not POLL.search(l):
            loop = ext == ".py" and any(re.match(r"\s*(while|for)\b", p) and len(p) - len(p.lstrip()) < len(l) - len(l.lstrip())
                                        for p in lines[max(0, i - 6):i])
            after = [l[SLEEP[ext].search(l).end():]] + lines[i + 1:i + 3]
            if not loop and any(LOOK[ext].search(a) for a in after):
                out.append(("sleep-look", i + 1, code))
        if WALL.search(l):
            out.append(("wall", i + 1, code))
        if FAKE.search(l) and "ncpu" not in l and not code.startswith("unset ") and "timelint" not in path:
            out.append(("cores", i + 1, code))
    return out


def selftest():
    bad = [("a.sh", 'sleep 1.5\neq "x" "$(st "$J")" queued\n', "sleep-look"), ("a.py", '    time.sleep(1)\n    kept = b.state(c) == "queued"\n', "sleep-look"),
           ("a.sh", '[ $el -le 6 ]; ok "waited" $?\n', "wall"), ("a.py", "    ok = time.time() - t0 < 5\n", "wall"),
           ("a.py", 'b.mem("memsize_mb=24576,avail_mb=300")\n', "cores")]
    good = [("a.sh", 'for _ in $(seq 50); do [ -e x ] && break; sleep 0.1; done\neq "x" 1 1\n'), ("a.sh", '"$R" start -- sleep 60\neq "x" 1 1\n'),
            ("a.py", "    while x():\n        time.sleep(0.1)\n    ok(1)\n"), ("a.sh", "looked $J\neq x 1 1\n"),
            ("a.py", 'b.mem("memsize_mb=24576,ncpu=15")\n')]
    for p, t, rule in bad:
        assert [f[0] for f in findings(p, t)] == [rule], ("not seen", rule, t)
    for p, t in good:
        assert not findings(p, t), ("false finding", t, findings(p, t))
    print("timelint selftest: %d planted faults seen, %d good forms passed" % (len(bad), len(good)))


def main():
    selftest()
    if "--selftest" in sys.argv:
        return 0
    found = []
    for pat in FILES:
        for p in sorted(glob.glob(os.path.join(ROOT, pat))):
            rel = os.path.relpath(p, ROOT)
            if not rel.endswith("timelint.py"):
                found += [(rel,) + f for f in findings(p, open(p, errors="replace").read())]
    if "--list" in sys.argv:
        for rel, rule, n, code in found:
            print("%s\t%s\t%s\t%d" % (rel, code, rule, n))
        return 0
    rows = [l.rstrip("\n").split("\t") for l in open(TABLE) if l.strip() and not l.startswith("#")]
    allowed = collections.Counter((r[0], r[1]) for r in rows)
    red = 0
    for rel, rule, n, code in found:
        if allowed[(rel, code)] > 0:
            allowed[(rel, code)] -= 1
        else:
            red += 1
            print("FAIL %s:%d %s: %s" % (rel, n, rule, code))
    for (rel, code), k in allowed.items():
        if k > 0:
            red += 1
            print("FAIL stale row in timelint.tsv: %s: %s" % (rel, code))
    print("timelint: %d red; on the list: %d (%d of them OPEN)" % (red, len(rows), sum(r[2].startswith("OPEN") for r in rows)))
    return 1 if red else 0


if __name__ == "__main__":
    sys.exit(main())
