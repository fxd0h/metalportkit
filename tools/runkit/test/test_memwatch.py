#!/usr/bin/env python3
"""Tests of `runkit memwatch`. Memory is never filled: the watcher reads fake figures (MPK_RUNKIT_MEM_FAKE_FILE), and the
jobs are real processes of a few tens of MB started WITHOUT runkit.

Safety: every watcher that can reach the floor here runs behind RUNNER, which lets it see only this test's own
processes. A fault seeded into the ownership test therefore cannot stop a real program of the machine."""
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
LIB = os.path.join(ROOT, "lib")
RUNKIT = os.path.join(ROOT, "bin", "runkit")
TEST = os.path.realpath(os.path.join(os.environ.get("MPK_TEST_DIR") or os.path.join(ROOT, "..", "..", "target", "mpk-test"),
                                     "memwatch-%d" % os.getpid()))
sys.path.insert(0, LIB)
import runkit_memwatch as W  # noqa: E402

OK = "memsize_mb=24576 wired_mb=4000 avail_mb=12000 ncpu=15"
HIGH = "memsize_mb=24576 wired_mb=21000 avail_mb=3000 ncpu=15"      # under the high mark, above the floor
FLOOR = "memsize_mb=24576 wired_mb=23040 avail_mb=900 ncpu=15"

RUNNER = """import os, sys
sys.path.insert(0, %r)
import runkit_memwatch as W
import runkit_mem as mem
real = W.processes
W.processes = lambda: [p for p in real() if str(p.pid) in open(os.environ["MPK_TEST_MW_ALLOWED"]).read().split()]
exec(os.environ.get("MPK_TEST_MW_FAULT", ""))
sys.exit(W.main(["run"]))
""" % LIB

JOB = """import signal, sys, time
if len(sys.argv) > 2:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
b = bytearray(int(sys.argv[1]) << 20)
b[::4096] = b"x" * len(range(0, len(b), 4096))
print("ready", flush=True)
time.sleep(600)
"""

PROG = """#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
int main(int c, char **v) {
    size_t n = (size_t)atoi(v[1]) << 20; char *b = malloc(n); memset(b, 1, n);
    puts("ready"); fflush(stdout); sleep(600); return b[n - 1];
}
"""


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        f.write(text)
    os.replace(path + ".tmp", path)
    return path


def read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


class Base(unittest.TestCase):
    def setUp(self):
        self.d = os.path.join(TEST, self._testMethodName)
        self.ours, self.other = os.path.join(self.d, "ours"), os.path.join(self.d, "elsewhere")
        self.home = os.path.join(self.d, "home")
        for p in (self.ours, self.other, self.home):
            os.makedirs(p, exist_ok=True)
        self.mem = write(os.path.join(self.d, "mem"), OK)
        self.allowed = write(os.path.join(self.d, "allowed"), "")
        self.job = write(os.path.join(self.d, "job.py"), JOB)
        self.env = dict(os.environ, MPK_RUNKIT_HOME=self.home, MPK_HOME=self.home, MPK_RUNKIT_MEM_FAKE_FILE=self.mem,
                        MPK_RUNKIT_MEMWATCH_ROOTS=self.ours, MPK_RUNKIT_MEMWATCH_MIN_MB="0",
                        MPK_RUNKIT_MEMWATCH_GRACE_S="0.5", MPK_TEST_MW_ALLOWED=self.allowed)
        self.env.pop("MPK_RUNKIT_CONFIG", None)
        self.env.pop("MPK_CONFIG", None)
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
            if p.stdout:
                p.stdout.close()

    def until(self, what, cond, limit=60):
        end = time.time() + limit
        while time.time() < end:
            if cond():
                return
            time.sleep(0.05)
        self.fail("%s: not within %d s\n%s" % (what, limit, self.log()))

    def log(self):
        return read(os.path.join(self.home, "memwatch", "watch.log"))

    def alerts(self):
        return read(os.path.join(self.home, "memwatch", "alerts.log"))

    def spawn(self, argv, cwd):
        """A job started by hand, not through runkit; returns once it holds its memory."""
        p = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, universal_newlines=True)
        self.procs.append(p)
        self.assertEqual(p.stdout.readline().strip(), "ready")
        with open(self.allowed, "a") as f:
            f.write("%d\n" % p.pid)
        return p

    def python_job(self, mb, cwd, *extra):
        return self.spawn([sys.executable, self.job, str(mb)] + list(extra), cwd)

    def watcher(self, **env):
        p = subprocess.Popen([sys.executable, "-c", RUNNER], env=dict(self.env, **env), stdout=subprocess.DEVNULL, cwd=self.d)
        self.procs.append(p)
        self.until("watcher start", lambda: "START pid %d" % p.pid in self.log())
        return p

    def runkit(self, *argv, **env):
        return subprocess.run([sys.executable, RUNKIT] + list(argv), env=dict(self.env, **env), capture_output=True,
                              text=True, timeout=120)


class Floor(Base):
    def scenario(self, **fault):
        """Three jobs, the foreign one the biggest; then the floor. The assertions every seeded fault must break."""
        big = self.python_job(60, self.ours)                       # ours by its working directory
        prog = os.path.join(self.ours, "prog")
        write(prog + ".c", PROG)
        subprocess.run(["cc", "-o", prog, prog + ".c"], check=True)
        small = self.spawn([prog, "30"], self.other)               # ours by its executable
        foreign = self.python_job(150, self.other)
        self.watcher(**fault)
        write(self.mem, FLOOR)
        self.until("both jobs of ours stopped", lambda: big.poll() is not None and small.poll() is not None, 30)
        self.until("alert with nothing left of ours", lambda: "nothing of ours to stop" in self.alerts(), 30)
        self.assertIsNone(foreign.poll(), "the foreign process was stopped")
        stops = [x for x in self.log().splitlines() if " STOPPED pid " in x]
        self.assertEqual([int(x.split(" pid ")[1].split()[0]) for x in stops], [big.pid, small.pid], self.log())
        self.assertIn("floor_to_stop_ms=", stops[0])
        self.assertIn("NOT ours and is left alone: pid %d " % foreign.pid, self.alerts())

    def test_stops_ours_biggest_first_and_never_the_foreign_one(self):
        self.scenario()

    def test_seeded_everything_is_ours_is_caught(self):
        with self.assertRaisesRegex(AssertionError, "the foreign process was stopped"):
            self.scenario(MPK_TEST_MW_FAULT="W.is_ours = lambda p, roots, uid: True")

    def test_seeded_floor_never_seen_is_caught(self):
        self.until = lambda what, cond, limit=60, real=self.until: real(what, cond, min(limit, 8))
        with self.assertRaisesRegex(AssertionError, "both jobs of ours stopped"):
            self.scenario(MPK_TEST_MW_FAULT="mem.runtime_low = lambda s, st=None: ''")

    def test_a_job_that_ignores_sigterm_is_killed_after_the_grace(self):
        job = self.python_job(30, self.ours, "ignore-term")
        self.watcher()
        write(self.mem, FLOOR)
        self.until("job killed", lambda: job.poll() is not None, 30)
        self.assertEqual(job.returncode, -signal.SIGKILL)
        self.until("logged", lambda: "by SIGKILL" in self.log())

    def test_many_small_ones_are_stopped_as_one_big_one_is(self):
        jobs = [self.python_job(30, self.ours) for _ in range(6)]
        self.watcher(MPK_RUNKIT_MEMWATCH_MIN_MB="120")
        write(self.mem, FLOOR)
        self.until("all small jobs stopped", lambda: all(j.poll() is not None for j in jobs), 30)
        self.assertIn("6 of them are stopped together", self.alerts())

    def test_it_stops_also_when_nothing_can_be_written(self):
        """A full disk, a folder that lost its rights: words are lost, the guard is not."""
        job = self.python_job(30, self.ours)
        self.watcher()
        d = os.path.join(self.home, "memwatch")
        for f in ("watch.log", "alerts.log"):
            if os.path.exists(os.path.join(d, f)):
                os.remove(os.path.join(d, f))
            os.makedirs(os.path.join(d, f))
        os.chmod(d, 0o555)
        self.addCleanup(os.chmod, d, 0o755)
        write(self.mem, FLOOR)
        self.until("job stopped", lambda: job.poll() is not None, 15)

    def test_small_ones_that_are_small_together_too_are_left(self):
        job = self.python_job(30, self.ours)
        self.watcher(MPK_RUNKIT_MEMWATCH_MIN_MB="500")
        write(self.mem, FLOOR)
        self.until("alert", lambda: "nothing of ours to stop" in self.alerts(), 30)
        self.assertIsNone(job.poll())

    def test_without_roots_it_only_alerts(self):
        job = self.python_job(30, self.ours)
        self.watcher(MPK_RUNKIT_MEMWATCH_ROOTS="")
        write(self.mem, FLOOR)
        self.until("alert", lambda: "no roots configured" in self.alerts(), 30)
        time.sleep(1.0)
        self.assertIsNone(job.poll())
        self.assertIn("left alone: pid %d " % job.pid, self.alerts())

    def test_high_mark_is_published_and_stops_nothing(self):
        job = self.python_job(30, self.ours)
        self.watcher()
        state = lambda: (W.json.loads(read(os.path.join(self.home, "memwatch", "state.json")) or "{}")).get("level")
        self.until("ok", lambda: state() == "ok", 30)
        write(self.mem, HIGH)
        self.until("high", lambda: state() == "high", 30)
        time.sleep(1.0)
        self.assertIsNone(job.poll())
        write(self.mem, OK)
        self.until("ok again", lambda: state() == "ok", 30)


class Lifecycle(Base):
    def test_one_per_machine_status_death_and_doctor(self):
        r = self.runkit("memwatch", "status")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        r = self.runkit("memwatch", "start")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        try:
            r = self.runkit("memwatch", "--status")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("level=ok", r.stdout)
            r = self.runkit("memwatch", "run")
            self.assertEqual(r.returncode, 75, r.stdout + r.stderr)
            self.assertIn("ok   memwatch: watcher running", self.runkit("doctor").stdout)
            pid = W.json.loads(read(os.path.join(self.home, "memwatch", "state.json")))["pid"]
            os.kill(pid, signal.SIGKILL)
            self.until("dead", lambda: self.runkit("memwatch", "status").returncode == 1, 30)
            self.assertIn("DIED", self.runkit("doctor").stdout)
            self.assertEqual(self.runkit("memwatch", "start").returncode, 0)
            self.assertEqual(self.runkit("memwatch", "stop").returncode, 0)
            r = self.runkit("memwatch", "status")
            self.assertEqual(r.returncode, 1)
            self.assertIn("no watcher is running", r.stdout)
        finally:
            self.runkit("memwatch", "stop")

    def test_doctor_warns_about_wired_work_without_a_watcher(self):
        self.assertIn("ok   memwatch: no watcher is running (no wired-heavy work now)", self.runkit("doctor").stdout)
        write(self.mem, HIGH)
        out = self.runkit("doctor").stdout
        self.assertIn("WARN memwatch: no watcher is running, and this machine has wired-heavy work (wired 21000 MB", out)


    def test_status_json_and_new_jobs_wait_at_the_high_mark(self):
        r = self.runkit("memwatch", "status", "--json")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertFalse(W.json.loads(r.stdout)["running"])
        write(self.mem, HIGH)
        watcher = self.watcher()
        state = os.path.join(self.home, "memwatch", "state.json")
        self.until("high", lambda: '"level": "high"' in read(state), 30)
        x = W.json.loads(self.runkit("memwatch", "status", "--json").stdout)
        self.assertEqual((x["running"], x["level"], x["pid"]), (True, "high", watcher.pid))
        mark = os.path.join(self.d, "ran")
        env = {"MPK_RUNKIT_HEAVY_POLL": "0.2", "MPK_RUNKIT_HEAVY_LOCK": os.path.join(self.d, "heavy.lock")}
        r = self.runkit("start", "--", "touch", mark, **env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("state=queued", r.stdout)
        self.assertIn("memory watcher reports level=high", r.stdout)
        time.sleep(1.0)
        self.assertFalse(os.path.exists(mark))
        write(self.mem, OK)
        self.until("the job ran", lambda: os.path.exists(mark), 60)


class Choice(unittest.TestCase):
    """Which process may be stopped: pure, with made-up processes."""

    ST = {"roots": ["/work/ours"], "min_mb": 256}

    def proc(self, pid, exe, cwd, mb, uid=501):
        return W.Proc(pid, uid, 1, exe, cwd, mb << 20, 0)

    def test_the_users_own_programs_are_safe(self):
        safe = [self.proc(10, "/Applications/Editor.app/Contents/MacOS/Editor", "/work/ours", 9000),
                self.proc(11, "/System/Applications/Utilities/Term.app/Contents/MacOS/Term", "/work/ours/sub", 8000),
                self.proc(12, "/opt/x/bin/tool", "/work/ours-not", 7000),          # a name prefix is not a path prefix
                self.proc(13, "/work/ours/gpu-test", "/", 6000, uid=0),            # another user's
                self.proc(14, "/work/ours/shell", "/work/ours", 5),                # too small to matter
                self.proc(15, "/work/ours/watcher", "/work/ours", 5000)]           # protected pid
        v, biggest = W.choose(safe, self.ST, 501, {15})
        self.assertIsNone(v, v and v.exe)
        self.assertEqual(biggest.pid, 10)
        job = self.proc(20, "/Applications/Xcode.app/Contents/Developer/usr/bin/python3", "/work/ours", 500)
        self.assertEqual(W.choose(safe + [job], self.ST, 501, {15})[0].pid, 20)   # a tool inside an IDE is not the IDE

    def test_shells_agents_and_named_programs_are_never_chosen(self):
        root = self.ST["roots"][0]
        kept = [self.proc(30, "/bin/zsh", root, 900), self.proc(31, "/opt/agent/share/claude/versions/2.1", root, 4000),
                self.proc(32, root + "/build/game", root, 9000)]
        job = self.proc(33, "/usr/local/bin/python3", root, 500)
        st = dict(self.ST, never=list(W.NEVER) + ["*/game"])
        self.assertEqual(W.choose(kept + [job], st, 501, set())[0].pid, 33)
        self.assertIsNone(W.choose(kept, st, 501, set())[0])
        self.assertEqual(W.choose(kept, dict(self.ST, never=[]), 501, set())[0].pid, 32)     # the control

    def test_seeded_applications_by_cwd_is_caught(self):
        app = self.proc(10, "/Applications/Editor.app/Contents/MacOS/Editor", "/work/ours", 9000)
        real, W.NOT_BY_CWD = W.NOT_BY_CWD, ("/nowhere/",)
        try:
            self.assertEqual(W.choose([app], self.ST, 501, set())[0].pid, 10)     # the guard above is what protects it
        finally:
            W.NOT_BY_CWD = real

    def test_a_root_that_holds_the_home_is_refused(self):
        home = os.path.expanduser("~")
        os.environ["MPK_RUNKIT_MEMWATCH_ROOTS"] = ":".join(["/", home, os.path.dirname(home), "/work/ours"])
        try:
            st = W.settings()
        finally:
            del os.environ["MPK_RUNKIT_MEMWATCH_ROOTS"]
        self.assertEqual((st["roots"], len(st["refused_roots"])), (["/work/ours"], 3))


if __name__ == "__main__":
    if sys.platform != "darwin" or not shutil.which("cc"):
        print("memwatch tests need macOS and a C compiler")
        sys.exit(4)
    os.makedirs(TEST, exist_ok=True)
    unittest.main(verbosity=1)
