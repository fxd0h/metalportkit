#!/usr/bin/env python3
"""runkit orphans with real shells: the fault it is there for is a helper that ended and left `until ...; do sleep; done` on a log
that will never change. Writes only under $MPK_TEST_DIR (default target/mpk-test/); ends only the shells it started."""
import json
import os
import signal
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)
BIN = os.path.join(ROOT, "bin", "runkit")
TEST = os.path.join(os.environ.get("MPK_TEST_DIR") or os.path.join(ROOT, "..", "..", "target", "mpk-test"), "orphans-%d" % os.getpid())


class Orphans(unittest.TestCase):
    def setUp(self):
        os.makedirs(TEST, exist_ok=True)
        self.started = []

    def tearDown(self):
        for p in self.started:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()

    def log(self, name, old_s):
        path = os.path.join(TEST, name)
        with open(path, "w") as f:
            f.write("start\n")
        os.utime(path, (time.time() - old_s, time.time() - old_s))
        return path

    def loop(self, argv):
        p = subprocess.Popen(argv, cwd=TEST, start_new_session=True, stdout=subprocess.DEVNULL)
        self.started.append(p)
        return p

    def listed(self, minutes="0.02"):
        time.sleep(2.5)
        r = subprocess.run([sys.executable, BIN, "orphans", "--older-than", minutes, "--json"], capture_output=True, text=True, timeout=120)
        j = json.loads(r.stdout)
        mine = {p.pid for p in self.started}
        return r, {x["pid"]: x for x in j["orphans"] if x["pid"] in mine}, {x["pid"] for x in j["not_checked"]} & mine

    def test_loops_on_a_log_that_stands_still(self):
        old, new = self.log("ended.log", 3600), self.log("alive.log", -3600)          # dated ahead: it counts as changing
        text = self.loop(["/bin/sh", "-c", "until grep -q DONE %s; do sleep 5; done" % old])
        with open(os.path.join(TEST, "wait.sh"), "w") as f:
            f.write("while [ ! -f never.done ]; do\n  sleep 5\ndone\n")
        script = self.loop(["bash", "wait.sh"])
        alive = self.loop(["/bin/sh", "-c", "until grep -q DONE %s; do sleep 5; done" % new])
        hidden = self.loop(["/bin/sh", "-c", 'L=x; until [ -f "$L" ]; do sleep 5; done'])
        no_loop = self.loop(["/bin/sh", "-c", "sleep 60; cat %s" % old])
        r, found, unknown = self.listed()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(sorted(found), sorted([text.pid, script.pid]), r.stdout)
        self.assertEqual((found[text.pid]["file"], found[script.pid]["unchanged_s"]), (old, None))
        self.assertEqual(unknown, {hidden.pid})
        self.assertNotIn(alive.pid, found)
        self.assertNotIn(no_loop.pid, found)
        self.assertEqual([p.poll() for p in self.started], [None] * 5, "a process was ended")

    def test_young_loops_are_not_listed(self):
        self.loop(["/bin/sh", "-c", "until grep -q DONE %s; do sleep 5; done" % self.log("y.log", 3600)])
        r, found, unknown = self.listed(minutes="600")
        self.assertEqual((found, unknown), ({}, set()), r.stdout)

    def test_a_list_of_processes_that_cannot_be_read_is_not_none(self):
        r = subprocess.run([sys.executable, BIN, "orphans"], capture_output=True, text=True, timeout=60, env=dict(os.environ, PATH=TEST))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("cannot be read", r.stderr)


if __name__ == "__main__":
    unittest.main()
