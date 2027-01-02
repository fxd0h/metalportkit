#!/usr/bin/env python3
"""Tests of the guards: each puts a failure in and must see it red, then the clean case, which must stay quiet.
Run: python3 test/test_guards.py. Writes under $MPK_RUNKIT_TEST_DIR (else scratch/), never a system temp folder. No sudo, no xctrace."""
import json, os, plistlib, signal, subprocess, sys, time, unittest

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)
W = os.path.join(os.path.abspath(os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(ROOT, "scratch")), "guards-%d" % os.getpid())
B = lambda n: os.path.join(ROOT, "bin", n)
PY = sys.executable
sys.path.insert(0, os.path.join(ROOT, "lib"))
sys.path.insert(0, HERE)
import looks
os.makedirs(W, exist_ok=True)
MAC = sys.platform == "darwin"

BASE = {k: v for k, v in os.environ.items() if not k.startswith("MPK_")}


def path(*a):
    return os.path.join(W, *a)


def write(name, text, mode="w"):
    p = path(name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, mode) as f:
        f.write(text)
    return p


def text(p):
    with open(p, errors="replace") as f:
        return f.read()


def home(name, **more):
    h = path(name + "-home")
    os.makedirs(h, exist_ok=True)
    # the machine's memory is a given one: on a small CI machine a job that declares 3000 MB would wait and not start
    return dict(BASE, MPK_RUNKIT_MEM_FAKE="memsize_mb=24576,wired_mb=3072,avail_mb=15360,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=5000,ncpu=15", MPK_RUNKIT_HOME=h, MPK_RUNKIT_TEST="1", MPK_RUNKIT_HEALTH_NOTIFY_CMD=write("notify-%s.sh" % name, "") and "%s %s" % ("sh", write("notify-%s.sh" % name, 'echo "$*" >> "%s"\n' % path(name + ".notes"))),
                MPK_RUNKIT_MEDIA_LOG_CMD="sh " + write("log-quiet.sh", "echo 'Timestamp               Ty Process'\n"), **more)


def sh(args, env, **kw):
    r = subprocess.run([str(a) for a in args], env=env, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, **kw)
    return r.returncode, r.stdout, r.stderr


CONF = "# runkit.health 1\n" + "\n".join("\t".join(r) for r in [
    ["rule", "misaligned", "red", "max", "100", r"emulated ([\d,]+) accesses a second", "each one is a trap into the kernel"],
    ["rule", "abi", "red", "never", "-", r"plugin refused", "the feature is off"],
    ["rule", "feature", "red", "must", "end", r"plugin ABI \d+ loaded", "the feature is on", "PLUGIN=1"],
    ["rule", "retries", "warn", "count", "2", r"retry", "many retries"],
    ["cond", "people", "matters", r"people in view: (\d+)"], ["cond", "cap", "matters", "-"], ["cond", "*_DIR", "note", "-"],
    ["metric", "gpu_ms", "ms", r"gpu ([\d.]+) ms"]]) + "\n"


class Rules(unittest.TestCase):
    """2: a line with a number over its limit; a line that must come and does not."""

    def check(self, log, *more):
        c, l = write("h.tsv", CONF), write("x.log", log)
        return sh([PY, B("runkit"), "health", "check", "--config", c, "--log", l] + list(more), home("rules"))

    def test_red(self):
        rc, out, _ = self.check("start\n\x1b[2memulated\x1b[0m 5,001 accesses a second\nend\n")
        self.assertEqual(rc, 80, out)
        self.assertIn("RED misaligned 5001, limit 100", out)

    def test_missing_line(self):
        rc, out, _ = self.check("start\n", "--cond", "PLUGIN=1")
        self.assertEqual(rc, 80, out)
        self.assertIn("RED feature the line never came", out)

    def test_clean(self):
        rc, out, _ = self.check("emulated 12 accesses a second\nplugin ABI 5 loaded\n", "--cond", "PLUGIN=1")
        self.assertEqual((rc, out.count("RED ")), (0, 0), out)
        self.assertEqual(self.check("nothing\n")[0], 0)            # the rule stands only with PLUGIN=1

    def test_closed(self):
        self.assertEqual(self.check("")[0], 81)                     # an empty log proves nothing
        for bad in ("", "# runkit.health 1\n", CONF + "rule\tx\tred\tmax\t5\tno group\tm\n", CONF + "rubbish\n"):
            rc = sh([PY, B("runkit"), "health", "check", "--config", write("bad.tsv", bad), "--log", write("y.log", "a\n")], home("rules"))[0]
            self.assertEqual(rc, 2, bad[-40:])

    def test_unreadable_number(self):
        c = write("nan.tsv", "# runkit.health 1\nrule\tr\tred\tmax\t5\trate (\\S+)\tm\n")
        self.assertEqual(sh([PY, B("runkit"), "health", "check", "--config", c, "--log", write("nan.log", "rate many\n")], home("rules"))[0], 80)


class Live(unittest.TestCase):
    """2 and 3, on a job that runs."""

    def job(self, name, body, *opts, **kw):
        env = kw.get("env") or home(name)
        s, log = write(name + ".py", body), path(name + ".log")
        c = write(name + ".tsv", kw.get("conf", CONF))
        open(log, "w").close()
        return sh([PY, B("runkit"), "run", "--health", c, "--log", log, "--run-dir", path(name + "-run"), "--class", "cpu", "--need-mb", "64"] + list(opts) + ["--", PY, s, log], env) + (env,)

    def test_red_while_it_runs(self):
        body = "import sys,time\nf=open(sys.argv[1],'a',buffering=1)\nf.write('emulated 5001 accesses a second\\n')\ntime.sleep(4)\nprint('END OF PROGRAM',file=sys.stderr,flush=True)\n"
        rc, out, err, env = self.job("live", body)
        self.assertEqual(rc, 80, err)
        self.assertLess(err.index("RED misaligned"), err.index("END OF PROGRAM"), err)       # said while it ran
        self.assertIn("HEALTH verdict=RED", err)
        looks.until(lambda: os.path.exists(path("live.notes")) and "misaligned" in text(path("live.notes")), "the notice", 60)
        self.assertIn("misaligned", text(path("live.notes")))
        self.assertIn("verdict=RED", text(path("live-run", "HEALTH.txt")))
        self.assertIn("outcome=red", sh([PY, B("runkit"), "jobs"], env)[1])

    def test_clean_run(self):
        rc, out, err, _ = self.job("clean", "import sys,time\nopen(sys.argv[1],'a').write('emulated 3 accesses a second\\n')\ntime.sleep(2.5)\n")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("RED", err)

    def test_own_code_stays(self):
        rc, out, err, _ = self.job("own", "import sys\nopen(sys.argv[1],'a').write('plugin refused\\n')\nsys.exit(5)\n")
        self.assertEqual(rc, 5, err)
        self.assertIn("RED abi", err)

    def test_usage(self):
        rc, _, err = sh([PY, B("runkit"), "run", "--health", write("u.tsv", CONF), "--", "true"], home("usage"))
        self.assertEqual(rc, 2, err)
        self.assertEqual(sh([PY, B("runkit"), "run", "--scene", "x", "--", "true"], home("usage"))[0], 2)

    @unittest.skipUnless(MAC, "the counts are read on macOS")
    def test_kernel_share(self):
        """The same scene, first computing, then in system calls: red with the name of the number."""
        env = home("share")
        conf = "# runkit.health 1\nrule\tr\tred\tnever\t-\tnever this\tm\ncond\tcap\tmatters\t-\n"
        calm = "import sys,time\nopen(sys.argv[1],'a').write('x\\n')\ne=time.time()+25\nwhile time.time()<e: sum(range(20000))\n"
        busy = "import sys,time,os\nopen(sys.argv[1],'a').write('x\\n')\ne=time.time()+25\nwhile time.time()<e:\n  for i in range(2000): os.stat('/usr')\n"
        rc, _, err, _ = self.job("calm", calm, "--scene", "s", "--cond", "cap=60", env=env, conf=conf)
        self.assertEqual(rc, 0, err)
        self.assertIn("no good run of this scene yet", err + text(path("calm-run", "HEALTH.txt")))
        rc, _, err, _ = self.job("busy", busy, "--scene", "s", "--cond", "cap=60", env=env, conf=conf)
        self.assertEqual(rc, 80, err)
        self.assertRegex(err, r"RED sys_share_pct sys_share_pct [\d.]+, the last good run of `s` had")
        self.assertRegex(err, r"RED bsd_s ")
        rc, _, err, _ = self.job("other", busy, "--scene", "s", "--cond", "cap=30", env=env, conf=conf)
        self.assertEqual(rc, 0, err)                                 # another cap: no comparison, and it says so
        self.assertIn("differs in cap", text(path("other-run", "HEALTH.txt")))
        rc, _, err, _ = self.job("calm2", calm, "--scene", "s", "--cond", "cap=60", env=env, conf=conf)
        self.assertEqual(rc, 0, err)                                 # the red run did not become the measure

    @unittest.skipUnless(MAC, "the counts are read on macOS")
    def test_watch(self):
        log = path("w.log")
        p = subprocess.Popen([PY, "-c", "import time\nf=open(%r,'w',buffering=1)\nf.write('emulated 9,000 accesses a second\\n')\ntime.sleep(4)" % log])
        rc, out, err = sh([PY, B("runkit"), "health", "watch", "--pid", p.pid, "--dir", path("w-run"), "--config", write("w.tsv", CONF), "--log", log, "--every", "1"], home("watch"))
        p.wait()
        self.assertEqual(rc, 80, out + err)
        self.assertIn("RED misaligned 9000", err)

    def test_numbers_in_every_job(self):
        env = home("plain")
        sh([PY, B("runkit"), "run", "--class", "cpu", "--need-mb", "64", "--", PY, "-c", "import time\ne=time.time()+7\nwhile time.time()<e: pass"], env)
        d = os.path.join(env["MPK_RUNKIT_HOME"], "jobs")
        r = [json.loads(text(os.path.join(d, f))) for f in os.listdir(d) if f.endswith(".json") and not f.endswith(".env.json")][0]
        if MAC:
            self.assertIn("csw_s", r.get("numbers") or {})


class Artefacts(unittest.TestCase):
    """1: a library built from old objects."""

    def setUp(self):
        self.tree = path("tree-%s" % self._testMethodName)
        os.makedirs(self.tree, exist_ok=True)
        g = lambda *a: subprocess.run(["git", "-C", self.tree, "-c", "user.name=t", "-c", "user.email=t@example.invalid"] + list(a), check=True, capture_output=True)
        g("init", "-q")
        with open(os.path.join(self.tree, "abi.h"), "w") as f:
            f.write("#define PLUGIN_ABI 5u\n")
        g("add", "abi.h")
        g("commit", "-qm", "x")
        self.commit = subprocess.run(["git", "-C", self.tree, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.list = write("artefacts-%s.tsv" % self._testMethodName, "plugin\t{out}/plugin.lib\ttext:ABI=(\\d+)\tsrc:abi.h:^#define PLUGIN_ABI (\\d+)u\tthe host refuses another ABI and the feature is off\n"
                          "host\t{out}/host\ttext:commit=([0-9a-f]{7})\t{commit7}\tthe binary of another commit\n")

    def gate(self, abi, commit=None, *more):
        out = path("out-%s-%s" % (self._testMethodName, abi))
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, "plugin.lib"), "wb") as f:
            f.write(b"\0\1ABI=%d\0" % abi)
        with open(os.path.join(out, "host"), "wb") as f:
            f.write(b"\0commit=" + (commit or self.commit)[:7].encode() + b"\0")
        return sh([PY, B("runkit-fresh-gate"), "--artefacts", self.list, "--tree", self.tree, "--set", "out=" + out] + list(more), home("art"))

    def test_old_objects(self):
        rc, out, _ = self.gate(1)
        self.assertEqual(rc, 78, out)
        self.assertRegex(out, r"STALE ARTEFACT plugin: it is `1`, the source at \w+ wants `5`")

    def test_other_commit(self):
        self.assertEqual(self.gate(5, "0123456789")[0], 78)

    def test_clean(self):
        rc, out, err = self.gate(5)
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("REFUSE", out + err)

    def test_closed(self):
        self.list = write("empty.tsv", "# nothing\n")
        self.assertEqual(self.gate(5)[0], 78)
        self.list = write("cols.tsv", "a\tb\n")
        self.assertEqual(self.gate(5)[0], 78)
        self.list = write("unset.tsv", "a\t{nowhere}/x\texists\tpresent\tm\n")
        self.assertEqual(self.gate(5)[0], 78)

    def test_changed_source(self):
        with open(os.path.join(self.tree, "abi.h"), "a") as f:
            f.write("// changed\n")
        self.assertEqual(self.gate(5)[0], 78)
        self.assertEqual(self.gate(5, None, "--commit", self.commit)[0], 0)


class Made(unittest.TestCase):
    """An output file the named run did not make: an old one of the same name lies where it was expected."""
    START = 1700000000

    def made(self, name, content="7\n", at=START + 5):
        p = write("made %s/%s" % (self._testMethodName, name), content)       # a space in the name
        os.utime(p, (at, at))
        return p

    def gate(self, *args):
        rc, out, err = sh([PY, B("runkit-fresh-gate")] + list(args), home("made"))
        return rc, out + err

    def refused(self, rx, *args):
        rc, out = self.gate(*args)
        self.assertEqual(rc, 78, out)
        self.assertRegex(out, rx)

    def test_old_file(self):
        self.refused(r"check=MADE REFUSE NOT MADE by this run: .*old\.txt is from 2023-.* \(1699999999\.000\).*started 2023-.* \(1700000000\.000\)",
                     "--made", self.made("old.txt", at=self.START - 1), "--since", str(self.START))

    def test_missing_empty_folder(self):
        self.refused(r"MADE REFUSE .*missing", "--made", path("made-nowhere", "r.txt"), "--since", str(self.START))
        self.refused(r"MADE REFUSE .*empty", "--made", self.made("e.txt", ""), "--since", str(self.START))
        self.refused(r"MADE REFUSE .*not a file", "--made", os.path.dirname(self.made("d.txt")), "--since", str(self.START))

    def test_nothing_to_prove_it_with(self):
        f = self.made("r.txt")
        self.refused(r"MADE REFUSE .*no --since", "--made", f)
        self.refused(r"MADE REFUSE .*--since", "--made", f, "--since", path("no-such-stamp"))
        self.refused(r"MADE REFUSE .*no --made", "--since", str(self.START), "--env", "X=1")

    def test_one_of_two(self):
        self.refused(r"refusals=1 ", "--made", self.made("new.txt"), "--made", self.made("old.txt", at=self.START - 9), "--since", str(self.START))

    def test_clean(self):
        stamp = self.made("start stamp", "", at=self.START)
        for since in (str(self.START), stamp):
            rc, out = self.gate("--made", self.made("a b.txt"), "--made", self.made("same.txt", at=self.START), "--since", since)
            self.assertEqual(rc, 0, out)
            self.assertNotIn("REFUSE", out)
        self.refused(r"NOT MADE", "--made", self.made("old.txt", at=self.START - 1), "--since", stamp)


class Inside(unittest.TestCase):
    """A copied folder that still points at the folder it was copied from."""

    def setUp(self):
        base = path("in-%s" % self._testMethodName)
        self.old, self.new = os.path.join(base, "b1"), os.path.join(base, "new install")
        for d in (self.old, self.new):
            os.makedirs(d, exist_ok=True)
        self.put("run me.sh", "cd %s/data\n" % self.new)

    def put(self, name, content, root=None):
        p = os.path.join(root or self.new, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(content.encode() if isinstance(content, str) else content)
        return p

    def gate(self, *more, **kw):
        args = ["--inside", kw.get("new", self.new), "--not-from", kw.get("old", self.old)]
        rc, out, err = sh([PY, B("runkit-fresh-gate")] + args + list(more), home("inside"))
        return rc, out + err

    def refused(self, rx, *more, **kw):
        rc, out = self.gate(*more, **kw)
        self.assertEqual(rc, 78, out)
        self.assertRegex(out, rx)

    def clean(self, *more, **kw):
        rc, out = self.gate(*more, **kw)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("REFUSE", out)
        return out

    def test_pointer_file(self):
        p = self.put("sub dir/out.path", "# where\n%s/results\n" % self.old)
        self.refused(r"check=INSIDE REFUSE .*sub dir/out\.path line 2 .*b1")
        os.replace(p, p + ".log")
        self.refused(r"out\.path\.log line 2")
        self.clean("--inside-skip", "*.log")
        self.clean("--inside-skip", "sub dir")

    def test_ends_of_a_path(self):
        for k, after in enumerate(("", "/x", "\n", '"', ":/bin", ". Then", " --fast")):
            p = self.put("p%d" % k, "from " + self.old + after)
            self.refused(r"p%d line 1" % k)
            os.replace(p, path("moved-%d" % k))

    def test_prefix_is_another_folder(self):
        self.put("p", "".join("%s%s\n" % (self.old, x) for x in ("5", "5/data", "-2", "_x", ".bak/y")))
        self.clean()

    def test_own_path_begins_like_the_old_one(self):
        old, new = self.old, self.old + " copy"
        os.makedirs(new, exist_ok=True)
        p = self.put("p", new + "/data\n", root=new)
        self.clean(old=old, new=new)
        with open(p, "a") as f:
            f.write(old + "/data\n")
        self.refused(r"p line 2", old=old, new=new)

    def test_links(self):
        target = self.put("f", "x", root=self.old)
        for k, to in enumerate((target, os.path.relpath(target, self.new), self.old, os.path.join(self.old, "gone"))):
            link = os.path.join(self.new, "a link %d" % k)
            os.symlink(to, link)
            self.refused(r"INSIDE REFUSE .*a link %d is a link into" % k)
            os.replace(link, path("moved-link-%d" % k))
        self.clean()

    def test_links_are_not_followed(self):
        away = path("away-%s" % self._testMethodName)
        self.put("p", self.old + "\n", root=away)
        os.symlink(away, os.path.join(self.new, "away"))
        os.symlink(self.new, os.path.join(self.new, "self"))
        os.symlink("run me.sh", os.path.join(self.new, "near"))
        self.clean()

    def test_binary_and_big(self):
        self.put("bin", b"\0\1" + self.old.encode())
        self.put("big", self.old + "\n" + "x" * 70000)
        self.clean()
        self.refused(r"big line 1", "--inside-max", "100000")

    @unittest.skipIf(not hasattr(os, "geteuid") or os.geteuid() == 0, "root reads everything")
    def test_unreadable(self):
        p = self.put("locked", "x")
        os.chmod(p, 0)
        try:
            self.refused(r"INSIDE REFUSE .*cannot read .*locked")
        finally:
            os.chmod(p, 0o600)

    def test_closed(self):
        rc, out, _ = sh([PY, B("runkit-fresh-gate"), "--inside", self.new], home("inside"))
        self.assertEqual(rc, 78, out)
        self.assertIn("no --not-from", out)
        rc, out, _ = sh([PY, B("runkit-fresh-gate"), "--not-from", self.old], home("inside"))
        self.assertEqual(rc, 78, out)
        self.assertIn("no --inside", out)
        self.refused(r"not a folder", new=path("no-such-folder"))
        self.refused(r"is inside", old=os.path.dirname(self.new))
        self.refused(r"is inside", old=self.new)
        empty = path("empty-%s" % self._testMethodName)
        os.makedirs(empty, exist_ok=True)
        self.refused(r"nothing", new=empty)

    def test_clean(self):
        self.assertRegex(self.clean(), r"check=INSIDE ok .*1 text files")


class Compare(unittest.TestCase):
    """5 and 4."""

    def run_dir(self, name, conds, gpu_ms, mhz, scene="square", verdict="GREEN"):
        nums = {"csw_s": 1000}
        if mhz:
            nums["gpu_mhz"] = mhz
        write(name + "/health.json", json.dumps(dict(format="runkit.health", version=1, verdict=verdict, scene=scene, machine="m", conds=conds, numbers=nums,
                                                     metrics={"gpu_ms": {"unit": "ms", "value": gpu_ms, "n": 9}}, config=write("cmp.tsv", CONF), reds=[], void=[])))
        return path(name)

    def cmp(self, a, b, *more):
        return sh([PY, B("runkit-compare"), "runs"] + list(more) + [a, b], home("cmp"))

    def test_other_conditions(self):
        a = self.run_dir("a1", {"people": "0", "cap": "60", "X": "0", "OUT_DIR": "1"}, 26, 1500)
        b = self.run_dir("b1", {"people": "1", "cap": "30", "X": "1", "OUT_DIR": "2"}, 22, 1500)
        rc, out, _ = self.cmp(a, b, "--under-test", "X")
        self.assertEqual(rc, 78, out)
        for w in ("REFUSED people differs: 0 against 1", "REFUSED cap differs", "(note only)"):
            self.assertIn(w, out)
        self.assertNotIn(" %", out)                                  # no verdict, no percentage

    def test_other_scene_or_nothing_recorded(self):
        c = {"people": "0", "cap": "60"}
        self.assertEqual(self.cmp(self.run_dir("a2", dict(c, X="0"), 26, 1500), self.run_dir("b2", dict(c, X="1"), 26, 1500, scene="hill"), "--under-test", "X")[0], 78)
        self.assertEqual(self.cmp(self.run_dir("a3", {"X": "0"}, 26, 1500), self.run_dir("b3", {"X": "1"}, 26, 1500), "--under-test", "X")[0], 78)
        self.assertEqual(self.cmp(self.run_dir("a4", dict(c, X="0"), 26, 1500), self.run_dir("b4", dict(c, X="1"), 26, 1500))[0], 78)

    def test_clean(self):
        c = {"people": "0", "cap": "60"}
        rc, out, _ = self.cmp(self.run_dir("a5", dict(c, X="0"), 26, 1593), self.run_dir("b5", dict(c, X="1"), 30, 950), "--under-test", "X")
        self.assertEqual(rc, 0, out)
        self.assertIn("26 ms at 1593 MHz -> 30 ms at 950 MHz", out)  # more ms and far fewer cycles
        self.assertIn("cycles -31.2 %", out)
        self.assertIn("the clocks differ", out)

    def test_no_clock(self):
        c = {"people": "0", "cap": "60"}
        rc, out, _ = self.cmp(self.run_dir("a6", dict(c, X="0"), 26, 1593), self.run_dir("b6", dict(c, X="1"), 30, None), "--under-test", "X")
        self.assertEqual(rc, 78, out)
        self.assertIn("gpu_ms has no gpu_mhz in B", out)

    def test_report(self):
        bad = write("bad.md", "The GPU frame is 26 ms now.\n\n| pass | GPU ms |\n|---|---|\n| sky | 3.1 |\n\nWe waited 250 ms for the lock.\n")
        good = write("good.md", "The GPU frame is 26 ms at 1593 MHz.\n\n| pass | GPU ms | MHz |\n|---|---|---|\n| sky | 3.1 ms | 1593 |\n\nWe waited 250 ms for the lock.\n")
        rc, out, _ = sh([PY, B("runkit"), "doctor", "--report", bad], home("rep"))
        self.assertEqual((rc, out.count("RP001")), (1, 2), out)
        rc, out, _ = sh([PY, B("runkit"), "doctor", "--report", good], home("rep"))
        self.assertEqual(rc, 0, out)
        self.assertEqual(sh([PY, B("runkit"), "doctor", "--report", bad, "--mark"], home("rep"))[1].count("[NO CLOCK"), 2)


class Media(unittest.TestCase):
    """8."""

    def env(self, internal, lines=""):
        n = "ext" if not internal else "int"
        d = {"Internal": internal, "BusProtocol": "USB", "DeviceIdentifier": "disk9s1", "RemovableMediaOrExternalDevice": not internal}
        pl = write(n + ".plist", plistlib.dumps(d), "wb")
        return dict(home("media"), MPK_RUNKIT_MEDIA_CMD="sh " + write(n + ".sh", 'cat "%s"\n' % pl),
                    MPK_RUNKIT_MEDIA_LOG_CMD="sh " + write("log-%s%d.sh" % (n, bool(lines)), "echo 'Timestamp               Ty Process'\n" + lines))

    LOST = "echo '2026-01-01 10:00:00.000 Df kernel[0:1] disk9s1: media is not present.'\n"

    def test_before(self):
        f = write("prog", "x")
        g = [PY, B("runkit-fresh-gate"), "--media", f]
        rc, out, err = sh(g, self.env(False))
        self.assertEqual(rc, 0, out + err)
        self.assertIn("check=MEDIA WARN", out + err)
        self.assertEqual(sh(g + ["--media-refuse"], self.env(False))[0], 78)
        rc, out, err = sh(g, self.env(True))
        self.assertEqual((rc, "WARN" in out + err), (0, False), out + err)
        self.assertEqual(sh([PY, B("runkit-fresh-gate"), "--media", "/Volumes/no-such-volume/x"], self.env(False))[0], 78)

    def test_death(self):
        run = [PY, B("runkit"), "run", "--class", "cpu", "--need-mb", "64", "--result", path("death.res"), "--", "sh", "-c", "sleep 1; exit 9"]
        rc, _, err = sh(run, self.env(False, self.LOST))
        self.assertEqual(rc, 9, err)
        self.assertIn("reason=media lost, no crash: 2026-01-01 10:00:00.000", text(path("death.res")))
        rc, _, err = sh(run, self.env(False))
        self.assertNotIn("media lost", text(path("death.res")))       # it died by itself


@unittest.skipUnless(MAC, "xctrace is a macOS tool")
class Dumps(unittest.TestCase):
    """7."""

    def test_record_and_places(self):
        t = path("utemp")
        write("utemp/instrumentsOLD.ktrace", "x" * 5000)
        stub = write("xctrace-stub.sh", 'out=$3\nmkdir -p "$out" "$TMPDIR/instrumentsIN"\nhead -c 200000 /dev/zero > "$TMPDIR/instrumentsIN/raw.ktrace"\n'
                     'head -c 300000 /dev/zero > "%s/instrumentsNEW.ktrace"\nexit ${STUB_RC:-0}\n' % t)
        env = dict(home("dumps"), MPK_RUNKIT_DUMPS_TEMP=t, MPK_RUNKIT_XCTRACE_CMD="sh " + stub, MPK_RUNKIT_DUMPS_LIMIT_GB="0.0002",
                   MPK_RUNKIT_XCTRACE_NAME="no-such-recorder")      # a stand-in called xctrace runs in another part of the selftest
        rc, out, err = sh(["bash", B("runkit-critpath"), "record", path("a.trace"), "--time-limit", "1s"], env)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(os.listdir(t), ["instrumentsOLD.ktrace"])            # its own went, the older one stayed
        self.assertFalse([f for f in os.listdir(W) if f.startswith(".xctrace-")])
        import runkit_dumps
        f = write("utemp-open/x.ktrace", "x")
        self.assertEqual(runkit_dumps.users(f), [])
        with open(f):
            self.assertIn(os.getpid(), runkit_dumps.users(f))                  # a file that somebody has open stays
        self.assertEqual(sh([PY, B("runkit"), "doctor", "--dumps"], env)[0], 0)
        write("utemp/instrumentsBIG.ktrace", "x" * 400000)
        rc, out, _ = sh([PY, B("runkit"), "doctor", "--dumps"], env)
        self.assertEqual(rc, 1, out)
        self.assertIn("OVER", out)
        self.assertEqual(sh(["bash", B("runkit-critpath"), "record", path("b.trace")], dict(env, STUB_RC="7"))[0], 7)
        # `game`: Apple's template on a running pid for N seconds, and the size of what it wrote
        said = write("xctrace-args.sh", 'out=$3\nmkdir -p "$out"\nprintf "%s|" "$@" > "' + path("args") + '"\nhead -c 2000000 /dev/zero > "$out/data"\n')
        game = ["bash", B("runkit-critpath"), "game"]
        rc, out, err = sh(game + [str(os.getpid()), "5", path("g.trace")], dict(env, MPK_RUNKIT_XCTRACE_CMD="sh " + said))
        self.assertEqual(rc, 0, out + err)
        self.assertIn("size=2.0MB", out)
        self.assertIn("|--template|Game Performance|--attach|%d|--time-limit|5s|" % os.getpid(), text(path("args")))
        gone = subprocess.Popen(["true"])
        gone.wait()
        for bad in ([str(gone.pid), "5"], ["name", "5"], [str(os.getpid()), "0"]):
            self.assertEqual(sh(game + bad + [path("bad.trace")], dict(env, MPK_RUNKIT_XCTRACE_CMD="sh " + said))[0], 2, bad)
        self.assertFalse(os.path.exists(path("bad.trace")))


class Pipes(unittest.TestCase):
    """9."""

    def lint(self, text):
        rc, out, _ = sh([PY, B("runkit"), "doctor", "--scripts", write("lint/x.sh", "#!/bin/bash\n" + text + "\n")], home("lint"))
        return rc, out

    def test_found(self):
        for t in ("./check --all | tail -3; echo $?", "./check | tail -3\necho \"rc=$?\"", "if ./check | tee log; then echo good; fi", "./check 2>&1 | tail -1; rc=$?", "ssh box './check | tail; echo $?'"):
            rc, out = self.lint(t)
            self.assertEqual((rc, "RK009" in out), (1, True), t)

    def test_quiet(self):
        for t in ("./check | grep -q ok; echo $?", "set -o pipefail\n./check | tail; echo $?", "./check | tail; echo ${PIPESTATUS[0]}", "./check > log; rc=$?; tail log", "./check | tail\nls\necho $?",
                  "echo text | sed s/a/b/; echo $?", "x=$(./list | head -1); ./check; echo $?"):
            rc, out = self.lint(t)
            self.assertEqual((rc, "RK009" in out), (0, False), t + "\n" + out)

    def test_runner(self):
        rc, out, _ = sh([PY, B("runkit"), "run", "--class", "cpu", "--need-mb", "64", "--tail", "2", "--", "sh", "-c", "echo 1; echo 2; echo 3; exit 6"], home("tail"))
        self.assertEqual(rc, 6)
        self.assertEqual(out.splitlines()[:2], ["2", "3"])
        self.assertIn("RUN rc=6", out)


class Reservation(unittest.TestCase):
    """6: declared far more than used."""

    def test_gives_back(self):
        env = dict(home("back"), MPK_RUNKIT_SCHED_GIVE_BACK_S="6")
        go = lambda *o: sh([PY, B("runkit"), "start"] + list(o) + ["--json", "--class", "cpu", "--name", "big", "--need-mb", "3000", "--", PY, "-c", "import time; time.sleep(16)"], env)
        rc, out, err = go()
        self.assertEqual(rc, 0, out + err)
        j = json.loads(out.splitlines()[0])["id"]
        rec = lambda: json.loads(text(os.path.join(env["MPK_RUNKIT_HOME"], "jobs", j + ".json")))
        self.assertGreater(rec()["reserve"]["mem"], 3000 << 20)
        end = time.time() + 14
        while time.time() < end and not rec().get("gave_back"):
            time.sleep(0.5)
        self.assertLess(rec()["reserve"]["mem"], 600 << 20)
        self.assertIn("gave back", sh([PY, B("runkit"), "jobs"], env)[1])
        self.assertEqual(sh([PY, B("runkit"), "wait", "--job", j, "--timeout", "60"], env)[0], 0)
        j = json.loads(go()[1].splitlines()[0])["id"]                          # the next one: the measured peak, not the 3000
        self.assertEqual(rec()["reserve"]["basis"], "measured")
        self.assertLess(rec()["reserve"]["mem"], 600 << 20)
        second, j = j, json.loads(go("--force-need")[1].splitlines()[0])["id"]
        self.assertEqual(rec()["reserve"]["basis"], "forced")
        for x in (second, j):                                                  # nothing is left running
            self.assertEqual(sh([PY, B("runkit"), "wait", "--job", x, "--timeout", "60"], env)[0], 0)

    def test_a_guess_says_so_and_gives_back_sooner_when_others_wait(self):
        env = dict(home("guess"), MPK_RUNKIT_SCHED_GIVE_BACK_S="600", MPK_RUNKIT_SCHED_GIVE_BACK_GUESS_S="2", MPK_RUNKIT_HEAVY_POLL="1", MPK_RUNKIT_LOOKS="1",
                   MPK_RUNKIT_MEM_FAKE="memsize_mb=24576,wired_mb=3072,avail_mb=9000,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=5000,ncpu=15")
        start = lambda name, *o: sh([PY, B("runkit"), "start", "--class", "cpu", "--name", name, "--kind", name] + list(o) + ["--", PY, "-c", "import time; time.sleep(300)"], env)[1]
        job = lambda out: next(l.split()[1] for l in out.splitlines() if l.startswith("JOB "))
        rec = lambda j: json.loads(text(os.path.join(env["MPK_RUNKIT_HOME"], "jobs", j + ".json")))
        out = start("unknown-kind")
        a = job(out)
        said = out.splitlines()[0]
        self.assertRegex(said, r"reserves \d+ MB, a guess: .*--need-mb")
        looks.until(lambda: rec(a)["state"] == "running" and time.time() - rec(a)["started_at"] > 3, "past the time a guess is held when somebody waits")
        looks.looked(env["MPK_RUNKIT_HOME"], a)          # and the supervisor has looked at it since
        self.assertIsNone(rec(a).get("gave_back"), "nobody waits: the guess stands until give_back_s")
        out = start("big", "--need-mb", "2500", "--cores", "1")
        b = job(out)
        self.assertNotIn("a guess", out.splitlines()[0])
        looks.until(lambda: rec(b)["state"] != "queued", "the second job starts", 120)
        states = rec(b)["state"], bool(rec(a).get("gave_back"))
        for j in (a, b):
            os.kill(rec(j)["waiter"], signal.SIGTERM)
            sh([PY, B("runkit"), "wait", "--job", j, "--timeout", "90"], env)
        self.assertEqual(states, ("running", True))

    def test_what_is_given_back(self):
        import runkit_book as K
        st, m = dict(margin_pct=10, margin_mb=128, slow=0.7), 1 << 20
        f = lambda mb, basis="declared", known=0: K.worst_now(dict(first=mb * m, basis=basis), [], 3000 * m, 3000 * m, 300, 300, st, 180, known * m) // m
        self.assertEqual(f(8320), 3750)
        self.assertEqual(f(8320, "measured"), 8320)         # its peak may come late
        self.assertEqual(f(8320, known=7900), 8320)         # the kind has used 7900 before
        self.assertEqual(f(8320, known=4000), 5000)
        self.assertEqual(f(3400), 3400)


class Lent(unittest.TestCase):
    """A job of two phases: a build of 8 GB, then a test of some MB that kept every other job waiting to its end. Made-up memory, real processes."""

    def setup_machine(self, name):
        self.env = dict(home(name), MPK_RUNKIT_SCHED_UNUSED_S="3", MPK_RUNKIT_HEAVY_POLL="0.3", MPK_RUNKIT_LOOKS="1")
        del self.env["MPK_RUNKIT_MEM_FAKE"]     # a file in its place, with the cores (ncpu) in it
        self.env["MPK_RUNKIT_MEM_FAKE_FILE"] = self.fake = path(name + ".mem")
        self.use = {}
        self.machine()
        self.ids = []

    def machine(self, **use):
        """use: MB each kind holds now; what is available falls with them."""
        self.use.update(use)
        with open(self.fake + ".new", "w") as f:
            f.write("memsize_mb=24576,wired_mb=3072,avail_mb=%d,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=5000,ncpu=15" % (12000 - sum(self.use.values()))
                    + "".join(",use_%s=%d" % x for x in self.use.items()))
        os.replace(self.fake + ".new", self.fake)

    def start(self, kind, need, *more):
        end = path("%s-%s.end" % (os.path.basename(self.fake), kind))
        out = sh([PY, B("runkit"), "start", "--class", "cpu", "--name", kind, "--kind", kind, "--need-mb", str(need), "--cores", "1"] + list(more)
                 + ["--", PY, "-c", "import os,sys,time\nwhile not os.path.exists(sys.argv[1]): time.sleep(0.1)", end], self.env)[1]
        j = next(l.split()[1] for l in out.splitlines() if l.startswith("JOB "))
        self.ids.append((j, end))
        return j

    def rec(self, j):
        return json.loads(text(os.path.join(self.env["MPK_RUNKIT_HOME"], "jobs", j + ".json")))

    def looked_on(self, j, n=8):
        """Until its supervisor has looked at the job n times more: well past unused_s by its own clock, whatever the machine's load."""
        for _ in range(n):
            looks.looked(self.env["MPK_RUNKIT_HOME"], j)

    def end(self, j):
        write_to = dict(self.ids)[j]
        with open(write_to, "w"):
            pass
        self.assertEqual(sh([PY, B("runkit"), "wait", "--job", j, "--timeout", "60"], self.env)[0], 0, self.rec(j))

    def tearDown(self):
        for j, _ in self.ids:
            if self.rec(j)["state"] != "finished":
                sh([PY, B("runkit"), "cancel", j, "--not-mine", "end of the test"], self.env)

    def test_what_is_not_used_is_lent_and_taken_back_only_when_there_is_room(self):
        self.setup_machine("lent")
        a = self.start("big", 8000)
        looks.until(lambda: self.rec(a)["state"] == "running", "the first job runs", 60)
        self.machine(big=8000)
        looks.until(lambda: (self.rec(a).get("use") or {}).get("mem") == 8000 << 20, "the first job holds its memory", 60)
        b = self.start("other", 6000)
        looks.until(lambda: self.rec(b).get("waiting"), "the second job says why it waits", 60)
        self.looked_on(a)                                                       # two builds at once: never, however long it lasts
        self.assertEqual(self.rec(b)["state"], "queued", "the first still uses what it booked")
        self.machine(big=55)
        looks.until(lambda: self.rec(b)["state"] == "running", "the second job starts on what the first does not use", 60)
        self.assertLess(self.rec(a)["reserve"]["mem"], 2000 << 20)
        self.assertTrue(self.rec(a).get("gave_back"))
        self.machine(other=6000)
        looks.until(lambda: (self.rec(b).get("use") or {}).get("mem") == 6000 << 20, "the second job holds its memory", 60)
        self.machine(big=3000)                                                  # the first grows again: there is no room for its 8 GB now
        looks.until(lambda: self.rec(a).get("held_mem"), "the one that took its memory back stands still", 60)
        self.assertGreater(self.rec(a)["reserve"]["mem"], 8000 << 20)
        self.assertEqual((self.rec(b)["state"], self.rec(b).get("held_mem")), ("running", ""), "who got the room keeps it")
        self.end(b)
        self.use.pop("other")
        self.machine()
        looks.until(lambda: not self.rec(a).get("held_mem"), "it goes on when there is room", 60)
        self.end(a)
        self.assertEqual(self.rec(a)["outcome"], "ok")

    def test_one_that_may_not_stand_still_lends_nothing(self):
        self.setup_machine("no-hold")
        a = self.start("big", 8000, "--no-hold")
        looks.until(lambda: self.rec(a)["state"] == "running", "the first job runs", 60)
        self.machine(big=55)
        b = self.start("other", 6000)
        self.looked_on(a)
        self.assertEqual(self.rec(b)["state"], "queued")
        self.assertGreater(self.rec(a)["reserve"]["mem"], 8000 << 20)
        self.end(a)


class WatcherStoodStill(unittest.TestCase):
    """A watcher that got no time itself (full machine, sleep, SIGSTOP) must not take its own wait for a stall of the program.
    Every case has its control: the program that really stands still is still found."""

    def stopped_together(self, watcher, program, seconds):
        for p in (watcher, program):
            os.kill(p.pid, signal.SIGSTOP)
        time.sleep(seconds)
        for p in (watcher, program):                    # the watcher wakes first: it sees nothing new yet
            os.kill(p.pid, signal.SIGCONT)
            time.sleep(0.7)

    def health(self, name, prints):
        log = path(name + ".log")
        write(name + ".log", "")
        conf = write(name + ".tsv", "# runkit.health 1\nrule\tready\tred\tmust\t7\tREADY\tit never got ready\n")
        # 12 x 0.25 s of its own time, then the line, then it lives on for a while
        job = subprocess.Popen([PY, "-c", "import sys, time\nfor i in range(12): time.sleep(0.25)\nopen(sys.argv[1], 'a').write(sys.argv[2])\nfor i in range(14): time.sleep(0.25)", log, prints])
        w = subprocess.Popen([PY, B("runkit"), "health", "watch", "--pid", str(job.pid), "--dir", path(name), "--config", conf, "--log", log, "--every", "60"],
                             env=home(name), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(1.2)
        self.stopped_together(w, job, 8)
        out = w.communicate(timeout=60)[0]
        job.wait()
        return w.returncode, out

    def test_health_counts_the_time_it_watched(self):
        rc, out = self.health("still-ok", "READY\n")
        self.assertNotIn("RED", out)
        rc, out = self.health("still-bad", "no\n")
        self.assertEqual(rc, 80, out)

    def test_health_says_when_it_could_not_judge(self):
        import runkit_health as H
        conf = H.load(write("gap.tsv", "# runkit.health 1\nrule\tready\tred\tmust\t10\tREADY\tit never got ready\n"))
        r = H.Run(os.getpid(), conf, write("gap.log", "x\n"), out=lambda m: None)
        r.t0 -= 60                                       # started a minute ago, and this is the first look
        r.last -= 60
        d = r.end(judge=False)
        self.assertEqual(d["reds"], [])
        self.assertTrue(any("stood still" in v for v in d["void"]), d["void"])

    def test_stall_watch(self):
        mark = "still-%d" % os.getpid()
        d = path("still-out")
        write("still-out/f", "x")
        job = subprocess.Popen([PY, "-c", "import sys, time\nwhile 1:\n open(sys.argv[2] + '/f', 'a').write('x')\n time.sleep(0.3)", mark, d])
        dead = subprocess.Popen([PY, "-c", "import time; time.sleep(900)", mark, os.path.dirname(write("still-dead/f", "x"))])
        w = subprocess.Popen([PY, B("runkit-stall-watch"), "--match", mark, "--dir-regex=" + mark + r" (\S+)", "--stall", "20", "--interval", "1", "--log", path("still.log")],
                             env=home("still"), stdout=subprocess.DEVNULL)
        try:
            time.sleep(1.5)
            self.stopped_together(w, job, 24)          # longer than the stall time
            time.sleep(1)
            self.assertIsNone(job.poll(), "a job that slept with its watcher was ended")
            looks.until(lambda: dead.poll() is not None, "the silent job is ended")
            self.assertIsNotNone(dead.poll(), "a silent job must still be ended")
            self.assertIsNone(job.poll())
        finally:
            for p in (w, job, dead):
                p.kill()
                p.wait()

    def lock_looks(self, name, looks, cpu=lambda t: 1.0, state="S"):
        """The first look at which the lock's holder is called stalled; looks are seconds on a clock of the test."""
        import runkit_lock as L
        me, rec = os.getpid(), dict(lock=path(name + ".lock"), start=1000.0, pid=os.getpid(), pgid=0, stall_s=300, max_hold_s=0)
        for t in looks:
            tab = {me: (1, me, 0.0, "wrapper", "S"), 999999: (me, me, cpu(t), "job", state)}
            if L.verdict(rec, tab, 1000.0 + t)[0] == "stall":
                return t
        return None

    def test_lock_holder(self):
        steady = list(range(0, 1200, 5))
        self.assertEqual(self.lock_looks("a", steady), 305)                                 # the control
        # the machine slept for 9 minutes: under the old limit of 10, over the stall time of 5
        self.assertIsNone(self.lock_looks("b", [0, 5, 545, 550, 555]))
        self.assertIsNotNone(self.lock_looks("c", [0, 5, 545] + list(range(550, 1200, 5))))  # and still none after it: stalled
        self.assertIsNotNone(self.lock_looks("d", range(0, 1200, 120)))                      # one look in two minutes, as the watchdog
        # it wants a core and gets none: that is a full machine, no stuck job
        self.assertIsNone(self.lock_looks("e", steady, state="R"))

    def test_idle_job(self):
        import runkit_sched as S
        def quiet(looks, cpu, state="S", every=10.0):
            i, out = S.Idle(every, 0.0), 0
            for t in looks:
                out = i.step(t, cpu(t), False, None, state == "R")
            return out
        self.assertEqual(quiet(range(10, 611, 10), lambda t: 1.0), 600)                      # the control
        self.assertEqual(quiet(range(10, 611, 10), lambda t: t * 0.5), 0)
        self.assertEqual(quiet([10, 20, 620], lambda t: 1.0 if t < 600 else 5.0), 0)         # 4 s of work in a gap of ten minutes
        self.assertLessEqual(quiet([10, 20, 620], lambda t: 1.0), 30)                        # nobody looked: not idle for ten minutes
        self.assertEqual(quiet(range(10, 611, 10), lambda t: 1.0, "R"), 0)


class ReadyMemory(unittest.TestCase):
    """The runtime floor over made-up vm statistics, in the unit and order host_statistics64 gives them (pages of 16 KiB)."""
    GB = 65536                                                                                # pages in a GiB

    def why(self, floor_mb=3072, fast=False, **gb):
        import runkit_mem as m
        gb = dict(dict(free=0.1, active=2.0, inactive=2.0, wired=3.0, purgeable=0.0, speculative=0.0, file_backed=1.0), **gb)
        words = {0: "free", 1: "active", 2: "inactive", 3: "wired", 22: "purgeable", 23: "speculative", 34: "file_backed"}
        class Lib:
            @staticmethod
            def host_statistics64(host, flavor, buf, count):
                for i, k in words.items():
                    buf[i] = int(gb[k] * ReadyMemory.GB)
                return 0
        old, env = (list(m._host), dict(m._mach), m._fake, sys.platform, os.sysconf), dict(rt_gb=2, rt_pct=4, rt_avail_mb=floor_mb)
        try:
            m._fake, sys.platform = (lambda: {"memsize_mb": 24576}), "darwin"
            m._host[:] = [Lib, 0]
            m._mach.clear(); m._mach.update(lib=Lib, host=0, memsize=24 << 30, page=16384)
            os.sysconf = lambda k: 16384
            return m.runtime_low(m.snapshot_fast() if fast else m.snapshot(gpu=False), env)
        finally:
            m._host[:] = old[0]
            m._mach.clear(); m._mach.update(old[1])
            m._fake, sys.platform, os.sysconf = old[2:]

    def test_ready_memory(self):
        for fast in (False, True):
            low = lambda **k: self.why(fast=fast, **k)
            # 22 GB of dirty memory: 8 GB of it inactive. The old count said 8.1 GB available
            self.assertIn("available memory 614 MB < 3072", low(active=9.0, inactive=8.0, file_backed=1.0))
            # a reader of large files: the same inactive pages, but file cache
            self.assertEqual(low(active=9.0, inactive=8.0, file_backed=16.0), "")
            self.assertEqual(low(free=4.0), "")
            self.assertEqual(low(purgeable=4.0), "")
            # speculative pages are in free AND in file-backed: once only
            self.assertIn("available memory 2048 MB", low(free=2.0, speculative=2.0, file_backed=2.0))
            # cache alone does not hide a full machine: 4 GB may be dirty or code in use
            self.assertIn("available memory", low(file_backed=4.0))
            self.assertIn("unwired headroom", low(free=9.0, wired=23.0))

    def test_share_of_the_file_cache(self):
        """The default is the old count; another share is taken by all who count; what is no share leaves the default and is said."""
        ask = "import runkit_mem as m; print(m.ready_pages(10, 5, 1000, 200), m.clean_pages(1000, 300, 200))"
        def run(**env):
            p = subprocess.run([PY, "-c", ask], capture_output=True, text=True, env=dict(BASE, PYTHONPATH=os.path.join(ROOT, "lib"), MPK_RUNKIT_HOME=path("share-home"), **env))
            return p.stdout.split(), p.stderr
        self.assertEqual(run()[0], ["415", "250"])
        self.assertEqual(run(MPK_RUNKIT_MEMGUARD_CLEAN_SHARE="1.0")[0], ["815", "500"])
        self.assertEqual(run(MPK_RUNKIT_MEMGUARD_CLEAN_SHARE="0")[0], ["15", "0"])
        for bad in ("1.5", "-1", "all", "nan"):
            out, err = run(MPK_RUNKIT_MEMGUARD_CLEAN_SHARE=bad)
            self.assertEqual(out, ["415", "250"], bad)
            self.assertIn("clean_share", err, bad)
        conf = write("share.toml", "[memguard]\nclean_share = 1.0\n")
        self.assertEqual(run(MPK_RUNKIT_CONFIG=conf)[0], ["815", "500"], "from the file, as the queue and memwatch read it")
        # The queue's own share: the guards' count (first figure) stays, the queue's (second) follows it; one job may ask for more.
        both = write("both.toml", "[memguard]\nclean_share = 1.0\nadmit_clean_share = 0.5\n")
        self.assertEqual(run(MPK_RUNKIT_CONFIG=both)[0], ["815", "250"])
        self.assertEqual(run(MPK_RUNKIT_CONFIG=both, MPK_RUNKIT_MEMGUARD_ADMIT_CLEAN_SHARE="1.0")[0], ["815", "500"])
        out, err = run(MPK_RUNKIT_CONFIG=conf, MPK_RUNKIT_MEMGUARD_ADMIT_CLEAN_SHARE="2")
        self.assertEqual(out, ["815", "500"], "no share: the guards' own")
        self.assertIn("admit_clean_share", err)

    def test_ready_memory_on_this_mac(self):
        if sys.platform != "darwin":
            self.skipTest("macOS only")
        import runkit_mem as m
        slow, fast = m.snapshot(gpu=False), m.snapshot_fast()
        self.assertLess(abs(slow["ready"] - fast["ready"]), 1 << 30)
        self.assertGreater(slow["ready"], 0)
        self.assertLessEqual(slow["ready"], slow["memsize"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
