#!/usr/bin/env python3
"""Tests of the switch registry (lib/runkit_switchreg.py), the decision rule (lib/runkit_decide.py) and the experiment
engine (lib/runkit_experiment.py, bin/runkit-experiment) with a fake program (test/fake-app.py). Stdlib only.
Every rule has a test; the cases are the ones that produced wrong conclusions in a real porting project:
  - a switch silently replaced by another one (an explicit worker count winning over a pool setting),
  - a switch structurally inert (its counter stays 0 all run),
  - turning a switch off silently moves to another code path that is unsafe to play,
  - two arms that reached different scenes (a fast and a slow mode) compared as if the switch made the difference,
  - a window that mixes capped pre-world frames with in-world frames.
Run: python3 test/test_experiment.py  (writes only under $MPK_TEST_DIR, default target/mpk-test/ at the repo root)
"""
import fcntl
import hashlib
import json
import types
import os
import shutil
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "lib"))
sys.path.insert(0, os.path.join(ROOT, "..", "lib"))
import runkit_app as A  # noqa: E402
import runkit_decide as D  # noqa: E402
import runkit_criteria as C  # noqa: E402
import runkit_crash as CR  # noqa: E402
import runkit_experiment as E  # noqa: E402
import runkit_preflight as PF  # noqa: E402
import runkit_proofs as PR  # noqa: E402
import runkit_switchreg as R  # noqa: E402
import runkit_runs  # noqa: E402
import runkit_screen as S  # noqa: E402

BIN = os.path.join(ROOT, "bin", "runkit-experiment")
SWB = os.path.join(ROOT, "bin", "runkit-switches")
APPB = os.path.join(ROOT, "bin", "runkit-app")
FAKE = os.path.join(HERE, "fake-app.py")
TEST = os.path.join(os.environ.get("MPK_TEST_DIR") or os.path.join(ROOT, "..", "..", "target", "mpk-test"),
                    "experiment-%d" % os.getpid())
# the engine looks at the screen of the machine: the tests give it a lit one, whatever this machine's is now
os.makedirs(TEST, exist_ok=True)
with open(os.path.join(TEST, "screen.json"), "w") as f:
    json.dump({"users": [{"kCGSSessionOnConsoleKey": True}], "displays": [[0, 3840, 2160, 60.0]]}, f)
os.environ["MPK_RUNKIT_SCREEN"] = os.path.join(TEST, "screen.json")
os.environ["MPK_RUNKIT_HOME"] = os.path.join(TEST, "home")        # what runs leave behind (disk of one run, usual power) stays with the tests

REGISTRY = """# runkit.switches 2
name\tdefault\toff\tcache_class\tlive\teffects\tdepends\tconflicts\toverrides\tconsequences\tforbid\tstatus\tsource\tnote
APP_FAST\t0\t\tno\tyes\t-\t-\t-\t-\t-\t-\tLIVE\ttest\tfaster frames
APP_WAKES\t0\t\tno\tyes\tdelta:inert_hits\t-\t-\t-\t-\t-\tLIVE\ttest\tlive, never acts
APP_SLOW\t0\t\tno\tno\t-\t-\t-\t-\t-\t-\tLIVE\ttest\tslower frames, not live
APP_TURBO\t0\t\tno\tno\tstat:turbo_hits\tAPP_QUEUE=1\t-\t-\t-\t-\tLIVE\ttest\tneeds the queue
APP_QUEUE\t0\t\tno\tno\t-\t-\t-\t-\t-\t-\tLIVE\ttest\t
APP_LEGACY\t0\t\tno\tno\t-\t-\tAPP_SAFE=1\tAPP_TURBO;;APP_LANES if APP_LEGACY>0\t-\t-\tLIVE\ttest\texplicit count wins
APP_LANES\t0\t\tno\tno\tlog:pool: lanes=([0-9]+)\t-\t-\t-\t-\t-\tLIVE\ttest\t
APP_INERT\t0\t\tno\tno\tdelta:inert_hits\t-\t-\t-\t-\t-\tLIVE\ttest\tnever acts
APP_SAFE\t0\t\tno\tno\t-\t-\t-\t-\t-\t-\tLIVE\ttest\t
APP_SHADE\t0\t\tyes\tyes\t-\t-\t-\t-\t-\t-\tLIVE\ttest\tchanges translations
APP_ODD\t0\t\t\tno\t-\t-\t-\t-\t-\t-\tLIVE\ttest\tno cache class
APP_HWPATH\t0\tunset,0\tyes\tno\t-\t-\t-\t-\t!APP_HWPATH => emulated-path\tplay: path:emulated-path & !APP_DROPPED # emulated path corrupts memory\tLIVE\ttest\toff = emulated
APP_DROPPED\tunset\t\tno\tno\t-\t-\t-\t-\t-\t-\tLIVE\ttest\t
APP_ONCE\t0\t\tno\tyes\tlog:took: APP_ONCE=([0-9]+)\t-\t-\t-\t-\t-\tLIVE\ttest\tsays it once, at the change
APP_MORE\t0\t\tno\tno\t-\t-\t-\t-\t-\t-\tLIVE\ttest\tmore draws
"""


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    return path


def adapter(d, **over):
    a = {"format": "runkit.experiment-adapter", "version": 1, "name": "fake",
         "registry": write(os.path.join(d, "switches.tsv"), REGISTRY),
         "context": "measure",
         "launch": [sys.executable, FAKE, "run"],
         "samples": {"regex": r"stats t=([0-9.]+) (.*)$"},
         "world_ready": "stat:world>0",
         "metric": {"field": "frame_ms", "unit": "ms"},
         "window": {"start_s": 0.1, "end_s": 1.1},
         "effect_deadline_s": 0.4,
         "fingerprint": [{"name": "tris", "field": "tris", "at_s": 0.2}],
         "labels": [{"label": "slow", "when": "tris>10000000"}, {"label": "fast", "when": "tris<6000000"}],
         "poll_s": 0.02, "max_run_s": 120, "stop_grace_s": 5, "min_coverage": 0.6,
         "control": {"argv": [sys.executable, FAKE, "ctl", "{run_dir}", "{assign...}"], "ok_regex": "^ok "},
         "inrun": {"warm_s": 0.2, "block_s": 0.5, "settle_s": 0.1, "pairs": 4},
         "decision": {"min_n": 3, "equiv_pct": 1.0, "ci": 0.95},
         "lock": {"path": os.path.join(d, "lock"), "wait_s": 1.0}}
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            a[k].update(v)
        else:
            a[k] = v
    if "proofs" not in over:
        a["proofs"] = proofs(d)
    p = os.path.join(d, "adapter.json")
    write(p, json.dumps(a))
    return p


def made_up(good, extra=""):
    """A log as the fake program writes it: with every counter moving, or with none and a GPU error."""
    k = lambda i: i if good else 0
    return "".join("stats t=%.2f frame_ms=40 tris=4000000 world=%d turbo_hits=%d inert_hits=%d new_hits=%d draws=1000 bad=%d\n%s" % (
        i * 0.1, i > 2, k(i), k(i), k(i), not good, ("pool: lanes=%d\n" % (4 if good else 0) if i % 3 == 0 else "") + ("took: APP_ONCE=1\n" if good and i == 4 else "")) for i in range(60)) + ("" if good else "gpu error: command buffer failed\n") + extra


def proofs(d, rows=None, **logs):
    """A proofs file with one good and one bad log for every guard the tests use; `rows`: only these (guard, kind, log name)."""
    logs = logs or {"good": made_up(True, "drawn at 640x360\n"), "bad": made_up(False).replace("world=1", "world=0")}
    rows = rows or [(g, k, k) for g in ("effect:APP_WAKES", "effect:APP_TURBO", "effect:APP_INERT", "effect:APP_LANES", "effect:APP_NEW", "effect:APP_ONCE", "gpu_errors", "require:four lanes", "require:size", "require:stats") for k in ("good", "bad")]
    for n, text in logs.items():
        write(os.path.join(d, "proofs", n + ".log"), text)
    return write(os.path.join(d, "proofs", "proofs.tsv"), "# runkit.proofs 1\nguard\tkind\tlog\tsha256\tnote\n" + "".join(
        "%s\t%s\t%s.log\t%s\tmade up\n" % (g, k, n, hashlib.sha256(logs[n].encode()).hexdigest()) for g, k, n in rows))


def arms(d, rows):
    return write(os.path.join(d, "arms.tsv"), "# runkit.arms 1\nlabel\tenv\n" + "".join("%s\t%s\n" % r for r in rows))


# How much longer a slow machine gets. min_coverage is never touched: a machine that stalls longer than a 0.4 s block can
# take is given longer blocks and windows, and a shortfall that is not the machine's is still there in the longer ones.
STRETCH = (1, 3, 6)


def stretch(path, k):
    """Every time span of the adapter file, k times as long."""
    with open(path) as f:
        a = json.load(f)
    for sec, keys in (("window", ("start_s", "end_s")), ("inrun", ("warm_s", "block_s", "settle_s"))):
        for key in keys:
            a[sec][key] = round(a[sec][key] * k, 3)
    for key in ("effect_deadline_s", "max_run_s"):
        a[key] = round(a[key] * k, 3)
    write(path, json.dumps(a))


def only_coverage(v):
    """Is some run of this verdict VOID for too few samples or too little time, and nothing else?"""
    return any(x["reasons"] and all("coverage" in r or "max_run_s" in r for r in x["reasons"]) for x in (v or {}).get("runs", []))


def experiment(d, extra=(), env=None, adapter_file="adapter.json"):
    e = dict(os.environ)
    e.update(env or {})
    base = os.path.join(d, "adapter.json")          # holds the timings, also for an overlay that extends it
    with open(base) as f:
        original = f.read()
    for k in STRETCH:
        if k != 1:
            write(base, original)
            stretch(base, k)
            for used in (os.path.join(d, "out"), os.path.join(d, "stamps"), (env or {}).get("FAKE_GPU_ERR")):
                if used and os.path.exists(used):    # the next try starts from the same state as the first
                    os.rename(used, "%s.short%d" % (used, k))
            os.makedirs(os.path.join(d, "stamps"), exist_ok=True)
            sys.stderr.write("slow machine: coverage short in %s, again with timings x%d\n" % (os.path.basename(d), k))
        r = subprocess.run([sys.executable, BIN, "run", "--adapter", os.path.join(d, adapter_file), "--arms",
                            os.path.join(d, "arms.tsv"), "--out", os.path.join(d, "out"), "--binary", FAKE] + list(extra),
                           capture_output=True, text=True, env=e, timeout=300)
        v = None
        vp = os.path.join(d, "out", "verdict.json")
        if os.path.isfile(vp):
            with open(vp) as f:
                v = json.load(f)
        if not only_coverage(v):
            break
    return r, v


class Registry(unittest.TestCase):
    def setUp(self):
        self.r = R.load(write(os.path.join(TEST, "reg", "switches.tsv"), REGISTRY))

    def kinds(self, env, ctx="any", touched=None):
        return sorted({(k, n) for k, n, _ in self.r.check_arm(env, ctx, touched)})

    def test_override_voids_the_overridden_switch(self):
        # an explicit count (APP_LEGACY) replaces the pool switch (APP_LANES): testing APP_LANES then proves nothing
        self.assertIn(("OVERRIDDEN", "APP_LANES"), self.kinds({"APP_LANES": "8", "APP_LEGACY": "1"}, touched=["APP_LANES", "APP_LEGACY"]))
        self.assertIn(("OVERRIDDEN", "APP_TURBO"), self.kinds({"APP_TURBO": "1", "APP_QUEUE": "1", "APP_LEGACY": "1"}))

    def test_override_condition_and_off(self):
        self.assertEqual(self.kinds({"APP_LANES": "8", "APP_LEGACY": "0"}), [])
        self.assertEqual(self.kinds({"APP_LANES": "8"}), [])

    def test_override_only_when_target_touched(self):
        self.assertEqual(self.kinds({"APP_LANES": "8", "APP_LEGACY": "1"}, touched=["APP_LEGACY"]), [])

    def test_depends(self):
        self.assertIn(("DEPENDS", "APP_TURBO"), self.kinds({"APP_TURBO": "1"}))
        self.assertNotIn(("DEPENDS", "APP_TURBO"), self.kinds({"APP_TURBO": "1", "APP_QUEUE": "1"}))

    def test_conflict(self):
        self.assertIn(("CONFLICT", "APP_LEGACY"), self.kinds({"APP_LEGACY": "1", "APP_SAFE": "1"}))

    def test_unknown_switch(self):
        self.assertIn(("UNKNOWN", "APP_NOPE"), self.kinds({"APP_NOPE": "1"}, touched=["APP_NOPE"]))

    def test_consequence_path_and_forbidden_in_play(self):
        # off (and unset: default 0) silently moves to the emulated path; that path is forbidden in play
        self.assertIn("emulated-path", self.r.paths({"APP_HWPATH": "0"}))
        self.assertIn("emulated-path", self.r.paths({}))
        self.assertNotIn("emulated-path", self.r.paths({"APP_HWPATH": "1"}))
        self.assertIn(("FORBIDDEN", "APP_HWPATH"), self.kinds({"APP_HWPATH": "0"}, "play"))
        self.assertIn(("FORBIDDEN", "APP_HWPATH"), self.kinds({}, "play"))
        self.assertEqual(self.kinds({"APP_HWPATH": "0"}, "measure"), [])
        self.assertEqual(self.kinds({"APP_HWPATH": "0", "APP_DROPPED": "x"}, "play"), [])

    def test_cache_class(self):
        self.assertTrue(self.r.get("APP_SHADE").cache_affecting)
        self.assertTrue(self.r.get("APP_ODD").cache_affecting)        # unknown = yes (fail closed)
        self.assertFalse(self.r.get("APP_FAST").cache_affecting)

    def test_effects(self):
        on = {"APP_TURBO": "1", "APP_LANES": "4", "APP_INERT": "1"}
        s = [{"t": 0, "turbo_hits": "0", "inert_hits": "5"}, {"t": 1, "turbo_hits": "7", "inert_hits": "5"}]
        res = {n: R.eval_effect(e, s, ["pool: lanes=0", "x", "pool: lanes=4"]) for n, e in self.r.effects_of(list(on), on)}
        self.assertTrue(res["APP_TURBO"][1])
        self.assertTrue(res["APP_LANES"][1])
        self.assertFalse(res["APP_INERT"][1])                          # delta 0: inert
        v, ok, _ = R.eval_effect("log:pool: lanes=([0-9]+)", s, ["pool: lanes=0"])
        self.assertFalse(ok)                                           # lanes never on
        v, ok, _ = R.eval_effect("stat:missing", s, [])
        self.assertFalse(ok)                                           # an absent counter is not a pass
        self.assertEqual(self.r.effects_of(["APP_TURBO"], {"APP_TURBO": "0"}), [])

    def test_lint(self):
        self.assertEqual(self.r.lint(), ["APP_ODD: cache_class is not yes/no (treated as yes)"])
        bad = REGISTRY + "APP_BAD\t0\t\tno\tno\tnope:x\t-\t-\tAPP_GHOST\t-\tplay: path:nowhere\t-\t-\t-\n"
        probs = R.load(write(os.path.join(TEST, "reg", "bad.tsv"), bad)).lint()
        self.assertTrue(any("unknown switch APP_GHOST" in p for p in probs))
        self.assertTrue(any("path 'nowhere'" in p for p in probs))
        self.assertTrue(any("bad effect kind" in p for p in probs))

    def test_cli_arm_and_gate(self):
        p = os.path.join(TEST, "reg", "switches.tsv")
        r = subprocess.run([sys.executable, SWB, "--registry", p, "arm", "APP_LANES=8", "APP_LEGACY=1"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 3)
        self.assertIn("ARM-CHECK OVERRIDDEN APP_LANES", r.stdout)
        ef = write(os.path.join(TEST, "reg", "play.env"), "HOME=/x\nAPP_HWPATH=0\n")
        r = subprocess.run([sys.executable, SWB, "--registry", p, "gate", "--context", "play", "--env-file", ef], capture_output=True, text=True)
        self.assertEqual(r.returncode, 78)
        self.assertIn("SWITCH-GATE verdict=REFUSED", r.stdout)
        r = subprocess.run([sys.executable, SWB, "--registry", p, "gate", "--context", "play", "APP_HWPATH=1"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)
        r = subprocess.run([sys.executable, SWB, "--registry", p, "lint"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)


class Decide(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(D.decide([40, 41, 40.5, 40.2], [34, 34.5, 34.2, 34.1])["decision"], "FASTER")
        self.assertEqual(D.decide([40, 41, 40.5], [46, 47, 46.5])["decision"], "SLOWER")
        self.assertEqual(D.decide([40.0, 40.1, 40.05, 40.02], [40.01, 40.06, 40.03, 40.08])["decision"], "SAME")
        self.assertEqual(D.decide([30, 50, 40], [31, 52, 38])["decision"], "CANNOT TELL")
        d = D.decide([40, 41], [30, 31, 32])
        self.assertEqual((d["decision"], d["verdict"]), ("VOID", "VOID"))

    def test_deterministic(self):
        a, b = [40, 41, 39, 40.5], [38, 39, 37.5, 38.2]
        self.assertEqual(D.decide(a, b), D.decide(a, b))


def fake_run(idx, arm, label, value, verdict="PASS"):
    return {"idx": idx, "arm": arm, "label": label, "verdict": verdict, "reasons": [],
            "metric": {"value": value, "n": 50, "coverage": 1.0}}


class Judge(unittest.TestCase):
    def setUp(self):
        self.a = E.load_adapter(adapter(os.path.join(TEST, "judge")))
        self.plan = {"mode": "abab", "context": "play", "differing": ["APP_X"], "inrun_refused": [],
                     "arms": [{"label": "base", "void": False, "findings": [], "env_hash": "e1", "binary_sha": "b1"},
                              {"label": "cand", "void": False, "findings": [], "env_hash": "e2", "binary_sha": "b1"}]}

    def test_cross_label_refused(self):
        # base reached the fast scene 3 times, cand the slow one 3 times: the gap is the scene, not the switch
        runs = [fake_run(i, "base", "fast", 43.5 + i * 0.1) for i in range(3)] + \
               [fake_run(3 + i, "cand", "slow", 63.3 + i * 0.1) for i in range(3)]
        v = E.judge(self.plan, runs, self.a)
        self.assertEqual(v["verdict"], "VOID")
        self.assertIn("cross-label", v["comparisons"][0]["why"])

    def test_same_label_decides_and_other_label_ignored(self):
        runs = [fake_run(i, "base", "fast", 43.5 + i * 0.1) for i in range(3)] + \
               [fake_run(3 + i, "cand", "fast", 40.0 + i * 0.1) for i in range(3)] + \
               [fake_run(6, "cand", "slow", 63.0)]
        v = E.judge(self.plan, runs, self.a)
        c = v["comparisons"][0]
        self.assertEqual((v["verdict"], c["decision"], c["label"]), ("PASS", "FASTER", "fast"))
        self.assertEqual(c["runs_per_label"], {"fast": [3, 3], "slow": [0, 1]})
        n = v["numbers"][0]
        for k in ("binary_sha", "env_hash", "label", "n", "coverage_min", "source"):
            self.assertIn(k, n["provenance"])

    def test_equal_programs_that_differ_by_luck_are_no_verdict(self):
        """Seen: three runs a side of one and the same program came out SLOWER."""
        runs = [fake_run(i, "base", "fast", x) for i, x in enumerate((40.0, 41.0, 40.4))] + [fake_run(3 + i, "cand", "fast", x) for i, x in enumerate((41.05, 41.3, 41.1))]
        v = E.judge(self.plan, runs, self.a)
        c = v["comparisons"][0]
        self.assertEqual((v["verdict"], c["decision"]), ("VOID", "CANNOT TELL"))
        self.assertRegex(c["why"], r"\(sees 2\.\d+ %, measured 1\.\d+ %; \d+ more pairs? would see it")
        self.assertGreater(c["sees_pct"], abs(c["delta_pct"]))

    def test_a_timer_in_one_arm_only_is_no_comparison(self):
        def runs(base, cand):
            return [dict(fake_run(i, "base", "fast", 43.5 + i * .1), disturbs=base) for i in range(3)] + [dict(fake_run(3 + i, "cand", "fast", 40 + i * .1), disturbs=cand) for i in range(3)]
        v = E.judge(self.plan, runs("", "cost,order"), self.a)
        self.assertEqual(v["verdict"], "VOID")
        self.assertIn("its measuring changed cost,order, that of the base nothing", str(v["runs"][3]["reasons"]))
        v = E.judge(self.plan, runs("order", "order"), self.a)
        self.assertEqual(v["verdict"], "PASS")
        self.assertIn("no figure here is that of play", str(v["unknowns"]))

    def test_one_run_an_arm_has_figures_and_no_verdict(self):
        self.a["decision"]["min_n"] = 1
        v = E.judge(self.plan, [fake_run(0, "base", "fast", 40.0), fake_run(1, "cand", "fast", 20.0)], self.a)
        self.assertEqual(v["verdict"], "VOID")
        self.assertIn("no verdict on speed", str(v["comparisons"][0]))
        self.assertEqual(v["comparisons"][0]["per_label"][0]["median_cand"], 20.0)

    def test_void_runs_do_not_count(self):
        runs = [fake_run(i, "base", "fast", 43.5) for i in range(3)] + \
               [fake_run(3 + i, "cand", "fast", 40.0, verdict="VOID") for i in range(3)]
        self.assertEqual(E.judge(self.plan, runs, self.a)["verdict"], "VOID")

    def test_window_anchored_on_world(self):
        # 2 s of capped pre-world frames at 33.3 ms, then the world at 40 ms: the window must hold world frames only
        s = [{"t": i * 0.1, "frame_ms": "33.3", "world": "0", "tris": "0"} for i in range(20)] + \
            [{"t": 2.0 + i * 0.1, "frame_ms": "40.0", "world": "1", "tris": "4000000"} for i in range(30)]

        class T:
            samples, lines = s, []
        w = E.world_t(T, "stat:world>0")
        self.assertAlmostEqual(w, 2.0)
        m = E.window_metric(s, w + 0.1, w + 1.1, "frame_ms")
        self.assertEqual(m["value"], 40.0)
        self.assertGreaterEqual(m["coverage"], 0.95)
        self.assertEqual(E.fingerprint(s, w, self.a)[1], "fast")
        # K consecutive samples: a one-sample spike before the world does not anchor the window
        s2 = list(s)
        s2[5] = dict(s2[5], world="1")
        T.samples = s2
        self.assertAlmostEqual(E.world_t(T, "stat:world>0"), 0.5)
        self.assertAlmostEqual(E.world_t(T, "stat:world>0 x5"), 2.0)

    def test_label_unknown_when_metric_missing(self):
        self.assertEqual(E.label_of({"tris": None}, self.a), "unknown")
        self.assertEqual(E.label_of({"tris": 8e6}, self.a), "unknown")      # between the two modes


class Plan(unittest.TestCase):
    def mk(self, rows, **kw):
        d = os.path.join(TEST, "plan-%d" % id(rows))
        a = E.load_adapter(adapter(d, **kw))
        return E.Engine(a, E.load_arms(arms(d, rows)), os.path.join(d, "out"), binary=FAKE, echo=False).plan()

    def test_modes(self):
        p = self.mk([("base", "-"), ("fast", "APP_FAST=1")])
        self.assertEqual(p["mode"], "inrun")
        self.assertTrue(any("APP_FAST: no effect counter" in w and "where it is read, test" in w for w in p["warnings"]))
        p = self.mk([("base", "-"), ("slow", "APP_SLOW=1")])
        self.assertEqual(p["mode"], "abab")
        self.assertTrue(any("not live" in x for x in p["inrun_refused"]))
        p = self.mk([("base", "-"), ("shade", "APP_SHADE=1")])
        self.assertEqual(p["mode"], "abab")
        self.assertTrue(p["arms"][1]["void"])                          # cache-affecting, no preflight
        p = self.mk([("base", "-"), ("shade", "APP_SHADE=1")], preflight={"argv": ["true"]})
        self.assertFalse(p["arms"][1]["void"])

    def test_inrun_refused_for_cache_switch(self):
        d = os.path.join(TEST, "plan-refuse")
        a = E.load_adapter(adapter(d))
        eng = E.Engine(a, E.load_arms(arms(d, [("base", "-"), ("shade", "APP_SHADE=1")])), os.path.join(d, "out"), mode="inrun", echo=False)
        with self.assertRaises(E.EngineError):
            eng.plan()


class EndToEnd(unittest.TestCase):
    """Real processes (the fake program). About 30 s in total."""

    def test_inrun_ab_faster(self):
        d = os.path.join(TEST, "e2e-inrun")
        adapter(d)
        arms(d, [("base", "-"), ("fast", "APP_FAST=1")])
        r, v = experiment(d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(v["experiment"]["mode"], "inrun")
        c = v["comparisons"][0]
        self.assertEqual((c["decision"], c["label"]), ("FASTER", "fast"))
        self.assertEqual(c["n_base"], 4)
        self.assertTrue(r.stdout.strip().splitlines()[-1].startswith("EXPERIMENT verdict=PASS"))
        rd = os.path.join(d, "out", "runs", "00-base")
        for f in ("run.json", "samples.tsv", "flips.tsv", "launch.json", "arm.env", "reproduce.sh", "launcher.out"):
            self.assertTrue(os.path.isfile(os.path.join(rd, f)), f)
        flips = open(os.path.join(rd, "flips.tsv")).read().splitlines()[2:]
        self.assertEqual(len(flips), 8)
        self.assertTrue(all("\tTrue\t" in x for x in flips))
        # judge again from the bundle: same decision
        r2 = subprocess.run([sys.executable, BIN, "judge", "--adapter", os.path.join(d, "adapter.json"), os.path.join(d, "out")],
                            capture_output=True, text=True)
        self.assertEqual(r2.returncode, 0)
        self.assertEqual(json.load(open(os.path.join(d, "out", "verdict.json")))["comparisons"][0]["decision"], "FASTER")

    def test_inrun_many_candidates_in_one_start(self):
        d = os.path.join(TEST, "e2e-inrun-many")
        adapter(d, inrun={"pairs": 3})
        arms(d, [("base", "-"), ("fast", "APP_FAST=1"), ("same", "APP_FAST=0"), ("inert", "APP_WAKES=1")])
        r, v = experiment(d)
        self.assertEqual(v["experiment"]["mode"], "inrun", r.stdout + r.stderr)
        self.assertEqual(len(v["runs"]), 1)
        got = {c["cand"]: c for c in v["comparisons"]}
        self.assertEqual(got["fast"]["decision"], "FASTER", r.stdout)
        self.assertNotIn(got["same"]["decision"], ("FASTER", "SLOWER", "VOID"), r.stdout)
        self.assertEqual(got["fast"]["n_cand"], 3)
        self.assertEqual(got["fast"]["beside_base"]["n"], 3)
        self.assertLess(got["fast"]["beside_base"]["high_pct"], 0)
        # the switch that never acts takes its own arm out, not the run
        self.assertEqual(got["inert"]["decision"], "VOID")
        self.assertIn("effect counter 0", got["inert"]["why"])
        flips = [x.split("\t") for x in open(os.path.join(d, "out", "runs", "00-base", "flips.tsv")).read().splitlines()[2:]]
        with open(os.path.join(d, "out", "runs", "00-base", "run.json")) as f:
            order = [b["label"] for b in json.load(f)["blocks"]]
        self.assertEqual(order, ["base", "fast", "base", "same", "base", "inert", "base", "inert", "base", "same", "base", "fast", "base", "fast", "base", "same", "base", "inert", "base"])
        # every side names every switch, so nothing of the one before stays
        self.assertTrue(all("APP_FAST=" in x[3] and "APP_WAKES=" in x[3] for x in flips), flips)
        # another field, from the same run: read from the log, not the first one's numbers
        a = json.load(open(os.path.join(d, "adapter.json")))
        a["metric"] = {"field": "draws", "unit": "1"}
        write(os.path.join(d, "draws.json"), json.dumps(a))
        subprocess.run([sys.executable, BIN, "judge", "--adapter", os.path.join(d, "draws.json"), os.path.join(d, "out")], capture_output=True, text=True)
        c = json.load(open(os.path.join(d, "out", "verdict.json")))["comparisons"][0]
        self.assertGreater(c["median_base"], 500)

    def test_inrun_one_refused_candidate_leaves_the_others(self):
        d = os.path.join(TEST, "e2e-inrun-refused")
        ctl = write(os.path.join(d, "ctl.py"), "import os, sys\nif 'APP_WAKES=1' in sys.argv: print('refused'); sys.exit(1)\n"
                    "os.execv(sys.executable, [sys.executable, %r, 'ctl'] + sys.argv[1:])\n" % FAKE)
        adapter(d, control={"argv": [sys.executable, ctl, "{run_dir}", "{assign...}"], "ok_regex": "^ok "}, inrun={"pairs": 3}, min_coverage=0.05)    # about the refused flip, not about samples: a starved program voids nothing here
        # APP_QUEUE is not live: all arms share it, so it is not told to the running program
        arms(d, [("base", "APP_QUEUE=1"), ("inert", "APP_QUEUE=1 APP_WAKES=1"), ("fast", "APP_QUEUE=1 APP_FAST=1")])
        r, v = experiment(d)
        got = {c["cand"]: c for c in v["comparisons"]}
        self.assertEqual((got["fast"]["decision"], got["inert"]["decision"]), ("FASTER", "VOID"), r.stdout + r.stderr)
        self.assertIn("did not confirm", got["inert"]["why"])
        with open(os.path.join(d, "out", "runs", "00-base", "flips.tsv")) as f:
            self.assertNotIn("APP_QUEUE", f.read())

    def test_inrun_flips_keep_the_frame_the_channel_says_and_need_it(self):
        for says, decision in (('"acts_from":42', "FASTER"), ("done", "VOID")):
            d = os.path.join(TEST, "e2e-inrun-frame-" + decision)
            ctl = write(os.path.join(d, "ctl.py"), "import subprocess, sys\nr = subprocess.run([sys.executable, %r, 'ctl'] + sys.argv[1:], capture_output=True, text=True)\n"
                        "print(r.stdout.strip() + ' ' + %r); sys.exit(r.returncode)\n" % (FAKE, says))
            adapter(d, control={"argv": [sys.executable, ctl, "{run_dir}", "{assign...}"], "ok_regex": "^ok ", "frame_regex": '"acts_from":([0-9]+)'}, inrun={"pairs": 3}, min_coverage=0.05)
            arms(d, [("base", "APP_QUEUE=1"), ("fast", "APP_QUEUE=1 APP_FAST=1")])
            r, v = experiment(d)
            self.assertEqual(v["comparisons"][0]["decision"], decision, r.stdout + r.stderr)
            if decision == "FASTER":
                with open(os.path.join(d, "out", "runs", "00-base", "flips.tsv")) as f:
                    self.assertEqual([l.split("\t")[-1].strip() for l in f.read().splitlines()[2:4]], ["42", "42"])

    def test_inrun_a_shared_switch_that_never_acts_is_a_warning(self):
        d = os.path.join(TEST, "e2e-inrun-shared")
        adapter(d, inrun={"pairs": 3})
        arms(d, [("base", "APP_INERT=1"), ("fast", "APP_INERT=1 APP_FAST=1")])
        r, v = experiment(d)
        self.assertEqual(v["comparisons"][0]["decision"], "FASTER", r.stdout + r.stderr)
        self.assertIn("the same in every arm: APP_INERT", v["runs"][0]["warnings"][0])

    def test_inrun_a_line_said_as_the_flip_is_made_counts_for_its_arm(self):
        d = os.path.join(TEST, "e2e-inrun-once")
        adapter(d, inrun={"pairs": 3})
        arms(d, [("base", "-"), ("once", "APP_ONCE=1 APP_FAST=1")])
        r, v = experiment(d)
        self.assertEqual(v["comparisons"][0]["decision"], "FASTER", r.stdout + r.stderr)

    def test_the_machine_is_recorded_beside_each_run(self):
        d = os.path.join(TEST, "e2e-machine")
        report = {"format": "runkit.machine-report", "window": {"seconds": 9.0}, "words": {}, "values": {"gpu.mhz": {"mean": 1500.0}},
                  "gpu_users": [{"role": "other", "gpu_pct_of_window": 46.0}, {"role": "run", "gpu_pct_of_window": 50.0}],
                  "lines": ["the run itself, app, used 50 % of the GPU for 9 of 9 s", "Browser used 46 % of the GPU for 9 of 9 s"]}
        # a stand-in for the recorder: `record --out FILE ...` until SIGTERM, `report FILE ...`
        b = write(os.path.join(d, "recorder"), "#!/bin/bash\necho \"$@\" >> '%s/calls'\nif [ $1 = sample ]; then echo '{\"format\": \"runkit.machine-sample\", \"gpu_users\": []}'; exit; fi\nif [ $1 = report ]; then echo '%s'; exit; fi\n"
                  "trap 'echo end >> \"$3\"; exit 0' TERM\necho start > \"$3\"\nwhile :; do sleep 0.1; done\n" % (d, json.dumps(report)))
        os.chmod(b, 0o755)
        adapter(d, machine={"every_s": 1, "own": ["helper"]})
        arms(d, [("base", "-"), ("fast", "APP_FAST=1")])
        r, v = experiment(d, env={"MPK_RUNKIT_MACHINE_BIN": b})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        m = v["runs"][0]["machine"]
        self.assertEqual((m["others_gpu_pct"], m["lines"], m["mean"]), (46.0, ["Browser used 46 % of the GPU for 9 of 9 s"], {"gpu.mhz": 1500.0}))
        with open(os.path.join(d, "out", "runs", "00-base", "machine.tsv")) as f:
            self.assertEqual(f.read(), "start\nend\n")
        with open(os.path.join(d, "calls")) as f:
            calls = f.read()
        self.assertRegex(calls, r"report \S+ --json --from \S+ --to \S+ .*--own helper")
        # without the recorder the run is judged as ever, and says why there is no recording
        d = os.path.join(TEST, "e2e-no-machine")
        adapter(d, machine={})
        arms(d, [("base", "-"), ("fast", "APP_FAST=1")])
        r, v = experiment(d, env={"MPK_RUNKIT_MACHINE_BIN": "/no/such/file"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("not built", v["runs"][0]["machine"]["unknown"])

    def test_slow_control_channel_keeps_blocks_whole(self):
        # a flip that takes longer than planned must not cut its block: the last one was stopped on the planned time
        d = os.path.join(TEST, "e2e-slow-ctl")
        slow = write(os.path.join(d, "slow-ctl.py"), "import os, sys, time\ntime.sleep(0.7)\n"
                     "os.execv(sys.executable, [sys.executable, %r, 'ctl'] + sys.argv[1:])\n" % FAKE)
        adapter(d, control={"argv": [sys.executable, slow, "{run_dir}", "{assign...}"], "ok_regex": "^ok "})
        arms(d, [("base", "-"), ("fast", "APP_FAST=1")])
        r, v = experiment(d)
        rd = os.path.join(d, "out", "runs", "00-base")
        with open(os.path.join(rd, "flips.tsv")) as f:
            flips = [float(x.split("\t")[0]) for x in f.read().splitlines()[2:]]
        with open(os.path.join(rd, "samples.tsv")) as f:
            rows = [x.split("\t") for x in f.read().splitlines() if not x.startswith("#")]
        last = float(rows[-1][rows[0].index("t")])
        with open(os.path.join(d, "adapter.json")) as f:
            block = json.load(f)["inrun"]["block_s"]
        self.assertEqual(len(flips), 8, r.stdout + r.stderr)
        for a, b in zip(flips, flips[1:] + [last + 0.3]):       # 0.3: the last sample before the stop
            self.assertGreaterEqual(b - a, block, r.stdout)

    def test_inrun_scene_fork_is_void(self):
        d = os.path.join(TEST, "e2e-fork")
        adapter(d)
        arms(d, [("base", "-"), ("fast", "APP_FAST=1")])
        r, v = experiment(d, env={"FAKE_SCENE": "fork", "FAKE_FORK_S": "1.5"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("scene label changed", json.dumps(v["runs"]))

    def test_abab_slower(self):
        d = os.path.join(TEST, "e2e-abab")
        adapter(d)
        arms(d, [("base", "-"), ("slow", "APP_SLOW=1")])
        r, v = experiment(d)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        c = v["comparisons"][0]
        self.assertEqual((v["experiment"]["mode"], c["decision"], c["n_base"], c["n_cand"]), ("abab", "SLOWER", 3, 3))
        order = [x["arm"] for x in v["runs"]]
        self.assertEqual(order, ["base", "slow", "slow", "base", "base", "slow"])

    def test_abab_effect_zero_is_void_and_stops_early(self):
        d = os.path.join(TEST, "e2e-inert")
        adapter(d)
        arms(d, [("base", "-"), ("inert", "APP_INERT=1")])
        t0 = time.time()
        r, v = experiment(d, extra=["--repeats", "1"])
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        run = [x for x in v["runs"] if x["arm"] == "inert"][0]
        self.assertIn("effect counter 0", " ".join(run["reasons"]))
        self.assertIn("EFFECT APP_INERT ZERO", r.stdout)
        self.assertLess(time.time() - t0, 30)

    def test_stop_command_timeout_voids_the_run_and_the_series_continues(self):
        d = os.path.join(TEST, "e2e-stop-timeout")
        adapter(d, stop={"argv": [sys.executable, "-c", "import time; time.sleep(30)"]},
                stop_cmd_timeout_s=0.5, stop_escalate_wait_s=0.5, stop_after_void=0)   # the rule that ends a series for it is tested in Series
        arms(d, [("base", "-"), ("slow", "APP_SLOW=1")])
        t0 = time.time()
        r, v = experiment(d, extra=["--repeats", "2"])
        self.assertNotIn("Traceback", r.stdout + r.stderr)
        self.assertEqual(len(v["runs"]), 4, r.stdout + r.stderr)          # the series ran to its end
        for run in v["runs"]:
            self.assertEqual(run["verdict"], "VOID")
            self.assertIn("stop escalated: stop command exceeded", " ".join(run["reasons"]))
        self.assertLess(time.time() - t0, 120)

    def test_static_override_runs_nothing(self):
        d = os.path.join(TEST, "e2e-override")
        adapter(d)
        arms(d, [("base", "-"), ("lanes", "APP_LANES=8 APP_LEGACY=1")])
        r, v = experiment(d)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(v["runs"], [])
        self.assertIn("OVERRIDDEN", v["comparisons"][0]["why"])
        self.assertFalse(os.path.isdir(os.path.join(d, "out", "runs")))

    def test_forbidden_in_play_runs_nothing(self):
        d = os.path.join(TEST, "e2e-forbid")
        adapter(d, context="play")
        arms(d, [("base", "APP_HWPATH=1"), ("emul", "APP_HWPATH=0")])
        r, v = experiment(d)
        self.assertEqual(r.returncode, 3)
        self.assertIn("FORBIDDEN", v["comparisons"][0]["why"])

    def test_lock_busy(self):
        d = os.path.join(TEST, "e2e-lock")
        adapter(d)
        arms(d, [("base", "-"), ("fast", "APP_FAST=1")])
        fd = os.open(os.path.join(d, "lock"), os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            r, _ = experiment(d)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        self.assertEqual(r.returncode, 75, r.stderr)

    def test_disk_budget(self):
        d = os.path.join(TEST, "e2e-disk")
        adapter(d, disk={"min_free_gb": 1e9})
        arms(d, [("base", "-"), ("fast", "APP_FAST=1")])
        r, _ = experiment(d)
        self.assertEqual(r.returncode, 78, r.stderr)

    def test_the_turn_of_another_owner(self):
        """Seen: turns were files with an owner's name, and a series started while another one's file stood there."""
        d = os.path.join(TEST, "e2e-turns")
        adapter(d, turns={"files": "turn-*", "mine": "turn-me"})
        arms(d, [("base", "-"), ("fast", "APP_FAST=1")])
        write(os.path.join(d, "turn-me"), "mine\n")
        spec, turn = {"files": "turn-*", "mine": "turn-me"}, lambda: E.not_my_turn(spec, d)
        self.assertEqual(turn(), "")
        write(os.path.join(d, "turn-ana"), "until 23:00, menus\n")
        r, _ = experiment(d)
        self.assertEqual(r.returncode, 75, r.stdout + r.stderr)
        self.assertRegex(r.stdout + r.stderr, r"turn-ana \(until 23:00, menus\)")
        self.assertFalse(os.path.exists(os.path.join(d, "out", "runs", "00-base", "launcher.out")))
        spec = {"file": "x"}
        self.assertRaises(E.EngineError, turn)

    def test_quiet_gate(self):
        d = os.path.join(TEST, "e2e-quiet")
        probe = write(os.path.join(d, "probe.sh"), "#!/bin/sh\necho gpu=50 cpu=10\n")
        os.chmod(probe, 0o755)
        adapter(d, quiet={"window_s": 0.2, "interval_s": 0.05, "gpu_max": 2, "max_wait_s": 0.3, "probe_argv": [probe]})
        arms(d, [("base", "-"), ("fast", "APP_FAST=1")])
        r, _ = experiment(d)
        self.assertEqual(r.returncode, 75, r.stderr)
        write(probe, "#!/bin/sh\necho gpu=0 cpu=10\n")
        r, v = experiment(d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_fingerprint_offline(self):
        # an old run can be labelled after the fact from its log alone
        d = os.path.join(TEST, "e2e-offline")
        adapter(d)
        os.makedirs(d, exist_ok=True)
        e = dict(os.environ, FAKE_RUN_S="1.6", FAKE_SCENE="slow")
        log = os.path.join(d, "app.log")
        with open(log, "w") as f:
            subprocess.run([sys.executable, FAKE, "run"], stdout=f, env=e, cwd=d, timeout=30)
        r = subprocess.run([sys.executable, BIN, "fingerprint", "--adapter", os.path.join(d, "adapter.json"), log],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["label"], "slow")
        self.assertAlmostEqual(out["metric"]["value"], 60.0, delta=1.5)


class Sync(unittest.TestCase):
    """runkit-switches sync: parts from git refs named in a queue file, a converter, hand rules, binary gaps; the engine
    refuses an experiment whose binary carries a name the registry lacks, and names the file to edit."""

    def setUp(self):
        self.d = os.path.join(TEST, "sync-" + self._testMethodName)
        self.repo = os.path.join(self.d, "repo")
        os.makedirs(self.repo, exist_ok=True)
        g = ["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        led = "name\tstatus\teffect\nAPP_OLD\tLIVE\tstat:old_hits\n"
        write(os.path.join(self.repo, "switches.tsv"), led)
        subprocess.run(g + ["add", "."], check=True)
        subprocess.run(g + ["commit", "-qm", "base"], check=True)
        subprocess.run(g + ["checkout", "-qb", "fx/new"], check=True)
        write(os.path.join(self.repo, "switches.tsv"), led + "APP_NEW\tCANDIDATE\tstat:new_hits\n")
        subprocess.run(g + ["commit", "-qam", "new switch"], check=True)
        self.sha = subprocess.run(["git", "-C", self.repo, "rev-parse", "--short=9", "HEAD"], capture_output=True, text=True).stdout.strip()
        subprocess.run(g + ["checkout", "-q", "-"], check=True)
        # the queue: a date column first, then branch and commit (the format of a real queue file)
        write(os.path.join(self.d, "queue.tsv"), "12-12 01:00\tfx/new\t0000000\tBUILD-OK\n12-12 02:00\tfx/new\t%s\tBUILD-OK\nfx/gone\tdeadbee\tx\n" % self.sha)
        conv = write(os.path.join(self.d, "conv.py"), "import sys\nrows=[l.split('\\t') for l in open(sys.argv[1]).read().splitlines()[1:] if l]\n"
                     "o=open(sys.argv[2],'w');o.write('# runkit.switches 2\\nname\\tdefault\\toff\\tcache_class\\teffects\\tstatus\\tsource\\n')\n"
                     "[o.write('%s\\t0\\tunset,0\\tno\\t%s\\t%s\\t%s\\n'%(r[0],r[2],r[1],sys.argv[3])) for r in rows]\n")
        write(os.path.join(self.d, "rules.tsv"), "# runkit.switches 2\nname\toverrides\tnote\nAPP_NEW\tAPP_OLD\tnew replaces old\n")
        # a binary: packed literals, a glued-on artefact, a cut literal, a real new name and an unknown name
        open(os.path.join(self.d, "app.bin"), "wb").write(b"\x00APP_OLDAPP_NEWrender\x00APP_NEWX\x00APP_NE\x00APP_NEW_DEPTH\x00APP_MYSTERY\x00")
        self.reg = os.path.join(self.d, "reg.tsv")

    def sync(self, *extra):
        return subprocess.run([sys.executable, SWB, "sync", "--out", self.reg, "--git-repo", self.repo, "--refs-file",
                               os.path.join(self.d, "queue.tsv"), "--git-path", "switches.tsv", "--convert",
                               "%s %s {in} {out} {ref}" % (sys.executable, os.path.join(self.d, "conv.py")),
                               "--rules", os.path.join(self.d, "rules.tsv")] + list(extra), capture_output=True, text=True)

    def test_sync_from_queue_rules_and_binary(self):
        r = self.sync("--binary", os.path.join(self.d, "app.bin"), "--prefixes", "APP_", "--hint", "edit switches.tsv")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        reg = R.load(self.reg)
        self.assertEqual(reg.get("APP_NEW").effects, ["stat:new_hits"])         # the last queued commit of fx/new
        self.assertEqual(reg.get("APP_NEW").source, self.sha)
        self.assertEqual(reg.get("APP_NEW").overrides, [("APP_OLD", "")])        # hand rule merged in
        self.assertIn("SYNC-SKIP fx/gone", r.stdout)
        gaps = sorted(l.split()[1].rstrip(":") for l in r.stdout.splitlines() if l.startswith("SYNC-GAP"))
        self.assertEqual(gaps, ["APP_MYSTERY", "APP_NEW_DEPTH"])                 # artefacts APP_NEWX / APP_NE dropped
        self.assertEqual(reg.get("APP_MYSTERY").status, "UNDOCUMENTED")
        self.assertIn("HINT edit switches.tsv", r.stdout)
        r = self.sync("--binary", os.path.join(self.d, "app.bin"), "--prefixes", "APP_", "--strict")
        self.assertEqual(r.returncode, 1)

    def test_engine_refuses_unregistered_and_undocumented(self):
        self.sync()                                                              # no binary: no UNDOCUMENTED rows
        d = os.path.join(self.d, "exp")
        adapter(d, registry=self.reg, binary_names={"prefixes": ["APP_"]}, registry_hint="edit switches.tsv of the branch")
        arms(d, [("base", "-"), ("new", "APP_NEW=1")])
        cmd = [sys.executable, BIN, "check", "--adapter", os.path.join(d, "adapter.json"), "--arms", os.path.join(d, "arms.tsv"),
               "--out", os.path.join(d, "out"), "--binary", os.path.join(self.d, "app.bin")]
        r = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("UNREGISTERED APP_MYSTERY", r.stdout)
        self.assertIn("HINT edit switches.tsv of the branch", r.stdout)
        self.sync("--binary", os.path.join(self.d, "app.bin"), "--prefixes", "APP_")
        r = subprocess.run(cmd, capture_output=True, text=True)
        self.assertNotIn("UNREGISTERED", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout)                              # gaps synced, arms do not set them
        arms(d, [("base", "-"), ("myst", "APP_MYSTERY=1 APP_TYPO=1")])
        r = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(r.returncode, 3)
        self.assertIn("UNDOCUMENTED APP_MYSTERY", r.stdout)
        self.assertIn("UNKNOWN APP_TYPO", r.stdout)

    def test_merge_rules(self):
        rows = R.merge_rows({}, [[{"name": "A", "cache_class": "yes", "depends": "B"}],
                                 [{"name": "A", "cache_class": "unknown", "depends": "C;;B", "effects": "stat:x"}]])
        self.assertEqual((rows["A"]["cache_class"], rows["A"]["depends"], rows["A"]["effects"]), ("yes", "B;;C", "stat:x"))


class App(unittest.TestCase):
    """The one 'is the application running?' answer (process name + pid file, never command-line text), the
    queue-ordered application lock, and their use by the experiment runner."""

    def setUp(self):
        self.d = os.path.join(TEST, "app-" + self._testMethodName)
        os.makedirs(self.d, exist_ok=True)
        self.name = "mpkapp%d" % (os.getpid() % 100000)
        self.exe = os.path.join(self.d, self.name)
        if not os.path.exists(self.exe):           # a program with its own process name (a copied system binary
            src = write(self.exe + ".c", "#include <unistd.h>\n#include <stdlib.h>\n"     # is killed by its signature)
                        "int main(int c, char **v) { sleep(c > 1 ? atoi(v[1]) : 30); return 0; }\n")
            if subprocess.run(["cc", "-o", self.exe, src], capture_output=True).returncode != 0:
                if os.environ.get("MPK_TEST_REQUIRE", "") not in ("", "0"):
                    self.fail("no C compiler (MPK_TEST_REQUIRE=1: a skip is a failure)")
                self.skipTest("no C compiler to make a test program with its own process name")
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait()

    def start(self, argv):
        p = subprocess.Popen(argv)
        self.procs.append(p)
        time.sleep(0.3)
        return p

    def test_waiter_with_the_run_command_is_not_the_app(self):
        # the failure this prevents: a waiter whose own command line holds the run command matched `pgrep -f` and waited on itself
        w = self.start(["bash", "-c", "sleep 30; : %s run --execute" % self.exe])
        self.assertEqual(A.running([self.name]), [])
        r = subprocess.run([sys.executable, APPB, "running", "--exe", self.name], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout)
        app = self.start([self.exe, "30"])
        self.assertEqual([x[0] for x in A.running([self.name])], [app.pid])
        # pid files: the app's pid counts; a pid that now belongs to another program (the waiter, a shell) does not
        write(os.path.join(self.d, "app.pid"), "%d\n" % app.pid)
        write(os.path.join(self.d, "reused.pid"), "%d\n" % w.pid)
        app.kill(); app.wait()
        self.assertEqual(A.running([self.name], [os.path.join(self.d, "reused.pid")]), [])
        app2 = self.start([self.exe, "30"])
        write(os.path.join(self.d, "app.pid"), "%d\n" % app2.pid)
        self.assertEqual([x[0] for x in A.running([], [os.path.join(self.d, "app.pid")])], [app2.pid])

    def test_lock_queue_order_and_app_outside(self):
        lock, order = os.path.join(self.d, "app.lock"), os.path.join(self.d, "order")
        def job(tag, hold):
            return subprocess.Popen([sys.executable, APPB, "lock", "--lock", lock, "--exe", self.name, "--poll", "0.05", "--",
                                     "sh", "-c", "echo %s-in >> %s; sleep %s; echo %s-out >> %s" % (tag, order, hold, tag, order)],
                                    stderr=subprocess.DEVNULL)
        ps = []
        def queued(p, tag):
            """Until the job holds a place in the queue (or already ran): only then may the next one start."""
            deadline = time.time() + 60
            while time.time() < deadline and p.poll() is None:
                tickets = os.listdir(lock + ".queue") if os.path.isdir(lock + ".queue") else []
                if any(t.endswith("-%d" % p.pid) for t in tickets):
                    return
                if os.path.isfile(order) and tag + "-in" in open(order).read():
                    return
                time.sleep(0.01)
            self.assertIsNotNone(p.poll(), "job %s never queued" % tag)
        for tag, hold in (("a", 1.0), ("b", 0.1), ("c", 0.1)):
            ps.append(job(tag, hold))
            queued(ps[-1], tag)
        for p in ps:
            self.assertEqual(p.wait(timeout=30), 0)
        self.assertEqual(open(order).read().split(), ["a-in", "a-out", "b-in", "b-out", "c-in", "c-out"])
        self.assertEqual([t for t in os.listdir(lock + ".queue")], [])            # tickets cleaned up
        self.start([self.exe, "30"])                                              # the app started without the lock
        r = subprocess.run([sys.executable, APPB, "lock", "--lock", lock, "--exe", self.name, "--wait", "1", "--poll", "0.1",
                            "--", "true"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 75)
        self.assertIn("runs outside the lock", r.stderr)
        r = subprocess.run([sys.executable, APPB, "lock", "--lock", lock, "--exe", "nosuchapp", "--quiet-window", "0.2",
                            "--quiet-interval", "0.05", "--quiet-max-wait", "0.3", "--gpu-max", "2", "--probe", "echo gpu=50 cpu=1",
                            "--", "true"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 75, r.stderr)
        r = subprocess.run([sys.executable, APPB, "lock", "--lock", lock, "--exe", "nosuchapp", "--", "sh", "-c", "exit 7"])
        self.assertEqual(r.returncode, 7)

    def test_runner_refuses_beside_a_running_app(self):
        d = self.d
        adapter(d, app={"exe": [self.name]}, app_exit_wait_s=0.3)
        arms(d, [("base", "-"), ("fast", "APP_FAST=1")])
        self.start([self.exe, "30"])
        r, _ = experiment(d)
        self.assertEqual(r.returncode, 75, r.stdout + r.stderr)
        self.assertIn("runs outside the lock", r.stdout + r.stderr)

    def test_busy_regex_retired(self):
        adapter(self.d, lock={"path": os.path.join(self.d, "l"), "busy_regex": "app run"})
        arms(self.d, [("base", "-"), ("fast", "APP_FAST=1")])
        r, _ = experiment(self.d)
        self.assertEqual(r.returncode, 2)
        self.assertIn("busy_regex is retired", r.stderr)


STAMP = """#!/usr/bin/env python3
# test stand-in for a cache stamp: check ENVFILE = ok when a marker named by the env file's content exists; bake = make it
import hashlib, os, sys
mode, envf, root = sys.argv[1:4]
m = os.path.join(root, hashlib.sha256(open(envf, "rb").read()).hexdigest()[:16])
if mode == "bake":
    open(m, "w").write("baked from " + envf + "\\n")
    print("baked", envf)
    sys.exit(int(os.environ.get("MPK_TEST_BAKE_RC", "0")))
print("stamp", "present" if os.path.exists(m) else "none")
sys.exit(0 if os.path.exists(m) else 1)
"""


def stamp_adapter(d, prebake=True, **over):
    root = os.path.join(d, "stamps")
    os.makedirs(root, exist_ok=True)
    sc = write(os.path.join(d, "stamp.py"), STAMP)
    kw = {"preflight": {"argv": [sys.executable, sc, "check", "{env_file}", root]}}
    if prebake:
        kw["prebake"] = {"argv": [sys.executable, sc, "bake", "{env_file}", root],
                         "env": {"PLAY_ENV_FILE": "{env_file}", "BAKE_SUFFIX": "{label}"}}
    kw.update(over)
    return adapter(d, **kw), root


class EnvCheckPrebakeExtends(unittest.TestCase):
    def d(self, name):
        return os.path.join(TEST, name)

    def cli(self, cmd, d, *extra):
        return subprocess.run([sys.executable, BIN, cmd, "--adapter", os.path.join(d, "adapter.json"), "--arms",
                               os.path.join(d, "arms.tsv"), "--binary", FAKE] + list(extra), capture_output=True, text=True,
                              timeout=120)

    def test_env_writes_the_exact_launch_file(self):
        d = self.d("env-exact")
        adapter(d)
        arms(d, [("base", "APP_SAFE=1"), ("fast", "APP_FAST=1 APP_LANES=")])
        base = write(os.path.join(d, "base.env"), "APP_QUEUE=1\n")
        r = self.cli("env", d, "--all", "--out", os.path.join(d, "envs"), "--env-file", base)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(open(os.path.join(d, "envs", "fast.env")).read(), "APP_FAST=1\nAPP_LANES=\nAPP_QUEUE=1\n")
        self.assertEqual(open(os.path.join(d, "envs", "base.env")).read(), "APP_QUEUE=1\nAPP_SAFE=1\n")
        # the launched arm's own file is byte-identical (in-run mode: base arm launches)
        r, v = experiment(d, extra=["--env-file", base])
        self.assertEqual(open(os.path.join(d, "out", "runs", "00-base", "arm.env")).read(),
                         open(os.path.join(d, "envs", "base.env")).read())
        r = self.cli("env", d, "nosuch", "--out", os.path.join(d, "envs"))
        self.assertEqual(r.returncode, 2)
        r = self.cli("env", d, "--out", os.path.join(d, "envs"))
        self.assertEqual(r.returncode, 2)

    def test_prebake_hook_runs_under_the_lock_with_the_exact_file(self):
        d = self.d("prebake-ok")
        _, root = stamp_adapter(d)
        arms(d, [("base", "-"), ("shade", "APP_SHADE=1")])
        r = self.cli("check", d, "--out", os.path.join(d, "chk"))
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("NOTE shade: preflight failed", r.stdout)
        r, v = experiment(d, extra=["--repeats", "1"])
        self.assertEqual(len(v["runs"]), 2, r.stdout + r.stderr)      # both arms launched (APP_SHADE has no counter: not PASS)
        log = open(os.path.join(d, "out", "engine.log")).read()
        self.assertIn("PREBAKE shade rc=0", log)
        self.assertIn("PREFLIGHT (after prebake) shade ok=True", log)
        self.assertEqual(sorted(os.listdir(root)).__len__(), 2)       # one stamp per exact env file
        self.assertIn("baked", open(os.path.join(d, "out", "prebake-shade.out")).read())

    def test_prebake_failure_is_void(self):
        d = self.d("prebake-fail")
        stamp_adapter(d)
        arms(d, [("base", "-"), ("shade", "APP_SHADE=1")])
        r, v = experiment(d, env={"MPK_TEST_BAKE_RC": "3"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(v["runs"], [])
        self.assertIn("PREFLIGHT", v["comparisons"][0]["why"])

    def test_missing_stamp_without_a_hook_fails_check_and_run_before_the_lock(self):
        d = self.d("stamp-nohook")
        stamp_adapter(d, prebake=False, lock={"path": os.path.join(d, "lock"), "wait_s": 1.0})
        arms(d, [("base", "-"), ("shade", "APP_SHADE=1")])
        r = self.cli("check", d, "--out", os.path.join(d, "chk"))
        self.assertEqual(r.returncode, 3)
        self.assertIn("ARM-CHECK base PREFLIGHT", r.stdout)
        self.assertIn("ARM-CHECK shade PREFLIGHT", r.stdout)           # every problem printed, not the first
        r, v = experiment(d)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(v["runs"], [])
        self.assertFalse(os.path.exists(os.path.join(d, "lock")))      # no queue ticket was taken
        self.assertIn("STATIC VOID", open(os.path.join(d, "out", "engine.log")).read())

    def test_check_prints_every_problem_at_once(self):
        d = self.d("check-all")
        stamp_adapter(d, prebake=False, binary_names={"prefixes": ["APP_"]}, context="play")
        arms(d, [("base", "APP_HWPATH=1 APP_NOPE=1"), ("emul", "APP_HWPATH=0")])
        r = self.cli("check", d, "--out", os.path.join(d, "chk"))
        self.assertEqual(r.returncode, 3)
        for want in ("base UNKNOWN APP_NOPE", "emul FORBIDDEN", "base PREFLIGHT", "emul PREFLIGHT"):
            self.assertIn(want, r.stdout)

    def test_extends_overlays_only_the_overridden_keys(self):
        d = self.d("extends")
        adapter(d)
        ov = write(os.path.join(d, "sub", "over.json"), json.dumps({
            "format": "runkit.experiment-adapter", "version": 1, "extends": "../adapter.json", "name": "over",
            "window": {"start_s": 0.2}, "labels": [{"label": "any", "when": "tris>=0"}]}))
        a = E.load_adapter(ov)
        base = E.load_adapter(os.path.join(d, "adapter.json"))
        self.assertEqual(a["window"], {"start_s": 0.2, "end_s": base["window"]["end_s"]})   # dicts merge
        self.assertEqual(a["labels"], [{"label": "any", "when": "tris>=0"}])               # lists replace
        self.assertEqual(a["launch"], base["launch"])
        self.assertEqual(a["registry"], base["registry"])
        self.assertEqual(a["_dir"], base["_dir"])
        self.assertEqual(a["_extends"], [os.path.abspath(os.path.join(d, "adapter.json"))])
        # a later fix of the shared adapter reaches the overlay
        shared = json.load(open(os.path.join(d, "adapter.json")))
        shared["stop"] = {"argv": ["x", "--nowait"]}
        write(os.path.join(d, "adapter.json"), json.dumps(shared))
        self.assertEqual(E.load_adapter(ov)["stop"]["argv"], ["x", "--nowait"])
        # a chain of two, and a loop
        ov2 = write(os.path.join(d, "o2.json"), json.dumps({"format": "runkit.experiment-adapter", "version": 1,
                                                          "extends": "sub/over.json", "metric": {"field": "x"}}))
        a2 = E.load_adapter(ov2)
        self.assertEqual((a2["window"]["start_s"], a2["metric"]["field"], len(a2["_extends"])), (0.2, "x", 2))
        loop = write(os.path.join(d, "loop.json"), json.dumps({"format": "runkit.experiment-adapter", "version": 1,
                                                             "extends": "loop.json"}))
        with self.assertRaises(E.EngineError):
            E.load_adapter(loop)
        # the engine runs an overlay like any adapter

    def test_extends_overlay_runs(self):
        d = self.d("extends-run")
        adapter(d)
        shutil_ov = {"format": "runkit.experiment-adapter", "version": 1, "extends": "adapter.json",
                     "window": {"start_s": 0.2, "end_s": 1.0}}
        write(os.path.join(d, "ov.json"), json.dumps(shutil_ov))
        arms(d, [("base", "-"), ("fast", "APP_FAST=1")])
        r, _ = experiment(d, adapter_file="ov.json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_arms_parser(self):
        d = self.d("arms-parse")
        hdr = "# runkit.arms 1\nlabel\tenv\tbinary\tnote\n"

        def load(rows):
            return E.load_arms(write(os.path.join(d, "a.tsv"), hdr + rows))
        a = load("base\t-\t\t\nx\tAPP_FAST=1 APP_LANES=\t\tnote here\n")
        self.assertEqual((a[1]["env"], a[1]["binary"], a[1]["note"]), ({"APP_FAST": "1", "APP_LANES": ""}, None, "note here"))
        self.assertEqual(a[0]["env"], {})
        a = load("base\t\t/bin/x\t\nx\tAPP_FAST=1\t\t\n")                      # an empty env column is no arm env
        self.assertEqual((a[0]["env"], a[0]["binary"]), ({}, "/bin/x"))
        for bad, why in (("base\t-\t\t\nx\tAPP_FAST=1\t\tn\textra\n", "5 columns"),
                         ("base\t-\t\t\nx\tAPP_FAST\t\t\n", "bad assignment"),
                         ("base\t-\t\t\n\tAPP_FAST=1\t\t\n", "label"),
                         ("base\t-\t\t\nx\t-\tAPP_FAST=1\t\n", "shifted"),
                         ("base\t-\t\t\nx y\tAPP_FAST=1\t\t\n", "label"),
                         ("base\t-\t\t\njunk line without tabs\n", "label")):
            with self.assertRaises(E.EngineError) as c:
                load(bad)
            self.assertIn(why, str(c.exception))
            self.assertIn("line", str(c.exception))
        with self.assertRaises(E.EngineError):
            E.load_arms(write(os.path.join(d, "h.tsv"), "# runkit.arms 1\nlabel\tenv\tcolour\nb\t-\t\nx\t-\t\n"))


def synthetic(base_work, cand_work, mode="abab", gpu=(), **work):
    """A verdict over synthetic run results: the candidate is 10 % faster; work = one counter value per unit."""
    a = E._merge(E.DEFAULTS, {"work": dict({"field": "draws", "max_diff_pct": 5.0, "action": "void"}, **work)})
    plan = {"mode": mode, "context": "measure", "differing": [], "inrun_refused": [],
            "arms": [{"label": n, "void": False, "findings": [], "binary_sha": "b", "env_hash": n} for n in ("base", "new")]}
    runs = []
    if mode == "abab":
        for side, works, ms in (("base", base_work, 40.0), ("new", cand_work, 36.0)):
            for i, w in enumerate(works):
                runs.append({"idx": len(runs), "arm": side, "verdict": "PASS", "reasons": [], "label": "fast", "work": w,
                             "metric": {"value": ms + 0.1 * i, "coverage": 1.0}})
    else:
        blocks = [{"arm": side, "value": ms + 0.1 * i, "coverage": 1.0, "work": w}
                  for side, works, ms in (("base", base_work, 40.0), ("cand", cand_work, 36.0)) for i, w in enumerate(works)]
        runs.append({"idx": 0, "arm": "base", "verdict": "PASS", "reasons": [], "label": "fast", "blocks": blocks})
    for i in gpu:
        runs[i].update(verdict="VOID", reasons=["dropped"], gpu_errors={"n": 2, "first": "x"})
    return E.judge(plan, runs, a)


class Guards(unittest.TestCase):
    def test_arms_that_did_different_work_are_refused(self):
        for mode in ("abab", "inrun"):
            v = synthetic([1000] * 3, [1100] * 3, mode)
            c = v["comparisons"][0]
            self.assertEqual((v["verdict"], c["decision"]), ("VOID", "VOID"), mode)
            self.assertIn("different work", c["why"])
            self.assertIn("10.0 %", c["why"])
            self.assertEqual(v["numbers"], [])          # nothing to quote from a refused comparison
            self.assertTrue(v["guards"])

    def test_equal_work_is_judged(self):
        for mode in ("abab", "inrun"):
            v = synthetic([1000] * 3, [1000, 1002, 998], mode)
            self.assertEqual((v["verdict"], v["comparisons"][0]["decision"]), ("PASS", "FASTER"), mode)
            self.assertNotIn("guards", v)
        self.assertEqual(synthetic([1000] * 3, [1050] * 3)["verdict"], "PASS")       # at the limit
        self.assertEqual(synthetic([1000] * 3, [1100] * 3, max_diff_pct=15)["verdict"], "PASS")

    def test_warn_action_and_spread_inside_an_arm(self):
        v = synthetic([1000] * 3, [1100] * 3, action="warn")
        self.assertEqual(v["verdict"], "PASS")
        self.assertIn("WARN", v["guards"][0])
        v = synthetic([900, 1000, 1100], [900, 1000, 1100])
        self.assertEqual(v["verdict"], "PASS")
        self.assertIn("one arm", v["guards"][0])

    def test_missing_work_counter_is_not_equal_work(self):
        v = synthetic([1000, 1000, None], [1000] * 3)
        self.assertEqual(v["verdict"], "VOID")
        self.assertIn("not checkable", v["comparisons"][0]["why"])

    def test_dropped_runs_are_reported(self):
        v = synthetic([1000] * 4, [1000] * 4, gpu=(0,))
        self.assertEqual(v["verdict"], "PASS")
        self.assertIn("dropped: 2 GPU error", v["guards"][0])
        v = synthetic([1000] * 3, [1000] * 3, gpu=(0,))
        self.assertEqual(v["verdict"], "VOID")
        self.assertIn("dropped for GPU errors", v["comparisons"][0]["why"])

    def test_the_drivers_errors_count_whatever_the_adapter_asks(self):
        victim = ("app: queue error: MTL4CommandQueueErrorDomain 1 (Discarded (victim of GPU error/recovery) "
                  "(00000005:kIOGPUCommandBufferCallbackErrorInnocentVictim))")
        old = "app: command buffer error: domain=MTLCommandBufferErrorDomain code=2"
        fault = "Caused GPU Address Fault Error (0000000b:kIOGPUCommandBufferCallbackErrorPageFault)"
        for spec in (None, {}, {"log": "gpu_errors=[1-9]"}, {"field": "errs"}):
            for line in (victim, old, fault):
                self.assertEqual(E.gpu_errors(spec, [], ["frame 1", line, "frame 2"]), (1, line[:200]), (spec, line))
            self.assertEqual(E.gpu_errors(spec, [], ["frame 1 gpu_errors=0", "MTLCommandBuffer made", "GPU 36.3 ms"]), (0, None), spec)
        self.assertEqual(E.gpu_errors({"log": "GPU: bad"}, [], ["GPU: bad", victim])[0], 2)

    def test_a_run_with_a_victim_is_void_without_a_guard_in_the_adapter(self):
        class Tail:
            samples, lines = [], [(0, 0, "x kIOGPUCommandBufferCallbackErrorInnocentVictim")]
        class Me:
            a = {}
        res = {"verdict": "PASS", "reasons": []}
        E.Engine._gpu_guard(Me, res, Tail, TEST)
        self.assertEqual((res["verdict"], res["gpu_errors"]["n"]), ("VOID", 1))
        Tail.lines, res = [(0, 0, "all is well")], {"verdict": "PASS", "reasons": []}
        E.Engine._gpu_guard(Me, res, Tail, TEST)
        self.assertEqual(res, {"verdict": "PASS", "reasons": []})

    def test_guard_typos_are_refused(self):
        d = os.path.join(TEST, "guard-typo")
        for bad in ({"work": {"feild": "draws"}}, {"work": {"field": "draws", "action": "ignore"}},
                    {"gpu_errors": {}}, {"gpu_errors": {"log": "("}}):
            with self.assertRaises(E.EngineError):
                E.load_adapter(adapter(d, **bad))

    def test_end_to_end(self):
        d = os.path.join(TEST, "guards-run")
        once = os.path.join(d, "gpu-error-once")
        adapter(d, work={"field": "draws"}, gpu_errors={"log": "^gpu error:"}, decision={"min_n": 2})
        arms(d, [("base", "-"), ("more", "APP_MORE=1 APP_FAST=1")])
        r, v = experiment(d, extra=["--repeats", "3"], env={"FAKE_GPU_ERR": once})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("GUARD run 0 (base) dropped: 1 GPU error", r.stdout)
        self.assertIn("different work", v["comparisons"][0]["why"])
        self.assertEqual([x["verdict"] for x in v["runs"]].count("VOID"), 1)
        with open(os.path.join(d, "out", "runs", "01-more", "samples.tsv")) as f:
            self.assertIn("draws", f.read().splitlines()[1].split("\t"))


class Values(unittest.TestCase):
    """A value the program cannot mean, and a switch given twice, are refused before any run."""

    def test_a_value_the_row_does_not_allow(self):
        d = os.path.join(TEST, "values")
        rows = [("APP_B", "bool"), ("APP_N", "int"), ("APP_S", "size"), ("APP_L", "list"), ("APP_P", "path"), ("APP_M", "off|fast|full"), ("APP_FREE", "")]
        reg = R.load(write(os.path.join(d, "s.tsv"), "# runkit.switches 2\nname\tvalues\n" + "".join("%s\t%s\n" % r for r in rows)))
        ok = {"APP_B": "1", "APP_N": "2", "APP_S": "640x360", "APP_L": "1,aa9f", "APP_P": "/x/y", "APP_M": "full", "APP_FREE": "16/9"}
        self.assertEqual(reg.check_arm(ok), [])
        bad = {"APP_B": "2", "APP_N": "1.5", "APP_S": "640x", "APP_L": "1,,2", "APP_M": "most", "APP_FREE": "1/Users/someone/run.log"}
        for n, v in bad.items():
            self.assertEqual([(k, s) for k, s, _ in reg.check_arm({n: v})], [("VALUE", n)], (n, v))
        self.assertEqual(reg.lint().count("APP_B: bad values 'bol'"), 0)

    def test_given_twice(self):
        d = os.path.join(TEST, "twice")
        with self.assertRaises(E.EngineError) as x:
            E.load_arms(arms(d, [("base", "-"), ("cand", "APP_FAST=1 APP_FAST=0")]))
        self.assertIn("given twice", str(x.exception))
        self.assertEqual(len(E.load_arms(arms(d, [("base", "APP_FAST=1"), ("cand", "APP_FAST=0")]))), 2)
        s = write(os.path.join(d, "switches.tsv"), REGISTRY)
        r = subprocess.run([sys.executable, SWB, "check", "APP_FAST=1", "APP_FAST=0"], capture_output=True, text=True,
                           env=dict(os.environ, MPK_RUNKIT_SWITCHES_LEDGER=s))
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("given twice", r.stderr)


class ZeroEffect(unittest.TestCase):
    """A counter at 0 drops a run only for what the arms differ in; the arms of one real day all had the same idle switch."""

    def test_only_a_differing_switch_voids(self):
        d = os.path.join(TEST, "zero-common")
        adapter(d, decision={"min_n": 1})
        arms(d, [("base", "APP_INERT=1"), ("cand", "APP_INERT=1 APP_FAST=1")])
        r, v = experiment(d, extra=["--mode", "abab", "--repeats", "1"])
        self.assertEqual([x["verdict"] for x in v["runs"]], ["PASS", "PASS"], r.stdout + r.stderr)
        self.assertIn("the same in every arm: APP_INERT", v["runs"][1]["warnings"][0])
        self.assertIn("WARNING run", r.stdout)
        d = os.path.join(TEST, "zero-differs")
        adapter(d, decision={"min_n": 1})
        arms(d, [("base", "-"), ("cand", "APP_INERT=1")])
        r, v = experiment(d, extra=["--mode", "abab", "--repeats", "1"])
        self.assertEqual([x["verdict"] for x in v["runs"]], ["PASS", "VOID"], r.stdout + r.stderr)
        self.assertIn("effect counter 0: APP_INERT", v["runs"][1]["reasons"][0])


class NoSampleLines(unittest.TestCase):
    """An arm without the setting that makes the program print the adapter's sample lines: the scene was ready and no run saw it."""

    def test_ready_but_no_sample_line(self):
        d = os.path.join(TEST, "no-samples")
        adapter(d, decision={"min_n": 1}, samples={"regex": r"ab sample t=([0-9.]+) (.*)$"}, world_ready="log:stats t=.* world=1",
                samples_grace_s=1.0, max_run_s=60)
        arms(d, [("base", "-"), ("cand", "APP_FAST=1")])
        t0 = time.time()
        r, v = experiment(d, extra=["--mode", "abab", "--repeats", "1"])
        self.assertLess(time.time() - t0, 40, r.stdout)
        why = " ".join(v["runs"][0]["reasons"])
        self.assertIn("the scene was ready", why, r.stdout + r.stderr)
        self.assertIn("samples.regex", why)


class RefusedBeforeLaunch(unittest.TestCase):
    """What `check` says in a second, so that no start is lost on it. The faults are the ones that lost starts."""

    def case(self, name, rows=(("base", "-"), ("cand", "APP_SLOW=1")), extra=(), common=None, orders=None, cmd="check", **over):
        d = os.path.join(TEST, "preflight-" + name)
        if orders is not None:
            write(os.path.join(d, "orders.txt"), orders[1])
            over["orders"] = dict({"argv": ["never-run", "{file}"], "file": "orders.txt"}, **orders[0])
        adapter(d, **over)
        arms(d, list(rows))
        more = list(extra)
        if common is not None:
            more += ["--env-file", write(os.path.join(d, "common.env"), common)]
        r = subprocess.run([sys.executable, BIN, cmd, "--adapter", os.path.join(d, "adapter.json"), "--arms", os.path.join(d, "arms.tsv"),
                            "--out", os.path.join(d, "out")] + more, capture_output=True, text=True, timeout=60)
        return r, d

    def test_a_setting_given_by_the_common_list_and_by_the_arm(self):
        r, d = self.case("twice", [("base", "-"), ("cand", "APP_LANES=4")], common="# for all\nAPP_LANES=2\n")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"cand TWICE APP_LANES: given twice: '2' \(.*common.env line 2\) and '4' \(arms table, arm cand\)")
        r, d = self.case("twice-common", common="APP_LANES=2\nAPP_LANES=3\n")
        self.assertIn("base TWICE APP_LANES: given twice: '2' (%s line 1) and '3'" % os.path.join(d, "common.env"), r.stdout)
        r, d = self.case("once", common="APP_LANES=2\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_setting_of_the_common_list_that_is_not_in_the_registry(self):
        r, d = self.case("unknown", common="APP_NOSUCH=1\n")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"base UNKNOWN APP_NOSUCH: set by .*common.env, not in the switch registry")

    def test_an_order_that_waits_longer_than_an_order_may(self):
        spec = {"order_s": 60, "waits": r"^stats (\d+)$"}
        w = {"start_s": 20, "end_s": 300}
        r, d = self.case("long", orders=(spec, "size 1\nstats 55\n# stats 900\n"), window=w)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r, d = self.case("long-bad", orders=(spec, "size 1\nstats 90  # settle\n"), window=w)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"ORDERS -: .*orders.txt line 2: the order 'stats 90' waits 90 s, one order may take 60 s")

    def test_orders_that_together_outlast_the_window(self):
        w = {"start_s": 1, "end_s": 100}
        r, d = self.case("sum", orders=({}, "wait seconds 40\nwait seconds 40\n"), window=w)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("orders.order_s): single waits are not checked", r.stdout)
        r, d = self.case("sum-bad", orders=({}, "wait seconds 40\n" * 3), window=w)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("add up to 120 s, the arm's window is 100 s", r.stdout)
        r, d = self.case("sum-run", orders=({}, "wait seconds 40\n" * 2), window=w, max_run_s=70)
        self.assertIn("add up to 80 s, max_run_s is 70 s", r.stdout)
        r, d = self.case("sum-start", orders=({}, "wait seconds 40\n" * 3), window=w, cmd="run")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("STATIC VOID", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(d, "out", "runs")), "something was launched")

    def test_a_data_disk_that_will_not_last_the_row(self):
        d = os.path.join(TEST, "preflight-row")
        free = shutil.disk_usage(TEST).free / 1024.0 ** 3
        disk = {"min_free_gb": round(free - 25, 1), "paths": []}          # 25 GB over the floor, 10 GB a run: 3 runs fit of 6
        r, d = self.case("row", disk=disk, decision={"min_n": 3})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("one run wrote not known last; not known how many of 6 runs fit", r.stdout)
        PF.record(os.environ["MPK_RUNKIT_HOME"], os.path.join(d, "adapter.json"), 10 * 1024 ** 3)
        r, d = self.case("row", disk=disk, decision={"min_n": 3})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"ROW REFUSED: .* GB free, floor [0-9.]+ GB, one run wrote 10.00 GB last; 3 of 6 runs fit")
        r, d = self.case("row", disk=disk, decision={"min_n": 3}, cmd="run")
        self.assertEqual(r.returncode, 78, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(os.path.join(d, "out", "runs")), "something was launched")
        r, d = self.case("row", disk=disk, extra=["--repeats", "1"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class CrashedRun(unittest.TestCase):
    """A program that dies by a signal leaves nothing in its log. The system's report names it, and the series ends."""

    PROGRAM = """import json, os, signal, sys, time
reports, crash = sys.argv[1], int(sys.argv[2])
for i in range(8):
    print('stats t=%.2f world=1 frame_ms=10' % (i * 0.1), flush=True)
    time.sleep(0.1)
if crash:
    body = {"pid": os.getpid(), "procName": "made-up-app", "exception": {"type": "EXC_BAD_ACCESS", "signal": "SIGBUS"}, "faultingThread": 1,
            "usedImages": [{"name": "made-up-app"}], "threads": [{"frames": []}, {"name": "render 2", "frames": [
                {"symbol": "draw_list", "imageIndex": 0}, {"imageIndex": 0, "imageOffset": 4096}]}]}
    with open(os.path.join(reports, 'made-up-app-1.ips'), 'w') as f:
        f.write(json.dumps({"app_name": "made-up-app", "bug_type": "309"}) + chr(10) + json.dumps(body, indent=1))
    os.kill(os.getpid(), signal.SIGKILL)
time.sleep(60)
"""

    def case(self, name, crash):
        d = os.path.join(TEST, "crash-" + name)
        reports = os.path.join(d, "reports")
        os.makedirs(reports, exist_ok=True)
        app = write(os.path.join(d, "app.py"), self.PROGRAM)
        adapter(d, launch=[sys.executable, app, reports, str(crash)], window={"start_s": 0.1, "end_s": 1.5 if crash else 0.6}, min_coverage=0.1)
        arms(d, [("base", "-"), ("cand", "APP_SLOW=1")])
        return experiment(d, extra=["--repeats", "2"], env={"MPK_RUNKIT_CRASH_DIR": reports, "MPK_RUNKIT_CRASH_WAIT": "1"})

    def test_a_crash_is_named_and_ends_the_series(self):
        r, v = self.case("bad", 1)
        self.assertEqual(len(v["runs"]), 1, r.stdout + r.stderr)
        why = v["runs"][0]["reasons"]
        self.assertRegex(why[0], r"^the program ended before it was asked to: ")    # the end itself first, then what the system says of it
        self.assertRegex(why[1], r"^the program crashed: made-up-app, EXC_BAD_ACCESS \(SIGBUS\) in thread 1 render 2: draw_list <- made-up-app\+0x1000; report .*made-up-app-1.ips$")
        self.assertIn("SERIES ENDED after run 1 of 4: the program crashed", r.stdout)

    def test_a_run_without_a_report_says_nothing_of_a_crash(self):
        r, v = self.case("good", 0)
        self.assertEqual([x.get("crash") for x in v["runs"]], [None] * 4, r.stdout + r.stderr)

    def test_reports_of_others_and_of_before_are_not_taken(self):
        d = os.path.join(TEST, "crash-parse")
        body = {"pid": 7, "procName": "other", "exception": {"type": "EXC_CRASH"}, "threads": [{"triggered": True, "frames": [{"symbol": "abort"}]}]}
        write(os.path.join(d, "other.ips"), json.dumps({"bug_type": "309"}) + "\n" + json.dumps(body))
        write(os.path.join(d, "hang.ips"), json.dumps({"bug_type": "288"}) + "\n" + json.dumps({"pid": 7, "procName": "other"}))
        write(os.path.join(d, "cut.ips"), '{"bug_type": "309"}\n{"pid": 7, "proc')
        was = os.environ.get("MPK_RUNKIT_CRASH_DIR")
        os.environ["MPK_RUNKIT_CRASH_DIR"] = d
        try:
            self.assertEqual(CR.find({7}, [], 0)["frames"], ["abort"])
            self.assertEqual(CR.find(set(), ["other"], 0)["thread"], "0")
            self.assertIsNone(CR.find({8}, ["made-up-app"], 0))
            self.assertIsNone(CR.find({7}, [], time.time() + 60))
        finally:
            del os.environ["MPK_RUNKIT_CRASH_DIR"]
            if was:
                os.environ["MPK_RUNKIT_CRASH_DIR"] = was


class ProgramBehindAShell(unittest.TestCase):
    """The launcher is a shell that lives on: a program that died 25 s before its stop was told as "still running when stopped, exit code 143"."""

    def run_it(self, name, env, how="run", **over):
        d = os.path.join(TEST, "behind-" + name)
        script = '"%s" "%s" run > app.log 2>&1 & echo $! > "%s/app.pid"; wait; sleep 120' % (sys.executable, FAKE, d)
        adapter(d, launch=["sh", "-c", script], log="{run_dir}/app.log", window={"start_s": 0.1, "end_s": 4.0}, decision={"min_n": 1}, **over)
        arms(d, [("base", "-"), ("cand", "APP_SLOW=1")])
        if how == "run":
            r, v = experiment(d, extra=["--repeats", "1"], env=env)
            self.assertTrue(v, r.stdout + r.stderr)
            with open(os.path.join(d, "out", "runs", "00-base", "run.json")) as f:
                self.bundle = json.load(f)
            return r, v
        r = subprocess.run([sys.executable, BIN, "rehearse", "--adapter", os.path.join(d, "adapter.json"), "--arms", os.path.join(d, "arms.tsv"), "--out", os.path.join(d, "out"),
                            "--binary", FAKE], capture_output=True, text=True, env=dict(os.environ, **env), timeout=200)
        return r, None

    def test_a_program_that_lives_until_it_is_asked(self):
        r, v = self.run_it("good", {})
        self.assertEqual([x["verdict"] for x in v["runs"]], ["PASS", "PASS"], r.stdout + r.stderr)
        self.assertIsNone(self.bundle.get("program_end"))

    def test_a_program_that_dies_by_a_signal_under_a_living_shell(self):
        r, v = self.run_it("bad", {"FAKE_DIE_S": "1.5"})
        run = v["runs"][0]
        self.assertEqual(run["verdict"], "VOID", r.stdout + r.stderr)
        how = "by SIGSEGV" if sys.platform == "darwin" else "how is not known here"
        self.assertRegex(run["reasons"][0], r"^the program ended before it was asked to: .*, %s, [0-9.]+ s after the launch \(at [0-9:]+\)$" % how, r.stdout)
        self.assertLess(self.bundle["wall_s"], 30, "the run ends with its program, not with its shell")

    def test_the_adapter_names_the_program(self):
        r, v = self.run_it("named", {"FAKE_DIE_S": "1.5"}, app={"pid_files": ["{adapter_dir}/app.pid"]})
        self.assertRegex(v["runs"][0]["reasons"][0], r"^the program ended before it was asked to: ", r.stdout + r.stderr)
        self.assertIn("the adapter's app", self.bundle["followed"])

    def test_a_rehearsal_says_it_first_and_is_not_ok(self):
        r, _ = self.run_it("rehearse", {"FAKE_DIE_S": "1.5"}, how="rehearse")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        first = next(l for l in r.stdout.splitlines() if "launch" in l and "MISSING" in l)
        self.assertIn("the program ended before it was asked to", first, r.stdout)
        self.assertNotIn("still running when it was stopped", r.stdout)


class OrdersAnswered(unittest.TestCase):
    """A run that is given a list of orders: one that was not answered makes the run nothing, and it ends there."""

    SENDER = """import sys, time
n, stop, dt = int(sys.argv[2]), int(sys.argv[3]), float(sys.argv[4])
assert open(sys.argv[1]).read()
if stop < 0:
    print('usage: sender FILE'); sys.exit(0)
for i in range(n):
    time.sleep(dt)
    print('%d\\tsize\\t%s' % (i + 1, 'no answer' if i + 1 == stop else 'taken'), flush=True)
    if i + 1 == stop:
        print('walk sent=%d answered=%d of=%d' % (i + 1, i, n)); sys.exit(2)
print('walk sent=%d answered=%d of=%d' % (n, n, n))
"""

    def given(self, name, n, stop, dt=0.05, **over):
        d = os.path.join(TEST, "orders-" + name)
        sender = write(os.path.join(d, "sender.py"), self.SENDER)
        write(os.path.join(d, "orders.txt"), "# a list\n" + "size 1\n" * over.pop("lines", n))
        adapter(d, decision={"min_n": 1}, orders=dict({"argv": [sys.executable, sender, "{file}", str(n), str(stop), str(dt)], "file": "orders.txt"}, **over))
        arms(d, [("base", "-"), ("cand", "APP_FAST=1")])
        return experiment(d, extra=["--mode", "abab", "--repeats", "1"])

    CHECK = """import sys
bad = [l.split()[0] for l in open(sys.argv[1]) if l.split('#')[0].strip() and l.split()[0] != 'size']
if bad:
    print('no order is named %s' % bad[0]); sys.exit(1)
"""

    def checked(self, name, line, how="run"):
        d = os.path.join(TEST, "orders-checked-" + name)
        sender = write(os.path.join(d, "sender.py"), self.SENDER)
        check = write(os.path.join(d, "check.py"), self.CHECK)
        write(os.path.join(d, "orders.txt"), "size 1\n" * 2 + line)
        adapter(d, decision={"min_n": 1}, orders={"argv": [sys.executable, sender, "{file}", "3", "0", "0.05"], "file": "orders.txt",
                                                  "check": [sys.executable, check, "{file}"]})
        arms(d, [("base", "-"), ("cand", "APP_FAST=1")])
        if how == "run":
            return experiment(d, extra=["--mode", "abab", "--repeats", "1"])
        return subprocess.run([sys.executable, BIN, "rehearse", "--adapter", os.path.join(d, "adapter.json"), "--arms", os.path.join(d, "arms.tsv"),
                               "--out", os.path.join(d, "out"), "--binary", FAKE], capture_output=True, text=True, timeout=200), None

    def test_a_list_the_check_passes_is_given(self):
        r, v = self.checked("good", "size 2\n")
        self.assertEqual([x["verdict"] for x in v["runs"]], ["PASS", "PASS"], r.stdout + r.stderr)

    def test_a_list_the_check_refuses_starts_nothing(self):
        r, v = self.checked("bad", "siez 2\n")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("base ORDERS -: the orders were refused by orders.check (exit 1): no order is named siez", r.stdout)
        self.assertNotIn("launched pid", r.stdout)

    def test_a_rehearsal_of_a_refused_list_says_why(self):
        r, _ = self.checked("rehearse", "siez 2\n", how="rehearse")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("no order is named siez", r.stdout)

    def test_all_answered_and_the_window_waits_for_the_last(self):
        r, v = self.given("good", 20, 0, dt=0.15)            # 3 s of orders, a window of 1.1 s
        self.assertEqual([x["verdict"] for x in v["runs"]], ["PASS", "PASS"], r.stdout + r.stderr)
        self.assertEqual(r.stdout.count("all answered"), 2, r.stdout)
        with open(os.path.join(TEST, "orders-good", "out", "runs", "00-base", "run.json")) as f:
            self.assertGreater(json.load(f)["wall_s"], 3.0)

    def test_the_first_missing_answer_ends_the_run(self):
        t0 = time.time()
        r, v = self.given("bad", 400, 3)
        self.assertLess(time.time() - t0, 60, r.stdout)
        self.assertEqual(v["runs"][0]["verdict"], "VOID", r.stdout + r.stderr)
        self.assertIn("sent=3 answered=2 of=400, exit 2: 3\tsize\tno answer", v["runs"][0]["reasons"][0])

    def test_a_run_cut_while_orders_were_answered_says_so(self):
        d = os.path.join(TEST, "orders-cut")
        sender = write(os.path.join(d, "sender.py"), self.SENDER)
        write(os.path.join(d, "orders.txt"), "size 1\n" * 400)
        adapter(d, decision={"min_n": 1}, max_run_s=3, window={"start_s": 0.1, "end_s": 1.2},
                orders={"argv": [sys.executable, sender, "{file}", "400", "0", "0.1"], "file": "orders.txt"})
        arms(d, [("base", "-"), ("cand", "APP_SLOW=1")])
        r, v = experiment(d, extra=["--repeats", "1"])
        self.assertRegex(r.stdout, r"RUN 0 base verdict=VOID .* cut by max_run_s [0-9]+ s while orders were still being answered: [1-9][0-9]* of 400 orders answered")

    def test_a_sender_that_read_another_list(self):
        r, v = self.given("other", 3, 0, lines=40)
        self.assertEqual(v["runs"][0]["verdict"], "VOID", r.stdout + r.stderr)
        self.assertIn("the list has 40 orders and the sender speaks of 3", v["runs"][0]["reasons"][0])

    def test_orders_for_an_arm_that_does_not_exist(self):
        r, v = self.given("nobody", 3, 0, arms=["cnad"])
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("cnad", r.stdout + r.stderr)

    def test_a_sender_that_prints_its_usage_gave_nothing(self):
        r, v = self.given("usage", 1, -1)
        self.assertEqual(v["runs"][0]["verdict"], "VOID", r.stdout + r.stderr)
        self.assertIn("no count of them, exit 0: usage", v["runs"][0]["reasons"][0])

    def test_only_the_arms_named_get_them(self):
        r, v = self.given("arms", 5, 2, arms=["cand"])
        self.assertEqual([x["verdict"] for x in v["runs"]], ["PASS", "VOID"], r.stdout + r.stderr)

    def test_a_missing_list_is_refused_at_load(self):
        d = os.path.join(TEST, "orders-load")
        for o in ({"argv": ["x", "{file}"], "file": "none.txt"}, {"argv": ["x"], "file": "adapter.json"}, {"argv": ["x", "{file}"], "file": "adapter.json", "arm": "a"}):
            with self.assertRaises(E.EngineError):
                E.load_adapter(adapter(d, orders=o))


class HeldBack(unittest.TestCase):
    """The numbers of one real pair of runs: the same scene at 30 W of GPU and 1486 MHz, then at 16 W and 1300 MHz, pressure nominal."""

    def res(self, system_w, gpu_w, mhz, pressure=None, busy=92.0, mode="high"):
        return {"idx": 1, "verdict": "PASS", "reasons": [], "machine": {"mean": {"power.system_w": system_w, "power.gpu_w": gpu_w, "gpu.mhz": mhz, "gpu.active_pct": busy},
                "thermal_pressure": pressure or {"nominal": 100}, "power_mode": {mode: 100}}}

    def judged(self, res, spec=None, name="a.json"):
        eng = types.SimpleNamespace(a={"held_back": spec, "_path": name}, log=lambda s: None, _void=E.Engine._void)
        E.Engine._power_guard(eng, res)
        return res

    def test_half_power_is_void_with_the_supplies(self):
        d = os.path.join(TEST, "held")
        plist = write(os.path.join(d, "ioreg.plist"), '''<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><array><dict>
<key>AppleRawAdapterDetails</key><array><dict><key>Watts</key><integer>140</integer></dict><dict><key>Watts</key><integer>96</integer></dict></array>
</dict></array></plist>''')
        old = dict(os.environ)
        os.environ.update(MPK_RUNKIT_HOME=os.path.join(d, "home"), MPK_RUNKIT_SUPPLIES=plist)
        try:
            self.assertEqual(self.judged(self.res(66, 16, 1300))["verdict"], "PASS")          # no usual yet: nothing is claimed
            for _ in range(3):
                self.assertEqual(self.judged(self.res(128, 31, 1486))["verdict"], "PASS")
            bad = self.judged(self.res(66, 16, 1300))
            self.assertEqual(bad["verdict"], "VOID", bad)
            self.assertIn("the machine was held back", bad["reasons"][0])
            self.assertIn("supplies 140+96 W", bad["reasons"][0])
            self.assertEqual(bad["power"]["supplies_w"], [140, 96])
            for ok in (self.res(66, 16, 1300, pressure={"heavy": 60, "nominal": 40}), self.res(66, 16, 1300, busy=30.0),
                       self.res(66, 16, 1300, mode="automatic"), self.res(66, 16, 1486), self.res(120, 29, 1300)):
                self.assertEqual(self.judged(ok)["verdict"], "PASS", ok)
            self.assertEqual(self.judged(self.res(66, 16, 1300), spec=False)["verdict"], "PASS")
            usual = {"usual": {"system_w": 130, "gpu_mhz": 1500}}
            self.assertEqual(self.judged(self.res(66, 16, 1300), spec=usual, name="other.json")["verdict"], "VOID")
            with self.assertRaises(E.EngineError):
                E.load_adapter(adapter(d, held_back={"usal": 1}))
        finally:
            os.environ.clear()
            os.environ.update(old)


def screen_file(path, locked=False, asleep=0, displays=None):
    """An injected answer of the two screen sources (MPK_RUNKIT_SCREEN)."""
    u = {"kCGSSessionOnConsoleKey": True}
    if locked:
        u["CGSSessionScreenIsLocked"] = True
    return write(path, json.dumps({"users": [u], "displays": [[asleep, 3840, 2160, 60.0]] if displays is None else displays}))


# Stand-ins for notifyutil and log. MODES: one word (high|low|automatic|broken) per read of the applied mode, the last one for
# all further reads. RECORD: a mode line of powerd at the middle of the asked stretch, or a log that cannot run.
NOTIFY = """#!%s
import os, sys
d = os.path.dirname(sys.argv[0])
name, n = sys.argv[2], os.path.join(d, "n")
modes = open(os.path.join(d, "modes")).read().split()
calls = int(open(n).read()) if os.path.exists(n) else 0
open(n, "w").write(str(calls + 1))
mode = modes[min(calls // 2, len(modes) - 1)]
if mode == "broken":
    sys.exit(1)
print(name, int(name.endswith(mode + "powermode")))
"""
LOG = """#!%s
import os, sys, time
d = os.path.dirname(sys.argv[0])
what = open(os.path.join(d, "record")).read()
if what == "fail":
    sys.exit(1)
print("Timestamp               Ty Process[PID:TID]")
if what:
    t = lambda o: time.mktime(time.strptime(sys.argv[sys.argv.index(o) + 1], "%%Y-%%m-%%d %%H:%%M:%%S"))
    at = time.strftime("%%Y-%%m-%%d %%H:%%M:%%S", time.localtime((t("--start") + t("--end")) / 2))
    print(at + ".000 Df powerd[1:2] [com.apple.powerd:lowPowerMode] PMH: " + what)
"""


class PowerMode(unittest.TestCase):
    def series(self, name, modes, record="", want="high"):
        d = os.path.join(TEST, "power-" + name)
        adapter(d, power_mode=want)
        arms(d, [("base", "APP_QUEUE=1"), ("cand", "APP_QUEUE=1 APP_TURBO=1")])
        for f, text in (("notifyutil", NOTIFY % sys.executable), ("log", LOG % sys.executable), ("modes", modes), ("record", record)):
            write(os.path.join(d, "bin", f), text)
        for f in ("notifyutil", "log"):
            os.chmod(os.path.join(d, "bin", f), 0o755)
        r, v = experiment(d, env={"PATH": os.path.join(d, "bin") + os.pathsep + os.environ["PATH"]})
        return r, v

    def test_the_asked_mode_runs_and_counts(self):
        r, v = self.series("good", "high", "com.apple.system.highpowermode = 1")
        self.assertTrue(v, r.stdout + r.stderr)
        self.assertEqual([x["verdict"] for x in v["runs"]], ["PASS"] * len(v["runs"]), r.stdout)
        self.assertEqual(v["runs"][0]["power_applied"]["record"], [])

    def test_another_applied_mode_starts_nothing(self):
        r, v = self.series("other", "automatic")
        self.assertEqual(r.returncode, 78, r.stdout + r.stderr)
        self.assertIn("the applied one is automatic", r.stdout + r.stderr)
        self.assertIsNone(v)

    def test_an_unknown_applied_mode_starts_nothing(self):
        r, v = self.series("unknown", "broken")
        self.assertEqual(r.returncode, 78, r.stdout + r.stderr)
        self.assertIn("the applied one is unknown", r.stdout + r.stderr)

    def test_a_mode_that_changes_during_a_run_voids_it(self):
        r, v = self.series("changes", "high high high automatic")     # series, launch, start of the watch, then another
        self.assertTrue(v, r.stdout + r.stderr)
        self.assertEqual(v["runs"][0]["verdict"], "VOID", r.stdout)
        self.assertIn("applied: high -> automatic", " ".join(v["runs"][0]["reasons"]))
        self.assertIn("not launched", " ".join(v["runs"][1]["reasons"]))

    def test_a_change_that_only_powerd_recorded_voids_it(self):
        r, v = self.series("record", "high", "com.apple.system.highpowermode = 0")
        self.assertTrue(v, r.stdout + r.stderr)
        self.assertEqual(v["runs"][0]["verdict"], "VOID", r.stdout)
        self.assertIn("powerd's record has another", " ".join(v["runs"][0]["reasons"]))

    def test_a_record_that_cannot_be_read_is_told(self):
        r, v = self.series("norecord", "high", "fail")
        self.assertTrue(v, r.stdout + r.stderr)
        self.assertEqual(v["runs"][0]["verdict"], "PASS", r.stdout)
        self.assertIn("powerd's record was not read", " ".join(v["runs"][0]["warnings"]))


class Screen(unittest.TestCase):
    LIT = {"locked": False, "display": "on", "displays": [[3840, 2160, 60.0]]}
    DARK = {"locked": True, "display": "off", "displays": [[3840, 2160, 60.0]]}

    def rec(self, *s):
        return {"start": s[0], "changes": [{"t": 1, "state": x} for x in s[1:-1]], "end": s[-1]}

    def test_read_from_a_given_file(self):
        d = os.path.join(TEST, "screen-read")
        old = os.environ.get("MPK_RUNKIT_SCREEN")
        try:
            os.environ["MPK_RUNKIT_SCREEN"] = screen_file(os.path.join(d, "s.json"))
            self.assertEqual(S.read(), self.LIT)
            self.assertEqual(S.words(S.read()), "screen unlocked, display on, 1 display(s) 3840x2160@60 Hz")
            screen_file(os.path.join(d, "s.json"), locked=True, asleep=1)
            self.assertEqual(S.read(), self.DARK)
            for text in ('{"users": null, "displays": null}', '{"users": [], "displays": []}', "not json", '{"users": [{}]}'):
                write(os.path.join(d, "s.json"), text)
                self.assertEqual(S.words(S.read()), "screen lock not read, display not read", text)
            os.environ["MPK_RUNKIT_SCREEN"] = os.path.join(d, "none")
            self.assertFalse(S.lit(S.read()))
        finally:
            os.environ.pop("MPK_RUNKIT_SCREEN")
            if old is not None:
                os.environ["MPK_RUNKIT_SCREEN"] = old

    def test_the_real_sources_answer_in_the_same_shape(self):
        old = os.environ.pop("MPK_RUNKIT_SCREEN", None)
        try:
            s = S.read()
            self.assertEqual(set(s), {"locked", "display", "displays"})
            self.assertIn(s["display"], ("on", "off", None))
            if sys.platform == "darwin":
                self.assertTrue(S.console_users(), "IOConsoleUsers was not read")
                self.assertIn(s["locked"], (True, False))
        finally:
            if old is not None:
                os.environ["MPK_RUNKIT_SCREEN"] = old

    def test_judged(self):
        lit, dark, unread = self.LIT, self.DARK, S.screen_of({})
        for spec in ("on", "any", None):
            self.assertEqual(S.judged(self.rec(lit, lit), spec), ("", ""), spec)
        for bad in (dark, unread, dict(lit, locked=True), dict(lit, display="off")):
            self.assertIn("asks for a lit, unlocked screen", S.judged(self.rec(lit, bad, lit), "on")[0])
        self.assertIn("changed during the run", S.judged(self.rec(lit, dict(lit, displays=[[1920, 1080, 60.0]])), "on")[0])
        for spec in ("any", None):
            why, warn = S.judged(self.rec(dark, dark), spec)
            self.assertEqual(why, "")
            self.assertIn("dark screen only", warn)
            self.assertIn("not known to hold", S.judged(self.rec(unread, unread), spec)[1])
        self.assertIn("not recorded", S.judged(None, "on")[0])
        self.assertEqual(S.judged(None, None), ("", ""))

    def test_a_change_between_the_looks_is_kept(self):
        seen, said = [self.LIT, self.DARK], []

        def look():
            return seen.pop(0) if seen else self.LIT
        w = S.Watch(said.append, every_s=0.01, look=look)
        t_end = time.time() + 10
        while len(w.rec["changes"]) < 2 and time.time() < t_end:
            time.sleep(0.01)
        rec = w.stop()
        self.assertEqual([c["state"] for c in rec["changes"]], [self.DARK, self.LIT])
        self.assertIn("display off", said[0])
        quiet = S.Watch(said.append, every_s=60, look=lambda: self.LIT).stop()
        self.assertEqual(quiet["changes"], [])

    def test_runs_with_different_screens_are_loud(self):
        runs = [{"idx": 0, "screen": self.rec(self.LIT, self.LIT)}, {"idx": 1, "screen": self.rec(self.DARK, self.DARK)}]
        self.assertIn("DIFFERENT SCREENS", S.lines(runs, None)[0])
        self.assertEqual(S.lines([runs[0], dict(runs[0], idx=1)], None), [])
        a = {"conds": {"X": "0"}, "screen": "lit"}
        why = runkit_runs.compare(a, dict(a, conds={"X": "1"}, screen="dark"), {"X"}, None)["why"]
        self.assertIn("THE SCREEN DIFFERS: lit against dark", why)
        self.assertEqual(runkit_runs.compare(a, dict(a, conds={"X": "1"}), {"X"}, None)["why"], [])

    def test_end_to_end(self):
        d = os.path.join(TEST, "screen-run")
        lit = screen_file(os.path.join(d, "lit.json"))
        dark = screen_file(os.path.join(d, "dark.json"), locked=True, asleep=1)
        now = os.path.join(d, "now.json")
        arms(d, [("base", "-"), ("fast", "APP_FAST=1")])

        def go(spec, start, launch=None):
            screen_file(now) if start == lit else screen_file(now, locked=True, asleep=1)
            adapter(d, **dict({"screen": spec, "decision": {"min_n": 1}}, **({"launch": launch} if launch else {})))
            return experiment(d, extra=["--repeats", "1", "--mode", "abab"], env={"MPK_RUNKIT_SCREEN": now})

        r, v = go("on", lit)
        self.assertEqual([x["verdict"] for x in v["runs"]], ["PASS", "PASS"], r.stdout + r.stderr)
        self.assertIn("screen unlocked, display on", [x for x in r.stdout.splitlines() if "STATE run 0" in x][0])
        with open(os.path.join(d, "out", "runs", "00-base", "run.json")) as f:
            self.assertEqual(json.load(f)["screen"]["end"]["display"], "on")
        r, v = go("on", dark)
        self.assertEqual(r.returncode, 75, r.stdout + r.stderr)
        self.assertIn("nothing was started", r.stdout + r.stderr)
        r, v = go("any", dark)
        self.assertEqual([x["verdict"] for x in v["runs"]], ["PASS", "PASS"], r.stdout + r.stderr)
        self.assertTrue([x for x in v["unknowns"] if "dark screen only" in x], v["unknowns"])
        swap = [sys.executable, "-c", "import os, shutil, sys; shutil.copy(%r, %r); os.execv(sys.executable, [sys.executable, %r, 'run'])" % (dark, now, FAKE)]
        r, v = go("on", lit, swap)
        self.assertEqual(v["runs"][0]["verdict"], "VOID", r.stdout + r.stderr)
        self.assertIn("changed during the run", " ".join(v["runs"][0]["reasons"]))
        with self.assertRaises(E.EngineError):
            E.load_adapter(adapter(d, screen="lit"))


class Settling(unittest.TestCase):
    """Two arms of 14 s, a line each 0.5 s: `slow` creeps down for 6 s after the change (17 % dearer at first), `quick` is there after 1 s."""

    def tail(self):
        def ms(t):
            if t < 14:
                return 30.0 + (0.1 if int(t * 2) % 2 else 0.0) if t >= 6 else 30.0 * (1.17 - 0.17 * t / 6)
            return 25.0 if t >= 15 else 31.0
        return types.SimpleNamespace(samples=[{"t": i * 0.5, "frame_ms": ms(i * 0.5)} for i in range(56)])

    def judged(self, settle, **inrun):
        a = {"inrun": dict({"settle_s": settle}, **inrun), "decision": {"equiv_pct": 1.0}, "metric": {"field": "frame_ms"}}
        blocks = [{"arm": "cand", "label": "slow", "window": [settle, 14.0]}, {"arm": "cand", "label": "quick", "window": [14 + settle, 28.0]}]
        return E.settled(a, self.tail(), blocks)

    def test_a_short_settle_is_refused_and_a_long_one_passes(self):
        took, why = self.judged(2.5)
        self.assertEqual(took["quick"], 1.0, took)
        self.assertTrue(5 <= took["slow"] <= 6, took)
        self.assertEqual(len(why), 1, why)
        self.assertIn("not settled: arm slow", why[0])
        self.assertEqual(self.judged(6.0)[1], [])
        self.assertEqual(self.judged(2.5, settle_tol_pct=20.0)[1], [])

    def test_a_short_block_and_one_hitch_are_not_judged_against_an_arm(self):
        self.assertIsNone(D.settling([(0, 1.0), (1, 2.0), (2, 1.0)], 0, 3, 1.0))
        calm = [(float(t), 30.0) for t in range(12)]
        self.assertEqual(D.settling(calm, 0, 12, 1.0), 0.0)
        a = {"inrun": {"settle_s": 2.0}, "decision": {"equiv_pct": 1.0}, "metric": {"field": "frame_ms"}}
        samples = [{"t": float(t), "frame_ms": 90.0 if t == 4 else 30.0} for t in range(36)]
        blocks = [{"arm": "base", "label": "base", "window": [t + 2.0, t + 12.0]} for t in (0.0, 12.0, 24.0)]
        self.assertEqual(E.settled(a, types.SimpleNamespace(samples=samples), blocks), ({"base": 0.0}, []))


class Stop(unittest.TestCase):
    """Made from a real loss: a series stopped by killing its shell left the arm's settings in the copy, and the next one was refused."""

    def test_stop_after_a_killed_engine(self):
        d = os.path.join(TEST, "stop")
        kept, made = write(os.path.join(d, "settings"), "as the user had it\n"), os.path.join(d, "settings.arm")
        adapter(d, put_back={"paths": [kept, made]}, window={"start_s": 0.1, "end_s": 60.0})
        arms(d, [("base", "-"), ("cand", "APP_FAST=1")])
        out = os.path.join(d, "out")
        p = subprocess.Popen([sys.executable, BIN, "run", "--adapter", os.path.join(d, "adapter.json"), "--arms", os.path.join(d, "arms.tsv"),
                              "--out", out, "--binary", FAKE, "--mode", "abab"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        running = os.path.join(out, "running.json")
        t = time.time() + 60
        while not os.path.exists(running) and time.time() < t:
            time.sleep(0.05)
        with open(running) as f:
            program = json.load(f)["launcher"][0]
        p.kill()                        # nothing of the engine's clean-up runs
        p.wait()
        write(kept, "the arm's\n")
        write(made, "the arm's\n")
        r = subprocess.run([sys.executable, BIN, "stop", out], capture_output=True, text=True, timeout=90)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(kept) as f:
            self.assertEqual(f.read(), "as the user had it\n")
        self.assertFalse(os.path.exists(made))
        self.assertIn("put-aside", r.stdout)
        with self.assertRaises(OSError):
            os.kill(program, 0)


class Compilers(unittest.TestCase):
    """Builds reached a measured machine three times in one day, each by another door: the report must say which."""

    def test_the_parent_is_named(self):
        tab = {10: ("make", 1, "launchd"), 20: ("bash", 1, ""), 21: ("cargo", 20, ""), 22: ("rustc", 21, ""), 30: ("rustc", 1, ""), 40: ("game", 1, "")}
        fake = {pid: {"name": n, "ppid": pp, "pgid": pid, "start": "x"} for pid, (n, pp, _) in tab.items()}
        old, E.L.procs = E.L.procs, lambda: fake
        try:
            got = E.L.compilers([{"pid": 10}])
        finally:
            E.L.procs = old
        self.assertIn("rustc, started by bash (pid 20)", got)
        self.assertIn("cargo, started by bash (pid 20)", got)
        self.assertIn("rustc, started by a process that has ended", got)
        self.assertEqual(len(got), 3, got)


class Require(unittest.TestCase):
    """What a comparison stands on is read back from the log of every run."""

    def test_missing_and_absent(self):
        spec = [{"name": "no extra frames", "log": "extra frames on", "absent": True}, {"name": "size", "log": r"drawn at 640x360\b"}]
        self.assertEqual(E.require_missing(spec, ["drawn at 640x360", "x"]), [])
        bad = E.require_missing(spec, ["drawn at 1280x720", "extra frames on"])
        self.assertEqual(len(bad), 2)
        self.assertIn("no extra frames: the log has", bad[0])
        self.assertIn("size: no log line matches", bad[1])

    def test_typos_are_refused(self):
        d = os.path.join(TEST, "require-typo")
        for bad in ({"log": "x"}, [{"name": "a"}], [{"log": "x"}], [{"name": "a", "log": "("}], [{"name": "a", "log": "x", "absnt": True}],
                    [{"name": "a", "log": "x", "absent": "yes"}]):
            with self.assertRaises(E.EngineError):
                E.load_adapter(adapter(d, require=bad))

    def test_a_run_under_other_conditions_does_not_count(self):
        d = os.path.join(TEST, "require-run")
        # the program says its lanes every tenth frame: on a slow machine that is not yet within the usual 0.4 s
        adapter(d, require=[{"name": "four lanes", "log": r"pool: lanes=4\b"}], decision={"min_n": 1}, effect_deadline_s=1.0)
        arms(d, [("base", "APP_LANES=4"), ("cand", "APP_FAST=1")])
        r, v = experiment(d, extra=["--mode", "abab", "--repeats", "1"])
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("GUARD run 1 (cand) dropped, condition not met: four lanes", r.stdout)
        self.assertEqual([x["verdict"] for x in v["runs"]], ["PASS", "VOID"], r.stdout)

    def test_every_run_gives_the_same_value(self):
        """Made from a real series: the fixed scene stood at two heights, one unit apart, and their figures were compared."""
        d = os.path.join(TEST, "require-same")
        # the draws field stands for the place the program reports: each arm gives another value
        adapter(d, require=[{"name": "place", "log": r"draws=([0-9]+)", "same": True}], decision={"min_n": 1}, effect_deadline_s=1.0,
                proofs=proofs(d, rows=[(g, k, k) for g in ("require:place", "gpu_errors") for k in ("good", "bad")], good=made_up(True), bad=made_up(False).replace(" draws=1000", "")))
        arms(d, [("base", "-"), ("cand", "APP_MORE=1")])
        r, v = experiment(d, extra=["--mode", "abab", "--repeats", "1"])
        self.assertEqual([x["verdict"] for x in v["runs"]], ["PASS", "VOID"], r.stdout + r.stderr)
        self.assertIn("this run says 1100, run 0 of the series said 1000", " ".join(v["runs"][1]["reasons"]))
        subprocess.run([sys.executable, BIN, "judge", "--adapter", os.path.join(d, "adapter.json"), "--again", os.path.join(d, "out")], capture_output=True, text=True)
        with open(os.path.join(d, "out", "verdict.json")) as f:
            self.assertEqual([x["verdict"] for x in json.load(f)["runs"]], ["PASS", "VOID"])
        with self.assertRaises(E.EngineError):
            E.load_adapter(adapter(d, require=[{"name": "a", "log": "x", "same": True}]))

    def test_a_broken_absent_condition_ends_the_run(self):
        """The fault this is made from: a run broke such a condition in its 95th second and went on to the 225th."""
        for where, at, verdict in (("log", "1.0", "VOID"), ("window", "1.0", "VOID"), ("started", "0", "PASS")):
            d = os.path.join(TEST, "require-early-" + where)
            adapter(d, require=[{"name": "four lanes", "log": r"pool: lanes=0\b", "absent": True, "where": where}], decision={"min_n": 1},
                    window={"start_s": 0.1, "end_s": 6.0})
            arms(d, [("base", "-"), ("cand", "APP_FAST=1")])
            r, v = experiment(d, extra=["--mode", "abab", "--repeats", "1"], env={"FAKE_BREAK_AT": at})
            base, cand = v["runs"]
            self.assertEqual((base["verdict"], cand["verdict"]), ("PASS", verdict), r.stdout + r.stderr)
            with open(os.path.join(d, "out", "runs", "01-cand", "samples.tsv")) as f:
                t = [float(x.split("\t")[0]) for x in f.read().splitlines()[2:]]
            if verdict == "VOID":
                self.assertIn("ENDED run 1 at its first broken condition: four lanes: the log has 'pool: lanes=0'", r.stdout)
                self.assertEqual(len([x for x in cand["reasons"] if x.startswith("condition not met: four lanes")]), 1, cand["reasons"])
                self.assertLess(t[-1], 4.0, "the run went on after the line")
            else:           # the same line before the scene started, which is not where it must be absent
                self.assertNotIn("ENDED", r.stdout)
                self.assertGreater(t[-1], 5.0)

    def test_clock_times(self):
        self.assertEqual(E.program_time("12.5"), 12.5)
        z = E.program_time("2026-01-31T12:00:05.25Z")
        self.assertAlmostEqual(z, 1769860805.25, places=3)
        self.assertAlmostEqual(E.program_time("2026-01-31T09:00:05.250-03:00"), z, places=3)
        self.assertAlmostEqual(E.program_time("2026-01-31 12:00:07") - z, 1.75, places=3)
        with self.assertRaises(E.EngineError):
            E.program_time("12:00")
        ad = {"samples": {"regex": r"^(\S+) stats (.*)$", "kv": E.DEFAULTS["samples"]["kv"]}}
        t = E.Tail("-", ad)
        t.add("\x1b[2m2026-01-31T23:59:58Z\x1b[0m stats \x1b[3mms\x1b[0m=9", 0)
        t.add("2026-02-01T00:00:03Z stats ms=8", 0)
        self.assertEqual((t.samples[0]["ms"], t.samples[1]["t"] - t.samples[0]["t"]), ("9", 5.0))


def cli(*args, **env):
    r = subprocess.run([sys.executable, BIN] + [str(x) for x in args], capture_output=True, text=True, timeout=120, env=dict(os.environ, **env))
    return r, (json.loads(r.stdout.splitlines()[-1]) if "--json" in args and r.stdout.startswith("{") else None)


LAUNCH = """#!/bin/bash
# start script of the tests: edits the settings of the program, starts it, puts them back
D=$1; shift
%s
cp "$D/settings" "$D/settings.kept"; echo "moved $APP_LABEL" > "$D/settings"
%s
%s
"$@" > "$D/app.log" 2>&1 & c=$!
echo "FOLDER $D"
wait $c
"""


class Rehearse(unittest.TestCase):
    """Each test plants one fault of an adapter; the rehearsal must name it, and say nothing of the sound one."""

    def world(self, name, top="", trap="trap 'kill $c; mv \"$D/settings.kept\" \"$D/settings\"' EXIT; trap 'exit 143' TERM", helper="", **over):
        d = os.path.join(TEST, "rehearse-" + name)
        write(os.path.join(d, "launch.sh"), LAUNCH % (top, trap, helper))
        write(os.path.join(d, "settings"), "mine\n")
        o = dict(launch=["bash", "{adapter_dir}/launch.sh", d, sys.executable, FAKE, "run"], log="{app_run_dir}/app.log", app_run_dir_regex=r"^FOLDER (\S+)",
                 put_back={"paths": [os.path.join(d, "settings")]}, control=None, max_run_s=40, world_timeout_s=15,
                 effect_deadline_s=1.0, window={"end_s": 5.0})                # room for a slow machine: nothing here is about time
        o.update(over)
        adapter(d, **o)
        arms(d, [("base", "-"), ("cand", "APP_LANES=4")])
        return d

    def go(self, d, *more):
        r, j = cli("rehearse", "--adapter", os.path.join(d, "adapter.json"), "--arms", os.path.join(d, "arms.tsv"), "--binary", FAKE,
                   "--out", os.path.join(d, "out"), "--json", *more)
        self.assertIsNotNone(j, r.stdout + r.stderr)
        self.assertEqual(r.returncode, 1 if j["missing"] else 0, r.stderr)
        return j, {s["step"]: s for s in j["steps"]}

    def test_a_sound_adapter_passes_and_says_what_it_did_not_see(self):
        d = self.world("sound", require=[{"name": "stats", "log": "world=1", "where": "started"}])
        j, s = self.go(d, "--seconds", "0.5")
        self.assertEqual((j["verdict"], j["missing"]), ("PASS", []), j)
        for x in ("launch", "run folder", "log", "samples", "field frame_ms", "world ready", "condition stats", "stop", "put back"):
            self.assertEqual(s[x]["state"], "OK", s[x])
        self.assertEqual(j["not_checked"], ["window", "other arms"])
        self.assertTrue(os.path.isfile(os.path.join(d, "out", "rehearsal.json")))

    def test_the_folder_line_may_be_anywhere_and_a_wrong_expression_is_named(self):
        d = self.world("folder", top="echo first line")                   # '^FOLDER' must match a later line too
        self.assertEqual(self.go(d, "--seconds", "0.3")[1]["run folder"]["state"], "OK")
        d = self.world("folder2", app_run_dir_regex=r"^FOLDR (\S+)", max_run_s=1.5)
        j, s = self.go(d)
        self.assertEqual(s["run folder"]["state"], "MISSING")
        self.assertIn("run folder", j["missing"])

    def test_a_program_that_ends_at_the_start_shows_its_last_words(self):
        d = self.world("ends", top="echo 'REFUSED: no such profile'; exit 1")
        j, s = self.go(d)
        self.assertIn("launch", j["missing"])
        self.assertIn("REFUSED: no such profile", s["launch"]["what"])

    def test_samples_fields_world_and_conditions(self):
        j, s = self.go(self.world("samples", samples={"regex": r"stats T=([0-9.]+) (.*)$"}, max_run_s=1.5))
        self.assertIn("samples", j["missing"])
        self.assertIn("the nearest line has 1 of its 1 words: 'stats t=", s["samples"]["what"])
        j, s = self.go(self.world("field", metric={"field": "frame_msec"}), "--seconds", "0.3")
        self.assertIn("field frame_msec", j["missing"])
        self.assertIn("frame_ms", s["field frame_msec"]["what"])
        j, s = self.go(self.world("ready", world_ready="stat:tris>99000000", world_timeout_s=1.5))
        self.assertIn("world ready", j["missing"])
        self.assertIn("tris went from 0 to", s["world ready"]["what"])
        j, s = self.go(self.world("cond", require=[{"name": "size", "log": "drawn at 640x360"}]), "--seconds", "0.3")
        self.assertEqual(j["missing"], ["condition size"])

    def test_an_effect_that_stays_at_zero(self):
        d = self.world("effect")
        arms(d, [("base", "-"), ("cand", "APP_INERT=1")])
        self.assertEqual(self.go(d, "--arm", "cand", "--seconds", "0.3")[0]["missing"], ["effect of APP_INERT"])

    def test_settings_not_put_back_and_a_helper_that_stays(self):
        d = self.world("left", trap="trap 'kill $c' EXIT; trap 'exit 143' TERM", helper="perl -e 'use POSIX; setsid; sleep 30' > /dev/null 2>&1 &")
        j, s = self.go(d, "--seconds", "0.3")
        self.assertEqual(j["missing"], ["put back"])
        r, l = cli("left", os.path.join(d, "out"), "--json")
        self.assertEqual((r.returncode, len(l["not_put_back"]), [x["name"] for x in l["processes"]]), (1, 1, ["perl"]), l)
        os.kill(l["processes"][0]["pid"], 9)
        write(os.path.join(d, "settings"), "mine\n")
        r, l = cli("left", os.path.join(d, "out"), "--json")
        self.assertEqual((r.returncode, l["verdict"]), (0, "PASS"), l)

    def test_a_finished_log_and_a_run_folder(self):
        d = self.world("done")
        self.go(d, "--seconds", "0.5")
        a = os.path.join(d, "adapter.json")
        for what in (os.path.join(d, "app.log"), os.path.join(d, "out", "runs", "00-base")):
            r, j = cli("rehearse", "--adapter", a, "--from", what, "--json")
            self.assertEqual((r.returncode, j["verdict"]), (0, "PASS"), j)
            self.assertIn("launch", j["not_checked"])
        log = write(os.path.join(d, "other.log"), "nothing here\n")
        r, j = cli("rehearse", "--adapter", a, "--from", log, "--json")
        self.assertEqual((r.returncode, j["missing"]), (1, ["samples"]))

    def test_every_arm(self):
        j, s = self.go(self.world("all"), "--all", "--seconds", "0.3")
        self.assertEqual(s["cand: effect of APP_LANES"]["state"], "OK")
        self.assertEqual(s["base: launch"]["state"], "OK")


def crit(d, **body):
    return write(os.path.join(d, "criteria.json"), json.dumps(dict({"format": "runkit.experiment-criteria", "version": 1, "reason": "what the arm costs"}, **body)))


class Criteria(unittest.TestCase):
    """The fault this is made from: an arm was meant to change the draws of a frame, a guard voided the whole series for it, and nobody could say so."""
    ALIKE = [{"name": "draws", "log": r"draws=([0-9]+)", "steady_pct": 15}]
    MAY = {"expect": {"more": {"draws": "the arm draws more on purpose"}}}

    def ad(self, name, **over):
        d = os.path.join(TEST, "criteria-" + name)
        return d, E.load_adapter(adapter(d, alike=self.ALIKE, machine=None, **over))

    def test_refused_before_the_start(self):
        d, a = self.ad("refused", criteria_may={"equiv_pct": {"max": 3}})
        ok = lambda **b: C.apply(a, C.load(crit(d, **b)), ["base", "more"])
        for bad, word in ((dict(reason=""), "reason"), ({"expect": {"more": {"draws": "because"}}}, "reason"), ({"expect": {"more": {"cores": "it takes more cores"}}}, "no `alike` guard"),
                          ({"expect": {"base": {"draws": "the base may change"}}}, "the base"), ({"set": {"equiv_pct": {"value": 4, "why": "small gains are noise"}}}, "no further than 3"),
                          ({"set": {"min_n": {"value": 1, "why": "one is quite enough"}}}, "does not name it"), ({"set": {"min_coverage": {"value": 0, "why": "I want all of it"}}}, "not a setting"),
                          ({"require": [{"name": "x", "log": "y"}]}, "reason")):
            with self.assertRaises(C.CriteriaError) as x:
                ok(**bad)
            self.assertIn(word, str(x.exception), bad)
        got = ok(set={"equiv_pct": {"value": 2.5, "why": "below this it is no use"}, "min_n": {"value": 5, "why": "more runs than usual"}})
        self.assertEqual((got["decision"]["equiv_pct"], got["decision"]["min_n"], a["decision"]["equiv_pct"]), (2.5, 5, 1.0))
        self.assertEqual(C.with_arms(None, [{"label": "more", "expect": "draws: it draws more on purpose"}])["expect"]["more"]["draws"], "it draws more on purpose")

    def test_an_expected_change_is_asked_of_the_base_only(self):
        d, a = self.ad("expect")
        blocks = [{"arm": "base" if i % 2 == 0 else "cand", "label": "base" if i % 2 == 0 else "more", "window": [10.0 * i + 2, 10.0 * i + 10], "value": 40.0} for i in range(7)]

        def tail(draws):
            return types.SimpleNamespace(samples=[], lines=[(0, 10.0 * i + 5, "draws=%d" % v) for i, v in enumerate(draws)])
        meant = tail([5450, 7476, 5460, 7470, 5455, 7480, 5450])
        whole = E.alike_values(a["alike"], meant, 0, 1e18)
        self.assertEqual(len(E.alike_guard(a, meant, "base", "inrun", blocks, whole)[0]), 1, "without criteria the series is void, as it was")
        a2 = C.apply(a, C.load(crit(d, **self.MAY)), ["base", "more"])
        why, values = E.alike_guard(a2, meant, "base", "inrun", blocks, whole)
        self.assertEqual((why, values["draws"]["median"]), ([], 5450))
        moved = tail([5450, 7476, 5460, 7470, 6900, 7480, 6905])
        self.assertIn("the base did not come back", E.alike_guard(a2, moved, "base", "inrun", blocks, whole)[0][0])
        short = tail([5450, 7476])
        self.assertIn("could not be read", E.alike_guard(a2, short, "base", "inrun", blocks, whole)[0][0])

    def test_a_base_that_changed_is_a_finding(self):
        bl = lambda vals: [{"arm": "base" if i % 2 == 0 else "cand", "label": "base" if i % 2 == 0 else "arm%d" % i, "value": v} for i, v in enumerate(vals)]
        got = C.base_change(bl([78, 70, 80, 70, 77, 70, 78, 70, 69, 60, 68, 60, 69, 60, 70]))
        self.assertEqual((got["flip"], got["after"], got["before"], got["now"]), (9, "arm7", 78.0, 69.0))
        self.assertIsNone(C.base_change(bl([78, 70, 69, 70, 77, 70, 70, 70, 78, 70, 69])), "noise is no step")
        self.assertIsNone(C.base_change(bl([78, 70, 78, 70, 78, 70, 78, 70, 69])), "one block is no change that stayed")

    def test_frozen_and_judged_again_with_others(self):
        d = os.path.join(TEST, "criteria-run")
        adapter(d, decision={"min_n": 1})
        arms(d, [("base", "-"), ("fast", "APP_FAST=1")])
        p = crit(d, set={"equiv_pct": {"value": 0.5, "why": "half a percent matters here"}})
        r, v = experiment(d, extra=["--mode", "abab", "--repeats", "3", "--criteria", p])
        self.assertEqual(v["verdict"], "PASS", r.stdout + r.stderr)
        self.assertIn("equiv_pct: 1.0 -> 0.5", v["criteria"]["changes"][0])
        with open(os.path.join(d, "out", "plan.json")) as f:
            self.assertEqual(json.load(f)["criteria"]["sha256"], v["criteria"]["sha256"])
        again = lambda *x: subprocess.run([sys.executable, BIN, "judge", "--adapter", os.path.join(d, "adapter.json"), os.path.join(d, "out")] + list(x), capture_output=True, text=True, timeout=60)
        r = again()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        crit(d, set={"equiv_pct": {"value": 1.0, "why": "half a percent was too strict"}})
        for extra in ((), ("--again",)):
            r = again("--criteria", p, *extra)
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            self.assertIn("verdict=LEAD", r.stdout)
            self.assertIn("criteria changed after the data were seen (set", r.stdout)

    def test_a_hush_shorter_than_the_window_is_refused(self):
        d = os.path.join(TEST, "criteria-hush")
        os.makedirs(d, exist_ok=True)
        write(os.path.join(d, "engine.log.hush"), "%d 60.0\n" % os.getpid())
        with self.assertRaises(E.EngineError) as x:
            E.hushed(d, 450)
        self.assertEqual(x.exception.code, 78)
        E.hushed(d, 40)                                     # long enough
        write(os.path.join(d, "engine.log.hush"), "%d auto\n" % os.getpid())
        E.hushed(d, 450)                                    # it takes the window from the log


class Series(unittest.TestCase):
    """The series ends when going on cannot give anything, and an arm is prepared again before each of its runs."""

    def run_it(self, name, rows, extra=("--mode", "abab"), env=None, **over):
        d = os.path.join(TEST, "series-" + name)
        o = dict(decision={"min_n": 2}, window={"start_s": 0.0, "end_s": 0.5}, effect_deadline_s=0.3, fingerprint=[], labels=[{"label": "one", "when": "x>0"}])
        o.update(over)
        adapter(d, **o)
        arms(d, rows)
        r = subprocess.run([sys.executable, BIN, "run", "--adapter", os.path.join(d, "adapter.json"), "--arms", os.path.join(d, "arms.tsv"), "--out", os.path.join(d, "out"),
                            "--binary", FAKE] + list(extra), capture_output=True, text=True, timeout=120, env=dict(os.environ, **(env or {})))
        with open(os.path.join(d, "out", "verdict.json")) as f:
            return r, json.load(f), d

    def test_reason_key(self):
        k = E.reason_key
        self.assertEqual(k("the launcher exited (code 1) before any sample: END"), k("the launcher exited (code 0) before any sample: END"))
        self.assertEqual(k("no log at /a/run-1/x.log"), k("no log at /a/run-22/x.log"))
        self.assertNotEqual(k("condition not met: size"), k("condition not met: limit"))

    def test_two_runs_void_for_one_reason_end_it(self):
        rows = [("base", "-"), ("cand", "APP_FAST=1")]
        r, v, d = self.run_it("ends", rows, launch=["bash", "-c", "echo no such file; exit 1"], decision={"min_n": 4})
        self.assertEqual((r.returncode, len(v["runs"])), (3, 2), r.stdout)
        self.assertIn("after run 2 of 8", v["ended_early"])
        self.assertIn("no such file", r.stdout)
        r, v, d = self.run_it("never", rows, launch=["bash", "-c", "exit 1"], stop_after_void=0)
        self.assertEqual((len(v["runs"]), "ended_early" in v), (4, False))

    def test_one_bad_arm_is_left_out_and_the_others_go_on(self):
        r, v, d = self.run_it("arm", [("base", "-"), ("inert", "APP_INERT=1"), ("fast", "APP_FAST=1")], decision={"min_n": 3})
        self.assertEqual([x["arm"] for x in v["runs"]], ["base", "inert", "fast", "fast", "inert", "base", "base", "fast"], r.stdout)
        self.assertNotIn("ended_early", v)

    def test_a_cache_with_one_stamp(self):
        d = os.path.join(TEST, "series-stamp")
        hook = write(os.path.join(d, "stamp.sh"), 'S=%s/stamp; want=$(grep APP_ "$2"); case $1 in make) echo "$want" > $S; echo x >> %s/made;; see) [ "$(cat $S 2>/dev/null)" = "$want" ] || { echo "the stamp is of another arm"; exit 1; };; '
                     'run) [ "$(cat $S)" = "$want" ] || { echo "REFUSED: stamp"; exit 1; }; exec "$3" "$4" run;; esac\n' % (d, d))
        over = dict(launch=["bash", hook, "run", "{env_file}", sys.executable, FAKE], preflight={"argv": ["bash", hook, "see", "{env_file}"]},
                    prebake={"argv": ["bash", hook, "make", "{env_file}"]})
        r, v, d = self.run_it("stamp", [("base", "APP_LANES=4"), ("cand", "APP_FAST=1")], **over)
        self.assertEqual([x["exit"] is not None and not [y for y in x["reasons"] if "exited" in y] for x in v["runs"]], [True] * 4, r.stdout)
        del over["prebake"]                                                # nothing can make it ready: no launch at all
        r, v, d = self.run_it("stamp", [("base", "APP_LANES=4"), ("cand", "APP_FAST=1")], **over)
        self.assertEqual(r.returncode, 3)

    def test_settings_not_put_back_end_it(self):
        d = os.path.join(TEST, "series-back")
        f = write(os.path.join(d, "settings"), "mine\n")
        r, v, d = self.run_it("back", [("base", "-"), ("cand", "APP_FAST=1")], launch=["bash", "-c", 'echo other > "$0"; exec "$1" "$2" run', f, sys.executable, FAKE], put_back={"paths": [f]})
        self.assertEqual(len(v["runs"]), 1)
        self.assertIn("did not put back", v["ended_early"])

    def test_a_run_in_another_state_of_the_machine_does_not_count(self):
        # what each run logs of the machine: 18 cores, and in the second one 12 for a part of the window
        d = os.path.join(TEST, "series-alike")
        n = os.path.join(d, "n")
        sh = write(os.path.join(d, "cores.sh"), 'echo x >> "%s"; N=$(wc -l < "%s"); { while :; do echo "cores 18 of 18"; [ $N = 2 ] && echo "cores 12 of 18"; sleep 0.05; done; } & k=$!; trap "kill $k" EXIT; trap "exit 143" TERM; "$1" "$2" run & wait $!\n' % (n, n))
        over = dict(launch=["bash", sh, sys.executable, FAKE], alike=[{"name": "cores", "log": r"cores ([0-9]+) of", "max_diff_pct": 0}], decision={"min_n": 1})
        r, v, _ = self.run_it("alike", [("base", "-"), ("cand", "APP_FAST=1")], extra=("--mode", "abab", "--repeats", "2"), **over)
        self.assertEqual([x["verdict"] for x in v["runs"]], ["PASS", "VOID", "PASS", "PASS"], r.stdout)
        self.assertIn("another state: cores was 12 to 18, in the runs of the base 18", r.stdout)
        for bad in ([{"name": "a"}], [{"name": "a", "log": "x"}], [{"name": "a", "log": "(x)", "field": "y"}]):
            with self.assertRaises(E.EngineError):
                E.load_adapter(adapter(os.path.join(TEST, "alike-typo"), alike=bad))

    def test_a_run_whose_scene_changes_on_the_way_does_not_count(self):
        # a running count beside the samples: 10 draws a frame in every run, and in the second one 60 from the middle of the window on
        import types
        def tail(jump):
            t = types.SimpleNamespace(lines=[], samples=[])
            n = 0
            for f in range(0, 100):
                n += 60 if jump and f >= 50 else 10
                t.samples.append({"t": f / 10.0, "frame": str(f)})
                if f % 10 == 0:
                    t.lines.append((0, f / 10.0, "queue: draws=%d" % n))
            return t
        spec = [{"name": "draws a frame", "log": r"draws=([0-9]+)", "per": "frame", "max_diff_pct": 15, "steady_pct": 15}]
        good, bad = E.alike_values(spec, tail(False), 1, 9), E.alike_values(spec, tail(True), 1, 9)
        self.assertEqual(good["draws a frame"], {"median": 10.0, "low": 10.0, "high": 10.0})
        self.assertEqual(E.unsteady(spec, good), [])
        self.assertEqual(E.unsteady(spec, bad), ["draws a frame changed inside the window: 10 to 60"])
        self.assertEqual(E.unsteady(spec, E.alike_values(spec, tail(False), 1.0, 1.5)), ["draws a frame could not be read in the window"])
        self.assertEqual(E.unsteady([dict(spec[0])], {}), ["draws a frame could not be read in the window"])
        # through the engine: a state that goes from 10 to 60 on the way drops the run, the base's as well
        d = os.path.join(TEST, "series-steady")
        n = os.path.join(d, "n")
        sh = write(os.path.join(d, "s.sh"), 'echo x >> "%s"; N=$(wc -l < "%s"); { while :; do echo "load 10"; [ $N = 1 ] && echo "load 60"; sleep 0.05; done; } & k=$!; trap "kill $k" EXIT; trap "exit 143" TERM; "$1" "$2" run & wait $!\n' % (n, n))
        over = dict(launch=["bash", sh, sys.executable, FAKE], alike=[{"name": "load", "log": r"load ([0-9]+)", "max_diff_pct": 15, "steady_pct": 15}], decision={"min_n": 1})
        r, v, _ = self.run_it("steady", [("base", "-"), ("cand", "APP_FAST=1")], extra=("--mode", "abab", "--repeats", "2"), **over)
        self.assertEqual([x["verdict"] for x in v["runs"]], ["VOID", "PASS", "PASS", "PASS"], r.stdout)
        self.assertIn("load changed inside the window: 10 to 60", r.stdout)
        for bad in ({"steady_pct": "x"}, {"per": 3}, {"per": "frame", "field": "y", "log": None}):
            with self.assertRaises(E.EngineError):
                E.load_adapter(adapter(os.path.join(TEST, "steady-typo"), alike=[dict({"name": "a", "log": "(x)"}, **bad)]))

    def test_an_effect_said_once_while_loading_counts_as_arrived(self):
        import types
        reg = E.R.Registry([], 2)
        line = lambda t, l: (0, t, l)
        tail = types.SimpleNamespace(samples=[{"t": 1.0}, {"t": 9.0}], lines=[line(None, "start"), line(2.0, "APP_AA: 3840x2160 made"), line(9.0, "jobs=0"), line(10.0, "jobs=0")])
        got = E.guard_effects(reg, [("APP_AA", "log:APP_AA: ([0-9]+)x")], tail, 8.0, 20.0)[0]
        self.assertEqual((got["ok"], got["value"], got["shows"]), (True, 3840, "arrived"))
        # a counter that stands at 0 in the scene is not saved by what it did while loading, and a line that never came stays missing
        tail.lines.insert(2, line(3.0, "jobs=7"))
        self.assertFalse(E.guard_effects(reg, [("APP_JOBS", "log:jobs=([0-9]+)")], tail, 8.0, 20.0)[0]["ok"])
        self.assertFalse(E.guard_effects(reg, [("APP_X", "log:never ([0-9]+)")], tail, 8.0, 20.0)[0]["ok"])

    def test_old_logs_are_asked_which_switches_never_acted(self):
        """The fault this is made from: a switch was on by default in 151 logs and never acted, and was believed to be in play."""
        d = os.path.join(TEST, "series-acted")
        p = adapter(d)
        log = lambda n, hits: write(os.path.join(d, n), "".join("stats t=%.2f frame_ms=40 tris=4000000 world=%d turbo_hits=%d inert_hits=0 draws=1000\n" % (i * 0.1, i > 2, hits * i) for i in range(30)))
        dead, live = log("dead.log", 0), log("live.log", 1)
        run = lambda *x: subprocess.run([sys.executable, SWB, "acted", "--adapter", p] + list(x), capture_output=True, text=True, timeout=60)
        r = run("APP_TURBO=1", dead, dead)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("NEVER-ACTED APP_TURBO: on, and its counter stood at 0 in all 2 logs", r.stdout)
        r = run("APP_TURBO=1", dead, live)          # once is enough: it acts
        self.assertNotIn("NEVER-ACTED APP_TURBO", r.stdout)
        self.assertEqual(run("APP_TURBO=1", write(os.path.join(d, "empty.log"), "nothing\n")).returncode, 3, "a log that cannot be read proves nothing")

    def test_a_run_beside_busy_programs_does_not_count(self):
        d = os.path.join(TEST, "series-crowded")
        rep = {"format": "runkit.machine-report", "window": {"seconds": 9.0}, "words": {}, "values": {}, "gpu_users": [{"role": "other", "gpu_pct_of_window": 4.0}],
               "cpu_users": [{"role": "other", "cpu_pct_of_window": 413.0}, {"role": "run", "cpu_pct_of_window": 700.0}, {"role": "other", "cpu_pct_of_window": 87.0}],
               "lines": ["Compiler used 413 % of a core for 9 of 9 s"]}
        b = write(os.path.join(d, "recorder"), "#!/bin/bash\nif [ $1 = sample ]; then echo '{\"format\": \"runkit.machine-sample\", \"gpu_users\": []}'; exit; fi\nif [ $1 = report ]; then echo '%s'; exit; fi\ntrap 'exit 0' TERM\necho start > \"$3\"\nwhile :; do sleep 0.1; done\n" % json.dumps(rep))
        os.chmod(b, 0o755)
        # the answer hangs on the cores of the recorded machine, so the test says which: a big one, and a small one that cannot have run 413 %
        for cores, limit, want, why in ((18, 300, "VOID", "other programs used 500 % of a core, at most 300 is allowed: Compiler used 413"),
                                        (18, 600, "PASS", ""), (3, 600, "VOID", "is not known (the rows name more cores than the machine's 3")):
            x = os.path.join(d, "%d-%d" % (cores, limit))
            adapter(x, machine={"max_others_cpu_pct": limit, "max_others_gpu_pct": 15}, decision={"min_n": 1})
            arms(x, [("base", "-"), ("fast", "APP_FAST=1")])
            r, v = experiment(x, ("--mode", "abab", "--repeats", "1"), env={"MPK_RUNKIT_MACHINE_BIN": b, "MPK_RUNKIT_CORES": str(cores)})
            self.assertEqual(v["runs"][0]["verdict"], want, r.stdout + r.stderr)
            self.assertIn(why, r.stdout)
        # a row of more cores than the machine has is a fault of the accounting: the machine's busy share less the run's own is taken, or it is not known
        import runkit_machine as K
        row = lambda role, pct: {"role": role, "cpu_pct": pct, "cpu_pct_of_window": pct}
        bad = {"cpu_users": [row("other", 17345.0), row("other", 40.0), row("run", 700.0)], "values": {"cpu.busy_pct": {"mean": 50.0}}}
        self.assertEqual(K.others_cpu(bad, 18), 200.0)
        self.assertIsNone(K.others_cpu(dict(bad, values={}), 18))
        self.assertEqual(K.others_cpu({"cpu_users": [row("other", 413.0), row("run", 700.0)], "values": {}}, 18), 413.0)
        # a row that fits the machine but not its busy share is as false: 936 % named, 34 % of 18 cores busy of which the run is 397 %
        def seen(busy, named, run=397.0):
            return {"cpu_users": [row("other", named), row("run", run)], "values": {"cpu.busy_pct": {"mean": busy}}}
        self.assertEqual(K.others_cpu(seen(34.46, 1023.0), 18), 223.3)
        self.assertEqual(E.crowded({"max_others_cpu_pct": 300}, {"others_cpu_pct": K.others_cpu(seen(34.46, 1023.0), 18)}), [])
        self.assertIn("add up to 1023 % of a core but the machine was busy with only 223 %", K.false_count(seen(34.46, 1023.0), 18)[0])
        # a load that was there stays one, and rows within a core of the share are taken as they are
        self.assertEqual(K.others_cpu(seen(91.0, 1037.0, 790.0), 18), 848.0)
        self.assertEqual(E.crowded({"max_others_cpu_pct": 300}, {"others_cpu_pct": 848.0})[0][:29], "other programs used 848 % of ")
        self.assertEqual((K.others_cpu(seen(29.7, 238.0, 379.0), 18), K.false_count(seen(29.7, 238.0, 379.0), 18)), (238.0, []))
        # a limit without a recording is not met: not known is not quiet
        self.assertEqual(E.crowded({"max_others_cpu_pct": 300}, {"unknown": "not built"}), ["the load of other programs is not known (not built)"])
        self.assertEqual(E.crowded({}, {"unknown": "not built"}), [])

    def test_no_run_beside_another_program_on_the_gpu(self):
        """The fault this is made from: our own GPU tools held the GPU at two starts of the program, and one arm was nearly blamed for it."""
        import runkit_machine as K
        g = lambda name, pct, secs=None, role="other": dict({"name": name, "owner": "", "role": role, "gpu_pct": pct, "gpu_pct_of_window": pct / 2.0},
                                                             **({"seconds": secs} if secs else {}))
        calm = [g("WindowServer", 30.0, 200), g("Browser Helper", 2.0, 40), g("Browser Helper", 9.0, 5), g("app", 90.0, 200, "run")]
        self.assertEqual(K.gpu_taken(calm, {}), [])
        self.assertEqual(K.gpu_taken(calm + [g("gpudebug", 0.6, 5)], {}), ["gpudebug 1 % for 5 s"])
        self.assertEqual(K.gpu_taken(calm + [g("Trainer", 12.0, 20)], {}), ["Trainer 12 % for 20 s"])
        self.assertEqual(K.gpu_taken([g("Trainer", 4.0), g("Trainer", 3.0)], {}, sample=True), ["Trainer 7 %"])
        for bad in ({"max": 5}, {"ok": "x"}, {"max_pct": "5"}, []):
            with self.assertRaises(E.EngineError):
                E.load_adapter(adapter(os.path.join(TEST, "alone-typo"), machine={}, gpu_alone=bad))
        d = os.path.join(TEST, "series-gpu-alone")

        def recorder(x, before, during):
            rep = {"format": "runkit.machine-report", "window": {"seconds": 9.0}, "words": {}, "values": {}, "cpu_users": [], "lines": [], "gpu_users": during}
            smp = {"format": "runkit.machine-sample", "gpu_users": before}
            b = write(os.path.join(x, "recorder"), "#!/bin/bash\nif [ $1 = report ]; then echo '%s'; exit; fi\nif [ $1 = sample ]; then echo '%s'; exit; fi\ntrap 'exit 0' TERM\necho start > \"$3\"\nwhile :; do sleep 0.1; done\n" % (json.dumps(rep), json.dumps(smp)))
            os.chmod(b, 0o755)
            adapter(x, machine={}, decision={"min_n": 1}, quiet={"max_wait_s": 0.5, "interval_s": 0.1})
            arms(x, [("base", "-"), ("fast", "APP_FAST=1")])
            return experiment(x, ("--mode", "abab", "--repeats", "1"), env={"MPK_RUNKIT_MACHINE_BIN": b})

        r, v = recorder(os.path.join(d, "before"), [g("Trainer", 40.0)], [])
        self.assertEqual(r.returncode, 75, r.stdout + r.stderr)
        self.assertIn("another program uses the GPU: Trainer 40 %. Nothing was launched", r.stderr)
        self.assertNotIn("launched pid", r.stdout)
        r, v = recorder(os.path.join(d, "during"), [g("WindowServer", 9.0)], [g("GPUToolsReplayService", 3.0, 15)])
        self.assertEqual([x["verdict"] for x in v["runs"]], ["VOID", "VOID"], r.stdout + r.stderr)
        self.assertIn("another program used the GPU between launch and end: GPUToolsReplayService 3 % for 15 s", r.stdout)
        r, v = recorder(os.path.join(d, "alone"), [g("WindowServer", 9.0)], [g("WindowServer", 9.0, 200)])
        self.assertEqual([x["verdict"] for x in v["runs"]], ["PASS", "PASS"], r.stdout + r.stderr)

    def test_a_run_with_a_broken_picture_does_not_count(self):
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.skipTest("framediff needs numpy")
        d = os.path.join(TEST, "series-picture")
        # each run writes one picture of 64 x 36: APP_LANES=4 a black one, else stripes
        shot = write(os.path.join(d, "shot.sh"), 'mkdir -p "$1/shots"; { printf "P6\\n64 36\\n255\\n"; perl -e \'for $y(0..35){for $x(0..63){print pack("C3", $ENV{APP_LANES} ? (0,0,0) : (40+$x*3, 90+$y*2, ($x*37+$y*11)%200))}}\'; } > "$1/shots/s1.ppm"; exec "$2" "$3" run\n')
        over = dict(launch=["bash", shot, "{run_dir}", sys.executable, FAKE], picture={"shots": "{run_dir}/shots", "against_base": True}, decision={"min_n": 1})
        r, v, _ = self.run_it("picture", [("base", "-"), ("black", "APP_LANES=4"), ("fast", "APP_FAST=1")], **over)
        self.assertEqual({x["arm"]: (x["verdict"], x["picture"]["verdict"]) for x in v["runs"]}, {"base": ("PASS", "OK"), "black": ("VOID", "BLACK"), "fast": ("PASS", "OK")}, r.stdout)
        self.assertIn("picture: BLACK", r.stdout)
        over["picture"] = {"shots": "{run_dir}/nowhere"}
        r, v, _ = self.run_it("picture2", [("base", "-"), ("fast", "APP_FAST=1")], **over)
        self.assertTrue(all(x["verdict"] == "VOID" for x in v["runs"]))

    def test_a_stopped_engine_stops_its_program(self):
        d = os.path.join(TEST, "series-term")
        adapter(d)
        arms(d, [("base", "-"), ("cand", "APP_FAST=1")])
        p = subprocess.Popen([sys.executable, BIN, "run", "--adapter", os.path.join(d, "adapter.json"), "--arms", os.path.join(d, "arms.tsv"), "--out", os.path.join(d, "out"),
                              "--binary", FAKE, "--mode", "abab"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out = os.path.join(d, "out", "runs", "00-base", "launcher.out")
        t_end = time.time() + 30
        while time.time() < t_end and not (os.path.isfile(out) and os.path.getsize(out)):
            time.sleep(0.05)
        p.terminate()
        so, se = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 143, se)
        r, l = cli("left", os.path.join(d, "out"), "--json")
        self.assertEqual((r.returncode, l["processes"], l["runs_with_processes"]), (0, [], 1), l)

    def test_typos_are_refused(self):
        d = os.path.join(TEST, "series-typo")
        for bad in (dict(put_back={"path": ["x"]}), dict(put_back={"paths": "x"}), dict(put_back={"argv": ["a", "b"]}), dict(stop_after_void=-1), dict(stop_after_void="2")):
            with self.assertRaises(E.EngineError):
                E.load_adapter(adapter(d, **bad))
SIZE = [{"name": "size", "log": r"drawn at 640x360\b"}]


class Proofs(unittest.TestCase):
    """The fault this is made from: a condition that read a line about the program's LAST start."""
    START = "last start: drawn at %s\n"

    def log(self, last, now):
        return self.START % last + made_up(True, "") .replace("stats t=0.40", "drawn at %s\nstats t=0.40" % now)

    def adapter(self, name, require, rows, extra=None, **over):
        d = os.path.join(TEST, "proofs-" + name)
        logs = {"same": self.log("640x360", "640x360"), "now-right": self.log("1280x720", "640x360"), "now-wrong": self.log("640x360", "1280x720")}
        logs.update(extra or {})
        p = adapter(d, require=require, proofs=proofs(d, rows, **logs), **over)
        arms(d, [("base", "-"), ("cand", "APP_FAST=1")])
        return d, p

    def judged(self, p, switches=()):
        a = E.load_adapter(p)
        return {x["guard"]: x for x in PR.check(a, R.load(a["registry"]), switches)}

    def refused(self, d, *words):
        r = subprocess.run([sys.executable, BIN, "run", "--adapter", os.path.join(d, "adapter.json"), "--arms", os.path.join(d, "arms.tsv"), "--out", os.path.join(d, "out"), "--binary", FAKE], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 78, r.stdout + r.stderr)
        for w in words:
            self.assertIn(w, r.stderr)
        self.assertFalse(os.path.exists(os.path.join(d, "out", "runs")), "nothing may start")
        return r

    def test_a_condition_that_reads_the_last_start_is_caught_and_the_place_mends_it(self):
        rows = [("require:size", "good", "now-right"), ("require:size", "bad", "now-wrong")]
        d, p = self.adapter("last", SIZE, rows)
        self.refused(d, "require:size", "LETS THROUGH the bad log now-wrong.log")
        d, p = self.adapter("first", [{"name": "size", "log": "last start: drawn at 640x360"}], rows)
        self.refused(d, "REFUSES the good log now-right.log")
        d, p = self.adapter("placed", [dict(SIZE[0], where="started")], rows)
        self.assertTrue(self.judged(p)["require:size"]["ok"], self.judged(p))

    def test_without_proof_nothing_starts(self):
        d, p = self.adapter("none", SIZE, [("require:other", "good", "same")])
        self.refused(d, "never seen to let a run through", "never seen to refuse one")
        d, p = self.adapter("half", SIZE, [("require:size", "good", "same")])
        self.refused(d, "never seen to refuse one")
        d, p = self.adapter("nofile", SIZE, [("require:size", "good", "same")], extra={"x": "y"})
        a = json.load(open(p))
        del a["proofs"]
        write(p, json.dumps(a))
        self.refused(d, "require:size")
        r = subprocess.run([sys.executable, BIN, "check", "--json", "--adapter", p, "--arms", os.path.join(d, "arms.tsv"), "--binary", FAKE, "--out", os.path.join(d, "chk")], capture_output=True, text=True)
        self.assertEqual((r.returncode, json.loads(r.stdout)["unproven"][0]["guard"]), (3, "require:size"))

    def test_a_changed_or_missing_or_empty_proof_log_is_no_proof(self):
        rows = [("require:size", "good", "now-right"), ("require:size", "bad", "now-wrong")]
        d, p = self.adapter("changed", [dict(SIZE[0], where="started")], rows)
        write(os.path.join(d, "proofs", "now-wrong.log"), self.log("640x360", "1280x720") + "one more line\n")
        self.assertIn("sha256 differs", self.judged(p)["require:size"]["why"])
        os.rename(os.path.join(d, "proofs", "now-right.log"), os.path.join(d, "proofs", "away.log"))
        self.assertIn("is not there", self.judged(p)["require:size"]["why"])
        d, p = self.adapter("empty", SIZE, [("require:size", "good", "same"), ("require:size", "bad", "blank")], extra={"blank": "no sample in it\n"})
        self.assertIn("proves nothing", self.judged(p)["require:size"]["why"])

    def test_effects_and_gpu_errors_need_proof_too(self):
        d, p = self.adapter("effects", [], [("gpu_errors", "good", "same"), ("gpu_errors", "bad", "same"), ("effect:APP_LANES", "good", "still"), ("effect:APP_LANES", "bad", "still")],
                            extra={"still": made_up(False)}, gpu_errors={"log": "gpu error"})
        got = self.judged(p, ["APP_LANES"])
        self.assertIn("LETS THROUGH the bad log same.log", got["gpu_errors"]["why"])
        self.assertIn("REFUSES the good log still.log", got["effect:APP_LANES"]["why"])
        self.assertEqual(set(self.judged(p)), {"gpu_errors"}, "a switch no arm sets needs none")
        self.assertTrue(all(x["ok"] for x in self.judged(adapter(os.path.join(TEST, "proofs-sound"), gpu_errors={"log": "gpu error"}), ["APP_LANES", "APP_INERT", "APP_TURBO"]).values()))

    def test_late_is_not_missing(self):
        late = made_up(False).replace("world=0", "world=1").replace("stats t=5.00", "pool: lanes=4\nstats t=5.00")
        d, p = self.adapter("late", [], [("effect:APP_LANES", "good", "late"), ("effect:APP_LANES", "bad", "none")], extra={"late": late, "none": made_up(False)})
        why = self.judged(p, ["APP_LANES"])["effect:APP_LANES"]["why"]
        self.assertIn("it IS there, but 5 s after the ready event", why)
        self.assertNotIn("IS there", PR.refusals(E.load_adapter(p), R.load(E.load_adapter(p)["registry"]), "effect:APP_LANES", *(lambda t: (t, 0.3))(E.parse_log_file(os.path.join(d, "proofs", "none.log"), E.load_adapter(p))))[0])

    def test_a_made_up_line_is_said_and_gives_way_to_a_real_log(self):
        d, p = self.adapter("made", [], [("effect:APP_LANES", "bad", "none")], extra={"none": made_up(False)})
        cli = lambda *a: subprocess.run([sys.executable, BIN, "prove"] + list(a) + ["--adapter", p], capture_output=True, text=True, timeout=60)
        base = write(os.path.join(d, "base.log"), made_up(False).replace("pool: lanes=0\n", ""))       # the switch says nothing yet
        self.assertEqual(cli(base, "--good", "APP_LANES", "--made", "pool: lanes=4", "--after", "no such line").returncode, 3)
        r = cli(base, "--good", "APP_LANES", "--made", "pool: lanes=4", "--after", r"stats t=0\.40")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("1 MADE UP", r.stdout)
        self.assertEqual(PR.made_up(E.load_adapter(p)), ["APP_LANES"])
        r = cli(write(os.path.join(d, "real.log"), made_up(True)), "--good", "APP_LANES")
        self.assertEqual((r.returncode, "MADE UP" in r.stdout, PR.made_up(E.load_adapter(p))), (0, False, []))

    def test_an_effect_that_reads_the_setting_back(self):
        self.assertTrue(R.arrived_only("APP_X", r"log:settings .*APP_X=([0-9]+)"))
        self.assertFalse(R.arrived_only("APP_X", r"log:APP_X: ([0-9]+) places") or R.arrived_only("APP_X", r"log:MY_APP_X=([0-9]+)") or R.arrived_only("APP_X", "stat:x_hits"))
        t = E.Tail("-", {"samples": {"regex": r"stats t=([0-9.]+) (.*)$", "kv": E.DEFAULTS["samples"]["kv"]}})
        for l in ("settings APP_X=1\n" + made_up(False)).splitlines():
            t.add(l, 0.0)
        reg = lambda n, d, e: "%s\t%s\t0\tno\tno\t%s\t-\t-\t-\t-\t-\tLIVE\ttest\t\n" % (n, d, e)
        f = write(os.path.join(TEST, "arrived.tsv"), REGISTRY.split("APP_FAST")[0] + reg("APP_X", 0, "log:settings .*APP_X=([0-9]+)") + reg("APP_DEFAULT_ON", 1, "stat:turbo_hits") + reg("APP_BLIND", 1, "-") + reg("APP_OFF", 0, "stat:turbo_hits"))
        self.assertEqual(E.switches_on(R.load(f), {"APP_X": "1"}, t, 0.3), {"acted": [], "arrived": ["APP_X"], "zero": ["APP_DEFAULT_ON"], "blind": ["APP_BLIND"]})

    def test_the_window_as_a_place(self):
        a = {"window": {"start_s": 1.0, "end_s": 2.0}, "world_ready": "stat:world>0", "samples": {"regex": r"stats t=([0-9.]+) (.*)$", "kv": E.DEFAULTS["samples"]["kv"]}}
        t = E.Tail("-", a)
        for l in (made_up(True).replace("stats t=0.50", "slow mode\nstats t=0.50").replace("stats t=1.80", "late mode\nstats t=1.80")).splitlines():
            t.add(l, 0.0)
        w = E.world_t(t, a["world_ready"])
        see = lambda rx, where, absent=True: E.guard_require([{"name": "m", "log": rx, "absent": absent, "where": where}], t, w, a)
        self.assertEqual([bool(see("slow mode", x)) for x in E.WHERE], [True, True, False])
        self.assertEqual([bool(see("late mode", x)) for x in E.WHERE], [True, True, True])
        self.assertIn("never started", E.guard_require([{"name": "m", "log": "x", "where": "started"}], t, None, a)[0])

    def test_prove_takes_a_run_and_judge_again_keeps_both_verdicts(self):
        d = os.path.join(TEST, "proofs-again")
        o = dict(decision={"min_n": 1}, window={"start_s": 0.0, "end_s": 0.8}, fingerprint=[], labels=[{"label": "one", "when": "world>0"}])
        o["fingerprint"] = [{"name": "world", "field": "world", "at_s": 0.1}]
        old = {"name": "size", "log": "stats t=9999"}                     # a wrong condition, "proven" by made-up logs: the data of the runs is sound
        adapter(d, require=[old], proofs=proofs(d, [("require:size", "good", "g"), ("require:size", "bad", "b")], g=made_up(True) + "stats t=9999 x=1\n", b=made_up(True)), **o)
        arms(d, [("base", "-"), ("cand", "APP_FAST=1")])
        r, v = experiment(d, extra=["--mode", "abab", "--repeats", "1"])
        self.assertEqual([x["verdict"] for x in v["runs"]], ["VOID", "VOID"], r.stdout)
        cli = lambda *a: subprocess.run([sys.executable, BIN] + list(a) + ["--adapter", os.path.join(d, "adapter.json")], capture_output=True, text=True, timeout=60)
        out, run = os.path.join(d, "out"), os.path.join(d, "out", "runs", "00-base")
        a = json.load(open(os.path.join(d, "adapter.json")))
        a.update(require=[{"name": "size", "log": "stats t=.* world=1"}], proofs="proofs2/proofs.tsv")
        write(os.path.join(d, "adapter.json"), json.dumps(a))
        self.assertEqual(cli("judge", "--again", out).returncode, 78, "a mended guard needs its proof first")
        self.assertEqual(cli("prove", run, "--good", "size").returncode, 1, "one kind is no proof")
        wrong = write(os.path.join(d, "other.log"), "stats t=1 world=0\nstats t=2 world=0\n")
        r = cli("prove", wrong, "--bad", "size", "--note", "never in the scene")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(cli("prove", run, "--bad", "size").returncode, 1, "the same log cannot be good and bad")
        keep = open(os.path.join(d, "proofs2", "proofs.tsv")).read().splitlines()
        write(os.path.join(d, "proofs2", "proofs.tsv"), "\n".join(keep[:-1]) + "\n")
        self.assertEqual(cli("prove", run, "--good", "nope").returncode, 2)
        r = cli("judge", "--again", out)
        self.assertIn("AGAIN run 0 base: VOID -> PASS", r.stdout, r.stderr)
        v, first = (json.load(open(os.path.join(out, x))) for x in ("verdict.json", "verdict-1.json"))
        self.assertEqual((first["verdict"], v["judged_again"]["was"], [x["was"] for x in v["judged_again"]["runs"]], [x["verdict"] for x in v["runs"]]), ("VOID", "VOID", ["VOID"] * 2, ["PASS"] * 2))
        self.assertIsNotNone(v["comparisons"][0].get("delta"))
        self.assertEqual(json.load(open(os.path.join(run, "run.json")))["verdict"], "VOID", "the first judgement of the run stays")
        # a run whose data is not sound stays void
        j = json.load(open(os.path.join(run, "run.json")))
        j["reasons"].append("the program exited at t=1.0 before the window ended")
        write(os.path.join(run, "run.json"), json.dumps(j))
        self.assertIn("AGAIN run 0 base: VOID -> VOID: the program exited", cli("judge", "--again", out).stdout)



class Clock(unittest.TestCase):
    """The fault: a gain of work read as a loss, because the candidate ran in another power state of the Mac."""
    PLAN = {"mode": "abab", "context": "x", "differing": [], "inrun_refused": [], "arms": [{"label": l, "void": False, "findings": [], "binary_sha": "s", "env_hash": "e", "env": {}} for l in ("base", "cand")]}

    def ad(self, **metric):
        return E._merge(E.DEFAULTS, {"metric": dict({"field": "gpu_ms", "unit": "ms"}, **metric), "decision": {"min_n": 2}, "samples": {"regex": r"stats t=([0-9.]+) (.*)$"}, "window": {"start_s": 1, "end_s": 5}, "_path": "x"})

    def runs(self, name, a, base=(20.0, 1600), cand=(23.0, 1200), clock=True):
        """The candidate needs 27.6 Mcycles for the base's 32, and yet 23 ms for 20."""
        out = []
        for i, (arm, (ms, mhz)) in enumerate((("base", base), ("cand", cand), ("cand", cand), ("base", base), ("base", base), ("cand", cand))):
            log = write(os.path.join(TEST, "clock-" + name, "%d.log" % i), "".join("stats t=%d gpu_ms=%.2f\n%s" % (t, ms + i * 0.01, "sensors gpu %d MHz\n" % mhz if clock and t % 2 else "") for t in range(9)))
            t = E.parse_log_file(log, a)
            r = {"idx": i, "arm": arm, "mode": "abab", "verdict": "PASS", "reasons": [], "label": "one", "log": log, "world_t": 0.0, "metric_field": E.CK.name(a["metric"]), "env_hash": "e", "binary_sha": "s",
                 "metric": E.window_metric(t.samples, 1, 5, "gpu_ms")}
            why = E.CK.attach(r, a["metric"], t)
            out.append(dict(r, verdict="VOID", reasons=[why]) if why else r)
        return out

    def test_in_ms_it_is_refused_and_in_cycles_it_is_the_gain(self):
        log = {"log": "sensors gpu ([0-9]+) MHz"}
        a = self.ad(clock=log)
        v = E.judge(self.PLAN, self.runs("ms", a), a)
        self.assertEqual(v["verdict"], "VOID")
        self.assertIn("1600 MHz for the base and at 1200", v["comparisons"][0]["why"])
        self.assertNotIn("delta", v["comparisons"][0])
        blind = self.ad(clock=log, clock_max_diff_pct=None)
        self.assertEqual(E.judge(self.PLAN, self.runs("blind", blind), blind)["comparisons"][0]["decision"], "SLOWER", "without the check the gain is read as a loss")
        c = self.ad(clock=log, by="cycles")
        x = E.judge(self.PLAN, self.runs("cyc", c), c)["comparisons"][0]
        self.assertEqual((x["decision"], round(x["delta_pct"]), x["clock"]["cand_mhz"]), ("FASTER", -14, 1200))
        self.assertAlmostEqual(x["clock"]["cand_ms"], 23.015, places=2)

    def test_no_clock_no_cycles(self):
        c = self.ad(clock={"log": "sensors gpu ([0-9]+) MHz"}, by="cycles")
        r = self.runs("none", c, clock=False)
        self.assertIn("clock is not known", r[0]["reasons"][0])
        self.assertEqual(E.judge(self.PLAN, r, c)["verdict"], "VOID")

    def test_runs_judged_in_ms_are_read_again_in_cycles_or_not_at_all(self):
        log = {"log": "sensors gpu ([0-9]+) MHz"}
        old = self.runs("again", self.ad(clock=log))[0]
        c = self.ad(clock=log, by="cycles")
        got = E.measured_again(old, c)
        self.assertEqual((got["metric"]["ms"], got["metric"]["value"], got["metric_field"]), (20.0, 32.0, "gpu_ms in cycles"))
        self.assertEqual(E.measured_again(got, c), got)
        for r in (dict(old, log="/no/such"), {k: v for k, v in dict(old, log="/no/such").items() if k != "metric_field"}):
            r = E.measured_again(r, c)
            self.assertEqual(r["verdict"], "VOID")
            self.assertIn("never read from this run", r["reasons"][-1])
        named = {k: v for k, v in old.items() if k != "metric_field"}
        self.assertEqual(E.measured_again(dict(named, metric=dict(old["metric"], value=99.0)), self.ad(clock=log))["metric"]["value"], 20.0, "an old run that does not say its field is read again")

    def test_typos(self):
        for bad in (dict(by="cycle"), dict(clock="mpk"), dict(clock={"log": "no group"}), dict(clock_max_diff_pct=-1), dict(by="cycles", unit="1")):
            with self.assertRaises(E.EngineError):
                E.load_adapter(adapter(os.path.join(TEST, "clock-typo"), metric=dict({"field": "gpu_ms", "unit": "ms"}, **bad)))

    def test_the_state_says_what_is_known(self):
        self.assertIn("not recorded", E.CK.state({}))
        s = E.CK.state({"machine": {"window": {"mean": {"gpu.mhz": 1601.6, "power.system_w": 136.3}, "thermal_pressure": {"moderate": 2, "nominal": 4}}}, "before": ["cc (build) 400 s"]})
        self.assertEqual(s, "1602 MHz GPU, 136 W system, pressure moderate 2, nominal 4; in the 10 min before: cc (build) 400 s")


class HeldUp(unittest.TestCase):
    """Two busy programs with one name in two folders keep the measurement waiting: the answer must say which one, not only `cpu 300 > 100`."""

    def test_who_and_from_where(self):
        d = os.path.join(TEST, "held")
        repo, sub = os.path.join(d, "engine"), os.path.join(d, "engine", "src")
        os.makedirs(sub)
        subprocess.run(["git", "init", "-q", repo], check=True)
        other = os.path.join(repo, "sub2")
        os.makedirs(other)
        subprocess.run(["git", "init", "-q", other], check=True)
        a, b = subprocess.Popen(["sleep", "60"], cwd=sub), subprocess.Popen(["sleep", "60"], cwd=other)
        rows = [{"pid": a.pid, "name": "cc", "owner": "", "cpu_pct": 250.0}, {"pid": b.pid, "name": "cc", "owner": "", "cpu_pct": 50.0}, {"pid": 1, "name": "tiny", "owner": "", "cpu_pct": 0.4}]
        n = os.path.join(d, "n")
        probe = write(os.path.join(d, "probe.sh"), 'echo x >> "%s"; [ $(wc -l < "%s") -gt 2 ] && echo "gpu=0 cpu=5" || echo "gpu=0 cpu=300"\n' % (n, n))
        real, A.runkit_machine.users = A.runkit_machine.users, lambda w=1.0: ({"cpu_users": rows, "gpu_users": []}, "")
        said = []
        try:
            q = {"window_s": 0.1, "interval_s": 0.3, "cpu_max": 100, "max_wait_s": 30, "probe_argv": ["bash", probe]}
            r = A.quiet(q, log=said.append)
            self.assertEqual([(x["program"], x["folder"], x["mean_pct"]) for x in r["held_up_by"]], [("cc", os.path.realpath(repo), 250.0), ("cc", os.path.realpath(other), 50.0)])
            self.assertGreater(r["held_up_by"][0]["seconds"], 0.5)
            self.assertGreaterEqual(r["waited_s"] + 0.1, r["held_up_by"][0]["seconds"])
            self.assertTrue(any(l.startswith("HELD UP for") and "cc in %s: 2.5 cores" % os.path.realpath(repo) in l for l in said), said)
            with self.assertRaises(A.Busy) as x:
                A.quiet(dict(q, cpu_max=1, max_wait_s=0), log=said.append)
            self.assertIn("engine: 2.5 cores", str(x.exception))
            r = A.quiet(dict(q, cpu_max=100), log=said.append)
            self.assertEqual((r["held_up_by"], len([l for l in said if l.startswith("HELD UP")])), ([], 1), "a quiet machine blames nobody")
        finally:
            A.runkit_machine.users = real
            a.kill(), b.kill(), a.wait(), b.wait()

if __name__ == "__main__":
    os.makedirs(TEST, exist_ok=True)
    unittest.main(verbosity=1)
