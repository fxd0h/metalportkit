#!/usr/bin/env python3
"""Tests for runkit_lessons: synthetic data only."""
import os, subprocess, sys, tempfile, unittest
HERE = os.path.dirname(os.path.realpath(__file__)); BIN = os.path.join(HERE, "..", "bin")
sys.path.insert(0, os.path.join(HERE, "..", "lib")); import runkit_lessons as L

def run(name, *a, stdin=None):
    r = subprocess.run([sys.executable, os.path.join(BIN, "runkit-" + name), *a], capture_output=True, text=True, input=stdin)
    return r.returncode, r.stdout

class T(unittest.TestCase):
    def setUp(self): base = os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(HERE, "..", "scratch"); os.makedirs(base, exist_ok=True); self.d = tempfile.mkdtemp(dir=base)
    def w(self, n, s):
        p = os.path.join(self.d, n); open(p, "w").write(s); return p

    def test_parity(self):
        a = self.w("a", "x\nEFFECTIVE build=r cap=30 env=A=1,B=2\n"); b = self.w("b", "EFFECTIVE build=n cap=30 env=A=1,B=3\n")
        self.assertEqual(run("parity", a, b)[0], 1)
        al = self.w("al", "build\tdifferent hosts by design\nenv.B\tdiagnostic only\n")
        self.assertEqual(run("parity", a, b, "--allow", al)[0], 0)
        self.assertEqual(run("parity", a, self.w("c", "nothing\n"))[0], 2)
        self.assertEqual(run("parity", a, b, "--allow", self.w("bad", "build\n"))[0], 3)
        wl = os.path.join(self.d, "waivers")
        self.assertEqual(run("parity", a, b, "--waive", "known", "--waiver-log", wl)[0], 0)
        self.assertIn("known", open(wl).read())
        self.assertEqual(run("parity", a, b, "--waive", "x")[0], 1)  # waiver without a log is refused

    def test_windows(self):
        v = [44640] + [48000] * 5 + [47520, 48480] + [48000] * 5
        r = L.flag_windows(v); self.assertEqual(r[0][2], "START"); self.assertEqual(r[6][2], "PAIRED"); self.assertEqual(r[7][2], "PAIRED")
        self.assertEqual(run("windows", stdin="\n".join(map(str, v)))[0], 0)
        self.assertEqual(run("windows", stdin="\n".join(map(str, [48000] * 4 + [44000] + [48000] * 4)))[0], 1)  # lone dip is real

    def test_stack(self):
        self.assertEqual(L.stack_violations([("t", 0x1000, 0x2000), ("t", 0x2000, 0x2000), ("u", 0x9000, None)]), [("t", 0x2000, 0x2000)])
        self.assertEqual(run("stackcheck", stdin="t\t0x1000\t0x2000\nu\t0x9000\t-\n")[0], 0)
        self.assertEqual(run("stackcheck", stdin="t\t0x3000\t0x2000\n")[0], 1)

    def test_liftgaps(self):
        a = self.w("l1", "rt: unresolved guest target 0x1431829a0 (x)\nrt: unresolved guest target 0x1431829a0\nok\n")
        b = self.w("l2", "0x1000\t3\tctx\n"); k = self.w("known", "0x1000\n")
        rc, out = run("liftgaps", a, b); self.assertEqual(rc, 0)
        self.assertIn("0x1431829a0\t2", out); self.assertIn("0x1000\t3", out)
        self.assertNotIn("0x1000", run("liftgaps", a, b, "--known", k)[1])

    def test_trigger(self):
        slow = self.w("s", "frame 100\nstory start\nframe 101\n"); fast = self.w("f", "frame 10\nframe 11\nstory start\n")
        rc, out = run("trigger", slow, fast, "--event", "story start", "--after", "5")
        self.assertEqual(rc, 0); self.assertIn("frame=105", out); self.assertIn("frame=16", out)
        self.assertEqual(run("trigger", self.w("n", "frame 1\n"), "--event", "story start")[0], 1)

    def test_verdict(self):
        self.assertEqual(run("verdict", "black", "a=0", "b=0", "--expect", "2")[0], 1)
        self.assertEqual(run("verdict", "black", "a=0", "b=0.4", "--expect", "2")[0], 0)  # one lit plane: not black
        self.assertEqual(run("verdict", "black", "a=0", "--expect", "2")[0], 3)          # unmeasured plane: NA
        self.assertEqual(L.limiter_label(10, 12, 33.3, title_cap_fps=30), "TITLE-CAP")
        self.assertEqual(L.limiter_label(10, 12, 16.7, host_cap_fps=60), "HOST-CAP")
        self.assertEqual(L.limiter_label(10, 40, 42, 60, 30), "GPU")
        self.assertEqual(L.limiter_label(45, 10, 48), "CPU")

    def test_fingerprint(self):
        m = self.w("m", "A\tcache\ttranslator reads it at line 10\nB\tnoncache\tonly logging\nC\tcache\t\n")
        self.assertEqual(run("fingerprint", "check", m)[0], 1)
        m2 = self.w("m2", "A\tcache\tev\nB\tnoncache\tev\n"); self.assertEqual(run("fingerprint", "check", m2)[0], 0)
        k = lambda s: run("fingerprint", "key", m2, self.w("v", s))[1]
        self.assertEqual(k("A=1\nB=1\n"), k("A=1\nB=2\n"))   # non-cache input must not move the key
        self.assertNotEqual(k("A=1\n"), k("A=2\n"))
        self.assertEqual(run("fingerprint", "key", m2, self.w("v2", "A=1\nZ=1\n"), "--strict")[0], 1)

    def test_lockkey(self):
        ext = '[[package]]\nname = "dep"\nversion = "1.0.0"\nsource = "registry+x"\ndependencies = [\n "z",\n]\n'
        a = self.w("l1", '[[package]]\nname = "mine"\nversion = "0.1.0"\ndependencies = [\n "dep",\n]\n\n' + ext)
        b = self.w("l2", '[[package]]\nname = "mine"\nversion = "0.2.0"\ndependencies = [\n "dep",\n "mine-core",\n]\n\n[[package]]\nname = "mine-core"\nversion = "0.1.0"\n\n' + ext)
        c = self.w("l3", ext.replace("1.0.0", "1.0.1"))
        ka, kb, kc = (run("fingerprint", "lockkey", x)[1].split("\t")[0] for x in (a, b, c))
        self.assertEqual(ka, kb)      # adding an internal crate / dependency does not move the key
        self.assertNotEqual(ka, kc)   # an external version does

    def source(self, name, text, *a):
        rc, out = run("fingerprint", "source", *a, self.w(name, text)); self.assertEqual(rc, 0); return out.split("\t")[0]

    def test_source_key(self):
        # (file, text, the same code with other comments, other code each of which must move the key)
        cases = [
            ("a.rs", 'fn f<\'a>(x: &\'a str) { // one\n\n  g("// no", \'"\', r#"/* " */"#); /* a /* b */ c */\n}\n',
             '// top\nfn f<\'a>(x: &\'a str) {\n  g("// no", \'"\', r#"/* " */"#); // it\'s\n\n}\n',
             ['fn f<\'a>(x: &\'a str) {\n  g("// yes", \'"\', r#"/* " */"#);\n}\n', 'fn f<\'a>(x: &\'a str) {\n  g("// no", \'"\', r#"/* x" */"#);\n}\n']),
            ("a.metal", 'int n = 1\'000; // a\nchar *s = "/* a */"; /* b\n c */ int k;\n', 'int n = 1\'000;\nchar *s = "/* a */"; /* other */ int k;\n',
             ['int n = 1\'000;\nchar *s = "/* b */"; /* b */ int k;\n', 'int n = 1\'001;\nchar *s = "/* a */"; /* b */ int k;\n']),
            ("a.cpp", 'auto s = R"x(// a\n\n)x"; // c \\\n still\nint i;\n', 'auto s = R"x(// a\n\n)x";\nint i;\n', ['auto s = R"x(// b\n\n)x";\nint i;\n', 'auto s = R"x(// a\n)x";\nint i;\n']),
            ("a.sh", '#!/bin/sh\n# a\necho "$(f "x # y")" ${a#b} $# # don\'t\ncat <<E\n# in\n\nE\n', '#!/bin/sh\necho "$(f "x # y")" ${a#b} $#\n\ncat <<E\n# in\n\nE\n# z\n',
             ['#!/bin/sh\necho "$(f "x # z")" ${a#b} $#\ncat <<E\n# in\n\nE\n', '#!/bin/sh\necho "$(f "x # y")" ${a#b} $#\ncat <<E\n# out\n\nE\n', '#!/bin/sh\necho "$(f "x # y")" ${a#c} $#\ncat <<E\n# in\n\nE\n',
              '#!/bin/bash\necho "$(f "x # y")" ${a#b} $#\ncat <<E\n# in\n\nE\n', '#!/bin/sh\necho "$(f "x # y")" ${a#b} $#\ncat <<E\n# in\nE\n']),
            ("a.py", '# a\ndef f():\n    """doc # x\n\n    """\n    return "# s"  # b\n', 'def f():\n\n    # c\n    """doc # x\n\n    """\n    return "# s"\n',
             ['def f():\n    """doc # y\n\n    """\n    return "# s"\n', 'def f():\n    """doc # x\n\n    """\n    return "# t"\n', 'def f():\n    """doc # x\n    """\n    return "# s"\n', 'def f():\n  """doc # x\n\n    """\n  return "# s"\n']),
        ]
        for name, text, same, others in cases:
            k = self.source(name, text)
            self.assertEqual(k, self.source(name, same), name + ": a comment moved the key")
            for o in others: self.assertNotEqual(k, self.source(name, o), name + ": changed code kept the key: " + o)

    def test_source_key_when_unsure(self):
        # what it cannot read counts whole: here a comment does move the key, and the output says so
        for name, a, b in (("u.txt", "x # a\n", "x # b\n"), ("u.py", 'f"{d["k # a"]}"\n', 'f"{d["k # b"]}"\n'), ("u.c", "int l = __LINE__; // a\n", "int l = __LINE__; // b\n"),
                           ("u.sh", 'echo "$(cat <<E\n# a\nE\n)"\n', 'echo "$(cat <<E\n# b\nE\n)"\n'), ("v.sh", "echo 'open # a\n", "echo 'open # b\n")):
            self.assertNotEqual(self.source(name, a), self.source(name, b), name)
            self.assertIn("whole=1", run("fingerprint", "source", self.w(name, a))[1])
        doc = lambda t, *a: self.source("d.rs", "/// %s\nfn f() {}\n" % t, *a)
        self.assertNotEqual(doc("a"), doc("b")); self.assertEqual(doc("a", "--drop-docs"), doc("b", "--drop-docs"))
        self.assertEqual(run("fingerprint", "source", os.path.join(self.d, "absent"))[0], 3)      # nothing to read is no key
        os.makedirs(os.path.join(self.d, "empty")); self.assertEqual(run("fingerprint", "source", os.path.join(self.d, "empty"))[0], 3)

    def logs(self, *a): return run("compare", "logs", *a)

    def test_logs_two(self):
        a = self.w("a.log", "2026-01-02 10:00:00.1 start pid=7\nimage mapped at 0x100000000\nenv FAST=1,MODE=x size 64 MB\nobject 0x7f00001238 took 12 ms\nworld\n")
        b = self.w("b.log", "2026-01-02 11:30:09.7 start pid=9\nimage mapped at 0x10c000000\nenv FAST=1,MODE=y,NEW=1 size 64 MB\nobject 0x7f00005678 took 14 ms\nFAULT in f\n")
        rc, out = self.logs(a, b); self.assertEqual(rc, 1)
        self.assertEqual(sorted(l.split("   in:")[0] for l in out.splitlines()[:-1]),
                         ["ONLY-A line 5: world", "ONLY-B line 5: FAULT in f", "VALUE MODE: x | y", "VALUE NEW: (not there) | 1", "VALUE at: 0x100000000 | 0x10c000000"])
        c = self.w("c.log", "2026-01-03 12:00:00.1 start pid=8\nenv FAST=1,MODE=x size 64 MB\nimage mapped at 0x100000000\nobject 0x7f00009998 took 13 ms\nworld\nworld\n")
        self.assertEqual(self.logs(a, c)[0], 0)                                 # time, order, ids, object pointers, how often
        self.assertEqual(self.logs(a, self.w("e.log", "\n"))[0], 3)            # an empty log is no equal log

    def test_logs_runs(self):
        p, good = [], ["0x100000000"] * 10
        for i, base in enumerate(good + ["0x10c000000", "0x10d200000", "0x10e000000"]):
            bad = base != good[0]
            p.append(self.w("r%d.log" % i, "boot %d\nseed=%d\nimage base=%s\nload\n%s\n" % (i, i * 7919 % 101, base, "FAULT\nstack a\nstack b" if bad else "world\nplay")))
        rc, out = self.logs("--runs", "--bad", "^FAULT", *p); self.assertEqual(rc, 1)
        self.assertTrue(out.startswith("VALUE base is not the usual 0x100000000 in 3 of 3 bad and 0 of 10 good runs"), out)
        self.assertIn("verdict=NAMED", out)
        for w in ("seed", "stack", "world"): self.assertNotIn(w, out)           # noise, and what follows the fault
        self.assertEqual(self.logs("--runs", "--bad", "^FAULT", *p[:10])[0], 3) # no bad run: nothing to judge
        same = [self.w("s%d.log" % i, "image base=0x100000000\n%s\n" % ("FAULT" if i > 5 else "world")) for i in range(9)]
        rc, out = self.logs("--runs", "--bad", "^FAULT", *same); self.assertEqual((rc, "verdict=NOTHING" in out), (0, True), out)

    def test_forks(self):
        def tree(name, files):
            for f, s in files.items():
                p = os.path.join(self.d, name, f); os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w") as h: h.write(s)
            return os.path.join(self.d, name)
        ours = tree("ours", {"a.rs": 'let a = env::var("MPK_OUR_FAST").is_ok_and(|v| v == "1");\nlet b = env::var("MPK_OUR_SAME")\n    .map_or(true, |v| v != "0");\nlet c = env_flag("MPK_OUR_NEW", true);\nlet g = env::var("MPK_OUR_ODD");\n',
                             "run.sh": 'export MPK_OUR_SIZE=64\n: "${MPK_OUR_SCRIPT:=0}"\n', "target/x.rs": 'env_flag("MPK_OUR_GONE", true);\n'})
        theirs = tree("theirs", {"a.rs": '// let z = env_flag("MPK_THE_COMMENT", true);\nlet a = env::var("MPK_THE_FAST").is_none_or(|v| v != "0");\nlet b = env_flag("MPK_THE_SAME", true);\nlet g = env_flag("MPK_THE_ODD", true);\nlet h = env::var("MPK_THE_GONE").is_ok();\n',
                                 "b.c": 'int d = flag(getenv("MPK_THE_WATER", "1"));\nint s = getenv("MPK_THE_SCRIPT") != NULL;\n', "tests.rs": 'env_flag("MPK_THE_TESTED", true);\n', "run.sh": 'default MPK_THE_HELPED 1\nexport MPK_THE_SIZE="${MPK_THE_SIZE:-256}"\nMPK_THE_SCRIPT=1 ./run\n'})
        a = ("forks", "--prefix", "MPK_OUR_", "--their-prefix", "MPK_THE_")
        rc, out = run("switches", *a, "--ours", ours, "--theirs", theirs, "--all"); self.assertEqual(rc, 1)
        got = {l.split()[1]: l.split()[0] for l in out.splitlines()[:-1]}
        self.assertEqual(got, {"MPK_OUR_FAST": "TAKE?", "MPK_THE_WATER": "TAKE?", "MPK_THE_HELPED": "TAKE?", "MPK_OUR_SCRIPT": "TAKE?", "MPK_OUR_SIZE": "VALUE", "MPK_THE_GONE": "MISSING", "MPK_OUR_ODD": "UNKNOWN", "MPK_OUR_NEW": "OURS", "MPK_OUR_SAME": "SAME"}, out)
        self.assertIn("a.rs:2", next(l for l in out.splitlines() if "MPK_OUR_FAST" in l))
        self.assertEqual(run("switches", *a, "--ours", ours, "--theirs", ours)[0], 3)       # the wrong prefix is no "nothing to take"
        self.assertEqual(run("switches", "forks", "--prefix", "MPK_OUR_", "--ours", ours, "--theirs", ours)[0], 0)

    def test_gpusane(self):
        log = self.w("g", "cb=7 120 ms\ncb=8 1500 ms\n")
        rc, out = run("gpusane", "cb", log, "--max-s", "1"); self.assertEqual(rc, 1); self.assertIn("cb=8", out); self.assertNotIn("cb=7", out)
        self.assertEqual(run("gpusane", "indirect", "4", "1", "1")[0], 0)
        self.assertEqual(run("gpusane", "indirect", "0xdeadbeef", "7", "1")[0], 1)

if __name__ == "__main__": unittest.main()
