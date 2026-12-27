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
    def slot(self, recs, waiting, others, t, more=True, every=1200, patience=1200, worth=60):
        return G.slot(recs, set(waiting.split()), others, t, 240, every, patience, worth, more)

    def go(self, who, expect, recs, waiting, others, t, **kw):
        return G.decide(who, expect, self.slot(recs, waiting, others, t, **kw), others, t, kw.get("patience", 1200))

    def test_the_queue_goes_on_until_all_that_runs_ends_within_the_slot(self):
        a, b, run = job("a", 100, expect_s=20), job("b", 150, expect_s=20), lambda left: [(job("long", 0, 50), left)]
        x = lambda left, t, e=None: self.go(job("x", 160), e, [a, b], "a b", run(left), t)[0]
        self.assertEqual([x(30, 200), x(400, 341), x(61, 341), x(60, 341)], ["", "", "", "wait"], "before it opens; too long; just too long; it closes")
        self.assertEqual([x(60, 341, 50), x(60, 341, 70)], ["", "wait"], "what ends before the last one still starts")
        first = lambda left, t: self.go(a, 20, [a, b], "a b", run(left), t)[0]
        self.assertEqual([first(30, 200), first(400, 341), first(60, 341)], ["wait", "wait", "go"])
        five = [job(i, 100, expect_s=30) for i in "abcde"]
        self.assertEqual(self.go(five[0], 30, five, "a b c d e", run(150), 341)[0], "go", "five jobs of 30 s are worth 150 s")

    def test_after_the_patience_it_closes_and_short_ones_still_start(self):
        a, run = job("a", 100), [(job("long", 0, 50), 2400)]
        at = lambda t, e: self.go(job("x", 160), e, [a], "a", run, t)[0]
        self.assertEqual([at(1539, None), at(1540, None), at(1540, 2300), at(1540, 2500)], ["", "wait", "", "wait"])
        self.assertEqual(self.go(a, 20, [a], "a", run, 1540)[0], "go")
        self.assertEqual(self.go(a, 20, [a], "a", run, 9999)[0], "go", "the long one ends some day: the slot keeps its place")
        endless = [(run[0][0], None)]
        self.assertEqual([self.go(job("x", 0), 5, [a], "a", endless, t)[0] for t in (1540, 340 + 2400)], ["wait", ""], "nobody knows when that one ends: not for ever")

    def test_one_slot_in_so_long(self):
        old, a = job("old", 100, 400, finished_at=430), job("a", 500)
        x = lambda t: self.go(job("x", 0), None, [old, a], "a", [(job("r", 0, 0), 10)], t)[0]
        self.assertEqual([x(800), x(1629), x(1630)], ["", "", "wait"])

    def test_nothing_else_waits(self):
        old, a = job("old", 100, 400, finished_at=430), job("a", 500)
        self.assertEqual(self.go(a, 20, [old, a], "a", [], 501, more=False)[0], "go")
        self.assertEqual(self.go(a, 20, [old, a], "a", [], 501, more=True)[0], "wait", "another one waits: it goes first until the slot opens")
        self.assertEqual(self.go(a, 20, [old, a], "a", [(job("r", 0, 0), 300)], 501, more=False)[0], "wait", "the machine is not quiet")

    def test_closed_stays_closed(self):
        run = [(job("late", 0, 50), 3000)]              # it runs over its usual time: now its cap counts
        self.assertEqual([self.go(job("x", 0), None, [job("a", 100, closing=c)], "a", run, 400)[0] for c in (None, 390)], ["", "wait"])

    def test_the_line_says_when_and_who(self):
        a, b, run = job("a", 100), job("b", 150), [(job("long", 0, 50), 400)]
        say = lambda t, r: G.line(self.slot([a, b], "a b", r, t), t, 1200, lambda x: "T%d" % x)
        self.assertEqual(say(200, run), "SLOT opens at T340: a, b")
        self.assertIn("at T1540 at the latest", say(400, run))
        self.assertEqual(say(1540, run), "SLOT closes the queue, begins about T1940: a, b")

    def test_an_open_slot_runs_all_of_its_jobs_and_no_later_one(self):
        a, b, late = job("a", 100, 200), job("b", 190), job("late", 210)
        recs = [a, b, late]
        self.assertEqual(self.go(b, 20, recs, "b late", [], 230)[0], "go")
        self.assertEqual(self.go(late, 20, recs, "b late", [], 230)[0], "wait")
        self.assertEqual(self.go(job("x", 0), 1, recs, "b late", [], 230)[0], "wait", "not even a short other job comes between")
        b["started_at"] = 230
        self.assertEqual(self.go(job("x", 0), 300, recs, "late", [], 260)[0], "", "between two slots the others get their turn")

    def test_an_open_slot_whose_jobs_do_not_come(self):
        a, b = job("a", 100, 200, finished_at=220), job("b", 190)
        go = lambda t: self.go(job("x", 0), 300, [a, b], "b", [], t)[0]
        self.assertEqual([go(230), go(1400), go(1421)], ["wait", "wait", ""])

    def test_priority_and_one_without_room(self):
        a, b = job("a", 100), job("b", 110, priority=5)
        self.assertEqual(self.go(b, 20, [a, b], "a b", [], 120, more=False)[0], "go")
        self.assertEqual(self.go(job("x", 0, priority=9), 999, [a, b], "a b", [], 120)[0], "")
        self.assertEqual(self.go(job("x", 0), 999, [job("a", 100, no_room=True)], "a", [], 120)[0], "", "other programs hold its memory: it holds nobody")
        self.assertEqual(self.go(job("x", 0), 999, [], "", [], 120)[0], "")


class Evening(unittest.TestCase):
    """The evening of 27 Dec: other jobs of 45 to 480 s come without end, three run at a time, and a timing job of 60 s asks every 7 minutes."""

    def run_it(self, every, worth, patience=1200):
        timing, n, t, running, idle = [job("t%d" % i, 600 + 420 * i, expect_s=60) for i in range(20)], 0, 0, [], 0
        while t < 14400:
            running = [(r, end) for r, end in running if end > t or r.update(finished_at=end)]
            asked = [x for x in timing if x["queued_at"] <= t]
            for x in [x for x in asked if not x["started_at"]]:
                others = [(r, end - t) for r, end in running]
                s = G.slot(asked, {x["id"] for x in asked if not x["started_at"]}, others, t, 240, every, patience, worth, True)
                if G.decide(x, 60, s, others, t, patience)[0] == "go":
                    x["closing"] = t
                    if not running:
                        x["started_at"], running = t, [(x, t + 60)]
                        break
            while len(running) < 3 and not any(r["id"][0] == "t" for r, _ in running):
                length, others = (300, 480, 45, 390)[n % 4], [(r, end - t) for r, end in running]
                s = G.slot(asked, {x["id"] for x in asked if not x["started_at"]}, others, t, 240, every, patience, worth, True)
                if G.decide(job("x%d" % n, t), length, s, others, t, patience)[0]:
                    break
                running.append((job("x%d" % n, t, t), t + length))
                n += 1
            idle += 2 * (3 - min(3, len(running))) * (not any(r["id"][0] == "t" for r, _ in running))
            t += 2
        return timing, idle

    def test_all_have_their_turn_and_the_queue_loses_less(self):
        timing, idle = self.run_it(1200, 60)
        waits = [x["started_at"] - x["queued_at"] for x in timing if x["started_at"]]
        starts = sorted(x["started_at"] for x in timing if x["started_at"])
        slots = [b for a, b in zip([-9999] + starts, starts) if b - a > 200]
        self.assertGreaterEqual(min(b - a for a, b in zip(slots, slots[1:])), 1200)
        self.assertLessEqual(max(waits), 2 * 1200 + 1200 + 480)
        _, before = self.run_it(0, 1e9)                 # each slot closes the queue when it opens, as it was
        self.assertLess(idle, before / 1.5, (idle, before))


class Live(unittest.TestCase):
    def test_real_jobs(self):
        """A held job runs, three timing jobs and a job of unknown length wait. The slot closes the queue; its three jobs run together, then the other one."""
        d = os.path.join(TEST, "live")
        os.makedirs(d)
        e = {k: v for k, v in os.environ.items() if not k.startswith(("MPK_", "RUNKIT_"))}
        env = dict(e, MPK_RUNKIT_HOME=os.path.join(d, "home"), MPK_RUNKIT_HEAVY_LOCK=os.path.join(d, "heavy.lock"), MPK_RUNKIT_HEAVY_POLL="0.2", MPK_RUNKIT_SCHED_POLL="0.2",
                   MPK_RUNKIT_JOBS_GATHER_S="0.001", MPK_RUNKIT_JOBS_SLOT_WORTH_S="100000")
        log, go = os.path.join(d, "log"), os.path.join(d, "go")

        def start(cls, name, body, *more):
            r = subprocess.run([sys.executable, R, "start", "--json", "--class", cls, "--name", name, "--need-mb", "50", "--cores", "0.1", *more, "--", "sh", "-c", "echo %s >> '%s'; %s" % (name, log, body)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=env, cwd=d, timeout=600)
            self.assertTrue(r.stdout.startswith("{"), r.stdout + r.stderr)
            return json.loads(r.stdout.splitlines()[0])["id"]
        rec = lambda i: json.load(open(os.path.join(d, "home", "jobs", i + ".json")))
        # a timing job that waits under an older runkit: alive, first in line, and it never takes a turn here
        old = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()", "runkit"], stdin=subprocess.PIPE)
        self.addCleanup(old.wait), self.addCleanup(old.stdin.close)
        os.makedirs(os.path.join(d, "home", "jobs"))
        t0 = time.time()
        with open(os.path.join(d, "home", "jobs", "0-old.json"), "w") as f:
            json.dump({"id": "0-old", "class": "timing", "fit": True, "state": "queued", "queued_at": t0 - 500, "heartbeat": t0 + 9000, "waiter": old.pid, "cap_s": 20, "cmd": ["x"], "cwd": d, "kind": "old", "exclusive": True,
                       "drain_max": 60, "aside": {"since": t0, "ids": []}, "name": "", "started_at": None}, f)
        first = start("auto", "before", "while [ ! -e '%s' ]; do sleep 0.1; done" % go, "--timeout", "3000")
        t = [start("timing", "t%d" % i, "true", "--timeout", "20", "--drain-max", "1") for i in range(3)]
        x = start("auto", "unknown", "true")
        long = start("auto", "long", "true", "--timeout", "9000")
        self.assertIn("quiet slot", rec(x)["waiting"], rec(x))
        self.assertIn("would run 9000 s", rec(long)["waiting"])
        self.assertIn("place 3 of 3 in the quiet slot", rec(t[2])["waiting"])
        self.assertIn("SLOT closes the queue", subprocess.run([sys.executable, R, "jobs"], stdout=subprocess.PIPE, env=env, universal_newlines=True).stdout)
        short = start("auto", "short", "true", "--timeout", "30")               # it ends before the running one: it goes in while the queue is closed
        self.assertEqual(subprocess.run([sys.executable, R, "wait", "--job", short, "--timeout", "600"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env).returncode, 0)
        open(go, "w").close()
        for i in [first] + t + [x, long]:
            self.assertEqual(subprocess.run([sys.executable, R, "wait", "--job", i, "--timeout", "600"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env).returncode, 0)
        with open(log) as f:
            self.assertEqual(f.read().split()[:5], ["before", "short", "t0", "t1", "t2"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
