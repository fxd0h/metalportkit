#!/usr/bin/env python3
"""Attacks on the promises of the guards: each test makes the real fault (real processes, files, locks, signals) that the guard exists for.

A guard that passed a gentle test was believed, and did not stop the hard fault. So the faults here are the ones beside the tested case: the
watcher killed, a job that leaves its group, a clock set back, a figure that cannot be read. Everything is small (sleeping processes); memory
is never really filled."""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import warnings

HERE = os.path.dirname(os.path.realpath(__file__))
B = os.path.join(HERE, "..", "bin")
sys.path[:0] = [os.path.join(HERE, "..", "lib"), os.path.join(HERE, "..", "..", "lib")]
warnings.simplefilter("ignore", ResourceWarning)
MAC = sys.platform == "darwin"

# A command whose child leaves the process group and does not listen to SIGTERM. argv[1]: file for the child's pid.
STUBBORN = """import os, signal, subprocess, sys, time
c = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(90)'],
                     start_new_session=%s, stdout=subprocess.PIPE)
c.stdout.readline()
open(sys.argv[1] + '.tmp', 'w').write(str(c.pid)); os.rename(sys.argv[1] + '.tmp', sys.argv[1])
time.sleep(90)
"""
# Loaded by every Python of the attacked tool: the wall clock falls back an hour once the file exists.
CLOCK = """import os, time
_t = time.time
time.time = lambda: _t() - (3600 if os.path.exists(os.environ['MPK_RUNKIT_TEST_CLOCK']) else 0)
"""


def alive(pid):
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(st) and not st.startswith("Z")


class Base(unittest.TestCase):
    def setUp(self):
        root = os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(HERE, "..", "scratch")
        os.makedirs(root, exist_ok=True)
        self.d = os.path.realpath(tempfile.mkdtemp(prefix="attack-", dir=root))
        self.env = dict(os.environ, MPK_RUNKIT_HOME=self.d + "/home", MPK_HOME=self.d + "/mpk", MPK_RUNKIT_HEAVY_GRACE="1", MPK_RUNKIT_GPULOG="0",
                        MPK_RUNKIT_HEAVY_POLL="0.2", MPK_RUNKIT_JOBS_BESIDE="0")
        for k in ("MPK_RUNKIT_JOB_ID", "MPK_RUNKIT_CONFIG", "MPK_CONFIG"):
            self.env.pop(k, None)
        os.makedirs(self.d + "/home")
        self.left = []
        self.addCleanup(self.clean)

    def clean(self):
        for p in self.left:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        shutil.rmtree(self.d, ignore_errors=True)

    def start(self, tool, *argv, **env):
        p = subprocess.Popen([os.path.join(B, tool)] + [str(a) for a in argv], env=dict(self.env, **env), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
        self.left.append(p.pid)
        return p

    def run_(self, tool, *argv, **env):
        r = subprocess.run([os.path.join(B, tool)] + [str(a) for a in argv], env=dict(self.env, **env), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def pid_in(self, path, limit=20):
        self.until("a pid in " + path, lambda: os.path.exists(path), limit)
        self.left.append(int(open(path).read()))
        return self.left[-1]

    def until(self, what, cond, limit=12):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if cond():
                return
            time.sleep(0.1)
        self.fail("not within %d s: %s" % (limit, what))

    def stubborn(self, own_session):
        return [sys.executable, "-c", STUBBORN % own_session, self.d + "/child"]

    def file(self, name, text):
        p = os.path.join(self.d, name)
        with open(p, "w") as f:
            f.write(text)
        return p

    def clock(self):
        """-> settings under which the wall clock of a tool falls back an hour when self.back() is called."""
        os.makedirs(self.d + "/site", exist_ok=True)
        self.file("site/sitecustomize.py", CLOCK)
        return dict(PYTHONPATH=self.d + "/site", MPK_RUNKIT_TEST_CLOCK=self.d + "/back")

    def back(self):
        self.file("back", "")


SLEEPER = [sys.executable, "-c", "import os, sys, time; open(sys.argv[1] + '.t', 'w').write(str(os.getpid())); os.rename(sys.argv[1] + '.t', sys.argv[1]); time.sleep(90)"]


class Guard(Base):
    def limit(self, own_session):
        p = self.start("runkit-guard", "--no-profile", "--max-s", 2, "--grace", 1, "--", *self.stubborn(own_session))
        child = self.pid_in(self.d + "/child")
        self.assertEqual(p.wait(20), 97)
        self.until("the child that ignores SIGTERM is gone", lambda: not alive(child), 5)

    def test_time_limit_ends_a_child_that_ignores_sigterm(self):
        self.limit(False)

    def test_time_limit_ends_a_child_in_a_session_of_its_own(self):
        self.limit(True)

    def ended_with_the_guard(self, sig):
        p = self.start("runkit-guard", "--no-profile", "--max-s", 60, "--", *SLEEPER, self.d + "/job")
        job = self.pid_in(self.d + "/job")
        time.sleep(0.5)
        os.kill(p.pid, sig)
        self.until("the command is gone with its guard", lambda: not alive(job))

    def test_a_killed_guard_leaves_no_command_unwatched(self):
        self.ended_with_the_guard(signal.SIGKILL)

    def test_a_terminated_guard_ends_its_command(self):
        self.ended_with_the_guard(signal.SIGTERM)

    def test_time_limit_holds_when_the_clock_goes_back(self):
        env = self.clock()
        p = self.start("runkit-guard", "--no-profile", "--max-s", 3, "--", *SLEEPER, self.d + "/job", **env)
        self.pid_in(self.d + "/job")
        self.back()
        self.assertEqual(p.wait(15), 97)

    def test_a_memory_limit_that_cannot_be_read_is_refused(self):
        os.makedirs(self.d + "/bin")
        for t in ("memory_pressure", "sysctl"):
            self.file("bin/" + t, "#!/bin/sh\nexit 1\n")
            os.chmod(self.d + "/bin/" + t, 0o755)
        for opt in (("--min-free", 5), ("--swap-grow-mb", 100)):
            rc, out = self.run_("runkit-guard", "--no-profile", *opt, "--", "sleep", "6", PATH=self.d + "/bin:" + os.environ["PATH"])
            self.assertEqual((opt[0], rc), (opt[0], 78), out)

    def test_swap_told_in_another_unit(self):
        os.makedirs(self.d + "/bin")
        self.file("bin/sysctl", "#!/bin/sh\nif [ -e '%s/grown' ]; then echo 'total = 8.00G  used = 3.00G  free = 5.00G'; else echo 'total = 8.00G  used = 0.00G  free = 8.00G'; fi\n" % self.d)
        os.chmod(self.d + "/bin/sysctl", 0o755)
        p = self.start("runkit-guard", "--no-profile", "--swap-grow-mb", 100, "--", *SLEEPER, self.d + "/job", PATH=self.d + "/bin:" + os.environ["PATH"])
        self.pid_in(self.d + "/job")
        time.sleep(1.5)
        self.file("grown", "")
        self.assertEqual(p.wait(15), 97)


class Timeout(Base):
    def test_a_child_in_a_session_of_its_own_that_ignores_sigterm(self):
        p = self.start("runkit-lock", "timeout", 2, "--", *self.stubborn(True))
        child = self.pid_in(self.d + "/child")
        self.assertEqual(p.wait(20), 124)
        self.until("the child is gone", lambda: not alive(child), 5)

    def test_a_killed_timeout_leaves_no_command_without_a_limit(self):
        p = self.start("runkit-lock", "timeout", 60, "--", *SLEEPER, self.d + "/job")
        job = self.pid_in(self.d + "/job")
        time.sleep(0.3)
        os.kill(p.pid, signal.SIGKILL)
        self.until("the command is gone with its limit", lambda: not alive(job))

    def test_a_lock_whose_longest_hold_is_over_when_the_clock_goes_back(self):
        env = self.clock()
        p = self.start("runkit-lock", "run", "--lock", self.d + "/a.lock", "--max-hold-min", "0.1", "--", *SLEEPER, self.d + "/job", **env)
        self.pid_in(self.d + "/job")
        self.back()
        self.assertEqual(p.wait(30), 124)


class Jobs(Base):
    def test_cap_ends_a_child_in_a_session_of_its_own_that_ignores_sigterm(self):
        p = self.start("runkit", "run", "--timeout", 2, "--", *self.stubborn(True))
        child = self.pid_in(self.d + "/child", 40)
        self.assertEqual(p.wait(30), 124)
        self.until("the child is gone", lambda: not alive(child), 5)

    def test_cap_holds_when_the_clock_goes_back(self):
        env = self.clock()
        p = self.start("runkit", "run", "--timeout", 3, "--", *SLEEPER, self.d + "/job", **env)
        self.pid_in(self.d + "/job", 40)
        self.back()
        self.assertEqual(p.wait(20), 124)

    def orphan(self, *opt, **env):
        p = self.start("runkit", "run", *opt, "--", *SLEEPER, self.d + "/job", **env)
        job = self.pid_in(self.d + "/job", 40)
        time.sleep(0.5)
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        time.sleep(1.5)
        self.assertTrue(alive(job), "an orphan goes on until a limit fires")
        return job

    def test_the_cap_holds_after_the_supervisor_was_killed(self):
        job = self.orphan("--timeout", 6)
        self.until("the job is gone at its cap", lambda: not alive(job))

    def test_the_memory_floor_holds_after_the_supervisor_was_killed(self):
        good = "memsize_mb=24576 wired_mb=4000 avail_mb=12000 gpu_limit_mb=16384 gpu_inuse_mb=0"
        job = self.orphan("--timeout", 60, MPK_RUNKIT_MEM_FAKE_FILE=self.file("mem", good))
        self.file("mem", good.replace("wired_mb=4000", "wired_mb=23900"))
        self.until("the job is gone at the floor", lambda: not alive(job))


if __name__ == "__main__":
    unittest.main(verbosity=2)
