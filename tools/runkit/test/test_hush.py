#!/usr/bin/env python3
"""runkit-hush: only the session's own busy processes are held, and they all go on afterwards, also when the holder is killed."""
import os, signal, subprocess, sys, tempfile, time, unittest
H = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(H, "..", "lib"))
import runkit_hush as U

BUSY = [sys.executable, "-c", "while True: pass"]
stat = lambda p: U.table().get(p, {}).get("stat", "")


class Hush(unittest.TestCase):
    def setUp(self):
        # a session with a busy child and a measured child; a busy stranger beside it
        self.s = subprocess.Popen([sys.executable, "-c", "import subprocess,sys,time\nb=[sys.executable,'-c','while True: pass']\n"
                                   "p=[subprocess.Popen(b) for _ in range(2)]\nprint(*[x.pid for x in p],flush=True)\ntime.sleep(60)\n"], stdout=subprocess.PIPE, universal_newlines=True)
        self.busy, self.run_ = map(int, self.s.stdout.readline().split())
        self.stranger = subprocess.Popen(BUSY)
        time.sleep(3)           # a process younger than 2 s is not held

    def tearDown(self):
        for p in (self.busy, self.run_, self.s.pid, self.stranger.pid):
            for sig in (signal.SIGCONT, signal.SIGKILL):
                try: os.kill(p, sig)
                except OSError: pass
        self.s.wait(); self.stranger.wait(); self.s.stdout.close()

    def test_holds_only_its_own_and_lets_go(self):
        self.assertEqual(U.to_hold(U.table(), self.s.pid, [self.run_]), [self.busy])
        during = {}
        def until():
            if self.busy in [p for p in during.get("n", [])]:
                during.update((p, stat(p)) for p in (self.busy, self.run_, self.stranger.pid)); return True
            during["n"] = [self.busy]; return False
        U.hush(self.s.pid, [self.run_], until, max_s=10, every_s=0.3)
        self.assertIn("T", during[self.busy]); self.assertNotIn("T", during[self.run_]); self.assertNotIn("T", during[self.stranger.pid])
        time.sleep(0.2); self.assertNotIn("T", stat(self.busy))

    def test_also_by_command_line(self):
        # a busy process outside the session is held only when it is named; the measured run never, even when it is
        t = U.table()
        self.assertNotIn(self.stranger.pid, U.to_hold(t, self.s.pid, [self.run_]))
        got = U.to_hold(t, self.s.pid, [self.run_], also=U.alike("while True: pass"))
        self.assertIn(self.stranger.pid, got)
        self.assertNotIn(self.run_, got)
        self.assertEqual(U.alike(None), set())

    def test_a_killed_holder_leaves_nothing_held(self):
        h = subprocess.Popen([sys.executable, "-c", "import sys; sys.path.insert(0,%r); import runkit_hush as U; U.hush(%d,[%d],lambda: False,60,0.2)" % (os.path.join(H, "..", "lib"), self.s.pid, self.run_)])
        for _ in range(50):
            if "T" in stat(self.busy): break
            time.sleep(0.1)
        self.assertIn("T", stat(self.busy))
        h.kill(); h.wait(); time.sleep(0.5)
        self.assertNotIn("T", stat(self.busy))


class BeingBorn(unittest.TestCase):
    """A command issued as the hush froze the session was lost and its caller hung for 37 minutes."""

    def test_a_shell_just_born_is_not_held(self):
        t = {1: {"ppid": 0, "uid": os.getuid(), "cpu": 0.0, "stat": "S", "name": "agent", "age": 900},
             2: {"ppid": 1, "uid": os.getuid(), "cpu": 0.0, "stat": "S", "name": "bash", "age": 0},
             3: {"ppid": 1, "uid": os.getuid(), "cpu": 0.0, "stat": "S", "name": "bash", "age": 30}}
        self.assertEqual(U.to_hold(t, 1, [], me=999), [3])
        t[2]["age"] = 2
        self.assertEqual(U.to_hold(t, 1, [], me=999), [2, 3])
        self.assertEqual([U.seconds(x) for x in ("00:01", "02:03", "1:00:00", "2-00:00:05")], [1, 123, 3600, 172805])


if __name__ == "__main__":
    unittest.main()
