#!/usr/bin/env python3
"""Tests of the quiet slot for short timing jobs (lib/runkit_gather.py): the decision by itself, a simulated evening in the new and in the old way, and
real jobs. The fault: nine timing jobs of about 20 s waited up to 17 minutes while jobs of 5 to 8 minutes went on starting."""
import json, os, subprocess, sys, time, unittest

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "lib"), os.path.join(HERE, "..", "..", "lib")]
import runkit_gather as G  # noqa: E402

R = os.path.join(HERE, "..", "bin", "runkit")
TEST = os.path.join(os.path.abspath(os.environ.get("MPK_TEST_DIR") or os.path.join(HERE, "..", "..", "..", "target", "mpk-test")), "gather-%d" % os.getpid())


def job(i, asked, started=None, **kw):
    return dict({"id": i, "queued_at": asked, "asked_at": asked, "started_at": started}, **kw)


class Decide(unittest.TestCase):
    def go(self, who, expect, recs, waiting, others, t, **kw):
        return G.decide(who, expect, recs, set(waiting.split()), others, t, kw.get("gather", 240), kw.get("patience", 1200))

    def test_before_the_slot_only_what_ends_in_time_starts(self):
        a, b, run = job("a", 100), job("b", 150), (job("long", 0, 50), 400)
        go = lambda e, t: self.go(job("x", 160), e, [a, b], "a b", [run], t)[0]
        self.assertEqual([go(100, 200), go(200, 200), go(None, 200)], ["", "wait", "wait"])
        what, text, ids, start = self.go(a, 20, [a, b], "a b", [run], 200)
        self.assertEqual((what, ids, start), ("wait", ["long"], 340), text)
        self.assertEqual(self.go(a, 20, [a, b], "a b", [], 200)[0], "go", "nothing runs: no need to wait for more")
        self.assertEqual(self.go(b, 20, [a, b], "a b", [], 200)[0], "wait")

    def test_when_it_is_due_nothing_new_makes_it_later(self):
        a, run = job("a", 100), (job("long", 0, 50), 60)
        self.assertEqual(self.go(a, 20, [a], "a", [run], 341)[0], "go", "it takes its place although something runs")
        x = job("x", 160)
        self.assertEqual([self.go(x, e, [a], "a", [run], 341)[0] for e in (50, 70, None)], ["", "wait", "wait"])
        self.assertEqual(self.go(x, 50, [a], "a", [(run[0], None)], 341)[0], "wait", "how long the other runs is not known")
        self.assertEqual(self.go(x, 900, [a], "a", [run], 341 + 1200)[0], "", "a slot that cannot begin does not hold the machine for ever")

    def test_an_open_slot_runs_all_of_its_jobs_and_no_later_one(self):
        a, b, late = job("a", 100, 200), job("b", 190), job("late", 210)
        recs = [a, b, late]
        self.assertEqual(self.go(b, 20, recs, "b late", [], 230)[0], "go")
        self.assertEqual(self.go(late, 20, recs, "b late", [], 230)[0], "wait")
        self.assertEqual(self.go(job("x", 0), 1, recs, "b late", [], 230)[0], "wait", "not even a short other job comes between")
        b["started_at"] = 230
        self.assertEqual(self.go(job("x", 0), 100, recs, "late", [], 260)[0], "", "between two slots the others get their turn")
        self.assertEqual(self.go(job("x", 0), 300, recs, "late", [], 260)[0], "wait")

    def test_an_open_slot_whose_jobs_do_not_come(self):
        a, b = job("a", 100, 200, finished_at=220), job("b", 190)
        go = lambda t: self.go(job("x", 0), 300, [a, b], "b", [], t)[0]
        self.assertEqual([go(230), go(1400), go(1421)], ["wait", "wait", ""])

    def test_priority_and_one_without_room(self):
        a, b = job("a", 100), job("b", 110, priority=5)
        self.assertEqual(self.go(b, 20, [a, b], "a b", [], 120)[0], "go")
        self.assertEqual(self.go(job("x", 0, priority=9), 999, [a, b], "a b", [], 120)[0], "")
        self.assertEqual(self.go(job("x", 0), 999, [job("a", 100, no_room=True)], "a", [], 120)[0], "", "other programs hold its memory: it holds nobody")
        self.assertEqual(self.go(job("x", 0), 999, [], "", [], 120)[0], "")


class Evening(unittest.TestCase):
    """One machine with room for three other jobs at a time, long ones without end, and nine timing jobs of 20 s that ask within two minutes."""

    def run_it(self, gather):
        timing = [job("t%d" % i, 600 + 15 * i) for i in range(9)]
        running, n, t = [], 0, 0
        while t < 7200 and any(not x["started_at"] for x in timing):
            running = [(r, end) for r, end in running if end > t]
            others = [(r, end - t) for r, end in running]
            asked = [x for x in timing if x["queued_at"] <= t]
            waiting = {x["id"] for x in asked if not x["started_at"]}
            for x in [x for x in asked if not x["started_at"]]:
                what = G.decide(x, 20, asked, waiting, others, t, gather, 1200)[0] if gather else "go"
                if what == "go" and not running:
                    x["started_at"] = t
                    running, others = [(x, t + 20)], [(x, 20)]
                    break
            while len(running) < 3 and not any(r["id"][0] == "t" for r, _ in running):
                length = (300, 480, 45, 390)[n % 4]
                if gather and G.decide(job("x%d" % n, t), length, asked, waiting, [(r, e - t) for r, e in running], t, gather, 1200)[0]:
                    break
                running.append((job("x%d" % n, t, t), t + length))
                n += 1
            t += 2
        return timing, t

    def test_all_nine_have_run_in_time(self):
        timing, _ = self.run_it(240)
        begin = min(x["started_at"] for x in timing)
        self.assertLessEqual(begin, 600 + 240 + 480, "what ran before the first asked may end; nothing new makes it later")
        self.assertLessEqual(max(x["started_at"] for x in timing), begin + 9 * 24, "one after another")

    def test_the_old_way_starves_them(self):
        timing, t = self.run_it(0)
        self.assertEqual((t, sum(bool(x["started_at"]) for x in timing)), (7200, 0), "the machine is never free by itself")


class Live(unittest.TestCase):
    def test_real_jobs(self):
        d = os.path.join(TEST, "live")
        os.makedirs(d)
        e = {k: v for k, v in os.environ.items() if not k.startswith(("MPK_", "RUNKIT_"))}
        env = dict(e, MPK_RUNKIT_HOME=os.path.join(d, "home"), MPK_RUNKIT_HEAVY_LOCK=os.path.join(d, "heavy.lock"), MPK_RUNKIT_HEAVY_POLL="0.2", MPK_RUNKIT_SCHED_POLL="0.2", MPK_RUNKIT_JOBS_GATHER_S="40")
        log = os.path.join(d, "log")

        def start(cls, name, secs, *more):
            r = subprocess.run([sys.executable, R, "start", "--json", "--class", cls, "--name", name, "--need-mb", "50", "--cores", "0.1", *more, "--", "sh", "-c", "echo %s >> '%s'; sleep %s" % (name, log, secs)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=env, cwd=d, timeout=60)
            self.assertTrue(r.stdout.startswith("{"), r.stdout + r.stderr)
            return json.loads(r.stdout.splitlines()[0])["id"]
        rec = lambda i: json.load(open(os.path.join(d, "home", "jobs", i + ".json")))
        # a timing job that waits under an older runkit: alive, first in line, and it never takes a turn here
        old = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", "runkit"])
        self.addCleanup(old.wait), self.addCleanup(old.kill)
        os.makedirs(os.path.join(d, "home", "jobs"))
        t0 = time.time()
        with open(os.path.join(d, "home", "jobs", "0-old.json"), "w") as f:
            json.dump({"id": "0-old", "class": "timing", "fit": True, "state": "queued", "queued_at": t0 - 500, "heartbeat": t0 + 90, "waiter": old.pid, "cap_s": 20, "cmd": ["x"], "cwd": d, "kind": "old", "exclusive": True,
                       "drain_max": 60, "aside": {"since": t0, "ids": []}, "name": "", "started_at": None}, f)
        first = start("auto", "before", 20, "--timeout", "38")
        t = [start("timing", "t%d" % i, 1, "--timeout", "20", "--drain-max", "1") for i in range(3)]
        x = start("auto", "unknown", 1)                                    # no known duration: it waits for the slot to be over
        long = start("auto", "long", 1, "--timeout", "300")
        self.assertIn("quiet slot", rec(x)["waiting"], rec(x))
        self.assertIn("would run 300 s", rec(long)["waiting"])
        self.assertIn("place 3 of 3 in the quiet slot", rec(t[2])["waiting"])
        for i in [first] + t + [x, long]:
            self.assertEqual(subprocess.run([sys.executable, R, "wait", "--job", i, "--timeout", "60"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env).returncode, 0)
        with open(log) as f:
            self.assertEqual(f.read().split()[:4], ["before", "t0", "t1", "t2"])
        a, b = rec(t[0]), rec(x)
        self.assertLess(a["started_at"] - a["asked_at"], 30)
        self.assertGreaterEqual(b["started_at"], rec(t[2])["finished_at"] - 0.3)


if __name__ == "__main__":
    unittest.main(verbosity=1)
