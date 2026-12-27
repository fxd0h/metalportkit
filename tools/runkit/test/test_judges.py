#!/usr/bin/env python3
"""What an experiment judges decides what may run beside it (lib/runkit_judges.py). Real jobs in a home of their own; no result depends on time:
every program runs until the test lets it go."""
import json, os, shutil, subprocess, sys, time, unittest
HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)
LIB = os.path.join(ROOT, "lib")
WORK = os.path.join(os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(ROOT, "scratch"), "judges-%d" % os.getpid())
sys.path[:0] = [LIB, HERE]
import test_experiment as X  # noqa: E402
import runkit_experiment as E  # noqa: E402

HOLD = """
import os, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import runkit_judges as J
go = sys.argv[3]
with J.Told({"judges": sys.argv[2], "name": "held"}):
    p = subprocess.Popen(["sh", "-c", 'while [ ! -e "$0" ]; do sleep 0.1; done', go, "the-drawing-program"])
    open(go + ".up", "w").close()
    p.wait()
"""


class Queue(unittest.TestCase):
    def setUp(self):
        self.d = os.path.join(WORK, self.id().split(".")[-1])
        os.makedirs(self.d)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("MPK_RUNKIT", "MPK_HOME"))}
        with open(os.path.join(self.d, "c.toml"), "w") as f:
            f.write('[heavy]\nbusy_pattern = "the-drawing-program"\npoll = 1\n')
        self.env.update(MPK_HOME=self.d, MPK_RUNKIT_HOME=self.d + "/home", MPK_RUNKIT_CONFIG=self.d + "/c.toml", MPK_RUNKIT_LOOKS="1", MPK_RUNKIT_SCHED_POLL="0.3",
                        MPK_RUNKIT_MEM_FAKE="memsize_mb=24576,wired_mb=3072,avail_mb=15360,gpu_limit_mb=16384,gpu_inuse_mb=0,foreign_mb=5000,ncpu=15")

    def until(self, f):
        end = time.time() + 600                         # only against hanging
        while not f() and time.time() < end:
            time.sleep(0.1)
        return f()

    def rec(self, j):
        with open(os.path.join(self.d, "home", "jobs", j + ".json")) as f:
            return json.load(f)

    def beside(self, judges):
        """-> the job that is handed in while an experiment of this kind runs outside the queue, after it has looked twice, and why it waits; then after it."""
        go = self.d + "/go"
        p = subprocess.Popen([sys.executable, "-c", HOLD, LIB, judges, go], env=self.env)
        self.assertTrue(self.until(lambda: os.path.exists(go + ".up")))
        o = subprocess.run([ROOT + "/bin/runkit", "start", "--class", "cpu", "--need-mb", "100", "--json", "--", "true"], env=self.env, capture_output=True, text=True).stdout
        j = json.loads(o.strip().split("\n")[-1])["id"]
        looks = os.path.join(self.d, "home", "jobs", j + ".looks")
        self.until(lambda: self.rec(j)["state"] == "finished" or os.path.exists(looks) and os.path.getsize(looks) >= 2)
        r = self.rec(j)
        open(go, "w").close()
        p.wait()
        self.assertTrue(self.until(lambda: self.rec(j)["state"] == "finished"))
        return r["state"], r["waiting"]

    def test_time_closes_the_queue(self):
        state, why = self.beside("time")
        self.assertEqual(state, "queued")
        self.assertIn("an experiment that judges time runs (held", why)

    def test_memory_does_not(self):
        self.assertNotEqual(self.beside("memory")[0], "queued")

    def test_it_is_booked_as_a_job(self):
        """Run by hand it puts itself into the queue, once, with the memory the adapter names; one that judges time does not."""
        for judges, kinds in (("memory", ["experiment-fake"]), ("time", [])):
            d = "%s/%s" % (self.d, judges)
            X.adapter(d, judges=judges, need_mb=200, **({"metric": {"field": "tris", "unit": "count"}} if judges == "memory" else {}))
            X.arms(d, [("base", "-"), ("slow", "NO_SUCH_SWITCH=1")])       # void before the first run: only the booking is asked here
            shutil.rmtree(os.path.join(self.d, "home", "jobs"), ignore_errors=True)
            r = subprocess.run([sys.executable, X.BIN, "run", "--adapter", d + "/adapter.json", "--arms", d + "/arms.tsv", "--out", d + "/out", "--binary", X.FAKE], env=self.env, capture_output=True, text=True)
            self.assertIn("EXPERIMENT", (r.stdout + r.stderr).upper())
            jobs = [n[:-5] for n in os.listdir(os.path.join(self.d, "home", "jobs")) if n.endswith(".json") and ".env" not in n] if os.path.isdir(os.path.join(self.d, "home", "jobs")) else []
            self.assertEqual([self.rec(j)["kind"] for j in jobs], kinds, r.stdout + r.stderr)
            self.assertEqual([(self.rec(j)["need_mb"], self.rec(j)["no_hold"]) for j in jobs], [(200, "an experiment")] * len(kinds))


class Verdict(unittest.TestCase):
    def judged(self, **over):
        d = os.path.join(WORK, self.id().split(".")[-1])
        a = E.load_adapter(X.adapter(d, **over))
        arm = lambda n: {"label": n, "void": False, "findings": [], "env_hash": n, "binary_sha": "b1"}
        plan = {"mode": "abab", "context": "play", "differing": ["APP_X"], "inrun_refused": [], "arms": [arm("base"), arm("cand")]}
        a["judges"] = over.get("judges") or "picture"
        return E.judge(plan, [X.fake_run(i, "base", "fast", 43.5 + i * .1) for i in range(3)] + [X.fake_run(3 + i, "cand", "fast", 40 + i * .1) for i in range(3)], a)

    def test_a_picture_experiment_says_nothing_about_speed(self):
        v = self.judged()
        self.assertEqual((v["verdict"], v["comparisons"][0]["decision"], v["numbers"]), ("PASS", "NOT JUDGED", []))
        self.assertNotIn("delta", v["comparisons"][0])

    def test_time_and_memory_are_judged(self):
        self.assertEqual(self.judged(judges="time")["comparisons"][0]["decision"], "FASTER")
        self.assertNotEqual(self.judged(judges="memory", metric={"field": "tris", "unit": "MB"})["comparisons"][0]["decision"], "NOT JUDGED")

    def test_wrong_adapters_are_refused(self):
        for over, word in (({"judges": "speed"}, "one of time"), ({"judges": "picture"}, "no key `picture`"), ({"judges": "memory"}, "metric is a time")):
            with self.assertRaises(E.EngineError) as x:
                E.load_adapter(X.adapter(os.path.join(WORK, "wrong"), **over))
            self.assertIn(word, str(x.exception))


if __name__ == "__main__":
    os.makedirs(WORK, exist_ok=True)
    try:
        sys.exit(not unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromModule(sys.modules["__main__"])).wasSuccessful())
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
