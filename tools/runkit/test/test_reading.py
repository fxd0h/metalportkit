#!/usr/bin/env python3
"""Tests of the commands that answer from what is already recorded: runkit-compare fields, runkit-gpubusy, runkit-gpucap gain.
Each has a planted world with a known answer, and the same world with a fault that must be seen. Stdlib only; writes under $MPK_TEST_DIR."""
import json, os, subprocess, sys, unittest

HERE = os.path.dirname(os.path.realpath(__file__))
BIN = os.path.join(HERE, "..", "bin")
TEST = os.path.join(os.path.abspath(os.environ.get("MPK_TEST_DIR") or os.path.join(HERE, "..", "..", "..", "target", "mpk-test")), "reading-%d" % os.getpid())


def write(text, *p):
    p = os.path.join(TEST, *p)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)
    return p


def go(tool, *a):
    by = [] if tool == "runkit-passtimes" else [sys.executable]         # a shell script
    r = subprocess.run(by + [os.path.join(BIN, tool)] + [str(x) for x in a], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
    return r, json.loads(r.stdout) if r.stdout.startswith("{") else None


def log(ms, n=10, clock=1000, extra="", head="size 640x360\n"):
    out = [head]
    for i in range(n):
        out.append("2026-01-31T12:00:%02d.5Z sensors gpu_mhz=%d\n" % (i, clock))
        out.append("2026-01-31T12:00:%02dZ stats frame_ms=%.2f gpu_ms=%.2f%s\n" % (i + 1, ms + (i % 3) * 0.1, ms / 2, " x=1" if i > 4 else ""))
        if i == 2:
            out.append("2026-01-31T12:00:%02d.2Z scene ready\n" % (i + 1))
    return "".join(out) + extra


class Fields(unittest.TestCase):
    def world(self, name, a=(20, 21, 20.5), b=(16, 17, 16.5)):
        return [write(log(x), name, "%s-%d" % (g, i), "app.log") for g, v in (("a", a), ("b", b)) for i, x in enumerate(v)]

    def test_two_groups_that_are_apart_and_two_that_are_not(self):
        r, j = go("runkit-compare", "fields", "--json", "--field", "frame_ms", "--group", r"/(\w)-\d/", *self.world("apart"))
        self.assertEqual([(g["group"], g["logs"], round(g["fields"]["frame_ms"]["median"], 2)) for g in j["groups"]], [("a", 3, 20.6), ("b", 3, 16.6)])
        self.assertTrue(j["compared"][0]["told"])
        self.assertRegex(j["compared"][0]["apart"], r"told from noise \(sees 5\.\d+ %, measured 19\.\d %\)")
        r, j = go("runkit-compare", "fields", "--json", "--field", "frame_ms", "--group", r"/(\w)-\d/", *self.world("mixed", b=(16, 20.7, 16.5)))
        self.assertRegex(j["compared"][0]["apart"], r"CANNOT TELL \(sees .* more pairs? would see it")
        r, j = go("runkit-compare", "fields", "--json", "--field", "frame_ms", "--group", r"/(\w)-\d/", *self.world("two", a=(20, 20.1), b=(16, 16.1)))
        self.assertIn("CANNOT TELL", j["compared"][0]["apart"], "two a side, wholly apart: one series of three does that by luck")
        r, j = go("runkit-compare", "fields", "--json", "--field", "frame_ms", "--group", r"/(\w)-\d/", *self.world("one", a=(20,), b=(16,)))
        self.assertIn("no verdict", j["compared"][0]["apart"])

    def test_products_carried_values_and_named_groups(self):
        p = write(log(20, clock=1500), "carry", "x.log")
        r, j = go("runkit-compare", "fields", "--json", "--field", "gpu_ms*gpu_mhz", "--field", "gpu_ms/frame_ms", "--line", "stats", "--line", "sensors", p)
        m = j["logs"][0]["median"]
        self.assertEqual((m["gpu_ms*gpu_mhz"], round(m["gpu_ms/frame_ms"], 3)), (15000.0, 0.498))
        p = write("".join("took 1%d.5 ms\n" % i for i in range(3)), "carry", "y.log")
        r, j = go("runkit-compare", "fields", "--json", "--field", "took", "--line", r"took (?P<took>\S+) ms", p)
        self.assertEqual(j["logs"][0]["median"]["took"], 11.5)

    def test_window_after_last_and_where(self):
        p = write(log(20), "window", "x.log")
        n = lambda *a: go("runkit-compare", "fields", "--json", "--field", "frame_ms", *a, p)[1]["logs"][0]["samples"]
        self.assertEqual((n(), n("--last", "4"), n("--where", "x=1"), n("--after", "scene ready"), n("--after", "scene ready", "--window", "1:3")), (10, 4, 5, 7, 2))

    def test_a_log_under_other_conditions_is_left_out_and_named(self):
        good, bad, dead = write(log(20), "cond", "good.log"), write(log(9, head="size 1280x720\n"), "cond", "bad.log"), write("nothing\n", "cond", "dead.log")
        r, j = go("runkit-compare", "fields", "--json", "--field", "frame_ms", "--require", "size 640x360", good, bad, dead, os.path.join(TEST, "cond", "none.log"))
        self.assertEqual([len(j["logs"]), len(j["left_out"])], [1, 3])
        self.assertIn("no line matches size 640x360", j["left_out"][0]["why"])
        r, j = go("runkit-compare", "fields", "--json", "--field", "frame_ms", dead)
        self.assertEqual(r.returncode, 3)

    def test_the_folder_of_an_experiment(self):
        ad = write(json.dumps({"format": "runkit.experiment-adapter", "version": 1, "launch": ["true"], "samples": {"regex": r"^(\S+) stats (.*)$"}, "world_ready": "log:scene ready",
                               "window": {"start_s": 0, "end_s": 5}}), "exp", "adapter.json")
        for i, (arm, ms, verdict) in enumerate((("base", 20, "PASS"), ("cand", 16, "PASS"), ("cand", 5, "VOID"))):
            p = write(log(ms), "exp", "logs", "%d.log" % i)
            write(json.dumps({"arm": arm, "log": p, "verdict": verdict, "reasons": ["effect counter 0"]}), "exp", "out", "runs", "%02d-%s" % (i, arm), "run.json")
        r, j = go("runkit-compare", "fields", "--json", "--field", "gpu_ms", "--adapter", ad, os.path.join(TEST, "exp", "out"))
        self.assertEqual([(g["group"], g["logs"], g["fields"]["gpu_ms"]["median"]) for g in j["groups"]], [("base", 1, 10.0), ("cand", 1, 8.0)])
        self.assertIn("effect counter 0", j["left_out"][0]["why"])

    def test_a_measuring_that_disturbs_is_not_compared_with_a_plain_run(self):
        plain, timer, timer2 = (write(log(x, extra=e), "disturb", n, "app.log") for x, e, n in ((20, "", "a-1"), (26, "timer on disturbs=order,cost:4%\n", "b-1"), (27, "timer on disturbs=cost:5%,order\n", "c-1")))
        r, j = go("runkit-compare", "fields", "--json", "--field", "frame_ms", "--group", r"/(\w)-\d/", plain, timer)
        self.assertEqual((r.returncode, j["groups"], j["compared"]), (78, [], []))
        self.assertIn("cost,order", j["refused"])
        r, j = go("runkit-compare", "fields", "--json", "--field", "frame_ms", "--group", r"/(\w)-\d/", timer, timer2)
        self.assertEqual((r.returncode, len(j["compared"])), (0, 1), "made in the same way")

    def test_a_timer_that_changes_the_order_gives_no_ranking(self):
        """Seen: a frame was ranked by a timer that let its passes run one by one, and four people followed the chains it showed."""
        rows = ("timer: sampled frames 10\npipeline made handle=0x7f01 shaders=[vertex 01ab, fragment 02cd]\n"
                "pass row 1920x1080 color vertex 0.1000 fragment 2.0000 ms 2.1000 passes 10 list 0x7f01:44+0\n")
        plain, silent, order = (write(x + rows, "timer", n) for n, x in (("plain", "timer on disturbs=none\n"), ("silent", ""), ("order", "timer on disturbs=order,cost:4%\n")))
        self.assertEqual(go("runkit-passtimes", plain)[0].returncode, 0)
        r = go("runkit-passtimes", silent)[0]
        self.assertEqual(r.returncode, 0)
        self.assertIn("does not say whether its timer changes", r.stderr)
        for a in ([order], ["table", order]):
            r = go("runkit-passtimes", *a)[0]
            self.assertEqual((r.returncode, r.stdout), (4, ""), a)
            self.assertIn("its timer changed cost (4%), order", r.stderr)
        self.assertEqual(go("runkit-passtimes", order, "--disturbed-ok", "only the sizes are read")[0].returncode, 0)
        r = go("runkit-passtimes", "compare", "--a", plain, "--b", order, "--no-account", "a", "--no-account", "b")[0]
        self.assertEqual(r.returncode, 4)
        self.assertIn("not alike: A: nothing; B: cost (4%), order", r.stderr)

    def test_the_speed_gate_refuses_unlike_timers(self):
        ref, cand = ([write(h + "a\t%g\nb\t%g\n" % (5 + i / 100, 3 + i / 100), "gate", "%s%d.tsv" % (n, i)) for i in range(3)] for n, h in (("r", ""), ("c", "# disturbs=order\n")))
        self.assertEqual(go("runkit-speed-gate", "compare", "--ref", *ref, "--cand", *ref)[0].returncode, 0)
        r = go("runkit-speed-gate", "compare", "--ref", *ref, "--cand", *cand)[0]
        self.assertEqual(r.returncode, 78, r.stdout + r.stderr)

    def test_a_capture_that_is_not_whole_is_refused(self):
        t = os.path.dirname(write("index", "cap", "x.gputrace", "index"))
        write("p" * 1000, "cap", "x.gputrace", "MTLTexture-1")
        write(json.dumps({"files": {"index": 5, "MTLTexture-1": 1000}}), "cap", "x.gputrace.capture.json")
        for what, how in (("500 bytes of 1000", lambda p: os.truncate(p, 500)), ("MTLTexture-1: gone", os.remove)):
            how(os.path.join(t, "MTLTexture-1"))
            for cmd in ("inspect", "profile"):
                r = go("runkit-gpucap", cmd, t, "--out", os.path.join(TEST, "cap", "out"))[0]
                self.assertEqual(r.returncode, 78, r.stdout + r.stderr)
                self.assertIn(what, r.stdout + r.stderr)

    def test_wrong_use(self):
        p = write(log(20), "use", "x.log")
        for a in (["--field", "a b", p], ["--field", "x", "--where", "x~1", p], ["--field", "x"], ["--field", "x", "--line", "(", p], ["--field", "frame_ms", "--base", "nope", p]):
            self.assertEqual(go("runkit-compare", "fields", *a)[0].returncode, 2, a)


COLS = ("start", "duration", "channel-name", "frame-number", "process", "cmdbuffer-id", "encoder-id")


def table(schema, cols, rows):
    """An exported table: each value is written once, with an id, and by reference afterwards."""
    ids, out = {}, []
    for r in rows:
        cells = []
        for c, (fmt, raw) in zip(cols, r):
            k = (c, fmt, raw)
            if k in ids:
                cells.append('<v ref="%d"/>' % ids[k])
            else:
                ids[k] = len(ids) + 1
                cells.append('<v id="%d" fmt="%s">%s</v>' % (ids[k], fmt, raw))
        out.append("<row>%s</row>" % "".join(cells))
    return '<?xml version="1.0"?>\n<trace-query-result><node><schema name="%s">%s</schema>%s</node></trace-query-result>' % (
        schema, "".join("<col><mnemonic>%s</mnemonic></col>" % c for c in cols), "\n".join(out))


def recording(name, spans):
    """spans: (start us, length us, channel, encoder, command buffer, process)"""
    write(table("metal-gpu-intervals", COLS, [((str(a), str(a * 1000)), (str(d), str(d * 1000)), (ch, ch), ("Frame 1", "1"), (p, p), ("cb%d" % cb, str(cb)), ("e%d" % e, str(e)))
                                              for a, d, ch, e, cb, p in spans]), name, "metal-gpu-intervals.xml")
    write(table("metal-application-encoders-list", ("encoder-id", "encoder-label", "cmdbuffer-label"), [(("e%d" % e, str(e)), ("pass %d" % e, "x"), ("cb", "x")) for e in range(1, 5)]),
          name, "metal-application-encoders-list.xml")
    return os.path.join(TEST, name)


class Busy(unittest.TestCase):
    WORLD = [(0, 1000, "Compute", 1, 1, "app (7)"), (1200, 800, "Compute", 2, 1, "app (7)"), (1600, 800, "Fragment", 3, 1, "app (7)"), (3000, 1000, "Compute", 4, 2, "app (7)"),
             (0, 5000, "Fragment", 9, 9, "other (8)")]

    def test_known_world(self):
        r, j = go("runkit-gpubusy", recording("busy", self.WORLD), "--process", "app", "--json")
        self.assertEqual((j["window_ms"], j["busy_ms"], j["idle_ms"], j["gaps"], j["frames"]), (4.0, 3.2, 0.8, 2, 1))
        self.assertEqual({k: v["ms"] for k, v in j["at_once"].items()}, {"Compute": 2.4, "Fragment": 0.4, "Compute+Fragment": 0.4, "nothing": 0.8})
        self.assertEqual({k: v["ms"] for k, v in j["gaps_by_border"].items()}, {"between command buffers": 0.6, "same command buffer": 0.2})
        self.assertEqual((j["longest_gaps"][0]["after"], j["longest_gaps"][0]["before"]), ("pass 3", "pass 4"))
        self.assertEqual({x["name"]: x["ms"] for x in j["alone"]}, {"pass 1": 1.0, "pass 4": 1.0, "pass 2": 0.4, "pass 3": 0.4})
        self.assertEqual(j["other_processes_ms"], {"other (8)": 5.0})

    def test_a_chain_that_waits_shows_beside_the_same_work_at_once(self):
        chain = [(i * 1100, 1000, "Compute", i + 1, 1, "app (7)") for i in range(4)]
        at_once = [(i * 10, 1000, "Compute", i + 1, 1, "app (7)") for i in range(4)]
        a, b = (go("runkit-gpubusy", recording(n, w), "--process", "app", "--json")[1] for n, w in (("chain", chain), ("once", at_once)))
        self.assertGreater(a["alone_pct"], 90)
        self.assertLess(b["alone_pct"], 5)
        self.assertGreater(b["compute_depth_pct"]["4"], 90)

    def test_window_and_wrong_input(self):
        d = recording("cut", self.WORLD)
        self.assertEqual(go("runkit-gpubusy", d, "--process", "app", "--to", "0.0021", "--json")[1]["intervals"], 2)
        r, _ = go("runkit-gpubusy", d, "--process", "nope")
        self.assertEqual(r.returncode, 3)
        self.assertIn("app (7) (4)", r.stderr)
        write("<a><b>", "broken", "metal-gpu-intervals.xml")
        self.assertEqual(go("runkit-gpubusy", os.path.join(TEST, "broken"), "--process", "app")[0].returncode, 3)
        self.assertEqual(go("runkit-gpubusy", d)[0].returncode, 2)


def picture(name, value):
    """A 64 x 36 PNG of stripes; `value` moves its colours."""
    import struct
    import zlib
    raw = b"".join(b"\0" + bytes(min(255, x) for i in range(64) for x in (40 + i * 2, 90 + y, (i * 37 + y * 11) % 120 + value)) for y in range(36))
    part = lambda k, b: struct.pack(">I", len(b)) + k + b + struct.pack(">I", zlib.crc32(k + b))
    p = write("", name)
    with open(p, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", 64, 36, 8, 2, 0, 0, 0)) + part(b"IDAT", zlib.compress(raw)) + part(b"IEND", b""))
    return p


class Profile(unittest.TestCase):
    """runkit-gpucap profile and compare on a stand-in for gpudebug. The real tool against known work: test_gpuprofile.sh"""

    def profile(self, name, *a, **env):
        d = os.path.join(TEST, name)
        os.makedirs(d, exist_ok=True)
        fake = write("#!/bin/sh\nexec '%s' '%s' \"$@\"\n" % (sys.executable, os.path.join(HERE, "fake-gpudebug.py")), name, "gpudebug")
        os.chmod(fake, 0o755)
        no = write("#!/bin/sh\necho 'Timestamp  x'\n", name, "nolog")
        os.chmod(no, 0o755)
        e = dict(os.environ, MPK_GPUDEBUG=fake, MPK_FAKE_STATE=d, MPK_RUNKIT_JOBS_GPU_LOG_CMD=no, **env)
        r = subprocess.run([sys.executable, os.path.join(BIN, "runkit-gpucap"), "profile", "x.gputrace", "--out", os.path.join(d, "out")] + list(a), stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, universal_newlines=True, env=e, timeout=60)
        f = os.path.join(d, "out", "profile.json")
        return r, json.load(open(f)) if os.path.isfile(f) else None, os.path.join(d, "out")

    def test_executed_instructions_counters_and_programs(self):
        r, j, out = self.profile("prof", "--exec", "serial", "--gpu-state", "medium")
        self.assertEqual(r.returncode, 0, r.stdout)
        e = {x["label"]: x for x in j["encoders"]}
        self.assertEqual((e["resolve"]["instructions"], e["resolve"]["figures"]["F32 Limiter"], e["resolve"]["counters"]), (3793748, 91.35, {"alu_utilization": 80.0}))
        self.assertEqual(e["lit"]["counters"], {}, "too short for the counters: no figure, not 0")
        self.assertEqual([(p["pipeline_label"], p["calls"], p["instructions"]) for p in j["programs"]], [("resolve", 1, 3793748), ("lit pass", 2, 1000)])
        self.assertEqual(j["picture"]["verdict"], "NOT CHECKED")
        self.assertIn("picture=NOT_CHECKED", r.stdout)
        with open(os.path.join(out, "encoders.tsv")) as f:
            self.assertIn("alu_utilization", f.readline())

    def test_repeats_are_sessions_and_equal_ones_are_one(self):
        self.assertEqual(self.profile("rep", "--repeat", "3", MPK_FAKE_TIMES="1")[1]["repeats"], 3)
        r, j, _ = self.profile("same", "--repeat", "3")
        self.assertEqual(j["repeats"], 1)
        self.assertIn("one measurement", r.stdout)

    def test_a_replay_that_draws_something_else_is_refused(self):
        a, b = picture("live.png", 0), picture("other.png", 100)
        r, j, _ = self.profile("pic-ok", "--live", "/tex=" + a, MPK_FAKE_PICTURE=a)
        if "numpy" in str(j and j["picture"]):
            self.skipTest("framediff needs numpy")
        self.assertEqual((r.returncode, j["picture"]["verdict"]), (0, "OK"), r.stdout)
        r, j, _ = self.profile("pic-bad", "--live", "/tex=" + a, MPK_FAKE_PICTURE=b)
        self.assertEqual((r.returncode, j), (78, None), r.stdout)
        r, j, _ = self.profile("pic-anyway", "--live", "/tex=" + a, "--anyway", MPK_FAKE_PICTURE=b)
        self.assertEqual((r.returncode, j["picture"]["verdict"]), (0, "DIFFERS"))

    def test_a_restart_of_the_gpu_voids_it(self):
        import time
        log = write("#!/bin/sh\necho 'Timestamp  x'; echo '%s kernel GPURestartBegin x'\n" % time.strftime("%Y-%m-%d %H:%M:%S.000"), "restart", "log")
        os.chmod(log, 0o755)
        d = os.path.join(TEST, "restart")
        e = dict(os.environ, MPK_GPUDEBUG=os.path.join(d, "gpudebug"), MPK_FAKE_STATE=d, MPK_RUNKIT_JOBS_GPU_LOG_CMD=log)
        os.chmod(write("#!/bin/sh\nexec '%s' '%s' \"$@\"\n" % (sys.executable, os.path.join(HERE, "fake-gpudebug.py")), "restart", "gpudebug"), 0o755)
        r = subprocess.run([sys.executable, os.path.join(BIN, "runkit-gpucap"), "profile", "x.gputrace", "--out", os.path.join(d, "out")], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=e, timeout=60)
        self.assertEqual(r.returncode, 79, r.stdout)

    def test_compare(self):
        def prof(name, instr, ms_all, **more):
            e = [{"encoder": "ce0", "label": "blur", "nth": 1, "instructions": instr, "ms": ms_all[0], "ms_all": ms_all}]
            return write(json.dumps(dict({"format": "runkit.gpuprofile", "version": 1, "gpu_state": "medium", "exec": "serial", "device": "x", "picture": {"verdict": "OK"}, "encoders": e,
                                          "programs": [{"program": "cs", "pipeline": "@cps1", "pipeline_label": "blur", "calls": 1, "cost_pct": 1.0, "instructions": instr}]}, **more)), name, "profile.json")
        a, b, c = prof("ca", 1000, [2.0, 2.1]), prof("cb", 2000, [4.0, 4.1]), prof("cc", 1000, [2.05, 2.2])
        r, j = go("runkit-gpucap", "compare", a, b, "--json")
        self.assertEqual((j["encoders"][0]["instructions"]["pct"], j["encoders"][0]["ms"]["beyond_repeats"], j["programs"][0]["instructions"]["change"]), (100.0, True, 1000))
        self.assertFalse(go("runkit-gpucap", "compare", a, c, "--json")[1]["encoders"][0]["ms"]["beyond_repeats"])
        self.assertIsNone(go("runkit-gpucap", "compare", a, prof("cd", 1, [9.0]), "--json")[1]["encoders"][0]["ms"]["beyond_repeats"])
        r, j = go("runkit-gpucap", "compare", a, prof("ce", 1, [9.0], gpu_state="high"), "--json")
        self.assertEqual((r.returncode, len(j["refused"])), (78, 1))
        self.assertEqual(len(go("runkit-gpucap", "compare", a, prof("cf", 1, [9.0], picture={"verdict": "NOT CHECKED"}), "--json")[1]["warnings"]), 1)

    def test_figures_in_other_regions(self):
        sys.path.insert(0, os.path.join(HERE, "..", "lib"))
        import runkit_gpuprofile as G
        for x, want in (("87,72\u00a0%", 87.72), ("87.72 %", 87.72), ("3793748728", 3793748728), ("3,793,748,728", 3793748728), ("3.793.748", 3793748), ("0.0400 ms", 0.04), ("12 \u00b5s", 0.012),
                        ("32 x 32", "32 x 32"), ("Compute", "Compute"), ("100,00 %", 100.0), ("1.234,5 ms", 1234.5)):
            self.assertEqual(G.figure(x), want, x)

    def test_counters_where_encoders_overlap(self):
        sys.path.insert(0, os.path.join(HERE, "..", "lib"))
        import runkit_gpuprofile as G
        enc = lambda: [{"begin_ns": 0, "end_ns": 100}, {"begin_ns": 50, "end_ns": 200}]
        s = {"c": {"samples": [{"t": t, "v": 1.0 if t < 50 else 5.0 if t < 100 else 3.0} for t in range(0, 200, 10)]}}
        a, b = enc(), enc()
        G.add_counters(a, s, False)
        G.add_counters(b, s, True)
        self.assertEqual([x["counters"]["c"] for x in a], [1.0, 3.0], "only the time in which it ran alone")
        self.assertEqual(b[0]["counters"]["c"], 3.0)


GH = r"""#!/usr/bin/env python3
import json, os, sys
W = json.load(open(os.environ["MPK_RUNKIT_TEST_GH"])); a = sys.argv[1:]; k = " ".join(a)
def out(x): print(x if isinstance(x, str) else json.dumps(x)); sys.exit(0)
if a[:2] == ["pr", "view"]: out(next(p for p in W["prs"] if p["number"] == int(a[2])))
if a[:2] == ["pr", "list"]: out(W["merged"] if "merged" in a else [p for p in W["prs"] if p["state"] == "OPEN"])
if a[:2] == ["run", "list"]: out([{"databaseId": i, "workflowName": "CI", "event": "pull_request", "status": "x", "conclusion": ""} for i, s in enumerate(W["runs"]) if s == a[a.index("--commit") + 1]])
if a[:2] == ["run", "view"] and "--log-failed" in a: out("scripts\tStep\t2026-01-31T12:00:00.0Z ok   it finds the error\nscripts\tStep\t2026-01-31T12:00:01.0Z FAIL two is not one\n")
if a[:2] == ["run", "view"]: out({"jobs": W["jobs"][int(a[2])]})
if a[0] == "api" and "annotations" in a[1]: out(W["notes"].get(a[1].split("/")[4], []))
if a[0] == "api" and "/branches" in a[1]: out("\n".join(W["branches"]))
if a[:2] == ["pr", "merge"]:
    n = int(a[2]); p = next(p for p in W["prs"] if p["number"] == n); p["state"] = "MERGED"; p["mergeCommit"] = {"oid": "f" * 40}; W["branches"].remove(p["headRefName"]); W["did"] = k; json.dump(W, open(os.environ["MPK_RUNKIT_TEST_GH"], "w")); out("")
if a[:2] == ["run", "rerun"]: W.setdefault("again", []).append(k); json.dump(W, open(os.environ["MPK_RUNKIT_TEST_GH"], "w")); out("")
sys.exit("fake gh: " + k)
"""


class Requests(unittest.TestCase):
    def world(self, name):
        step = lambda c: {"name": "Step", "conclusion": c}
        job = lambda i, n, c, *s: {"name": n, "databaseId": i, "status": "completed" if c else "in_progress", "conclusion": c, "steps": [step(x) for x in s]}
        prs = [dict(number=n, title="t%d" % n, headRefName="b%d" % n, headRefOid=str(n) * 40, baseRefName="main", isDraft=False, mergeable="MERGEABLE", createdAt="", url="", state="OPEN") for n in range(1, 6)]
        prs[4]["mergeable"] = "CONFLICTING"
        w = {"prs": prs, "runs": ["1" * 40, "2" * 40, "3" * 40, "5" * 40], "merged": [{"number": 9, "headRefName": "old", "isCrossRepository": False}, {"number": 8, "headRefName": "gone", "isCrossRepository": False}],
             "jobs": [[job(10, "test", "success", "success"), job(11, "docs", "skipped")], [job(20, "test", "success", "success"), job(21, "scripts", "failure", "success", "failure"), job(22, "mac", "cancelled")],
                      [job(30, "test", "success", "success"), job(31, "mac", "failure")], [job(50, "test", "success", "success")]],
             "notes": {"10": [{"annotation_level": "warning", "message": "Node.js 20 is deprecated"}], "31": [{"annotation_level": "failure", "message": "The job was not acquired by Runner"}]},
             "branches": ["main", "b1", "b2", "b3", "b4", "b5", "old"]}
        f = write(json.dumps(w), "gh-" + name, "w.json")
        g = write(GH.replace("#!/usr/bin/env python3", "#!" + sys.executable), "gh-" + name, "gh")
        os.chmod(g, 0o755)
        os.environ.update(MPK_GH=g, MPK_RUNKIT_TEST_GH=f)
        return f

    def test_each_word(self):
        self.world("words")
        r, j = go("runkit-prs", "o/r", "--json")
        p = {x["pr"]: x for x in j["requests"]}
        self.assertEqual({k: v["is"] for k, v in p.items()}, {1: "GREEN", 2: "RED", 3: "NO-RUNNER", 4: "NO-CHECKS", 5: "CONFLICT"})
        self.assertEqual([(x["job"], x["step"], x["says"]) for x in p[2]["jobs"] if x["is"] == "failed"], [("scripts", "Step", ["FAIL two is not one"])])
        self.assertIn("Node.js 20 is deprecated", p[1]["notes"][0], "a warning behind a green check")
        self.assertIn("not acquired", p[3]["notes"][0])
        self.assertEqual(j["merged_branches_left"], [{"branch": "old", "pr": 9}])

    def test_merge_takes_only_the_tested_commit_when_it_is_green(self):
        f = self.world("merge")
        for n, sha in ((1, "2" * 40), (2, "2" * 40), (3, "3" * 40), (4, "4" * 40), (1, "1")):
            self.assertEqual(go("runkit-prs", "merge", "o/r", "--pr", n, "--tested", sha)[0].returncode, 78, (n, sha))
        r, _ = go("runkit-prs", "merge", "o/r", "--pr", 1, "--tested", "1" * 10)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("merged=yes pr=1 commit=ffffffffff branch=gone", r.stdout)
        with open(f) as h:
            self.assertIn("--match-head-commit " + "1" * 40, json.load(h)["did"])

    def test_again_starts_only_what_had_no_machine(self):
        f = self.world("again")
        r, _ = go("runkit-prs", "again", "o/r", "--pr", 2)
        self.assertIn("again=1 failed_for_a_real_reason=1", r.stdout)
        with open(f) as h:
            self.assertEqual(json.load(h)["again"], ["run rerun -R o/r --job 22"])


class Loose(unittest.TestCase):
    def test_what_is_in_no_build(self):
        d = os.path.join(TEST, "repo")
        os.makedirs(d)
        env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="a", GIT_AUTHOR_EMAIL="a@b", GIT_COMMITTER_NAME="a", GIT_COMMITTER_EMAIL="a@b")

        def git(*a):
            r = subprocess.run(["git", "-C", d] + list(a), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, env=env)
            self.assertEqual(r.returncode, 0, r.stdout)
            return r.stdout.strip()

        def commit(name, text, title):
            with open(os.path.join(d, name), "w") as f:
                f.write(text)
            git("add", name), git("commit", "-q", "-m", title)
        git("init", "-q", "-b", "build")
        commit("base", "x\n", "base")
        for b, f in (("copied", "one"), ("forgotten", "two"), ("changed", "three")):
            git("checkout", "-q", "-b", b, "build")
            commit(f, f + "\n", "add " + f)
        git("checkout", "-q", "-b", "inside", "forgotten")
        git("checkout", "-q", "forgotten")
        commit("two-b", "more\n", "more of two")
        git("checkout", "-q", "build")
        commit("other", "o\n", "other")
        git("cherry-pick", "copied")                                    # another hash, the same change
        commit("three", "three, mended\n", "add three")
        r, j = go("runkit-loose", "--repo", d, "--into", "build", "--json")
        b = {x["branch"]: x for x in j["branches"]}
        self.assertEqual((r.returncode, sorted(b)), (1, ["changed", "forgotten"]))
        self.assertEqual([(c["title"], c["title_is_there"]) for c in b["changed"]["commits"]], [("add three", True)])
        self.assertEqual((b["forgotten"]["loose"], b["forgotten"]["also_in"]), (2, ["inside"]))
        self.assertEqual(j["worktrees"], [])
        write("half\n", "repo", "half-done")
        j = go("runkit-loose", "--repo", d, "--into", "build", "--into", "changed", "--into", "forgotten", "--json")[1]
        self.assertEqual((j["branches"], j["worktrees"][0]["new"]), ([], 1))
        self.assertEqual(go("runkit-loose", "--repo", d, "--into", "nope")[0].returncode, 3)
        # by itself: `runkit jobs` starts the look, and the next one says it
        import time
        cf = write('[loose]\nrepo = "%s"\ninto = "build"\n' % d, "loose.toml")
        e = dict({k: v for k, v in os.environ.items() if not k.startswith(("MPK_", "RUNKIT_"))}, MPK_RUNKIT_HOME=os.path.join(TEST, "loose-home"), MPK_RUNKIT_CONFIG=cf)
        jobs = lambda: subprocess.run([sys.executable, os.path.join(BIN, "runkit"), "jobs"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, env=e).stdout
        self.assertIn("LOOSE not looked at yet", jobs())
        for _ in range(100):
            if os.path.exists(os.path.join(TEST, "loose-home", "loose.json")):
                break
            time.sleep(0.1)
        self.assertIn("LOOSE 2 branch(es) and 1 worktree(s) hold work that is not in build", jobs())


class Outside(unittest.TestCase):
    def test_a_program_of_somebody_else_sees_nothing_of_ours(self):
        repo = os.path.join(TEST, "private")
        subprocess.run(["git", "init", "-q", repo], check=True)
        secret, free = write("the secretgame notes\n", "private", "notes.md"), write("a question\n", "private", "question.txt")
        e = dict(os.environ, MPK_RUNKIT_HOME=os.path.join(TEST, "home-out"), OUR_ROOT=repo, OUR_TOKEN="x1y2")

        def run(*a):
            return subprocess.run([sys.executable, os.path.join(BIN, "runkit"), "outside"] + list(a), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=e, cwd=repo)
        r = run("--", "cat", "notes.md")
        self.assertEqual(r.returncode, 78)
        self.assertIn("inside the repository", r.stderr)
        self.assertEqual(run("--word", "secretgame", "--", "echo", "about SecretGame").returncode, 78)
        self.assertEqual(run("--word", "secretgame", "--give", secret, "--", "true").returncode, 78)
        self.assertEqual(run("--", "sh", "-c", "cat %s" % secret).returncode, 78, "a path inside the text of a shell")
        if repo_top(TEST):                               # the tests' folder lies in this repository: such a home is refused too
            r = run("--", "true")
            self.assertEqual(r.returncode, 78)
            self.assertIn("lies inside the repository", r.stderr)
        # the same with a home that counts as outside
        drive = ("import sys; sys.path[:0] = %r; import runkit_outside as O; real, home = O.repo_of, %r; O.repo_of = lambda p: None if O.os.path.realpath(p).startswith(home) else real(p); sys.exit(O.main(sys.argv[1:]))"
                 % ([os.path.join(HERE, "..", "lib"), os.path.join(HERE, "..", "..", "lib")], os.path.realpath(e["MPK_RUNKIT_HOME"])))
        r = subprocess.run([sys.executable, "-c", drive, "--word", "secretgame", "--give", free, "--", "sh", "-c", "pwd; ls; env; exit 5"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=e, cwd=repo)
        self.assertEqual(r.returncode, 5, r.stderr)
        self.assertIn("question.txt", r.stdout.split())
        self.assertNotIn("notes.md", r.stdout)
        for x in ("OUR_ROOT", "OUR_TOKEN", "x1y2", repo + "\n"):
            self.assertNotIn(x, r.stdout)
        self.assertIn("OUR_ROOT", r.stderr)


def repo_top(p):
    r = subprocess.run(["git", "-C", p, "rev-parse", "--show-toplevel"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
    return r.stdout.strip()


if __name__ == "__main__":
    os.makedirs(TEST, exist_ok=True)
    unittest.main(verbosity=1)
