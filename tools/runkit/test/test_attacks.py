#!/usr/bin/env python3
"""Attacks on the promises of the guards: each test makes the real fault (real processes, files, locks, signals) that the guard exists for.

A guard that passed a gentle test was believed for a week, and did not stop the hard fault. So every guard that can refuse or stop has a row in
tools/runkit/guards.tsv, and `runkit-guards check` (in CI) wants a proof for it. The attacks here are the ones beside the tested case: the watcher
killed, the job that leaves its group, a clock set back, a figure that cannot be read, many small ones in place of one big one.
Everything is small (sleeping processes); memory is never really filled here."""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
import warnings

import looks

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


def text(path):
    with open(path) as f:
        return f.read()


def alive(pid):
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(st) and not st.startswith("Z")


class Base(unittest.TestCase):
    def setUp(self):
        root = os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(HERE, "..", "scratch")
        os.makedirs(root, exist_ok=True)
        self.d = os.path.realpath(tempfile.mkdtemp(prefix="attack-", dir=root))
        self.env = dict(os.environ, MPK_RUNKIT_HOME=self.d + "/home", MPK_HOME=self.d + "/mpk", MPK_RUNKIT_HEAVY_GRACE="1", MPK_RUNKIT_GPULOG="0",
                        MPK_RUNKIT_HEAVY_POLL="0.2", MPK_RUNKIT_JOBS_BESIDE="0", MPK_RUNKIT_LOOKS="1")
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

    def looked(self):
        """The one job of this test has looked twice more: what it has not done by now it decided not to do."""
        home = self.env["MPK_RUNKIT_HOME"]
        looks.until(lambda: looks.records(home), "a job record")
        looks.looked(home, *looks.records(home))

    def none_left(self, mark):
        """The pids that carry this text, once there is none."""
        look = lambda: subprocess.run(["pgrep", "-f", mark], capture_output=True, text=True).stdout.split()
        try:
            looks.until(lambda: not look(), "no process of " + mark, 60)
        except AssertionError:
            pass
        return [int(x) for x in look()]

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
        self.assertEqual(p.wait(looks.NEVER), 97)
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
        self.assertEqual(p.wait(looks.NEVER), 97)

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
        self.file("bin/sysctl", "#!/bin/sh\necho x >> '%s/asked'\nif [ -e '%s/grown' ]; then echo 'total = 8.00G  used = 3.00G  free = 5.00G'; else echo 'total = 8.00G  used = 0.00G  free = 8.00G'; fi\n" % (self.d, self.d))
        os.chmod(self.d + "/bin/sysctl", 0o755)
        p = self.start("runkit-guard", "--no-profile", "--swap-grow-mb", 100, "--", *SLEEPER, self.d + "/job", PATH=self.d + "/bin:" + os.environ["PATH"])
        self.pid_in(self.d + "/job")
        looks.until(lambda: os.path.exists(self.d + "/asked") and os.path.getsize(self.d + "/asked") >= 4, "two readings of the swap", 60)
        self.file("grown", "")
        self.assertEqual(p.wait(looks.NEVER), 97)


class Start(Base):
    """The moment between the start of the command and the guard that holds it."""
    TOOLS = (("runkit-guard", "--no-profile", "--max-s", "60"), ("runkit-lock", "timeout", "60"), ("runkit", "run", "--timeout", "60"))

    def fault(self, after):
        os.makedirs(self.d + "/site", exist_ok=True)
        self.file("site/sitecustomize.py", "import os, signal, subprocess\n_i = subprocess.Popen.__init__\ndef init(self, a, *r, **k):\n    _i(self, a, *r, **k)\n" + after + "\nsubprocess.Popen.__init__ = init\n")
        return dict(PYTHONPATH=self.d + "/site")

    def attack(self, env):
        for n, t in enumerate(self.TOOLS):
            with self.subTest(tool=t[0]):
                f = "%s/job%d" % (self.d, n)
                p = self.start(*t, "--", *SLEEPER, f, **env)
                self.assertNotEqual(p.wait(looks.NEVER), 0)
                left = self.none_left(f)
                self.left += left
                self.assertEqual(left, [], "the command runs on with no guard")

    def test_a_leash_whose_shell_is_dead(self):
        self.attack(self.fault("    if isinstance(a, list) and a[:2] == ['/bin/sh', '-c'] and 'trap' in a[2]:\n        self.kill(); self.wait()"))

    def test_a_signal_that_comes_with_the_start(self):
        self.attack(self.fault("    if isinstance(a, list) and '/job' in str(a[-1]) and 'import os, sys' in str(a):\n        os.kill(os.getpid(), signal.SIGTERM)"))


class Timeout(Base):
    def test_a_child_in_a_session_of_its_own_that_ignores_sigterm(self):
        p = self.start("runkit-lock", "timeout", 2, "--", *self.stubborn(True))
        child = self.pid_in(self.d + "/child")
        self.assertEqual(p.wait(looks.NEVER), 124)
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
        self.assertEqual(p.wait(looks.NEVER), 124)


class Jobs(Base):
    def test_cap_ends_a_child_in_a_session_of_its_own_that_ignores_sigterm(self):
        p = self.start("runkit", "run", "--timeout", 2, "--", *self.stubborn(True))
        child = self.pid_in(self.d + "/child", 40)
        self.assertEqual(p.wait(looks.NEVER), 124)
        self.until("the child is gone", lambda: not alive(child), 5)

    def test_cap_holds_when_the_clock_goes_back(self):
        env = self.clock()
        p = self.start("runkit", "run", "--timeout", 3, "--", *SLEEPER, self.d + "/job", **env)
        self.pid_in(self.d + "/job", 40)
        self.back()
        self.assertEqual(p.wait(looks.NEVER), 124)

    def orphan(self, *opt, **env):
        p = self.start("runkit", "run", *opt, "--", *SLEEPER, self.d + "/job", **env)
        job = self.pid_in(self.d + "/job", 40)
        self.looked()                   # the supervisor has its job written down
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        self.assertTrue(alive(job), "an orphan goes on until a limit fires")
        return job

    def test_the_cap_holds_after_the_supervisor_was_killed(self):
        t0 = time.monotonic()
        job = self.orphan("--timeout", 20)
        looks.until(lambda: not alive(job), "the job is gone at its cap")
        self.assertGreaterEqual(time.monotonic() - t0, 20, "it went with its supervisor, not at its cap")

    def test_the_memory_floor_holds_after_the_supervisor_was_killed(self):
        good = "memsize_mb=24576 wired_mb=4000 avail_mb=12000 gpu_limit_mb=16384 gpu_inuse_mb=0 ncpu=15"
        job = self.orphan("--timeout", 60, MPK_RUNKIT_MEM_FAKE_FILE=self.file("mem", good))
        self.file("mem", good.replace("wired_mb=4000", "wired_mb=23900"))
        self.until("the job is gone at the floor", lambda: not alive(job))


class YieldTo(Base):
    """A person opens the program: a job of ours waits, or is held still with everything below it.
    Every job says what it needs: one that is not known books a share of the free memory, and on a small Mac the second then waits for the first."""
    TICK = "import os, subprocess, sys, time\nif len(sys.argv) > 2: subprocess.Popen([sys.executable, '-c', open(sys.argv[2]).read(), sys.argv[1]], start_new_session=True)\np = sys.argv[1] + str(len(sys.argv))\nopen(p + '.tmp', 'w').write(str(os.getpid())); os.rename(p + '.tmp', p + '.pid')\nwhile True:\n    open(p, 'a').write('x'); time.sleep(0.1)"

    def setUp(self):
        Base.setUp(self)
        self.env["MPK_RUNKIT_MEM_FAKE"] = "memsize_mb=24576,wired_mb=3072,avail_mb=15360,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=5000,ncpu=15"
        self.name = "app" + os.path.basename(self.d)[-6:]         # its own: a program left by another test holds nobody here
        self.app = self.d + "/" + self.name
        os.symlink("/bin/sleep", self.app)            # a copy of a system program is killed by macOS
        self.file("tick.py", self.TICK)

    def open_app(self, seconds=60):
        """As a person opens it: below nobody of ours, also when this suite itself runs as a job."""
        out = subprocess.run(["sh", "-c", '"$0" "$1" > /dev/null 2>&1 & echo $!', self.app, str(seconds)], capture_output=True, text=True).stdout
        self.left.append(int(out))
        looks.until(lambda: self.app in subprocess.run(["ps", "-o", "command=", "-p", out.strip()], capture_output=True, text=True).stdout, "the program is up", 60)
        return types.SimpleNamespace(pid=int(out), kill=lambda: os.kill(int(out), signal.SIGKILL), wait=lambda: self.until("it is gone", lambda: not alive(int(out))))

    def size(self):
        return tuple(os.path.getsize(self.d + "/n" + x) if os.path.exists(self.d + "/n" + x) else 0 for x in "23")

    def tickers(self):
        """The pids of the job and of its child, as they wrote them down."""
        return [int(text(f)) for f in (self.d + "/n2.pid", self.d + "/n3.pid") if os.path.exists(f)]

    def job(self, *opt, **env):
        j = self.start("runkit", "run", "--need-mb", 10, "--yield-to", self.name, *opt, "--", sys.executable, self.d + "/tick.py", self.d + "/n", self.d + "/tick.py", **env)
        self.addCleanup(lambda: subprocess.run(["pkill", "-KILL", "-f", self.d + "/n"]))
        return j

    def still(self):
        def look():                     # both of its processes are stopped, as the kernel says it
            pids = self.tickers()
            st = [subprocess.run(["ps", "-o", "stat=", "-p", str(x)], capture_output=True, text=True).stdout.strip() for x in pids]
            return len(pids) == 2 and all(x.startswith("T") for x in st)
        return look

    def test_the_job_and_all_below_it_stand_still_and_go_on(self):
        self.job()
        self.until("both work", lambda: min(self.size()) > 15)
        app = self.open_app()
        self.until("both stand still", self.still())
        app.kill()
        app.wait()
        a = self.size()
        self.until("both go on", lambda: min(x - y for x, y in zip(self.size(), a)) > 3)

    def test_it_waits_before_its_start(self):
        app = self.open_app()
        self.job()
        self.looked()
        self.assertEqual(self.size(), (0, 0))
        app.kill()
        app.wait()
        self.until("it starts", lambda: min(self.size()) > 0)
        rc, out = self.run_("runkit", "run", "--need-mb", 10, "--wait-max", 50, "--yield-to", self.name, "--", "true")
        self.assertEqual(rc, 0, out)
        self.open_app()
        rc, out = self.run_("runkit", "run", "--need-mb", 10, "--wait-max", 1, "--yield-to", self.name, "--", "true")
        self.assertEqual(rc, 75, out)
        self.assertIn(self.name + " runs", out)
        self.assertEqual(self.run_("runkit", "run", "--need-mb", 10, "--yield-to", self.name + " 9999", "--", "true")[0], 0)         # other arguments
        self.assertEqual(self.run_("runkit", "run", "--need-mb", 10, "--no-yield", "--", "true", MPK_RUNKIT_JOBS_YIELD_TO=self.name)[0], 0)
        self.assertEqual(self.run_("runkit", "run", "--need-mb", 10, "--wait-max", 1, "--", "true", MPK_RUNKIT_JOBS_YIELD_TO=self.name)[0], 75)

    def test_time_held_is_not_the_jobs_and_a_cap_still_ends_it(self):
        j = self.job("--timeout", 20)
        self.until("it works", lambda: min(self.size()) > 0)
        app = self.open_app()
        self.until("it stands still", self.still())
        time.sleep(21)
        self.assertIsNone(j.poll(), "the cap does not run while it is held")
        app.kill()
        app.wait()
        self.assertEqual(j.wait(looks.NEVER), 124)

    def test_a_killed_supervisor_leaves_nothing_held(self):
        j = self.job()
        self.until("it works", lambda: min(self.size()) > 15)
        self.open_app()
        self.until("it stands still", self.still())
        os.kill(j.pid, signal.SIGKILL)
        a = self.size()
        self.until("it goes on", lambda: min(x - y for x, y in zip(self.size(), a)) > 3)

    def test_told_to_end_while_held(self):
        j = self.job()
        self.until("it works", lambda: min(self.size()) > 15)
        self.open_app()
        self.until("it stands still", self.still())
        os.kill(j.pid, signal.SIGTERM)
        self.assertEqual(j.wait(looks.NEVER), 143)
        a = self.size()
        looks.until(lambda: not any(alive(x) for x in self.tickers()), "both are gone", 60)
        a = self.size()
        self.assertEqual(a, self.size())

    def test_a_run_of_ours_holds_nobody(self):
        self.start("runkit", "run", "--class", "cpu", "--need-mb", 10, "--", self.app, 60)
        looks.until(lambda: subprocess.run(["pgrep", "-f", self.app + " 60"], capture_output=True).returncode == 0, "our own run of it is up", 60)
        rc, out = self.run_("runkit", "run", "--wait-max", 50, "--need-mb", 10, "--yield-to", self.name, "--", "true")
        self.assertEqual(rc, 0, out)

    def test_a_job_from_inside_the_batch_does_not_wait_for_it(self):
        env = dict(MPK_RUNKIT_HEAVY_HOLD_FILE=self.d + "/hold")
        self.file("hold", "%d x" % os.getpid())
        self.assertEqual(self.run_("runkit", "run", "--need-mb", 10, "--wait-max", 50, "--", "true", **env)[0], 0)
        self.file("hold", "%d x" % self.open_app().pid)
        self.assertEqual(self.run_("runkit", "run", "--need-mb", 10, "--wait-max", 1, "--", "true", **env)[0], 75)

    def test_a_measurement_held_in_the_middle_is_void(self):
        up, go = self.d + "/up", self.d + "/go"
        j = self.start("runkit", "run", "--class", "timing", "--yield-to", self.name, "--", "sh", "-c", ': > "$0"; while [ ! -e "$1" ]; do sleep 0.1; done', up, go)
        looks.until(lambda: os.path.exists(up), "the timing job runs")
        app = self.open_app()
        looks.until(lambda: any(x.startswith("T") and go in x for x in subprocess.run(["ps", "-axo", "stat=,command="], capture_output=True, text=True).stdout.splitlines()), "it stands still")
        app.kill()
        app.wait()
        self.file("go", "")
        out = j.communicate(timeout=looks.NEVER)[0]
        self.assertEqual(j.returncode, 79, out)
        self.assertIn("VOID", out)


class Pressure(unittest.TestCase):
    """What was recorded on a 24 GB Mac, one row a second: (level, swap, wired, ready, avail in MB)."""
    CALM = [(1, 2983, 3002, 9443, 11931), (1, 2983, 3006, 3065, 10090), (1, 2983, 3007, 1782, 10082), (1, 2983, 3006, 1269, 9715)] + [(1, 2983, 3016, 1433, 9245)] * 8
    DIRTY = [(1, 2983, 3022, 5282, 9216), (1, 2983, 3022, 2259, 6947), (1, 2983, 3023, 1326, 9728), (2, 2983, 3023, 1248, 4720), (4, 4255, 3031, 1246, 3531)]

    def ends(self, rows, **st):
        import runkit_mem as mem
        at = {"i": 0}
        d = mem.Danger(dict(mem.settings(), rt_avail_mb=256, **st), lambda: dict(pressure=rows[at["i"]][0], swap=rows[at["i"]][1] << 20), lambda: float(at["i"]))
        for at["i"], r in enumerate(rows):
            why = d.why(dict(memsize=24576 << 20, wired=r[2] << 20, ready=r[3] << 20, avail=r[4] << 20))
            if why:
                return at["i"], why
        return None, ""

    def test_a_large_calm_program_lives_and_a_dirty_one_ends(self):
        self.assertEqual(self.ends(self.CALM), (None, ""))
        i, why = self.ends(self.DIRTY)
        self.assertEqual(i, 4)
        self.assertRegex(why, "^critical memory pressure.*still to be had: 1246 MB available, 3531 MB with .*pressure critical; swap 4255 MB")
        self.assertIn("unwired headroom", self.ends([(1, 0, 23000, 900, 1000)])[1])

    def test_warning_alone_ends_nothing_and_growing_swap_does(self):
        full = lambda level, step: [(level, 3000 + step * i, 3000, 1300, 5000) for i in range(30)]
        self.assertEqual(self.ends(full(2, 0)), (None, ""), "an hour at warning is no danger while swap stands still")
        self.assertIn("swap grows by 100 MB/s", self.ends(full(2, 100))[1])
        self.assertEqual(self.ends(full(1, 100)), (None, ""))
        self.assertIn("swap grows by 800 MB/s", self.ends(full(1, 800))[1])


@unittest.skipUnless(MAC and os.environ.get("MPK_TEST_REAL_MEMORY") == "1", "takes up to 3 GB for real: MPK_TEST_REAL_MEMORY=1")
class RealMemory(Base):
    """Memory really taken and really read. Only the limit is moved, to 700 MB under what the machine has now, so nothing gets short.

    The program that takes it goes on until it has seen the memory under the limit for a second, by its own reading of vm_stat. So each test knows
    whether the fault was there: with it the guard must act; without it nothing was tried, and that is said and is no pass (`tried`).
    selftest.sh runs these alone: a neighbour that gives memory back lifts the figure over the limit again."""
    HOG = """import ctypes, mmap, os, re, subprocess, sys, time
def ready():
    t = subprocess.run(['vm_stat'], capture_output=True, text=True).stdout
    n = lambda k: int(re.search(re.escape(k) + r':\\s+(\\d+)', t).group(1))
    return (n('Pages free') + n('Pages speculative') + n('Pages purgeable') + (n('File-backed pages') - n('Pages speculative')) // 2) * int(re.search(r'size of (\\d+)', t).group(1)) >> 20
def say(name, text):
    open(sys.argv[1] + name + '.tmp', 'w').write(text); os.rename(sys.argv[1] + name + '.tmp', sys.argv[1] + name)
how, limit, most = sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
time.sleep(1)
step, held, under, end = os.urandom(64 << 20), [], 0, time.monotonic() + 40       # noise: pages of zeros would be compressed, and take nothing
while time.monotonic() < end:
    r = ready()
    under = under + 1 if r < limit else 0
    say('', '%d MB taken, %d MB ready, limit %d MB' % (64 * len(held), r, limit))
    if under == 5 or how == 'wired' and 64 * len(held) >= most:
        say('.there', '%d MB taken, %d MB ready, limit %d MB' % (64 * len(held), r, limit))
        time.sleep(40)
        break
    if r > limit - 150 and 64 * len(held) < most:
        m = mmap.mmap(-1, 64 << 20)
        m[:] = step
        if how == 'wired' and ctypes.CDLL(None, use_errno=True).mlock(ctypes.byref(ctypes.c_char.from_buffer(m)), ctypes.c_size_t(64 << 20)): sys.exit('mlock refused')
        held.append(m)
    else:
        time.sleep(0.2)
"""

    def now(self):
        import runkit_mem as mem
        return mem.snapshot(gpu=False)

    def hog(self, how, limit=0, most=3000):
        return [sys.executable, self.file("hog.py", self.HOG) or self.d + "/hog.py", self.d + "/hog", how, limit, most]

    def limit(self):
        """The limit in MB. A machine that has too little left for the test gets none."""
        have = self.now()["ready"] >> 20
        self.not_tried(have < 1200, "%d MB ready at the start, 1200 are needed" % have)
        return have - 700

    def not_tried(self, when, why):
        if when:
            (self.fail if os.environ.get("MPK_TEST_REQUIRE", "") not in ("", "0") else self.skipTest)("NOT TRIED: " + why)

    def tried(self):
        """Nothing stopped the program: was the memory under the limit at all?"""
        last = lambda x: open(self.d + "/hog" + x).read() if os.path.exists(self.d + "/hog" + x) else ""
        self.not_tried(not last(".there"), "the memory never stayed under the limit; last seen: " + (last("") or "nothing"))
        return "the guard let it pass, under the limit for a second: " + last(".there")

    def test_a_job_that_takes_the_memory_is_ended_at_the_floor(self):
        limit = self.limit()
        lim = dict(MPK_RUNKIT_MEMGUARD_RT_AVAIL_MB=str(limit))
        rc, out = self.run_("runkit", "run", "--need-mb", 100, "--", "sleep", 3, **lim)
        self.assertEqual(rc, 0, "the limit alone stops nothing: " + out)
        p = self.start("runkit", "run", "--need-mb", 100, "--", *self.hog("dirty", limit), **lim)
        out = p.communicate(timeout=120)[0]
        self.assertEqual(p.returncode, 76, out if p.returncode == 76 else self.tried() + "\n" + out)
        self.assertIn("available memory", out)

    def test_the_watcher_ends_a_process_that_no_job_started(self):
        limit = self.limit()
        small = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(200)", self.d], cwd=self.d)
        self.left.append(small.pid)
        self.addCleanup(lambda: small.poll() is None and (small.kill(), small.wait()))
        self.start("runkit", "memwatch", "run", MPK_RUNKIT_MEMGUARD_RT_AVAIL_MB=str(limit), MPK_RUNKIT_MEMWATCH_ROOTS=self.d)
        p = subprocess.Popen([str(x) for x in self.hog("dirty", limit)], cwd=self.d)
        self.left.append(p.pid)
        self.addCleanup(lambda: p.poll() is None and (p.kill(), p.wait()))
        p.wait(120)
        self.assertLess(p.returncode, 0, "" if p.returncode < 0 else self.tried())
        self.assertIsNone(small.poll(), "the small one goes on")

    def test_no_start_when_the_memory_is_taken(self):
        """The limit stays, only the memory changes: taken = refused, given back = it starts."""
        before = self.now()["wired"]
        p = subprocess.Popen([str(x) for x in self.hog("wired", 0, 1500)])
        self.left.append(p.pid)
        self.addCleanup(lambda: p.poll() is None and (p.kill(), p.wait()))
        self.until("the memory is wired", lambda: os.path.exists(self.d + "/hog.there") or p.poll() is not None, 40)
        self.assertIsNone(p.poll(), "the memory could not be wired")
        self.until("macOS tells it", lambda: self.now()["wired"] - before > 1400 << 20)      # seen: for about a second it told the figure from before
        s = self.now()
        env = dict(MPK_RUNKIT_MEMGUARD_MARGIN_GB=str((((s["memsize"] - s["wired"]) >> 20) + 600) / 1024.0), MPK_RUNKIT_MEMGUARD_MARGIN_PCT="0")
        rc, out = self.run_("runkit-memfit", "--need-mb", 100, "--", "touch", self.d + "/ran", **env)
        self.assertNotEqual(rc, 0, out)
        self.assertIn("REFUSE", out)
        self.assertFalse(os.path.exists(self.d + "/ran"))
        p.kill()
        p.wait()
        self.until("it fits again", lambda: self.run_("runkit-memfit", "--need-mb", 100, "--", "touch", self.d + "/ran", **env)[0] == 0)
        self.assertTrue(os.path.exists(self.d + "/ran"))


class Remote(Base):
    def test_a_host_that_takes_the_connection_and_never_answers(self):
        import socket
        s = socket.socket()
        self.addCleanup(s.close)
        s.bind(("127.0.0.1", 0))
        s.listen(5)
        t = time.time()
        rc, out = self.run_("runkit-ssh", "--timeout", 3, "-o", "ConnectTimeout=50", "-p", s.getsockname()[1], "127.0.0.1", "true")
        self.assertEqual(rc, 124, out)
        self.assertLess(time.time() - t, 15)


@unittest.skipUnless(MAC, "lockf")
class SharedBuild(Base):
    def test_a_build_killed_while_it_holds_the_lock(self):
        git = lambda *a: subprocess.run(["git", "-C", self.d + "/src"] + list(a), check=True, capture_output=True)
        os.makedirs(self.d + "/src")
        self.file("src/x", "one")
        git("init", "-q")
        git("add", "x")
        git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x")
        opt = ["--src", self.d + "/src", "--root", self.d + "/root", "--ref", "HEAD"]
        p = self.start("runkit-sharedbuild", *opt, "--", *SLEEPER, self.d + "/job")
        job = self.pid_in(self.d + "/job", 20)
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        self.assertTrue(alive(job), "only the wrapper was killed: the build goes on")
        rc, out = self.run_("runkit-sharedbuild", *opt, "--wait-s", 1, "--", "true")
        self.assertEqual(rc, 75, "no second build in the folder of one that runs: " + out)
        os.kill(job, signal.SIGKILL)
        rc, out = self.run_("runkit-sharedbuild", *opt, "--wait-s", 10, "--", "cat", "x")
        self.assertEqual(rc, 0, "the lock went with the build: " + out)


class Stall(Base):
    def job(self, ignore):
        os.makedirs(self.d + "/out")
        self.file("out/log", "x")
        code = "import os, signal, sys, time\n%s\nopen(sys.argv[2], 'w').write(str(os.getpid()))\ntime.sleep(90)" % ("signal.signal(signal.SIGTERM, signal.SIG_IGN)" if ignore else "")
        p = subprocess.Popen([sys.executable, "-c", code, self.d + "/out", self.d + "/job"])
        self.left.append(p.pid)
        self.addCleanup(lambda: p.poll() is None and (p.kill(), p.wait()))
        self.until("the job is up", lambda: os.path.exists(self.d + "/job"))
        return p

    def watch(self):
        return self.start("runkit-stall-watch", "--match", self.d + "/job", "--dir-regex=(%s/out)" % self.d, "--stall", 1, "--interval", 1, "--log", self.d + "/w.log")

    def test_a_silent_job_that_ignores_sigterm(self):
        p = self.job(True)
        self.watch()
        self.until("the job is gone", lambda: p.poll() is not None)

    def test_a_file_dated_in_the_future_is_no_sign_of_life(self):
        p = self.job(False)
        t = time.time() + 86400
        os.utime(self.d + "/out/log", (t, t))
        self.watch()
        self.until("the job is gone", lambda: p.poll() is not None)


class RemoteDelete(Base):
    def setUp(self):
        Base.setUp(self)
        for x in ("Share", "whole/inner", "fuse", "local"):
            os.makedirs(os.path.join(self.d, x))
        self.env["MPK_RUNKIT_MOUNTS_FILE"] = self.file("mounts", "/dev/disk3s1 on / (apfs, local)\n//u@h/v on {0}/Share (smbfs, nodev)\n//u@h/w on {0}/whole/inner (smbfs, nodev)\n"
                                                       "me@box:/srv/me on {0}/fuse (macfuse, nodev)\n".format(self.d))

    def refused(self, *argv):
        rc, out = self.run_("runkit-remote-guard", *argv)
        self.assertEqual(rc, 77, "%s: %s" % (argv, out))

    def test_a_local_folder_that_holds_a_share(self):
        self.refused(self.d + "/whole")

    def test_a_share_mounted_through_ssh(self):
        self.refused(self.d + "/fuse")

    def test_the_path_as_the_value_of_an_option(self):
        self.refused("--", "echo", "--target-directory=" + self.d + "/Share")

    @unittest.skipUnless(MAC and os.path.exists(HERE.upper()), "needs a file system that ignores case")
    def test_the_share_in_other_letters(self):
        self.refused(self.d + "/sHARE")

    def test_the_share_inside_a_command_of_a_shell(self):
        self.refused("--", "sh", "-c", "echo rm -r " + self.d + "/Share; true")

    def test_the_word_that_allows_belongs_to_the_guard_and_not_to_the_command(self):
        self.refused("--", "echo", "--allow-remote", self.d + "/Share")

    def test_a_local_folder_passes(self):
        self.assertEqual(self.run_("runkit-remote-guard", self.d + "/local")[0], 0)


class TimingLock(Base):
    def test_a_run_whose_holder_was_killed_still_holds_the_machine(self):
        for sig in (signal.SIGKILL, signal.SIGTERM):
            f = "%s/job%d" % (self.d, sig)
            p = self.start("runkit-timing", "hold", "--", *SLEEPER, f)
            job = self.pid_in(f)
            self.assertEqual(self.run_("runkit-timing", "status")[0], 1)
            os.kill(p.pid, sig)
            p.wait()                # a zombie would still count as a holder
            looks.until(lambda: not alive(job) or self.run_("runkit-timing", "status")[0] == 1, "signal %d: the run is gone or the lock held" % sig, 60)
            # either the run went with its holder or the lock is still held; never a run that nobody sees
            self.assertTrue(not alive(job) or self.run_("runkit-timing", "status")[0] == 1, "signal %d: the run goes on and the lock says free" % sig)
            os.kill(job, signal.SIGKILL) if alive(job) else None

    def test_many_that_find_a_dead_holder_never_run_at_once(self):
        d = self.d + "/t"
        env = dict(MPK_RUNKIT_TIMING_DIR=d)
        code = "import os, sys, time\nf = sys.argv[1]\ntry: os.mkdir(f)\nexcept OSError: open(f + '.twice', 'w')\ntime.sleep(0.05)\ntry: os.rmdir(f)\nexcept OSError: pass"
        for n in range(4):
            os.makedirs(d + "/lock.d", exist_ok=True)
            self.file("t/lock.d/pid", "999999")
            ps = [self.start("runkit-timing", "hold", "--wait", 60, "--", sys.executable, "-c", code, self.d + "/in", **env) for _ in range(12)]
            for p in ps:
                self.assertEqual(p.wait(60), 0, p.stdout.read())
            self.assertFalse(os.path.exists(self.d + "/in.twice"), "two runs held the lock at once (round %d)" % n)


class Judges(Base):
    """An input without a sound figure is never a pass."""
    def budget(self, rows):
        return self.run_("runkit-budget-gate", "--min-n", 10, self.file("b.tsv", "scene\tframe_ms\n" + rows))

    def test_budget(self):
        self.assertEqual(self.budget("a\t10\n" * 50)[0], 0)
        for rows in ("a\tnan\n" * 50, "", "a\t10\n" * 40 + "a\tnan\n" * 10, "a\t0\n" * 50, "a\t-5\n" * 50, "a\t0.0166\n" * 50):
            rc, out = self.budget(rows)
            self.assertNotEqual(rc, 0, "%r passed: %s" % (rows[:12], out))

    def speed(self, ref, cand):
        r = [self.file("r%d.tsv" % i, "".join("%s\t%s\n" % (k, v * (1 + i * .001) if isinstance(v, float) else v) for k, v in ref.items())) for i in range(3)]
        c = [self.file("c%d.tsv" % i, "".join("%s\t%s\n" % (k, v * (1 + i * .001) if isinstance(v, float) else v) for k, v in cand.items())) for i in range(3)]
        return self.run_("runkit-speed-gate", "compare", "--ref", *r, "--cand", *c)

    def test_speed(self):
        ref = {"a": 5.0, "b": 3.0}
        self.assertEqual(self.speed(ref, ref)[0], 0)
        for bad in ({}, {"a": "nan", "b": 3.0}, {"a": 0.0, "b": 0.0}, {"a": 9.0, "b": 3.0}):
            rc, out = self.speed(ref, bad)
            self.assertNotEqual(rc, 0, "%s passed: %s" % (bad, out))

    def test_compare(self):
        go = lambda *f: self.run_("runkit-compare", kind, *f)[0]
        for kind, x, y in (("digest", "aa", "bb"), ("sig", "10,10", "90,90")):
            a, b = self.file("a.tsv", "k\t%s\nl\t%s\n" % (x, x)), self.file("b.tsv", "k\t%s\nl\t%s\n" % (x, y))
            part, e = self.file("p.tsv", "k\t%s\n" % x), self.file("e.tsv", "")
            self.assertEqual([go(a, a, a), go(a, a, b), go(a, a, part), go(a, a, e), go(e, e, e)], [0, 1, 3, 3, 3], kind)


if __name__ == "__main__":
    unittest.main(verbosity=2)
