#!/usr/bin/env python3
"""Tests of metalportkit_mcp against the real commands, on the synthetic world of blind/make_world.py. Run: python3 tests/test_server.py
Each judging tool is asked about a world with a planted fault and about the same world without it: it must tell them apart.
Writes under $MPK_TEST_DIR (default target/mpk-test, git-ignored), never a system temp folder; the world stays there."""
import json, os, shutil, subprocess, sys, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "..", "metalportkit_mcp.py")
MAKE = os.path.join(HERE, "blind", "make_world.py")
SCRATCH = os.path.join(os.path.abspath(os.environ.get("MPK_TEST_DIR") or os.path.join(HERE, "..", "..", "..", "target", "mpk-test")), "agent-mcp")
REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
META = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}
sys.path.insert(0, os.path.join(HERE, ".."))
import metalportkit_mcp as M  # noqa: E402


class Server:
    def __init__(self, env):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("MPK_", "RUNKIT_"))}
        self.p = subprocess.Popen([sys.executable, SERVER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=dict(e, **env))
        self.n = 0

    def raw(self, line):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())

    def rpc(self, method, params=None):
        self.n += 1
        return self.raw(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}))

    def call(self, tool, **args):
        r = self.rpc("tools/call", {"name": tool, "arguments": args})["result"]
        return r["content"][0]["text"] if r["isError"] else r["structuredContent"]

    def close(self):
        self.p.stdin.close()
        self.p.wait(10)
        self.p.stdout.close()


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(SCRATCH, exist_ok=True)
        cls.w = w = os.path.join(SCRATCH, "w-%d-%d" % (os.getpid(), time.time()))
        subprocess.run([sys.executable, MAKE, w, "--start"], check=True, stdout=subprocess.DEVNULL)
        with open(os.path.join(w, "tasks.json")) as f:
            q = json.load(f)
        tasks, cls.ask = {t["id"]: t["env"] for t in q}, {t["id"]: t["ask"] for t in q}
        cls.env = tasks["T03"]
        cls.idle, cls.busy = Server(cls.env), Server(tasks["T01"])
        cls.app = next(p for p in (os.path.join(w, "bins", d, "app") for d in os.listdir(os.path.join(w, "bins"))) if p in cls.ask["T07"])

    @classmethod
    def tearDownClass(cls):
        cls.idle.close(), cls.busy.close()
        subprocess.run([sys.executable, MAKE, cls.w, "--stop"], stdout=subprocess.DEVNULL)

    def p(self, *x):
        return os.path.join(self.w, *x)

    def read(self, *x):
        with open(self.p(*x), errors="replace") as f:
            return f.read()

    def write(self, text, *x):
        os.makedirs(os.path.dirname(self.p(*x)), exist_ok=True)
        with open(self.p(*x), "w") as f:
            f.write(text)
        return self.p(*x)

    def says(self, r, *words):
        self.assertIsInstance(r, dict, r)
        for x in words:
            self.assertIn(x, r["answer"])
        return r

    def fails(self, r, *words):
        self.assertIsInstance(r, str, r)
        self.assertRegex(r, r"^CAUSE: .+\nFIX: .+")
        for x in words:
            self.assertIn(x, r)

    # ---- protocol
    def test_old_and_new_protocol(self):
        r = self.idle.rpc("initialize", {"protocolVersion": "2025-06-18"})["result"]
        self.assertEqual((r["protocolVersion"], r["serverInfo"]["name"]), ("2025-06-18", "metalportkit"))
        self.assertNotIn("resultType", r)
        self.assertEqual(self.idle.rpc("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"], M.LEGACY[0])
        d = self.idle.rpc("server/discover", META)["result"]
        self.assertEqual((d["resultType"], d["supportedVersions"][0]), ("complete", "2026-07-28"))
        self.assertEqual(d["instructions"], r["instructions"])
        self.assertEqual(self.idle.rpc("tools/list", META)["result"]["resultType"], "complete")
        e = self.idle.rpc("tools/list", {"_meta": {"io.modelcontextprotocol/protocolVersion": "1900-01-01"}})["error"]
        self.assertEqual((e["code"], e["data"]["requested"]), (-32022, "1900-01-01"))
        self.assertEqual(self.idle.rpc("nope")["error"]["code"], -32601)
        self.assertEqual(self.idle.rpc("tools/call", {"name": "nope"})["error"]["code"], -32602)
        self.assertEqual(self.idle.raw("{broken")["error"]["code"], -32700)

    def test_instructions_and_list(self):
        t = self.idle.rpc("initialize")["result"]["instructions"]
        self.assertLessEqual(len(t.splitlines()), 25)
        self.assertLess(len(t), 2000)                       # clients cut at about 2 KB
        tools = self.idle.rpc("tools/list")["result"]["tools"]
        names = {x["name"] for x in tools}
        self.assertTrue(18 <= len(names) <= 35, len(names))         # and what the list costs a client that loads it whole:
        self.assertLess(len(json.dumps(tools)), 35000)
        for n in M.TOOLS:                                   # every tool that is there is in the instructions, none that is not
            if n not in ("list_machines", "is_memory_guarded"):
                self.assertEqual(n in t, n in names, n)
        for x in tools:
            self.assertLess(len(x["description"]), 500)
            an = x["annotations"]
            self.assertEqual(an["readOnlyHint"], x["name"] not in ("run_job", "add_fact", "cancel_job", "what_holds_it_back"), x["name"])
            self.assertEqual(an["destructiveHint"], x["name"] in ("run_job", "cancel_job"))

    @unittest.skipUnless(sys.platform == "darwin", "the memory watcher needs macOS")
    def test_memory_guard_answers_without_a_watcher(self):
        home = self.p("no-watcher-home")
        os.makedirs(home, exist_ok=True)
        s = Server(dict(self.env, MPK_RUNKIT_HOME=home))
        try:
            r = self.says(s.call("is_memory_guarded"), "No", "no watcher is running")
            self.assertIn("runkit memwatch start", r["next"])
        finally:
            s.close()

    def test_missing_command_hides_its_tool(self):
        root = self.p("half-checkout")
        shutil.copytree(os.path.join(REPO, "tools"), os.path.join(root, "tools"), ignore=shutil.ignore_patterns("target", "scratch", "runkit-hazards", "node_modules"))
        s = Server(dict(self.env, MPK_ROOT=root))
        try:
            self.assertNotIn("find_gpu_hazards", {x["name"] for x in s.rpc("tools/list")["result"]["tools"]})
            self.assertNotIn("find_gpu_hazards", s.rpc("initialize")["result"]["instructions"])
            self.assertIn("-32602", json.dumps(s.rpc("tools/call", {"name": "find_gpu_hazards"})))
        finally:
            s.close()

    def test_bad_calls_say_what_to_do(self):
        self.fails(self.idle.call("runkit.gate"), "is_build_fresh")
        self.fails(self.idle.call("is_build_fresh", binary="x"), "no argument binary", "program")
        self.fails(self.idle.call("run_job", command="ls", dry_run="no"), "dry_run")
        self.fails(self.idle.call("run_job", command="ls", dry_run=True, job_for="fast"), "timing, gpu, cpu")
        self.fails(self.idle.call("run_job", dry_run=True), "`command` is missing")
        self.fails(self.idle.call("is_build_fresh", program=self.p("bins", "nope")), "does not exist", os.path.basename(os.path.dirname(self.app)))
        self.fails(self.idle.call("list_jobs", machine="elsewhere"), "no machine called")
        self.fails(self.idle.call("read_experiment", dir=self.p("times")), "verdict.json")
        self.fails(self.idle.call("read_trace", file=self.p("times", "before", "run0.tsv")))

    # ---- jobs
    def test_job_from_start_to_result(self):
        t0 = time.time()
        r = self.says(self.idle.call("run_job", command="echo one; sleep 1; echo two >&2; exit 5", dry_run=False, name="demo", cwd=self.w, env={"A": "b"}), "Job ")
        jid = r["data"]["job_id"]
        self.assertLess(time.time() - t0, 30)
        for _ in range(4):
            r = self.idle.call("check_job", job_id=jid, wait_s=30)
            if r["data"]["state"] == "finished":
                break
        self.says(r, "FAILED", "exit code 5")
        self.assertEqual(r["data"]["output_tail"], ["one", "two"])
        self.fails(self.idle.call("check_job", job_id="nope"), jid)
        self.says(self.idle.call("list_jobs"), "ended in the last hour")
        self.assertIn(jid, json.dumps(self.idle.call("list_jobs")["data"]["finished_last_hour"]))

    def test_too_large_waits_and_says_for_what(self):
        """64 GB machine with 8 cores (faked), 30 wired: two jobs of 4 GB run side by side, one of 20 GB waits until they end, then runs by itself.
        The cores are faked too: on a machine with 3 the small one waits for cores, and that is not what is asked here."""
        w = self.p("state-fit")
        s = Server(dict(self.env, MPK_RUNKIT_HOME=w, MPK_RUNKIT_MEM_FAKE=self.env["MPK_RUNKIT_MEM_FAKE"] + " ncpu=%s" % os.environ.get("MPK_TEST_NCPU", 8)))
        try:
            go = self.p("state-fit-go")                # the small ones hold until the others have been looked at, however slow the machine is
            hold = ["/bin/sh", "-c", 'n=0; while [ ! -e "$0" ] && [ $n -lt 600 ]; do sleep 0.2; n=$((n+1)); done', go]
            small = [s.call("run_job", command=hold, dry_run=False, name="small-%d" % i, need_gb=4, job_for="gpu")["data"] for i in (1, 2)]
            self.assertEqual([x["state"] for x in small], ["running"] * 2, small)
            r = self.says(s.call("run_job", command="echo large-ran", dry_run=False, name="large", need_gb=20, job_for="gpu"), "waits by itself")
            large = r["data"]
            self.assertEqual(large["state"], "queued")
            self.assertTrue(set(large["waiting_for"]) & {x["job_id"] for x in small}, large)
            self.says(s.call("list_jobs"), "2 running", "large", "waits behind small-")
            tiny = s.call("run_job", command="echo tiny", dry_run=False, name="tiny", need_gb=0.1)["data"]
            self.says(s.call("check_job", job_id=tiny["job_id"], wait_s=30), "finished well")       # a slow machine may show it queued for a moment
            self.assertEqual(s.call("check_job", job_id=large["job_id"])["data"]["state"], "queued", "a job that fits passes the one that waits")
            open(go, "w").close()
            r = s.call("check_job", job_id=large["job_id"], wait_s=60)
            self.says(r, "finished well")
            rec = lambda j: json.loads(self.read("state-fit", "jobs", j + ".json"))
            self.assertLess(rec(tiny["job_id"])["finished_at"], rec(large["job_id"])["started_at"], "a job that fits passes the one that waits")
            self.assertEqual(r["data"]["output_tail"], ["large-ran"])
        finally:
            s.close()

    def test_running_job_does_not_block(self):
        jid = self.idle.call("run_job", command=["/bin/sleep", "4"], dry_run=False)["data"]["job_id"]
        t0 = time.time()
        r = self.idle.call("check_job", job_id=jid, wait_s=0)
        self.assertLess(time.time() - t0, 4)
        self.assertNotIn("finished well", r["answer"])

    def test_lost_job_is_said(self):
        jid = self.idle.call("run_job", command="echo x", dry_run=False)["data"]["job_id"]
        self.idle.call("check_job", job_id=jid, wait_s=30)
        d = json.loads(self.read("state-idle", "jobs", jid + ".json"))
        for k in ("state", "finished_at", "exit_code", "outcome"):
            d.pop(k, None)
        d.update(id="20200101-000000-dead", state="running", pid=999999, started_at=d["queued_at"])          # planted: a record whose process is gone
        self.write(json.dumps(d), "state-idle", "jobs", d["id"] + ".json")
        self.says(self.idle.call("check_job", job_id=d["id"], wait_s=0), "LOST")

    def test_guards_of_run_job(self):
        before = set(os.listdir(self.p("state-idle")))
        for c in ("rm -rf x", "cd a && rm b", ["bash", "-lc", "rm x"], "sudo bash -c 'rm x'", "find . -delete", "find . -exec rm {} +", "ls | xargs rm", "git clean -fd", "nice -n 5 rmdir x"):
            for dry in (True, False):
                self.fails(self.idle.call("run_job", command=c, dry_run=dry), "refused")
        r = self.idle.call("run_job", command="echo never-started-1", dry_run=True)
        self.says(r, "Nothing was started")
        self.says(self.idle.call("run_job", command="echo never-started-2", dry_run=True, job_for="timing"), "alone")
        s = Server({k: v for k, v in self.env.items() if k != "MPK_ALLOW_QUEUE"})
        try:
            self.fails(s.call("run_job", command="echo never-started-3", dry_run=False), "MPK_ALLOW_QUEUE", "Tell the user")
            self.says(s.call("run_job", command="echo never-started-4", dry_run=True), "Nothing was started")
        finally:
            s.close()
        jobs = self.p("state-idle", "jobs")
        self.assertNotIn("never-started", "".join(self.read("state-idle", "jobs", f) for f in os.listdir(jobs)) if os.path.isdir(jobs) else "")
        self.assertTrue(before <= set(os.listdir(self.p("state-idle"))))
        self.fails(self.idle.call("run_job", command="echo big", dry_run=False, need_gb=60), "did not start", "FIX: ")

    def test_job_does_not_inherit_the_permission(self):
        jid = self.idle.call("run_job", command='echo "allow=[$MPK_ALLOW_QUEUE]"', dry_run=False)["data"]["job_id"]
        self.assertEqual(self.idle.call("check_job", job_id=jid, wait_s=40)["data"]["output_tail"], ["allow=[]"])

    def test_queue_and_quiet(self):
        self.says(self.busy.call("list_jobs"), "translate-all", "unit-suite", "waits behind translate-all")
        self.says(self.busy.call("is_machine_quiet"), "No, ", "translate-all")
        r = self.idle.call("is_machine_quiet")               # the load of this computer is not ours to choose
        self.assertNotIn("translate-all", json.dumps(r))
        self.assertEqual(r["data"]["quiet"], r["answer"].startswith("Yes"))

    def test_running_and_memory(self):
        r = self.says(self.idle.call("is_program_running", name="blobserver"), "Yes")
        self.assertIn(json.loads(self.read("live.json"))["blobserver"], r["data"]["pids"])          # another world may run one too
        self.says(self.idle.call("is_program_running", name="blobserver-2"), "No, ")
        self.says(self.idle.call("does_memory_fit", need_gb=40), "No: 40 GB", "28.3")
        self.says(self.idle.call("does_memory_fit", need_gb=10), "Yes: 10 GB")
        self.says(self.idle.call("does_memory_fit", need_gb=28.2), "Yes: 28.2 GB", "waits until")
        self.says(self.idle.call("list_machines"), "No other machine")

    # ---- before a run
    def test_fresh(self):
        self.says(self.idle.call("is_build_fresh", program=self.app, cache=self.p("app-cache")), "No, do not run it", "clamp the light index")
        ok = dict(self.env, MPK_RUNKIT_CONFIG=self.p("runkit-ok.toml"), MPK_CONFIG=self.p("runkit-ok.toml"))
        built = subprocess.run(["git", "-C", self.p("repo"), "rev-parse", os.path.basename(os.path.dirname(self.app))[4:]], capture_output=True, text=True, check=True).stdout
        self.write(built.strip() + " the commit it was built from\n", "ok-fixes.txt")
        self.write(self.read("runkit.toml").replace("required-fixes.txt", "ok-fixes.txt"), "runkit-ok.toml")
        s = Server(ok)
        try:
            self.says(s.call("is_build_fresh", program=self.app, cache=self.p("app-cache")), "Yes, it is fresh")
        finally:
            s.close()
        self.fails(self.idle.call("is_build_fresh"), "nothing to check")

    def test_switches(self):
        self.says(self.idle.call("check_switches", settings=["APP_FAST_PATH=1", "APP_SAFE_MODE=1"]), "No, they must not")
        self.says(self.idle.call("check_switches", settings=["APP_FAST_PATH=1", "APP_SAFE_MODE=0"]), "No conflict is recorded")
        self.says(self.idle.call("check_switches", settings=["APP_TYPO=1"]), "NOT in the ledger", "APP_TYPO")

    # ---- judge
    def test_output(self):
        base = [self.p("out", "base%d" % i) for i in (1, 2, 3)]
        self.says(self.idle.call("did_output_change", unchanged_runs=base, changed_run=self.p("out", "changed")), "Yes: 2 of 24", "pass07, pass19", "1 item(s) differ between unchanged runs")
        self.says(self.idle.call("did_output_change", unchanged_runs=base[:2], changed_run=base[2]), "No: no item changed")
        self.fails(self.idle.call("did_output_change", unchanged_runs=base[:1], changed_run=base[2]), "run the unchanged program again")
        self.fails(self.idle.call("did_output_change", unchanged_runs=base[:2], changed_run=self.p("runs")), "not something to compare")

    def test_output_of_framediff_runs(self):
        def run(name, digest):
            d = self.p("fd", name)
            self.write(json.dumps({"format": "framediff", "version": 1, "producer": "t", "frames": 1, "meta": {}}), d, "framediff.json")
            self.write(json.dumps({"frame": 1, "passes": [{"name": "p", "index": 0, "targets": [], "buffers": [{"name": "b1", "offset": 0, "length": 4, "digest": digest}]}]}), d, "frames", "000001.json")
            return d
        a, b, same, other = run("a", "a" * 32), run("b", "a" * 32), run("same", "a" * 32), run("other", "f" * 32)
        r = self.idle.call("did_output_change", unchanged_runs=[a, b], changed_run=other)
        if isinstance(r, str) and "numpy" in r:
            self.skipTest("numpy missing")
        self.says(r, "Yes: 1 of 1", "b1")
        self.says(self.idle.call("did_output_change", unchanged_runs=[a, b], changed_run=same), "No: ")

    def test_speed(self):
        b, a = [self.p("times", "before")], [self.p("times", "after")]
        r = self.says(self.idle.call("did_speed_change", before=b, after=a), "Yes, slower: shadows 4.02 to 5.42")
        self.assertNotIn("sky", r["answer"])
        self.says(self.idle.call("did_speed_change", before=b, after=b), "Cannot tell: total: these repeats see no change under 0.743 ms (6.0 %)")     # one stage is that noisy
        self.says(self.idle.call("did_speed_change", before=a, after=b), "Faster: ", "shadows")
        self.says(self.idle.call("did_speed_change", before=[self.p("times", "before", "run0.tsv")], after=[self.p("times", "after", "run0.tsv")]), "Cannot tell: 1 repeats against 1 show no noise", "3 a side are the least")

    def test_cancel_takes_only_this_sessions_jobs(self):
        s = Server(dict(self.env, MPK_ALLOW_QUEUE="1", MPK_RUNKIT_HOME=self.p("cancel-home"), MPK_RUNKIT_HEAVY_LOCK=self.p("cancel.lock")))
        try:
            j = s.call("run_job", command="sleep 60", job_for="cpu", dry_run=False)["data"]["job_id"]
            other = json.loads(subprocess.run([sys.executable, os.path.join(REPO, "tools", "runkit", "bin", "runkit"), "start", "--json", "--class", "check", "--owner", "ana", "--", "sleep", "60"], stdout=subprocess.PIPE,
                                              env=dict(os.environ, **dict(self.env, MPK_RUNKIT_HOME=self.p("cancel-home"), MPK_RUNKIT_HEAVY_LOCK=self.p("cancel.lock")))).stdout.splitlines()[0])["id"]
            r = self.says(s.call("cancel_job", job_ids=[j, other], why="not needed"), "%s: cancelled" % j, "%s: refused" % other)
            self.assertIn("ask the user", r["next"])
            self.says(s.call("check_job", job_id=j), "cancelled by agent-session", "not needed")
            subprocess.run([sys.executable, os.path.join(REPO, "tools", "runkit", "bin", "runkit"), "cancel", other, "--not-mine", "test ends"], stdout=subprocess.DEVNULL,
                           env=dict(os.environ, **dict(self.env, MPK_RUNKIT_HOME=self.p("cancel-home"), MPK_RUNKIT_HEAVY_LOCK=self.p("cancel.lock"))))
        finally:
            s.close()
        s = Server(dict(self.env, MPK_ALLOW_QUEUE=""))
        try:
            self.fails(s.call("cancel_job", job_ids=["x"]), "MPK_ALLOW_QUEUE")
        finally:
            s.close()

    # ---- what is already recorded
    def test_logs(self):
        line = lambda ms, n: "size 640x360\n" + "".join("t=%d frame_ms=%.1f gpu_ms=%.1f\n" % (i, ms, ms / 2) for i in range(n))
        for g, v in (("old", (20, 21)), ("new", (16, 17))):
            for i, ms in enumerate(v):
                self.write(line(ms, 5), "logs", "%s-%d" % (g, i), "app.log")
        self.write(line(5, 5).replace("640x360", "1280x720"), "logs", "new-9", "app.log")
        ask = dict(logs=[self.p("logs", "*", "app.log")], fields=["frame_ms", "gpu_ms/frame_ms"], group=r"/logs/(\w+)-", base="old", must_have=["size 640x360"])
        r = self.says(self.idle.call("what_do_logs_say", **ask), "old: frame_ms 20.5", "new against old, frame_ms -4", "CANNOT TELL (measured 19.5 %", "Left out: new-9/app.log")
        self.assertIn("1 left out", r["coverage"])
        self.says(self.idle.call("what_do_logs_say", logs=[self.p("logs", "nope.log")], fields=["x"]), "Nothing can be said", "no such log")
        self.fails(self.idle.call("what_do_logs_say", logs=["x"], fields=["a b"]), "--field")

    def test_pictures(self):
        def ppm(name, f):
            os.makedirs(os.path.dirname(self.p("pics", name)), exist_ok=True)
            with open(self.p("pics", name), "wb") as h:
                h.write(b"P6\n64 36\n255\n" + bytes(c for y in range(36) for x in range(64) for c in f(x, y)))
        good = lambda x, y: (40 + x * 3, 90 + y * 2, (x * 37 + y * 11) % 200)
        ppm("a/s1.ppm", good), ppm("b/s1.ppm", lambda x, y: (0, 0, 0)), ppm("c/s1.ppm", lambda x, y: (250, 250, 20) if x < 20 and y < 20 else good(x, y))
        self.says(self.idle.call("is_picture_sound", pictures=[self.p("pics", "a")]), "Yes")
        self.says(self.idle.call("is_picture_sound", pictures=[self.p("pics", "b")]), "No", "BLACK")
        self.says(self.idle.call("is_picture_sound", pictures=[self.p("pics", "c")]), "Yes")
        self.says(self.idle.call("is_picture_sound", pictures=[self.p("pics", "c")], base=[self.p("pics", "a")]), "No", "DIFFERS")

    def test_gpu_time(self):
        cols = ("start", "duration", "channel-name", "process", "encoder-id", "cmdbuffer-id")
        rows = "".join("<row>%s</row>" % "".join('<v fmt="%s">%s</v>' % (x, x) for x in (a, d, ch, "app (7)", e, 1)) for a, d, ch, e in ((1000000, 3000000, "Compute", 1), (5000000, 1000000, "Fragment", 2)))
        self.write("<r><node><schema>%s</schema>%s</node></r>" % ("".join("<col><mnemonic>%s</mnemonic></col>" % c for c in cols), rows), "gpu", "metal-gpu-intervals.xml")
        r = self.says(self.idle.call("where_gpu_time_goes", recording=self.p("gpu"), process="app"), "80 %", "idle 1 ms in 1 gaps")
        self.assertIn("no names", r["limits"])
        self.fails(self.idle.call("where_gpu_time_goes", recording=self.p("gpu"), process="nope"), "app (7)")

        def prof(name, n, **more):
            e = {"encoder": "ce0", "label": "blur", "nth": 1, "instructions": n, "ms": n / 1000.0, "ms_all": [n / 1000.0], "cost_pct": 100.0, "figures": {"F32 Limiter": 91.0, "Texture Read Limiter": 3.0}}
            self.write(json.dumps(dict({"format": "runkit.gpuprofile", "version": 1, "gpu_state": "medium", "exec": "serial", "repeats": 1, "device": "x", "profile": "x", "picture": {"verdict": "NOT CHECKED"}, "counters": {},
                                        "encoders": [e], "programs": []}, **more)), name, "profile.json")
            return self.p(name)
        a, b = prof("prof-a", 1000), prof("prof-b", 2000)
        r = self.says(self.idle.call("where_gpu_time_goes", profile=a), "blur 100 %", "1000 instructions executed", "F32 91 %")
        self.assertIn("other work", r["limits"])
        self.says(self.idle.call("where_gpu_time_goes", profile=a, compare_with=b), "1000 to 2000 (+100.0 %)")
        self.says(self.idle.call("where_gpu_time_goes", profile=a, compare_with=prof("prof-c", 1, gpu_state="high")), "cannot be compared")
        self.fails(self.idle.call("where_gpu_time_goes", profile=self.p("gpu")), "profile.json")

    def test_project_state(self):
        d = self.p("build-repo")
        os.makedirs(d)
        git = lambda *a: subprocess.run(["git", "-C", d, "-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false"] + list(a), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        git("init", "-q", "-b", "build"), git("commit", "-q", "--allow-empty", "-m", "base"), git("checkout", "-q", "-b", "side")
        self.write("x\n", "build-repo", "f"), git("add", "f"), git("commit", "-q", "-m", "the forgotten mend")
        self.says(self.idle.call("what_is_not_merged", repo=d, into=["build"]), "1 of 1 branches", "the forgotten mend")
        git("checkout", "-q", "build"), git("commit", "-q", "--allow-empty", "-m", "z"), git("cherry-pick", "side")
        self.says(self.idle.call("what_is_not_merged", repo=d, into=["build"]), "0 of 1 branches")
        self.fails(self.idle.call("what_is_not_merged", repo=d, into=["nope"]), "no branch nope")
        t = self.p("agents")
        old = {"timestamp": "2026-01-31T12:00:00Z", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "1", "name": "Bash", "input": {"command": "x"}}]}}
        self.write(json.dumps(old), "agents", "a1.output")
        self.says(self.idle.call("are_agents_stuck", transcripts=t), "STUCK a1")
        self.write(json.dumps(dict(old, message={"role": "assistant", "stop_reason": "end_turn", "content": []})), "agents", "a1.output")
        self.says(self.idle.call("are_agents_stuck", transcripts=t), "None")

    def test_pull_requests(self):
        pr = {"number": 4, "title": "t", "headRefName": "b", "headRefOid": "a" * 40, "baseRefName": "main", "isDraft": False, "mergeable": "MERGEABLE", "createdAt": "", "url": "", "state": "OPEN"}
        job = {"name": "mac", "databaseId": 7, "status": "completed", "conclusion": "failure", "steps": []}
        gh = self.write("#!%s\nimport sys, json\nk = ' '.join(sys.argv[1:])\nprint(json.dumps(%r if 'merged' in k else [%r] if k.startswith('pr list') else [{'databaseId': 1, 'workflowName': 'CI', 'event': 'x'}] if k.startswith('run list')"
                        " else {'jobs': [%r]} if k.startswith('run view') else []))\n" % (sys.executable, [], pr, job), "gh", "gh")
        os.chmod(gh, 0o755)
        s = Server(dict(self.env, MPK_GH=gh))
        try:
            r = self.says(s.call("are_pull_requests_ready", repo="o/r"), "4 NO-RUNNER")
            self.assertIn("no verdict on the change", r["limits"])
        finally:
            s.close()

    def test_a_stopped_experiment_says_what_it_left(self):
        moved = self.write("other\n", "stopped", "settings")
        self.write(json.dumps({"format": "runkit.experiment-state", "version": 1, "paths": {moved: "file 0000"}, "commands": [], "lock": None}), "stopped", "out", "state.json")
        self.says(self.idle.call("read_experiment", dir=self.p("stopped", "out")), "No verdict", moved)

    def test_rehearsal_of_a_finished_log(self):
        ad = {"format": "runkit.experiment-adapter", "version": 1, "name": "x", "launch": ["true"], "samples": {"regex": r"stats t=([0-9.]+) (.*)$"},
              "world_ready": "log:scene ready", "window": {"start_s": 1, "end_s": 3}}
        good = "".join("stats t=%d frame_ms=16.6\n%s" % (i, "scene ready\n" if i == 2 else "") for i in range(9))
        a, log = self.write(json.dumps(ad), "rehearse", "adapter.json"), self.write(good, "rehearse", "good.log")
        r = self.says(self.idle.call("check_experiment", adapter=a, tried_on=log), "reads this run right")
        self.assertIn("launch", r["coverage"])
        log = self.write(good.replace("frame_ms", "ms"), "rehearse", "bad.log")
        self.says(self.idle.call("check_experiment", adapter=a, tried_on=log), "void", "field frame_ms")
        self.write(json.dumps({"rehearsed": "arm base", "steps": [{"step": "log", "state": "MISSING", "what": "no log at x", "fix": "correct log"}], "not_checked": []}), "rehearse", "out", "rehearsal.json")
        self.says(self.idle.call("read_experiment", dir=self.p("rehearse", "out")), "no log at x")
        self.fails(self.idle.call("check_experiment", adapter=a), "arms")

    def test_experiment(self):
        self.says(self.idle.call("read_experiment", dir=self.p("experiment")), "batched-uploads is FASTER", "-12.1 %")

    def test_fix_worth(self):
        if not M.present("is_fix_worth_it"):
            self.skipTest("runkit-verdict work is not in this checkout")
        a = self.write("instructions\t200\nload\t60\nspill_store\t20\n", "work", "a.tsv")
        b = self.write("instructions\t180\nload\t60\nspill_store\t0\n", "work", "b.tsv")
        r = self.says(self.idle.call("is_fix_worth_it", before=a, after=b, output_equal_proof="digests", made_by="build:x"), "Yes, keep it", "spill_store 20 to 0")
        self.says(self.idle.call("is_fix_worth_it", before=b, after=a, output_equal_proof="digests", made_by="build:x"), "Not by the counts")
        self.says(self.idle.call("is_fix_worth_it", before=a, after=b), "Not decided", "Missing")
        self.assertTrue(r["coverage"])
        up = self.write("instructions\t190\nload\t70\nspill_store\t0\n", "work", "c.tsv")
        for want, kw in (("POTENTIAL", dict(before=a, after=b, output_equal_proof="d", made_by="experiment:x")), ("TIME-DECIDES", dict(before=a, after=up, output_equal_proof="d", made_by="build:x")),
                         ("REJECT", dict(before=a, after=b, output_differs_proof="d", made_by="build:x")), ("NOT-ENOUGH-DATA", dict(before=a, after=b))):
            self.assertEqual(self.idle.call("is_fix_worth_it", **kw)["data"]["verdict"], want)

    # ---- causes
    def test_frame(self):
        r = self.says(self.idle.call("where_frame_time_goes", dir=self.p("recording"), thread="update", frames=20), "takes 20.0 ms", "program 12.5 ms", "update <- worker 7.0 ms")
        self.assertAlmostEqual(sum(r["data"]["by_kind_ms"].values()), 20, 1)
        self.assertAlmostEqual(sum(r["data"]["by_thread_chain_ms"].values()), 20, 1)
        self.fails(self.idle.call("where_frame_time_goes", dir=self.p("recording"), thread="nobody", frames=20))
        self.fails(self.idle.call("where_frame_time_goes", dir=self.p("recording"), thread="update"), "`frames`")

    def test_hazards(self):
        r = self.says(self.idle.call("find_gpu_hazards", trace=self.p("gpu-events")), "Yes. read before write", "tex_smoke", "blur_cs")
        self.assertIn("NOT_RESIDENT", r["coverage"]["not_judged_or_weak"])
        lines = [l for l in self.read("gpu-events", "events.jsonl").splitlines(True) if "tex_smoke" not in l]          # the fault taken out
        self.write("".join(lines), "gpu-clean", "events.jsonl")
        r = self.says(self.idle.call("find_gpu_hazards", trace=self.p("gpu-clean")), "No hazard was seen", "too little for a clean verdict")

    def test_diverge(self):
        g, b = self.p("runs", "good.tsv"), self.p("runs", "bad.tsv")
        self.says(self.idle.call("where_runs_diverge", run_a=g, run_b=b), "frame=14", "1920x1080 in A and 1280x720 in B")
        self.says(self.idle.call("where_runs_diverge", run_a=g, run_b=g), "They do not diverge")

    def test_trace(self):
        f = self.p("probe", "lookups.rtr.zst")
        r = self.idle.call("read_trace", file=f)
        if isinstance(r, str) and ("numpy" in r or "zstd" in r):
            self.skipTest(r)
        self.says(r, "lookup_call (10 times")
        r = self.says(self.idle.call("read_trace", file=f, where=["ret==0"], group="caller"), "8 event(s)", "0x40001000: 5", "0x40002000: 3")
        r = self.idle.call("read_trace", file=f, where=["ret==0"], group="caller", box="10,10,10:20,20,20", agg="count,min:x")
        self.assertEqual([x[:2] for x in r["data"]["rows"]], [["0x40001000", 4], ["0x40002000", 2]])
        self.fails(self.idle.call("read_trace", file=f, event="other", limit=5), "lookup_call")

    # ---- guards
    def test_run_health(self):
        rules = self.write("# runkit.health 1\nrule\ttraps\tred\tmax\t100\ttraps ([\\d,]+) a second\teach is a trap into the kernel\n", "guards", "h.tsv")
        bad, good = self.write("traps 5,001 a second\n", "guards", "bad.log"), self.write("traps 3 a second\n", "guards", "good.log")
        self.says(self.idle.call("is_run_healthy", log=bad, config=rules), "No: traps: 5001, limit 100")
        self.says(self.idle.call("is_run_healthy", log=good, config=rules), "Yes")
        self.fails(self.idle.call("is_run_healthy", run=self.p("guards")), "health.json")

    def test_what_used_the_machine(self):
        head = {"format": "runkit.machine-report", "version": 1, "file": "x", "about": {"chip": "Chip", "every_s": "5", "least": "a program has a row from 0.5 % of the GPU"},
                "window": {"seconds": 30.0, "samples": 6}, "words": {}, "not_available": {"fan.rpm": "this machine has no fan"}, "cpu_users": []}
        value = {"n": 6, "mean": 46.0, "median": 46.0, "p95": 50.0, "worst": 51.0, "unit": "%", "note": ""}
        def planted(name, users, lines):
            f = self.write("#!/bin/sh\ncat <<'END'\n%s\nEND\n" % json.dumps(dict(head, values={"gpu.active_pct": value}, gpu_users=users, lines=lines)), "machine", name)
            os.chmod(f, 0o755)
            s = Server(dict(self.env, MPK_RUNKIT_MACHINE_BIN=f))
            self.addCleanup(s.close)
            return s
        rec = self.write("# runkit.machine 1\n", "machine", "run1", "machine.tsv")
        own = {"who": "engine", "name": "engine", "owner": "", "role": "run"}
        other = {"who": "Browser (page)", "name": "page", "owner": "Browser", "role": "other"}
        s = planted("busy", [own, other], ["the run itself, engine, used 50 % of the GPU for 30 of 30 s", "Browser (page) used 46 % of the GPU for 12 of 30 s"])
        r = self.says(s.call("what_used_the_machine", recording=os.path.dirname(rec)), "Browser (page) used 46 % of the GPU for 12 of 30 s", "gpu.active_pct 46")
        self.assertNotIn("engine", r["answer"])
        self.assertIn("no fan", r["coverage"])
        self.says(planted("calm", [own], ["the run itself, engine, used 50 % of the GPU for 30 of 30 s"]).call("what_used_the_machine", recording=rec), "no other program")
        self.fails(s.call("what_used_the_machine", recording=self.p("machine")), "no recording")
        self.fails(s.call("what_used_the_machine"), "`recording`")

    def test_runs_and_traps(self):
        def run(name, people, x, ms, mhz):
            self.write(json.dumps({"format": "runkit.health", "version": 1, "verdict": "GREEN", "scene": "s", "machine": "m", "conds": {"people": people, "X": x}, "numbers": {"gpu_mhz": mhz},
                                   "metrics": {"gpu_ms": {"unit": "ms", "value": ms, "n": 5}}, "reds": [], "void": []}), "guards", name, "health.json")
            return self.p("guards", name)
        a, b, c = run("a", "0", "0", 26, 1593), run("b", "1", "1", 30, 950), run("c", "0", "1", 30, 950)
        self.says(self.idle.call("can_runs_be_compared", before=a, after=b, under_test=["X"]), "No verdict", "people differs: 0 against 1")
        self.says(self.idle.call("can_runs_be_compared", before=a, after=c, under_test=["X"]), "They can be compared", "at 950 MHz")
        self.says(self.idle.call("find_traps", kind="scripts", paths=[self.write("./check | tail; echo $?\n", "guards", "x.sh")]), "1 finding", "RK009")
        self.says(self.idle.call("find_traps", kind="report", paths=[self.write("GPU 26 ms at 1593 MHz\n", "guards", "r.md")]), "Nothing found")

    # ---- knowledge
    def test_facts(self):
        self.says(self.idle.call("find_fact", text="0x140012340"), "confirmed", "staging ring")
        self.says(self.idle.call("add_fact", about="func A", statement="reads the count at offset 8", status="F", source="disasm A+0x10"), "Stored as F")
        self.fails(self.idle.call("add_fact", about="q", statement="c", status="F"), "source")
        self.says(self.idle.call("add_fact", about="section S", statement="pattern X", status="N", source="all of S"), "searched, not found")
        self.says(self.idle.call("find_fact", text="offset count"), "1 recorded", "func A")           # words, any order
        self.says(self.idle.call("find_fact", text="count zebra"), "Nothing holds all of", "zebra")
        self.says(self.idle.call("find_fact", text="zebra"), "Nothing is recorded")
        self.says(self.idle.call("find_fact", text="100%"), "Nothing is recorded")                   # % is not a wildcard
        self.assertEqual([x["about"] for x in self.idle.call("find_fact", status="N")["data"]["facts"] if x["statement"] == "pattern X"], ["section S"])
        r = self.idle.rpc("tools/call", {"name": "find_fact", "arguments": {"text": "count"}})["result"]
        self.assertTrue(r["_meta"]["provenance"]["untrusted_content"])
        self.assertEqual(json.loads(r["content"][0]["text"]), r["structuredContent"])

    def test_what_holds_it_back(self):
        d = self.p("cpu-report")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "report.json"), "w") as f:
            json.dump({"pid": 7, "brake": {"data not there (cache misses)": .6, "wrong branches": .1, "plain work and its own chains of results": None}, "missing": {"delivery": "gone"}}, f)
        self.says(self.idle.call("what_holds_it_back", side="cpu", report=d), "data not there 60 %", "Missing: delivery")
        self.fails(self.idle.call("what_holds_it_back", side="disk", report=d), "cpu, gpu")
        self.fails(self.idle.call("what_holds_it_back", side="gpu"), "`program` or `report` is missing")

    def test_find_command(self):
        self.says(self.idle.call("find_command", words="thermal state"), "runkit-thermal")
        self.says(self.idle.call("find_command", words="zzqq"), "No command mentions")
        self.says(self.idle.call("find_command", words="CPU cycles of a running program: cache misses, stalls, branch, by thread and function"), "command(s) for", "runkit-critpath")
        # words in common with some command are not an answer: it says so, and lists what it has as near ones
        self.says(self.idle.call("find_command", words="record consecutive pictures of a running program and compare two filters on them"), "Nothing fits", "Near ones only")

    def test_long_result_is_cut_and_saved(self):
        os.environ["MPK_AGENT_HOME"] = self.p("cut-home")
        big = {"rows": [{"i": i, "text": "x" * 50} for i in range(4000)]}
        r = M.result("a", big)
        self.assertLessEqual(len(json.dumps(r["data"])), M.MAX_DATA)
        self.assertEqual(json.loads(self.read(r["full_output"])), big)
        self.assertNotIn("full_output", M.result("a", {"rows": [1]}))


if __name__ == "__main__":
    unittest.main(verbosity=1)
