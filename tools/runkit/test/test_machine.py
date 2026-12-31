#!/usr/bin/env python3
"""What the other runkit commands do with the recorder: name who uses the GPU, and go on when there is no recorder.
The recorder itself is tested in crates/runkit-tools (cargo test -p runkit-tools); here a stand-in prints a planted answer."""
import json, os, subprocess, sys, time, unittest

HERE = os.path.dirname(os.path.realpath(__file__))
BIN = os.path.join(HERE, "..", "bin")
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
import runkit_app, runkit_machine  # noqa: E402

DIR = os.path.join(os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(HERE, "..", "scratch"), "machine-%d-%d" % (os.getpid(), time.time()))


def user(name, owner="", **kw):
    return dict({"pid": 1, "name": name, "owner": owner}, **kw)


class Machine(unittest.TestCase):
    def setUp(self):
        os.makedirs(DIR, exist_ok=True)
        self.old = os.environ.get("MPK_RUNKIT_MACHINE_BIN")

    def tearDown(self):
        os.environ.pop("MPK_RUNKIT_MACHINE_BIN", None)
        if self.old is not None:
            os.environ["MPK_RUNKIT_MACHINE_BIN"] = self.old

    def plant(self, gpu, cpu=(), none=None):
        d = {"format": "runkit.machine-sample", "version": 1, "values": {}, "not_available": none or {}, "gpu_users": list(gpu), "cpu_users": list(cpu)}
        f = os.path.join(DIR, self.id().split(".")[-1])
        with open(f, "w") as h:
            h.write("#!/bin/sh\ncat <<'END'\n%s\nEND\n" % json.dumps(d))
        os.chmod(f, 0o755)
        os.environ["MPK_RUNKIT_MACHINE_BIN"] = f

    def sample(self, *more):
        p = subprocess.run([sys.executable, os.path.join(BIN, "runkit-contention"), "sample", "--json"] + list(more), stdout=subprocess.PIPE, universal_newlines=True, check=True)
        return json.loads(p.stdout)

    def gpu_reasons(self, d):
        return [x for x in d["over"] if "of the GPU" in x]

    def test_a_browser_on_the_gpu_is_named(self):
        self.plant([user("page-gpu", "Browser", gpu_pct=30.0), user("page-gpu", "Browser", gpu_pct=16.0), user("compositor", gpu_pct=2.0)])
        self.assertEqual(self.gpu_reasons(self.sample()), ["other programs use 48 % of the GPU, above 10 %: Browser (page-gpu) 46 %, compositor 2 %"])

    def test_a_little_use_and_the_own_program_are_no_reason(self):
        self.plant([user("compositor", gpu_pct=4.0), user("engine", gpu_pct=80.0)])
        self.assertEqual(self.gpu_reasons(self.sample("--own-re", "^engine$")), [])
        self.assertEqual(len(self.gpu_reasons(self.sample())), 1)
        self.assertEqual(self.gpu_reasons(self.sample("--gpu-max", "90")), [])

    def test_without_the_recorder_it_is_unknown_and_not_quiet_by_silence(self):
        os.environ["MPK_RUNKIT_MACHINE_BIN"] = os.path.join(DIR, "nowhere")
        d = self.sample()
        self.assertIsNone(d["gpu_users"])
        self.assertIn("not built", d["gpu_users_unknown"])
        self.assertEqual(subprocess.run([os.path.join(BIN, "runkit-machine"), "sample"], stderr=subprocess.DEVNULL).returncode, 4)
        self.plant([], none={"gpu.procs": "no GPU here"})
        self.assertEqual(self.sample()["gpu_users_unknown"], "no GPU here")

    def test_the_quiet_gate_says_who(self):
        self.plant([user("page-gpu", "Browser", gpu_pct=46.0)], [user("indexer", cpu_pct=300.0)])
        for say, probe in (("gpu 46.0 > 10 (Browser (page-gpu) 46 %)", "gpu=46 cpu=5"), ("cpu 400.0 > 200 (indexer 300 %)", "gpu=1 cpu=400")):
            q = {"window_s": 0.1, "interval_s": 0.01, "max_wait_s": 0, "gpu_max": 10, "cpu_max": 200, "probe_argv": ["/bin/echo", probe]}
            with self.assertRaises(runkit_app.Busy) as e:
                runkit_app.quiet(q)
            self.assertIn(say, str(e.exception))
        os.environ["MPK_RUNKIT_MACHINE_BIN"] = os.path.join(DIR, "nowhere")
        with self.assertRaises(runkit_app.Busy) as e:
            runkit_app.quiet(q)
        self.assertTrue(str(e.exception).endswith("cpu 400.0 > 200"), e.exception)

    def test_shares_of_one_program_add_up(self):
        rows = [user("a", cpu_pct=5.0), user("b", "App", cpu_pct=4.0), user("b", "App", cpu_pct=4.0), user("c", cpu_pct=0.1)]
        self.assertEqual(runkit_machine.said(rows, "cpu_pct"), "App (b) 8 %, a 5 %")


class Energy(unittest.TestCase):
    """Joules of the watched program by side: a row that reaches over a turn holds work of the other side."""

    def recording(self, rows):
        os.makedirs(DIR, exist_ok=True)
        f = os.path.join(DIR, self.id().split(".")[-1] + ".tsv")
        with open(f, "w") as h:
            h.write("# runkit.machine 1\n# rows\n")
            for up, joules in rows:           # up in seconds; UTC is 1000 s ahead of it
                e = "" if joules is None else "%d\t%d" % (joules * 1e9, joules * 1e9)
                h.write("s\t%d\t%d\t0\n" % (up * 1000, (up + 1000) * 1000))
                h.write("r\t%d\t1000\t1\t500.0\t9\t9\t9\t9%s\n" % (up * 1000, "\t" + e if e else "\t\t"))
        return runkit_machine.energy_rows(f)

    def test_each_side_gets_only_its_own_rows(self):
        rows = self.recording([(1, 2.0), (2, 2.0), (3, 9.0), (4, 3.0), (5, 3.0)])
        self.assertEqual(runkit_machine.power_between(rows, 1000, 1002), (2.0, 2.0))
        self.assertEqual(runkit_machine.power_between(rows, 1003, 1005), (3.0, 2.0))
        # the row from 2 to 3 lies over both edges and belongs to neither
        self.assertEqual(runkit_machine.power_between(rows, 1000, 1002.5), (2.0, 2.0))

    def test_the_processes_of_one_interval_are_one_row_and_one_stretch_of_time(self):
        os.makedirs(DIR, exist_ok=True)
        f = os.path.join(DIR, "two-processes.tsv")
        with open(f, "w") as h:                # a launcher and its child: the recorder writes their sum, and their number in the third field
            h.write("# runkit.machine 1\n# rows\ns\t1000\t1001000\t0\nr\t1000\t1000\t2\t500.0\t9\t9\t9\t9\t5000000000\t0\n")
        self.assertEqual(runkit_machine.power_between(runkit_machine.energy_rows(f), 1000, 1001), (5.0, 1.0))

    def test_energy_that_was_not_billed_is_no_value_and_never_0(self):
        rows = self.recording([(1, None), (2, None)])
        self.assertEqual(rows, [])
        self.assertIsNone(runkit_machine.power_between(rows, 1000, 1002))

    def test_a_side_gets_watts_and_joules_a_frame(self):
        import runkit_experiment as E

        class Tail:
            samples = [{"t": t, "frames": 50 * t} for t in range(0, 7)]
        rows = self.recording([(1, 2.0), (2, 2.0), (3, 9.0), (4, 3.0), (5, 3.0), (6, 3.0)])
        res = {"blocks": [{"arm": "base", "label": "", "window": [0, 2]}, {"arm": "cand", "label": "new", "window": [3, 6]}]}
        a = {"inrun": {"settle_s": 0}, "machine": {"frames": "frames"}}
        got = E.energy_told(res, rows, Tail, "inrun", a, lambda t: t + 1000)
        self.assertEqual(got["energy_w"], [["base", 2.0], ["new", 3.0]])
        self.assertEqual(got["energy_mj_frame"], [["base", 40.0], ["new", 60.0]])
        self.assertEqual(got["energy_minstr_frame"][0][0], "base")
        runs = [{"arm": "base", "verdict": "PASS", "report": {"energy_w": [["base", 2.0], ["new", 3.0]] * 4},
                 "blocks": [{"arm": "base", "label": "", "value": 0}, {"arm": "cand", "label": "new", "value": 0}] * 4}]
        plan = {"mode": "inrun", "arms": [{"label": "base"}, {"label": "new"}]}
        dec = {"min_n": 3, "equiv_pct": 1.0, "ci": 0.95}
        self.assertEqual(E.energy_judged(plan, runs, dec)["energy_w"]["new"]["decision"], "SLOWER")
        runs[0]["report"]["energy_w"] = [["base", 2.0], ["new", 2.0]] * 4
        self.assertNotIn(E.energy_judged(plan, runs, dec)["energy_w"]["new"]["decision"], ("SLOWER", "FASTER"))
        a["machine"] = {}
        self.assertNotIn("energy_mj_frame", E.energy_told(res, rows, Tail, "inrun", a, lambda t: t + 1000))


if __name__ == "__main__":
    unittest.main()
