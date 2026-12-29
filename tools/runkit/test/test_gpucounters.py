"""runkit-gpubusy counters: what it refuses, how it reads a counter table and what it sums, on tables written by hand; and, with
MPK_RUNKIT_LIVE_XCTRACE=1 on a Mac with Instruments and a GPU, against three GPU programs whose brake is known."""
import json, os, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
import runkit_gpucounters as G  # noqa: E402

TOOL = os.path.join(HERE, "..", "bin", "runkit-gpubusy")


def table(rows):
    """An exported counter table as xctrace writes it: a value is written once and referred to by id afterwards."""
    ids, out = {}, []

    def one(tag, key, fmt, body):
        if (tag, key) in ids:
            return '<%s ref="%d"/>' % (tag, ids[tag, key])
        ids[tag, key] = len(ids) + 1
        return '<%s id="%d" fmt="%s">%s</%s>' % (tag, ids[tag, key], fmt, body, tag)

    for t, name, v in rows:
        out.append("<row>%s<duration>5</duration>%s<formatted-label ref=\"999\"/>%s</row>" % (one("start-time", t, t, t), one("gpu-counter-name", name, name, "1." + name), one("fixed-decimal", v, v, v)))
    return "\n".join(out) + "\n"


class Tables(unittest.TestCase):
    def test_reads_refs_and_names_the_busiest_unit_and_the_empty_cores(self):
        rows = []
        # four windows of 50 us: memory is highest in three, arithmetic in one; the cores stand empty in two
        for w, mem, alu, occ in ((0, 90, 10, 5), (1, 80, 20, 5), (2, 70, 20, 50), (3, 10, 60, 80)):
            rows += [(w * 50000, "Memory Limiter", mem), (w * 50000, "ALU Limiter", alu), (w * 50000, "Total Occupancy", occ), (w * 50000, "Top Performance Limiter", 99)]
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "c.xml")
            with open(f, "w") as h:
                h.write(table(rows))
            counters = G.read_counters(f, 50000)
        rep = G.analyse(counters, [(0, 100000, "Compute light"), (100000, 200000, "Fragment")], 50000, 10)
        self.assertEqual(rep["windows"], 4)
        self.assertEqual([(b["unit"], b["share"]) for b in rep["busiest"]], [("Memory Limiter", .75), ("ALU Limiter", .25)])
        self.assertEqual(rep["cores"]["under_10"], .5)
        steps = {s["step"]: s for s in rep["steps"]}
        self.assertEqual((steps["Compute light"]["limiter"], steps["Compute light"]["limiter_mean"], steps["Compute light"]["empty_share"]), ("Memory Limiter", 85, 1))
        self.assertIsNone(G.analyse(counters, [(10**9, 10**9 + 1000, "elsewhere")], 50000, 10))         # no window with work: no report
        self.assertIsNone(G.analyse({}, [(0, 100000, "x")], 50000, 10))

    def test_full_cores_are_not_launching_and_a_quiet_gpu_has_no_busy_unit(self):
        counters = {"Compute Shader Launch Limiter": {0: (99, 1), 1: (99, 1), 2: (1, 1)}, "ALU Limiter": {0: (80, 1), 1: (30, 1), 2: (2, 1)},
                    "Total Occupancy": {0: (90, 1), 1: (10, 1), 2: (1, 1)}}
        rep = G.analyse(counters, [(0, 150000, "Compute x")], 50000, 5)
        self.assertEqual({b["unit"]: round(b["share"], 2) for b in rep["busiest"]}, {"ALU Limiter": .33, "Compute Shader Launch Limiter": .33, G.NONE: .33})

    def test_refuses_without_the_process(self):
        gone = subprocess.Popen(["true"])
        gone.wait()
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, MPK_RUNKIT_XCTRACE_CMD="false")
            for who in (str(gone.pid), "no-such-program-name"):
                r = subprocess.run([sys.executable, TOOL, "counters", who, "--out", os.path.join(d, "o")], capture_output=True, text=True, env=env, timeout=60)
                self.assertEqual(r.returncode, 2, r.stderr)
            self.assertEqual(os.listdir(d), [])


@unittest.skipUnless(os.environ.get("MPK_RUNKIT_LIVE_XCTRACE") == "1" and sys.platform == "darwin", "live recordings: MPK_RUNKIT_LIVE_XCTRACE=1 on a Mac with Instruments")
class Live(unittest.TestCase):
    """Each program has one brake; the busiest unit has to be of its kind."""
    KINDS = {"memory": ("MMU", "Last Level Cache", "Memory"), "arithmetic": ("ALU", "Instruction", "F32", "Control Flow"), "launch": ("Launch", "no unit busy")}

    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix=".gpu-brakes-", dir=os.environ.get("MPK_RUNKIT_TEST_DIR") or HERE)
        cls.exe = os.path.join(cls.d, "load")
        subprocess.run(["clang", "-O2", "-fobjc-arc", "-framework", "Foundation", "-framework", "Metal", "-o", cls.exe, os.path.join(HERE, "gpu-fixture", "load.m")],
                       check=True, env=dict(os.environ, TMPDIR=cls.d + "/"))

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["rm", "-rf", cls.d])

    def check(self, kind):
        p = subprocess.Popen([self.exe, kind, "900"], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(p.stdout.readline().strip(), "ready")
            time.sleep(2)
            r = subprocess.run([sys.executable, TOOL, "counters", str(p.pid), "--out", os.path.join(self.d, kind)], capture_output=True, text=True, timeout=1200)
            self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-2000:])
            with open(os.path.join(self.d, kind, "report.json")) as f:
                rep = json.load(f)
            unit = rep["busiest"][0]["unit"]
            print("\n%s: %s in %.0f %%; step %s" % (kind, unit, 100 * rep["busiest"][0]["share"], rep["steps"][0]["step"]))
            self.assertTrue(any(k in unit for k in self.KINDS[kind]), rep["busiest"][:3])
            self.assertIn("step-" + kind, rep["steps"][0]["step"])
            if kind == "launch":                    # tiny work shows as empty cores, whatever stands highest
                self.assertGreater(rep["cores"]["under_10"], .9, rep["cores"])
        finally:
            p.kill()
            p.wait()
            p.stdout.close()

    def test_memory(self):
        self.check("memory")

    def test_arithmetic(self):
        self.check("arithmetic")

    def test_launch(self):
        self.check("launch")


if __name__ == "__main__":
    unittest.main()
