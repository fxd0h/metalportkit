#!/usr/bin/env python3
"""Tests of `runkit cancel` and of the line about timing jobs that keep others waiting. Real jobs in a registry of their own under $MPK_TEST_DIR."""
import json, os, subprocess, sys, time, unittest

HERE = os.path.dirname(os.path.realpath(__file__))
R = os.path.join(HERE, "..", "bin", "runkit")
TEST = os.path.join(os.path.abspath(os.environ.get("MPK_TEST_DIR") or os.path.join(HERE, "..", "..", "..", "target", "mpk-test")), "cancel-%d" % os.getpid())
sys.path[:0] = [os.path.join(HERE, "..", "lib"), os.path.join(HERE, "..", "..", "lib")]


class Cancel(unittest.TestCase):
    def setUp(self):
        self.d = os.path.join(TEST, self._testMethodName)
        os.makedirs(os.path.join(self.d, "mine")), os.makedirs(os.path.join(self.d, "other"))
        for x in ("mine", "other"):
            subprocess.run(["git", "init", "-q", os.path.join(self.d, x)], check=True)
        e = {k: v for k, v in os.environ.items() if not k.startswith(("MPK_", "RUNKIT_"))}
        self.env = dict(e, MPK_RUNKIT_HOME=os.path.join(self.d, "home"), MPK_RUNKIT_HEAVY_LOCK=os.path.join(self.d, "heavy.lock"), MPK_RUNKIT_HEAVY_POLL="0.2", MPK_RUNKIT_HEAVY_GRACE="2")
        self.ids = []

    def tearDown(self):
        self.rk("cancel", *self.ids, "--not-mine", "end of the test")

    def rk(self, *a, where="mine", **env):
        return subprocess.run([sys.executable, R] + list(a), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, cwd=os.path.join(self.d, where), env=dict(self.env, **env), timeout=90)

    def start(self, cls, cmd, *more, **kw):
        r = self.rk("start", "--json", "--class", cls, *more, "--", "sh", "-c", cmd, **kw)
        j = json.loads(r.stdout.splitlines()[0])
        self.ids.append(j["id"])
        return j

    def rec(self, i):
        with open(os.path.join(self.d, "home", "jobs", i + ".json")) as f:
            return json.load(f)

    def cancel(self, *a, **kw):
        r = self.rk("cancel", "--json", *a, **kw)
        return r.returncode, {x["id"]: x["result"] for x in json.loads(r.stdout)["jobs"]}

    def alive(self, pid):
        return subprocess.run(["ps", "-o", "state=", "-p", str(pid)], stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()[:1] not in ("", "Z")

    def test_running_with_its_tree_and_queued_and_what_waited_goes_on(self):
        pids = os.path.join(self.d, "pids")
        fled = "perl -e 'use POSIX; setsid; open F, \">>%s\"; print F \"$$\\n\"; close F; sleep 60' & sleep 60 & echo $! >> '%s'; wait" % (pids, pids)     # one child leaves the group
        a = self.start("timing", fled)
        b = self.start("timing", "echo never > '%s'" % os.path.join(self.d, "b-ran"))
        c = self.start("timing", "echo yes > '%s'" % os.path.join(self.d, "c-ran"))
        self.assertEqual([self.rec(x["id"])["state"] for x in (a, b)], ["running", "queued"])
        for _ in range(100):
            if os.path.exists(pids) and len(open(pids).read().split()) == 2:
                break
            time.sleep(0.1)
        rc, got = self.cancel(a["id"], b["id"], "--why", "not needed now")
        self.assertEqual((rc, got), (0, {a["id"]: "cancelled", b["id"]: "cancelled"}))
        self.assertEqual([self.alive(p) for p in open(pids).read().split()], [False, False])
        ra, rb = self.rec(a["id"]), self.rec(b["id"])
        self.assertEqual([(r["state"], r["outcome"], r["exit"]) for r in (ra, rb)], [("finished", "cancelled", 143)] * 2)
        self.assertIn("not needed now", ra["reason"])
        self.assertIsNone(rb["started_at"])
        self.assertEqual(self.rk("wait", "--job", c["id"], "--timeout", "30").returncode, 0, "the reservation was given back")
        self.assertTrue(os.path.exists(os.path.join(self.d, "c-ran")))
        self.assertFalse(os.path.exists(os.path.join(self.d, "b-ran")))
        self.assertEqual(self.cancel(a["id"]), (0, {a["id"]: "ended before"}))

    def test_only_ones_own(self):
        a = self.start("check", "sleep 60")
        self.assertEqual(self.cancel(a["id"], where="other"), (78, {a["id"]: "refused"}))
        self.assertEqual(self.rec(a["id"])["state"], "running")
        b = self.start("check", "sleep 60", MPK_RUNKIT_OWNER="ana")
        self.assertEqual(self.cancel(b["id"])[0], 78, "same folder, another owner")
        self.assertEqual(self.cancel(b["id"], where="other", MPK_RUNKIT_OWNER="ana")[0], 0, "same owner, another folder")
        self.assertEqual(self.cancel(a["id"], "--not-mine", "ana agreed", where="other")[0], 0)
        self.assertIn("NOT its owner: ana agreed", self.rec(a["id"])["reason"])
        self.assertEqual(self.cancel("nope"), (3, {"nope": "unknown"}))
        self.assertEqual(self.rk("cancel").returncode, 2)

    def test_ones_own_from_another_folder_by_the_folder_or_the_name_of_its_start(self):
        mine = os.path.join(self.d, "mine")
        a, b = self.start("check", "sleep 60"), self.start("check", "sleep 60", "--name", "bake")
        c = self.start("check", "sleep 60", "--name", "bake", MPK_RUNKIT_OWNER="ana")
        self.assertEqual(self.cancel(a["id"], "--from", mine, where="other")[0], 0, "the folder it was started from")
        self.assertEqual(self.cancel(b["id"], "--name", "bake", where="other")[0], 0, "the name of its start")
        self.assertIn("--name bake", self.rec(b["id"])["reason"])
        d = self.start("check", "sleep 60", "--name", "bake")
        for wrong in (["--from", os.path.join(self.d, "other")], ["--name", "other"], ["--name", "bake", "--from", os.path.join(self.d, "other")]):
            self.assertEqual(self.cancel(d["id"], *wrong, where="other")[0], 78, wrong)
        self.assertEqual(self.cancel(c["id"], "--name", "bake", "--from", mine, where="other")[0], 78, "another owner's job")
        self.assertEqual(self.cancel(c["id"], "--name", "bake", where="other", MPK_RUNKIT_OWNER="eva")[0], 78)
        self.assertNotIn("finished", [self.rec(x["id"])["state"] for x in (c, d)], "both are still there")

    def test_a_job_whose_supervisor_is_gone(self):
        a = self.start("check", "sleep 60")
        r = self.rec(a["id"])
        os.kill(r["waiter"], 9)
        time.sleep(0.3)
        self.assertTrue(self.alive(r["pid"]))
        self.assertEqual(self.cancel(a["id"])[0], 0)
        self.assertFalse(self.alive(r["pid"]))
        self.assertEqual(self.rec(a["id"])["outcome"], "cancelled")


class After(Cancel):
    """Steps chained by the id of the job before, not by a loop that looks for a name."""
    test_running_with_its_tree_and_queued_and_what_waited_goes_on = test_only_ones_own = test_a_job_whose_supervisor_is_gone = None
    test_ones_own_from_another_folder_by_the_folder_or_the_name_of_its_start = None

    def test_it_waits_for_the_job_and_starts_after_it(self):
        log = os.path.join(self.d, "order")
        a = self.start("check", "sleep 2; echo a >> '%s'; exit 3" % log)
        b = self.start("check", "echo b >> '%s'" % log, "--after", a["id"])
        self.assertIn("for job %s" % a["id"], self.rec(b["id"])["waiting"])
        self.assertEqual(self.rk("wait", "--job", b["id"], "--timeout", "30").returncode, 0)
        self.assertEqual(open(log).read(), "a\nb\n")

    def test_after_ok_refuses_when_the_step_before_failed(self):
        ran = os.path.join(self.d, "ran")
        a = self.start("check", "sleep 1; exit 3")
        b = self.start("check", "echo x > '%s'" % ran, "--after-ok", a["id"])
        self.rk("wait", "--job", b["id"], "--timeout", "30")
        r = self.rec(b["id"])
        self.assertEqual(r["outcome"], "refused")
        self.assertIn("ended with outcome failed", r["reason"])
        self.assertFalse(os.path.exists(ran))
        c = self.start("check", "sleep 0.5")
        d = self.start("check", "echo x > '%s'" % ran, "--after-ok", c["id"])
        self.assertEqual(self.rk("wait", "--job", d["id"], "--timeout", "30").returncode, 0)

    def test_a_name_that_matches_nothing_is_an_error_at_once(self):
        r = self.rk("start", "--after", "prebake-script", "--", "true")
        self.assertEqual(r.returncode, 3)
        self.assertIn("no such job", r.stderr)

    def test_a_timing_job_has_a_cap(self):
        self.assertEqual(self.rec(self.start("timing", "true")["id"])["cap_s"], 1800)


class Keeps(unittest.TestCase):
    def rec(self, i, cls, queued, started=None, **more):
        return (dict({"id": i, "name": i, "class": cls, "cmd": ["x"], "kind": "no such kind", "cwd": "/w/" + i, "queued_at": queued, "started_at": started, "waiting_for": []}, **more), "running" if started else "queued")

    def test_when_it_is_said(self):
        import runkit_jobs as J
        run, behind = self.rec("t1", "timing", 0, 10, owner="ana"), self.rec("t2", "timing", 5)
        small = [self.rec("c%d" % n, "check", 100) for n in range(4)]
        x = J.timing_report([run, behind] + small, 700)
        self.assertEqual(([r["id"] for r in x["timing"]], len(x["waiting"]), x["longest_wait_s"]), (["t1", "t2"], 4, 600))
        line = J.timing_line(x)
        for w in ("2 job(s)", "4 others", "10 min", "of ana", "runkit cancel"):
            self.assertIn(w, line)
        self.assertIsNone(J.timing_report([run] + small[:2], 700), "two others are not many")
        self.assertIsNone(J.timing_report([run] + small, 150), "they have not waited long")
        self.assertIsNone(J.timing_report([self.rec("b", "build", 0, 10)] + small, 700), "no timing job")
        memory = [self.rec("m%d" % n, "check", 100, waiting_for=["b"]) for n in range(4)]
        self.assertIsNone(J.timing_report([run] + memory, 700), "they wait for another job")


class NoCases(unittest.TestCase):
    """Made from fourteen green results of one day that had run nothing: a wrapper had dropped the name they were given."""
    setUp, tearDown, rk, start, rec = Cancel.setUp, Cancel.tearDown, Cancel.rk, Cancel.start, Cancel.rec

    def done(self, cmd, *more):
        j = self.start("check", cmd, *more)
        self.rk("wait", "--job", j["id"], "--timeout", "60")
        r = self.rec(j["id"])
        return r["outcome"], r.get("cases"), r["reason"]

    def test_zero_cases_is_red(self):
        out, n, why = self.done("echo 'Ran 0 tests in 0.000s'; echo OK")
        self.assertEqual((out, n), ("red", 0), why)
        self.assertIn("0 cases ran", why)
        self.assertEqual(self.done("echo 'test result: ok. 0 passed; 0 failed; 0 ignored'")[:2], ("red", 0))
        self.assertEqual(self.done("echo 'test result: ok. 0 passed; 0 failed;'; echo 'test result: ok. 3 passed; 0 failed;'")[:2], ("ok", 3))
        self.assertEqual(self.done("echo built")[:2], ("ok", None))
        self.assertEqual(self.done("echo built", "--cases", "cases=([0-9]+)")[:2], ("red", 0))
        self.assertEqual(self.done("echo cases=4", "--cases", "cases=([0-9]+)")[:2], ("ok", 4))


class Hoarder(unittest.TestCase):
    """One job booked nearly all the memory and used little; sixty jobs waited half an hour behind it."""

    def test_named_once_with_the_figures(self):
        import types, runkit_jobs as J
        said, gib = [], 1 << 30
        old = J.say, J.live_recs
        J.say, J.live_recs = lambda pfx, s: said.append(s), lambda: [{"state": "queued"}, {"state": "queued"}]
        try:
            job = {"reserve": {"mem": 100 * gib}, "fit": True, "id": "j1", "kind": "bake"}
            w = types.SimpleNamespace(job=job, meter=types.SimpleNamespace(peak=3 * gib, t0=0.0), named=False, pfx="")
            J.Watch.name_hoarder(w, 30.0)
            self.assertEqual(said, [], "too early to say")
            J.Watch.name_hoarder(w, 61.0)
            J.Watch.name_hoarder(w, 70.0)
            self.assertEqual(len(said), 1, said)
            self.assertIn("booked 102400 MB and has used at most 3072 MB", said[0])
            self.assertIn("2 job(s) wait", said[0])
            w.named, w.meter.peak = False, 60 * gib
            J.Watch.name_hoarder(w, 90.0)
            self.assertEqual(len(said), 1, "it uses what it booked")
        finally:
            J.say, J.live_recs = old


if __name__ == "__main__":
    unittest.main(verbosity=1)
