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

    def test_gpusane(self):
        log = self.w("g", "cb=7 120 ms\ncb=8 1500 ms\n")
        rc, out = run("gpusane", "cb", log, "--max-s", "1"); self.assertEqual(rc, 1); self.assertIn("cb=8", out); self.assertNotIn("cb=7", out)
        self.assertEqual(run("gpusane", "indirect", "4", "1", "1")[0], 0)
        self.assertEqual(run("gpusane", "indirect", "0xdeadbeef", "7", "1")[0], 1)

if __name__ == "__main__": unittest.main()
