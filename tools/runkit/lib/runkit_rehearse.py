"""The rehearsal of an experiment: ONE short run, or one finished log, through the whole adapter, and a list of what is missing.

A series of eight runs in which every run fails for one same reason in the adapter costs the time of eight runs and gives nothing.
Each step below is a place where that has happened. A step is OK, MISSING (the series would be void), WARN, or NOT CHECKED with the
reason; NOT CHECKED is never counted as good. The engine itself does the run (runkit_experiment.Engine.run_one), so that what passes
here is what a series does; this file only shortens the window and words the result.
"""
import json
import os
import re

import runkit_app as A
import runkit_experiment as E
import runkit_switchreg as R

FORMAT = "runkit.experiment-rehearsal"
OK, MISSING, WARN, NOT = "OK", "MISSING", "WARN", "NOT CHECKED"


def plain_words(regex):
    """The plain words of a regular expression, to find the lines that nearly match."""
    plain = re.sub(r"\\[a-zA-Z]|\[[^\]]*\]|\(\?[^)]*\)|\{[^}]*\}", " ", regex)
    return sorted(set(re.findall(r"[A-Za-z0-9_]{3,}", re.sub(r"\\(.)", r" \1 ", plain))))


def near(regex, lines):
    """What to say when nothing matches: the line that holds most words of the expression, else the last line."""
    w = plain_words(regex)
    hit = max(lines, key=lambda l: sum(x in l for x in w), default="")
    n = sum(x in hit for x in w)
    if n:
        return "the nearest line has %d of its %d words: %r" % (n, len(w), hit.strip()[:200])
    last = next((l for l in reversed(lines) if l.strip()), None)
    return ("no line holds one of its words; " if w else "") + ("the last line is %r" % last.strip()[:200] if last else "the log is empty")


def fields_wanted(a, registry, assigns, env):
    """[(field, what it is for)] of the sample fields that the adapter and the switches of the arm stand on."""
    out = [(a["metric"]["field"], "metric.field")]
    for k in ("work", "gpu_errors"):
        if (a.get(k) or {}).get("field"):
            out.append((a[k]["field"], k + ".field"))
    out += [(f["field"], "fingerprint %s" % f["name"]) for f in a.get("fingerprint", [])]
    m = re.match(r"^stat:([A-Za-z0-9_]+)", a.get("world_ready") or "")
    if m:
        out.append((m.group(1), "world_ready"))
    return out


def read_steps(add, a, tail, registry, assigns, env, world, res=None):
    """The steps that a log alone can show; the same for a live run and for a finished one."""
    lines = [l for _, _, l in tail.lines]
    n = len(tail.samples)
    if not n:
        add("samples", MISSING, "samples.regex %s matches none of %d lines; %s" % (a["samples"]["regex"], len(lines), near(a["samples"]["regex"], lines)),
            "correct samples.regex: group 1 is the time, group 2 the key=value fields")
        return
    per = E.sample_period(tail.samples)
    if per is None:
        add("samples", MISSING, "%d of %d lines are samples, but their time never moves on (always %s)" % (n, len(lines), tail.samples[0]["t"]), "group 1 of samples.regex must be the program's clock")
    else:
        add("samples", OK, "%d of %d lines are samples, one each %.3g s" % (n, len(lines), per))
    seen = {}
    for f, why in fields_wanted(a, registry, assigns, env):
        seen.setdefault(f, []).append(why)
    for f, why in seen.items():
        have = sum(1 for s in tail.samples if R.num(s.get(f)) is not None)
        if have:
            add("field " + f, OK if have * 2 >= n else WARN, "a number in %d of %d samples (%s)" % (have, n, ", ".join(why)))
        else:
            keys = sorted({k for s in tail.samples[:200] for k in s} - {"t", "_arrival"})
            add("field " + f, MISSING, "in no sample (%s); the samples have: %s" % (", ".join(why), " ".join(keys[:40]) or "no key=value fields at all"), "name a field that is there, or correct samples.kv")
    spec = a.get("world_ready")
    if world is None:
        kind, _, rest = (spec or "").partition(":")
        if kind == "log":
            how = near(rest, lines)
        else:
            f = re.match(r"\w*", rest).group(0)
            v = [R.num(s.get(f)) for s in tail.samples if R.num(s.get(f)) is not None]
            how = "%s went from %g to %g" % (f, min(v), max(v)) if v else "%s is in no sample" % f
        add("world ready", MISSING, "%s never came; %s" % (spec, how), "correct world_ready, or give the program more time (world_timeout_s)")
    else:
        add("world ready", OK, "%s, %.3g s after the first sample%s" % (spec or "the first sample", world - tail.samples[0]["t"],
            ", %.0f s after the launch" % res["world_wall_s"] if res and res.get("world_wall_s") else ""))
    for c in a.get("require") or []:
        bad = E.guard_require([c], tail, world, a)
        if not bad:
            add("condition " + c["name"], OK, "no line matches %s" % c["log"] if c.get("absent") else "in the log")
        else:
            add("condition " + c["name"], MISSING, bad[0] + ("" if c.get("absent") else "; " + near(c["log"], lines)), "the program did not run under this condition: set it, or correct require")
    k, first = E.gpu_errors(a.get("gpu_errors"), tail.samples, lines)
    if a.get("gpu_errors") or k:
        add("GPU errors", MISSING if k else OK, "%d, first: %s" % (k, first) if k else "none")
    if world is not None:
        got = res.get("effects") if res else None
        if got is None:
            got = E.guard_effects(registry, registry.effects_of(list(assigns), env), tail, world, 1e18)
        for e in got:
            add("effect of " + e["switch"], OK if e["ok"] else MISSING, "%s: %s" % (e["effect"], e["how"]), "" if e["ok"] else "the switch does nothing here, or its counter is not the right one")
        proven = {e["switch"] for e in got}
        for s in assigns:
            if s not in proven:
                add("effect of " + s, NOT, "the registry has no effect counter for it: a run cannot prove that it acted")


def window_step(add, a, world, last_t):
    end = float(a["window"]["end_s"])
    if world is None:
        return
    if last_t >= world + end:
        add("window", OK, "the log goes on past world+%gs" % end)
    else:
        add("window", NOT, "the program was seen until world+%.3gs, a run of the series needs world+%gs" % (last_t - world, end))


def offline(a, path, assigns, base_env):
    """The steps for a finished run: a log file, or a run folder of the engine (launcher.out, run.json)."""
    steps, add = _steps()
    log = path
    if os.path.isdir(path):
        rj, lo = os.path.join(path, "run.json"), os.path.join(path, "launcher.out")
        text = open(lo, errors="replace").read() if os.path.isfile(lo) else None
        if a.get("app_run_dir_regex") and text is not None:
            m = re.search(a["app_run_dir_regex"], E.ANSI.sub("", text), re.M)
            add("run folder", OK if m else MISSING, m.group(1) if m else "app_run_dir_regex %s matches no launcher line; %s" % (a["app_run_dir_regex"], near(a["app_run_dir_regex"], text.splitlines())),
                "" if m else "correct app_run_dir_regex")
            log = E.expand([a["log"]], {"app_run_dir": m.group(1), "run_dir": path, "adapter_dir": a["_dir"]})[0] if m else None
        else:
            log = E.expand([a["log"]], {"run_dir": path, "adapter_dir": a["_dir"]})[0]
        if os.path.isfile(rj) and not (log and os.path.isfile(log)):
            log = json.load(open(rj)).get("log")
    if not log or not os.path.isfile(log):
        add("log", MISSING, "no log at %s" % (log or path), "correct `log` of the adapter")
    else:
        t = E.parse_log_file(log, a)
        add("log", OK if t.lines else MISSING, "%s, %d lines" % (log, len(t.lines)))
        world = E.world_t(t, a.get("world_ready")) if t.samples else None
        reg = R.load(a["registry"]) if a.get("registry") else R.Registry([], 2)
        read_steps(add, a, t, reg, assigns, dict(base_env, **assigns), world)
        if t.samples:
            window_step(add, a, world, t.samples[-1]["t"])
    ended = []
    if os.path.isdir(path) and os.path.isfile(os.path.join(path, "run.json")):
        with open(os.path.join(path, "run.json")) as f:
            ended = [r for r in json.load(f).get("reasons") or [] if "exited" in r]
    if ended:
        add("launch", MISSING, "%s; its last lines: %s" % (ended[0], " | ".join(E.last_lines(os.path.join(path, "launcher.out"), 6))), "start it by hand: bash %s" % os.path.join(path, "reproduce.sh"))
    for s in ("prepare", "stop", "put back") if ended else ("prepare", "launch", "stop", "put back"):
        add(s, NOT, "a finished run cannot show it: rehearse with a live run")
    return steps


def _steps():
    steps = []

    def add(step, state, what, fix=""):
        steps.append(dict({"step": step, "state": state, "what": what}, **({"fix": fix} if fix and state != OK else {})))
    return steps, add


def live(eng, label=None, seconds=None, full=False):
    """One run of one arm (default: the base) through the engine. Returns the steps."""
    steps, add = _steps()
    a = eng.a
    plan = eng.plan()
    arm = next((x for x in eng.arms if x["label"] == label), None) if label else eng.arms[0]
    if arm is None:
        raise E.EngineError("no arm %r (arms: %s)" % (label, ", ".join(x["label"] for x in eng.arms)))
    for x in plan["arms"]:
        for f in x["findings"]:
            add("arm " + x["label"], MISSING, "%s %s: %s" % (f["kind"], f["switch"], f["why"]))
    if not any(s["state"] == MISSING for s in steps):
        add("arms", OK, "%d arms, no finding of the static check; mode %s" % (len(eng.arms), plan["mode"]))
    for x in eng.proofs():                                               # it still runs: a rehearsal is where the first proof comes from
        add("proof " + x["guard"], OK if x["ok"] else MISSING, "%d good and %d bad log(s) judged right" % (x["good"], x["bad"]) if x["ok"] else x["why"],
            "runkit-experiment prove %s --good all --adapter %s, and a run it must refuse with --bad" % (os.path.join(eng.out, "runs", "00-" + arm["label"]), a.get("_path")))
    if next(x for x in plan["arms"] if x["label"] == arm["label"])["void"]:
        for s in ("launch", "log", "world ready", "stop", "put back"):
            add(s, NOT, "the arm %s is void already, nothing was started" % arm["label"])
        return steps
    inrun = plan["mode"] == "inrun"
    real, a = a, dict(a)
    if not full:
        need = [float(seconds) if seconds else 5.0] + [float(f.get("at_s", 0)) + 1 for f in a.get("fingerprint", [])]
        if not inrun and eng.registry.effects_of(list(arm["env"]), eng.arm_env(arm)):
            need.append(float(a["effect_deadline_s"]) + 1)
        a["window"] = {"start_s": 0.0, "end_s": min(max(need), float(real["window"]["end_s"]))}
        a["inrun"] = dict(a["inrun"], warm_s=min(1.0, float(a["inrun"]["warm_s"])), pairs=1, block_s=min(float(a["inrun"]["block_s"]), float(a["inrun"]["settle_s"]) + 5.0))
        a["min_coverage"] = 0.0
    q = dict(a["quiet"], max_wait_s=0.0) if a.get("quiet") else None
    a["quiet"] = dict(real["quiet"], window_s=0.0)                       # its time is not compared: a busy machine does not stop it
    eng.a = a
    exes, pf = E.app_of(a)
    lk = a["lock"].get("path") or os.path.join(eng.out, "experiment.lock")
    try:
        lock = A.AppLock(lk, exes, pf, wait_s=a["lock"].get("wait_s", 3600), poll_s=min(1.0, float(a["poll_s"])), label="runkit-experiment rehearse %s" % eng.out, log=eng.log)
        lock.__enter__()
    except A.Busy as x:
        raise E.EngineError("lock: %s" % x, 75)
    try:
        if q and float(q.get("window_s") or 0):
            try:
                E.quiet_gate(dict(a, quiet=q), eng.log)
                add("quiet", OK, "the machine is quiet enough now")
            except E.EngineError as x:
                add("quiet", WARN, "%s; a series would wait up to %ss for each run" % (x, real["quiet"].get("max_wait_s")), "close what is running, or correct the limits in `quiet`")
        eng.keep_state()
        res = eng.run_one(0, arm, "inrun" if inrun else "abab", cands=[(x["label"], {k: v for k, v in x["env"].items() if k in plan["differing"]}) for x in eng.arms[1:]] if inrun else None)
        others = [x for x in eng.arms if x is not arm] if a.get("preflight") and not inrun else []
        prep = {}
        if others and eng.last:                                          # one after the other, then the first again: a cache with one stamp shows here
            for x in others + [arm]:
                prep[x["label"]] = eng.preflight_arm(x)
    finally:
        lock.__exit__()
        eng.a = real
    run_dir = os.path.join(eng.out, "runs", "00-%s" % arm["label"])
    if not eng.last:                                                       # it was not launched
        add("prepare " + arm["label"], MISSING, res["reasons"][0], "the adapter's preflight, and its prebake hook if it has one, must make this arm ready")
        for s in ("launch", "log", "world ready", "stop", "put back"):
            add(s, NOT, "nothing was started")
        return steps
    tail, ctx = eng.last
    if a.get("preflight"):
        add("prepare " + arm["label"], OK, "the preflight passed just before the launch")
        for l, (ok, txt) in prep.items():
            if l != arm["label"] and not ok:
                add("prepare " + l, WARN if a.get("prebake") else MISSING, "not ready after the run of %s: %s" % (arm["label"], txt[-200:]),
                    "it will be prepared again before each of its runs (that takes time)" if a.get("prebake") else "give the adapter a prebake hook, or a cache that holds every arm")
    early = next((r for r in res["reasons"] if "exited" in r), None)
    tail_text = " | ".join(E.last_lines(os.path.join(run_dir, "launcher.out"), 6))
    if res.get("program_end"):
        add("launch", MISSING, E.PG.words(res["program_end"]) + "; the last lines: " + (tail_text or "none"), "start it by hand: bash %s" % os.path.join(run_dir, "reproduce.sh"))
        steps.insert(0, steps.pop())
    elif early:
        add("launch", MISSING, early + "; its last lines: " + (tail_text or "none"), "start it by hand: bash %s" % os.path.join(run_dir, "reproduce.sh"))
    else:
        add("launch", OK, "%s was still running when it was stopped" % (res.get("followed") or "the launcher (no process of its own was found to hold the log)"))
    if "{app_run_dir}" in a["log"]:
        if ctx.get("app_run_dir"):
            add("run folder", OK, ctx["app_run_dir"])
        else:
            out = E.last_lines(os.path.join(run_dir, "launcher.out"), 100000)
            add("run folder", MISSING, "app_run_dir_regex %s matches no launcher line; %s" % (a.get("app_run_dir_regex"), near(a.get("app_run_dir_regex") or "", out)), "correct app_run_dir_regex, or let the launch script print the folder")
    if tail is None or not tail.lines:
        add("log", MISSING, "%s %s" % (res.get("log") or "no path", "is empty" if tail is not None and os.path.isfile(tail.path) else "does not exist"), "correct `log`, or let the launch script make the file")
    else:
        add("log", OK, "%s, %d lines" % (res["log"], len(tail.lines)))
        assigns = dict(eng.arms[1]["env"]) if inrun else dict(arm["env"])
        read_steps(add, a, tail, eng.registry, assigns, dict(eng.arm_env(arm), **assigns), res.get("world_t"), res)
        if inrun:
            fl = [r for r in res["reasons"] if "control channel" in r]
            add("control channel", MISSING if fl or not res.get("blocks") else OK, fl[0] if fl else "%d flips confirmed" % len(res.get("blocks") or []))
        if tail.samples:
            window_step(add, real, res.get("world_t"), tail.samples[-1]["t"])
    if a.get("picture"):
        p = res["picture"]
        add("picture", OK if p["verdict"].startswith("OK") else MISSING, "%s, %d pictures" % (p["verdict"], p["shots"]) if "shots" in p else p["why"], "correct picture.shots, or let the program run long enough to make one" if "why" in p else "")
    bad = res["stop_notes"]
    add("stop", MISSING if bad else OK, "; ".join(bad) if bad else "ended %.3g s after it was asked, exit code %s" % (res["stop_s"], res["exit"]), "the stop command must end the program by itself" if bad else "")
    for x in res["not_put_back"]:
        add("put back", MISSING, x, "the launch script must put it back also when it is stopped (trap)")
    for x in res["left"]:
        add("put back", WARN, "process %d %s still lives" % (x["pid"], x["name"]), "end it in the stop, or name it in put_back.may_stay")
    if not res["not_put_back"] and not res["left"]:
        n = len(eng.before["paths"]) + len(eng.before["commands"])
        add("put back", OK if n else NOT, "%d watched paths and commands are as before, and no process is left" % n if n else
            "no process is left; which settings the launch changes is not known: name them in the adapter's put_back")
    if len(eng.arms) > 1 and not inrun:
        add("other arms", NOT, "only %s was run; another one: rehearse --arm %s" % (arm["label"], " | ".join(x["label"] for x in eng.arms if x is not arm)))
    return steps


def report(steps, how):
    word = "FAIL" if any(s["state"] == MISSING for s in steps) else "PASS"
    return {"format": FORMAT, "version": 1, "verdict": word, "rehearsed": how, "steps": steps,
            "missing": [s["step"] for s in steps if s["state"] == MISSING], "not_checked": [s["step"] for s in steps if s["state"] == NOT]}
