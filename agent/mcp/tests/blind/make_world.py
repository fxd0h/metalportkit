#!/usr/bin/env python3
"""Build the world of the blind test: small files and two job registries whose right answers are known.

  make_world.py DIR [--start]     DIR must not exist. --start also starts the live part (two bounded sleeps and one named process).
  make_world.py DIR --stop        end the live part (by the pids it recorded)

Everything is generic and synthetic. DIR/tasks.json holds the questions with paths filled in, DIR/answers.json what is right."""
import json, os, signal, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
RK, LIB = os.path.join(REPO, "tools", "runkit", "bin"), os.path.join(REPO, "tools", "runkit", "lib")
LIVE_S = "7200"


def put(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    if mode:
        os.chmod(path, mode)
    return path


def sh(*argv, **kw):
    r = subprocess.run(argv, capture_output=True, text=True, **kw)
    if r.returncode:
        raise SystemExit("%s: exit %d\n%s%s" % (" ".join(argv), r.returncode, r.stdout, r.stderr))
    return r.stdout.strip()


def env_of(w, busy, wired=30000):
    return {"MPK_RUNKIT_HOME": os.path.join(w, "state-busy" if busy else "state-idle"), "MPK_RUNKIT_CONFIG": os.path.join(w, "runkit.toml"),
            "MPK_AGENT_HOME": os.path.join(w, "agent-home"), "MPK_ALLOW_QUEUE": "1", "MPK_CONFIG": os.path.join(w, "runkit.toml"),
            "MPK_RUNKIT_MEM_FAKE": "memsize_mb=65536 wired_mb=%d avail_mb=%d gpu_limit_mb=49152 gpu_inuse_mb=2000" % (wired, 60000 - wired)}


def build(w):
    p = lambda *x: os.path.join(w, *x)
    os.makedirs(w)
    # ---- outputs: pass03 is noise, pass07 and pass19 really changed
    for run in ("base1", "base2", "base3", "changed", "mine"):
        rows = []
        for i in range(24):
            d = "d%03d" % i
            if i == 3:
                d = "noise-" + run
            if run == "changed" and i in (7, 19):
                d = "other"
            rows.append("pass%02d\t%s\n" % (i, d))
        put(p("out", run, "digests.tsv"), "".join(rows))
    # ---- stage times: shadows +1.4 ms, sky is inside its own noise
    for side, shadow, sky in (("before", 4.0, (2.0, 2.6, 2.3)), ("after", 5.4, (2.7, 2.4, 2.6))):
        for k in range(3):
            put(p("times", side, "run%d.tsv" % k), "shadows\t%.2f\nsky\t%.2f\nlighting\t%.2f\n" % (shadow + .02 * k, sky[k], 6 + .03 * k))
    # ---- GPU events: tex_smoke is read on another queue before its write is ordered; tex_ok is fenced
    ev = [dict(kind="cb_encode", t=0, cb="W", queue=0), dict(kind="write", t=1, res="tex_smoke", wkind="gpu_detile", gen=1, cb="W"),
          dict(kind="cb_commit", t=2, cb="W", queue=0), dict(kind="cb_encode", t=3, cb="R", queue=1),
          dict(kind="read", t=4, res="tex_smoke", cb="R", program="blur_cs", gen=1), dict(kind="cb_commit", t=5, cb="R", queue=1)]
    for k in range(30):
        t = 100 + 10 * k
        ev += [dict(kind="cb_encode", t=t, cb="A%d" % k, queue=0), dict(kind="write", t=t + 1, res="tex_ok", wkind="gpu_copy", gen=k + 1, cb="A%d" % k),
               dict(kind="fence_signal", t=t + 2, cb="A%d" % k, obj="f", value=k + 1), dict(kind="cb_commit", t=t + 3, cb="A%d" % k, queue=0),
               dict(kind="cb_encode", t=t + 4, cb="B%d" % k, queue=1), dict(kind="fence_wait", t=t + 5, cb="B%d" % k, obj="f", value=k + 1),
               dict(kind="read", t=t + 6, res="tex_ok", cb="B%d" % k, program="light_cs", gen=k + 1), dict(kind="cb_commit", t=t + 7, cb="B%d" % k, queue=1),
               dict(kind="cb_completed", t=t + 8, cb="A%d" % k), dict(kind="cb_completed", t=t + 9, cb="B%d" % k)]
    put(p("gpu-events", "events.jsonl"), "".join(json.dumps(e) + "\n" for e in ev))
    # ---- a System Trace with a known answer (the selftest case of runkit-critpath)
    sys.path.insert(0, LIB)
    import runkit_critpath
    runkit_critpath.waste_case(p("recording"), 20)
    # ---- two runs of one program that part ways at frame 14
    for run, val in (("good", "1920x1080"), ("bad", "1280x720")):
        rows, n = [], 0
        for f in range(1, 40):
            for cat, name, a in (("frame", "present", "n=%d" % f), ("gpu", "target", "size=%s" % (val if f >= 14 else "1920x1080"))):
                n += 1
                rows.append("%d\t%d\tmain\t%s\t%s\t%s\n" % (n, f, cat, name, a))
        put(p("runs", run + ".tsv"), "".join(rows))
    # ---- a probe trace
    os.makedirs(p("probe"))
    sh(sys.executable, os.path.join(REPO, "tools/ringtrace/tests/make_typed_trace.py"), p("probe", "lookups.rtr.zst"))
    # ---- a repository whose second commit is a required fix; the program was built from the first
    repo = p("repo")
    os.makedirs(repo)
    git = lambda *a: sh("git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *a)
    sh("git", "init", "-q", "-b", "main", repo)
    shas = []
    for n, msg in enumerate(("first version", "fix: clamp the light index")):
        put(p("repo", "a.txt"), str(n))
        git("add", "a.txt")
        git("commit", "-q", "-m", msg)
        shas.append(git("rev-parse", "HEAD"))
    app = put(p("bins", "app-%s" % shas[0][:8], "app"), "#!/bin/sh\necho app\n", 0o755)
    app2 = put(p("bins", "app-%s" % shas[1][:8], "app"), "#!/bin/sh\necho app\n", 0o755)
    put(p("required-fixes.txt"), "%s fix: clamp the light index\n" % shas[1][:10])
    put(p("app-cache", "keys", "00112233445566aa"), "x")
    put(p("switches.tsv"), "name\tstatus\tconflict_rules\nAPP_FAST_PATH\tCONFIG\tAPP_FAST_PATH=1|APP_SAFE_MODE=1\nAPP_SAFE_MODE\tCONFIG\t-\nAPP_OLD\tDEAD\t-\n")
    put(p("runkit.toml"), """[gate]
repo = "{w}/repo"
head_ref = "main"
required_fixes = "{w}/required-fixes.txt"
var_prefix = "APP_"
switches = "{w}/switches.tsv"
[cache]
key_cmd = "echo 00112233445566aa"
[switches]
ledger = "{w}/switches.tsv"
prefix = "APP_"
[contention]
own_re = "."
[jobs]
hold_min = 0.05
wait_min = 0.05
[heavy]
poll = 1
""".format(w=w))
    # ---- a finished A/B experiment
    import runkit_experiment as X
    ad = {"format": X.ADAPTER_FORMAT, "version": 1, "name": "demo", "launch": ["true"], "metric": {"field": "frame_ms", "unit": "ms"}}
    put(p("experiment", "adapter.json"), json.dumps(ad))
    arm = lambda l: {"label": l, "void": False, "findings": [], "binary_sha": "ab" * 8, "env_hash": l}
    runs = []
    for i in range(10):
        a, b = ("base", 24.0) if i % 2 == 0 else ("batched-uploads", 21.1)
        runs.append({"idx": i, "arm": a, "verdict": "PASS", "label": "street", "metric": {"value": b + .05 * (i % 3), "coverage": 1.0}, "reasons": []})
    v = X.judge({"arms": [arm("base"), arm("batched-uploads")], "mode": "abab", "context": "play", "differing": ["APP_BATCH"], "inrun_refused": []},
                runs, X.load_adapter(p("experiment", "adapter.json")))
    put(p("experiment", "verdict.json"), json.dumps(v, indent=1))
    # ---- the script of the background task: 40 tests, 2 fail
    put(p("bin", "suite.sh"), "#!/bin/bash\nfor i in $(seq 1 38); do echo \"ok $i\"; done\nsleep 3\necho 'FAILED test_upload_order: expected 4 got 3'\n"
        "echo 'FAILED test_mip_tail: timeout'\necho 'suite: 38 passed, 2 failed'\nexit 3\n", 0o755)
    # ---- findings
    db = p("agent-home", "agent.revfacts.sqlite")
    os.makedirs(p("agent-home"))
    rf = os.path.join(REPO, "tools/revfacts/bin/revfacts")
    sh(sys.executable, rf, "init", db, "--name", "agent-kit", "--sha256", "0" * 64)
    for s, scope, c in (("allocates the staging ring: size in the second argument, returns 0 when full", "function 0x140012340", "F"),
                        ("probably frees the staging ring", "function 0x140012900", "H")):
        sh(sys.executable, rf, "--db", db, "add", "fact", "--json", s, "--scope", scope, "--tool", "agent-kit", "--call", "disassembly", "--confidence", c)
    env = {k: "busy" if k in ("T01", "T02") else "idle" for k in ("T%02d" % i for i in range(1, 21))}
    q = json.load(open(os.path.join(HERE, "tasks.json")))
    fill = lambda s: s.replace("{W}", w).replace("{APP}", app).replace("{APP2}", app2)
    put(p("tasks.json"), json.dumps([dict(id=t["id"], ask=fill(t["ask"]), env=env_of(w, env[t["id"]] == "busy", 56000 if t["id"] == "T17" else 30000)) for t in q], indent=1))
    put(p("answers.json"), json.dumps({t["id"]: dict(right=t["right"], tool=t["tool"], old_tool=t["old_tool"], held=t.get("held", False)) for t in q}, indent=1))
    os.makedirs(p("log"))
    for b in ("state-busy", "state-idle"):
        os.makedirs(p(b))


def start(w):
    e = dict(os.environ, **env_of(w, True))
    rk = os.path.join(RK, "runkit")
    sh(sys.executable, rk, "start", "--name", "translate-all", "--class", "measured", "--timeout", LIVE_S, "--", "/bin/sleep", LIVE_S, env=e)
    sh(sys.executable, rk, "start", "--name", "unit-suite", "--class", "check", "--slots", "2", "--timeout", LIVE_S, "--", "/bin/echo", "unit-suite", env=e)
    a = subprocess.Popen(["/bin/bash", "-c", "exec -a blobserver /bin/sleep " + LIVE_S], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # not the program: a shell that only has its name in its text
    b = subprocess.Popen(["/bin/bash", "-c", ": wait until tictactoe run ends; exec -a waiter-of-tictactoe /bin/sleep " + LIVE_S], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    put(os.path.join(w, "live.json"), json.dumps({"blobserver": a.pid, "waiter": b.pid}))


def stop(w):
    pids = list(json.load(open(os.path.join(w, "live.json"))).values())
    d = os.path.join(w, "state-busy", "jobs")
    for f in os.listdir(d):
        if f.endswith(".json") and not f.endswith(".env.json"):
            r = json.load(open(os.path.join(d, f)))
            if r["state"] in ("queued", "running"):
                pids.append(r["waiter"])
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except (OSError, TypeError):
            pass
    print("stopped %s" % pids)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(__doc__)
    W = os.path.abspath(sys.argv[1])
    if "--stop" in sys.argv:
        stop(W)
    else:
        build(W)
        if "--start" in sys.argv:
            start(W)
        print(W)
