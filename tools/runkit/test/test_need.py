#!/usr/bin/env python3
"""What admission books for a kind of job (lib/runkit_sched.py: need_mb), on a made-up 24 GB machine. Pure: profiles in a test
folder, no process. The fault it is there for: one heavy run among many light ones booked the machine for every one after it,
and a second job of the kind stood queued beside one that used a third of its reservation."""
import os
import shutil
import sys
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "lib"))
sys.path.insert(0, os.path.join(ROOT, "..", "lib"))
TEST = os.path.join(os.environ.get("MPK_TEST_DIR") or os.path.join(ROOT, "..", "..", "target", "mpk-test"), "need-%d" % os.getpid())
os.environ["MPK_RUNKIT_HOME"] = TEST
import runkit_book as book  # noqa: E402
import runkit_sched as S  # noqa: E402

GB = 1 << 30
ST = S.settings()
W = dict(memsize=24 * GB, gpu_limit=18 * GB, ncpu=15, wired=3 * GB, gpu=0, avail=20 * GB)
HEAVY, LIGHT = 14000, 4600          # MB


class Booked(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(TEST, ignore_errors=True)
        self.n = 0

    def run_of(self, mem_mb, full=True, end=None):
        self.n += 1
        c = {"step": 60, "mb": [mem_mb // 2, mem_mb]}
        return S.record("app build", "m", dict(id="j%d" % self.n, mem_mb=mem_mb, wired_mb=None, wired_src="no GPU use seen", cores=4.0,
                                                cores_mean=1.0, curve=c if full else None, seconds=300, gpu=False, full=full, at=float(self.n),
                                                **({"end": end} if end else {})))

    def second_job(self, prof):
        """'' when a second job of the kind starts beside one that holds LIGHT, else why it waits."""
        v = S.needs("cpu", prof, W["memsize"], W["ncpu"], st=ST)
        job = lambda i: dict(v, id=i, kind="app build", cls="cpu", prio=0, queued_at=0.0, curves=book.curves(prof))
        first = dict(job("a"), started=0.0, real=LIGHT << 20, age=100.0)
        return S.plan([job("b")], [first], W, ST, 100.0)["b"]

    def test_one_heavy_run_of_twenty_does_not_book_the_machine_for_the_rest(self):
        self.run_of(HEAVY)
        for _ in range(19):
            p = self.run_of(LIGHT)
        self.assertEqual((p["need_mb"], p["peak_mb"] >= LIGHT), (LIGHT, True), p)
        self.assertEqual(self.second_job(p), "")
        # the fault: the highest of the kept runs, as a profile of before had it
        old = dict(p, peak_mb=HEAVY, need_mb=None, runs=p["runs"] + [dict(p["runs"][-1], mem_mb=HEAVY, curve={"step": 60, "mb": [HEAVY]})])
        self.assertIn("memory", self.second_job(old))

    def test_a_last_run_over_its_history_books_the_larger_figure_at_once(self):
        for _ in range(25):
            p = self.run_of(LIGHT)
        self.assertEqual(self.second_job(p), "")
        p = self.run_of(HEAVY)
        self.assertEqual(p["need_mb"], HEAVY)
        self.assertIn("memory", self.second_job(p))
        self.assertEqual(self.run_of(LIGHT)["need_mb"], LIGHT)          # one of 27: an outlier again

    def test_a_stopped_run_that_went_over_still_counts(self):
        for _ in range(25):
            self.run_of(LIGHT)
        self.run_of(HEAVY, full=False, end="cut")
        self.assertEqual(self.run_of(LIGHT)["need_mb"], HEAVY)

    def test_few_runs_and_a_profile_of_before(self):
        self.run_of(HEAVY)
        for _ in range(3):
            p = self.run_of(LIGHT)
        self.assertEqual(p["need_mb"], HEAVY)          # under twenty runs the percentile is the highest
        del p["need_mb"]
        self.assertGreater(S.needs("cpu", p, W["memsize"], W["ncpu"], st=ST)["mem"], HEAVY << 20)

    def test_what_a_running_job_holds_is_never_booked_away(self):
        for _ in range(20):
            p = self.run_of(LIGHT)
        v = S.needs("cpu", p, W["memsize"], W["ncpu"], st=ST)
        free = lambda real: S.room(W, [dict(v, real=real)], ST)["memory"]
        self.assertEqual(free(0) - free(12 * GB), 12 * GB - v["mem"])


if __name__ == "__main__":
    unittest.main()
