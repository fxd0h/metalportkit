"""runkit-critpath bottlenecks: what it refuses, what it says is missing, its sums, against a stand-in for xctrace with tables written
by hand; and, with MPK_RUNKIT_LIVE_XCTRACE=1 on a Mac with Instruments, against four programs whose brake is known."""
import json, os, random, signal, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "runkit-critpath")

STUB = r'''
import os, sys, time
a = sys.argv[1:]
opt = lambda n: a[a.index(n) + 1]
if a[0] == "record":
    with open(os.environ["MPK_STUB_LOG"], "a") as f:
        f.write("record %s %s\n" % (os.path.basename(opt("--output")), opt("--attach")))
    if os.environ.get("MPK_STUB_KILL") and os.path.basename(opt("--output")).startswith(os.environ["MPK_STUB_KILL"]):
        os.kill(int(opt("--attach")), 9)
    os.makedirs(opt("--output"))
    sys.exit(0)
pid, table = os.environ["MPK_STUB_PID"], opt("--xpath").split('"')[-2]
with open(os.environ["MPK_STUB_LOG"], "a") as f:
    f.write("export %s\n" % table)
col = lambda names: "<schema>%s</schema>" % "".join("<col><mnemonic>%s</mnemonic></col>" % n for n in names)
who = lambda: '<thread fmt="worker-3 0x1f (app, pid: %s)"/><process fmt="app (%s)"/>' % (pid, pid)
rows = []
if table == "MetricTable":
    head = col(["timestamp", "duration", "pmi-event", "thread", "process", "metric-value"])
    # two slices of 1 ms, one at 0 and one 1 s later: a hole; the second has three times the cycles
    for start, cyc, data in ((0, 1000, "0.9"), (1000000000, 3000, "0.5")):
        for ev, v in (("cycle", str(cyc)), ("memory_miss", data), ("memory_miss_executing", "0.0")):
            rows.append('<start-time>%d</start-time><duration>1000000</duration><string>%s</string>%s<fixed-decimal>%s</fixed-decimal>' % (start, ev, who(), v))
else:
    head = col(["time", "thread", "process", "core", "stack"])
    for start, fn in ((500000, "chase"), (1000500000, "spin")):
        rows.append('<sample-time>%d</sample-time>%s<core fmt="CPU 1 (P Core)"/><backtrace><frame id="f%d" name="%s"><binary id="b%d" name="app" path="/x"/></frame></backtrace>' % (start, who(), start, fn, start))
print("<r><node>%s%s</node></r>" % (head, "".join("<row>%s</row>" % r for r in rows)))
'''


class Stand(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="bottlenecks-")
        with open(os.path.join(self.d, "stub.py"), "w") as f:
            f.write(STUB)
        modes = [{"name": m, "display_name": m} for m in ("bottlenecks", "processing", "delivery", "x_sampling")]
        with open(os.path.join(self.d, "bottleneck.json"), "w") as f:
            json.dump({"name": "bottleneck", "modes": modes}, f)
        self.p = subprocess.Popen(["sleep", "60"])
        self.log = os.path.join(self.d, "log")
        self.env = dict(os.environ, MPK_RUNKIT_XCTRACE_CMD="%s %s" % (sys.executable, os.path.join(self.d, "stub.py")),
                        MPK_RUNKIT_RECOUNT_DIR=self.d, MPK_RUNKIT_XCTRACE_NAME="no-such-recorder", MPK_RUNKIT_DUMPS_TEMP=self.d,
                        MPK_STUB_PID=str(self.p.pid), MPK_STUB_LOG=self.log)

    def tearDown(self):
        self.p.kill()
        self.p.wait()
        subprocess.run(["rm", "-rf", self.d])

    def run_tool(self, *args, **env):
        r = subprocess.run(["bash", TOOL, "bottlenecks"] + list(args), env=dict(self.env, **env), capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout, r.stderr

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return f.read().split("\n")[:-1]

    def test_refuses_without_the_process_and_records_nothing(self):
        gone = subprocess.Popen(["true"])
        gone.wait()
        for who in (str(gone.pid), "no-such-program-name", "1"):
            rc, out, err = self.run_tool(who, "--out", os.path.join(self.d, "o"))
            self.assertEqual(rc, 2, out + err)
        for bad in (["--modes", "x_sampling"], ["--modes", "nothing"], ["--seconds", "0"]):
            self.assertEqual(self.run_tool(str(self.p.pid), *bad)[0], 2, bad)
        self.assertEqual(self.calls(), [])

    def test_records_all_first_and_sums_by_cycles(self):
        out_dir, js = os.path.join(self.d, "o"), os.path.join(self.d, "r.json")
        rc, out, err = self.run_tool(str(self.p.pid), "--out", out_dir, "--modes", "processing,delivery", "--json", js)
        self.assertEqual(rc, 0, out + err)
        kinds = [c.split()[0] for c in self.calls()]
        self.assertEqual(kinds, ["record"] * 2 + ["export"] * 4)            # the program is needed for the records only
        with open(js) as f:
            r = json.load(f)["modes"]["processing"]
        self.assertAlmostEqual(r["all"]["metrics"]["memory_miss"], (1000 * .9 + 3000 * .5) / 4000)
        self.assertAlmostEqual(r["covered_s"], .002)
        self.assertAlmostEqual(r["largest_hole_s"], .999)
        self.assertEqual([(x["name"], round(x["share"], 2)) for x in r["by_function"]], [("spin", .75), ("chase", .25)])
        self.assertEqual(r["by_thread"][0]["name"], "worker")
        self.assertIn("largest: not said", out)
        self.assertEqual([f for f in os.listdir(out_dir) if f.endswith(".xml")], [])

    def test_a_process_that_goes_away_ends_the_recording(self):
        out_dir = os.path.join(self.d, "o")
        rc, out, err = self.run_tool(str(self.p.pid), "--out", out_dir, MPK_STUB_KILL="processing")
        self.assertEqual(rc, 3, out + err)
        self.assertEqual([c for c in self.calls() if c.startswith("record")], ["record processing.trace %d" % self.p.pid])
        self.assertIn("MISSING bottlenecks: not recorded", out)
        self.assertIn("MISSING delivery: not recorded", out)


@unittest.skipUnless(os.environ.get("MPK_RUNKIT_LIVE_XCTRACE") == "1" and sys.platform == "darwin", "live recordings: MPK_RUNKIT_LIVE_XCTRACE=1 on a Mac with Instruments")
class Live(unittest.TestCase):
    """Each program has one brake; the tool has to name it."""
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix=".brakes-", dir=os.environ.get("MPK_RUNKIT_TEST_DIR") or HERE)
        random.seed(1)
        n, body = 40960, 390                        # 1.56 KB a block, 64 MB
        order = list(range(n))
        random.shuffle(order)
        following = {order[i]: order[i + 1] for i in range(n - 1)}
        with open(os.path.join(cls.d, "chain.s"), "w") as f:
            f.write(".text\n.p2align 6\n.globl _chain\n_chain:\n b Lb%d\n" % order[0])
            for i in range(n):
                f.write("Lb%d:\n" % i + "".join(" add x%d, x%d, #1\n" % (1 + k % 7, 1 + k % 7) for k in range(body)))
                f.write(" b Lb%d\n" % following[i] if i in following else " subs x0, x0, #1\n b.eq 1f\n b _chain\n1: ret\n")
        cls.exe = os.path.join(cls.d, "brakes")
        subprocess.run(["clang", "-O2", "-o", cls.exe, os.path.join(HERE, "bottleneck-fixture", "brakes.c"), os.path.join(cls.d, "chain.s")],
                       check=True, env=dict(os.environ, TMPDIR=cls.d + "/"))

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["rm", "-rf", cls.d])

    def check(self, kind, key):
        p = subprocess.Popen([self.exe, kind, "300"], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(p.stdout.readline().strip(), "ready")
            time.sleep(1)
            js = os.path.join(self.d, kind + ".json")
            r = subprocess.run(["bash", TOOL, "bottlenecks", str(p.pid), "--out", os.path.join(self.d, kind), "--json", js], capture_output=True, text=True, timeout=900)
            self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-2000:])
            with open(js) as f:
                rep = json.load(f)
            b = rep["brake"]
            named = {k: v for k, v in b.items() if k != "fetch, not cache" and v is not None}
            self.assertTrue(max(named, key=named.get).startswith(key), b)
            print("\n%s: %s, program needed %.0f s" % (kind, {k.split()[0]: round(100 * v, 1) for k, v in b.items()}, rep["program_needed_s"]))
        finally:
            p.kill()
            p.wait()
            p.stdout.close()

    def test_code(self):
        self.check("code", "code not there")

    def test_data(self):
        self.check("data", "data not there")

    def test_branch(self):
        self.check("branch", "wrong branches")

    def test_plain(self):
        self.check("plain", "plain work")


if __name__ == "__main__":
    unittest.main()
