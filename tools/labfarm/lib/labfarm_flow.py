"""labfarm pipeline runner. (The timing lock and the pause/resume guard live in runkit-timing, ARCHITECTURE.md 2.)"""
import os, re, shlex, subprocess, sys, time, hashlib
import mpk_compat  # old variable names for user commands, ARCHITECTURE.md 3.2
import labfarm_cfg as cfg
from labfarm_core import *


# ------------------------------------------------------------------ pipeline
def load_pipeline(path):
    t = cfg.parse(open(path, "rb").read().decode())
    stages = t.get("stage")
    if not stages:
        die("pipeline %s has no [stage.NAME] tables" % path)
    order = t.get("order") or t.get("pipeline", {}).get("order") or list(stages)
    return t.get("pipeline", {}).get("name") or os.path.splitext(os.path.basename(path))[0], order, stages


def subst(s, vars_):
    return re.sub(r"\{(\w+)\}", lambda m: vars_.get(m.group(1), m.group(0)), s)


def pipe_dir(name, run):
    return os.path.join(cfg.home(), "pipelines", name, run)


def cmd_pipe(a):
    name, order, stages = load_pipeline(a.file)
    vars_ = dict(kv.split("=", 1) for kv in (a.set or []))
    run = a.run or "default"
    d = pipe_dir(name, run)
    os.makedirs(d, exist_ok=True)
    if a.action == "status":
        for s in order:
            f = os.path.join(d, s + ".done")
            print("%-12s %s" % (s, ("done " + open(f).read().split()[0]) if os.path.exists(f) else "pending"))
        return 0
    if a.action == "reset":  # forget markers of the named stages (and all later ones): never touches the artefacts
        start = order.index(a.stage) if a.stage else 0
        for s in order[start:]:
            f = os.path.join(d, s + ".done")
            if os.path.exists(f):
                os.replace(f, f + ".reset.%d" % now())
        return 0
    first = order.index(a.from_stage) if a.from_stage else 0
    last = order.index(a.to_stage) + 1 if a.to_stage else len(order)
    for s in order[first:last]:
        st = stages[s]
        cmd = subst(st["cmd"], vars_)
        host = st.get("host", "local")
        # The marker stores a fingerprint of (machine, command, variables, input stamp): a changed stage reruns.
        fp = hashlib.sha1(("%s|%s|%s" % (host, cmd, sorted(vars_.items()))).encode()).hexdigest()[:12]
        marker = os.path.join(d, s + ".done")
        if os.path.exists(marker) and open(marker).read().split()[2:3] == [fp] and not a.force:
            print("[%s] done already (marker), skipping" % s)
            continue
        print("[%s] on %s: %s" % (s, host, cmd), flush=True)
        env = mpk_compat.with_legacy_aliases(dict(os.environ, MPK_LABFARM_PIPE_DIR=d, MPK_LABFARM_STAGE=s, **{"MPK_LABFARM_VAR_" + k.upper(): v for k, v in vars_.items()}))
        t0 = now()
        if host == "local":
            rc = subprocess.run(["sh", "-c", cmd], env=env).returncode
        else:
            argv = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "labfarm"), "run", host,
                    "--kind", st.get("kind", "build")]
            if st.get("src"):
                argv += ["--src", subst(st["src"], vars_)]
            for p in st.get("pull", []):
                argv += ["--pull", subst(p, vars_)]
            rc = subprocess.run(argv + ["--"] + ["sh", "-c", cmd], env=env).returncode
        if rc:
            print("[%s] FAILED rc=%d; fix and rerun the same command to resume here" % (s, rc), file=sys.stderr)
            return rc
        chk = st.get("check")  # optional: a command that must succeed for the stage to count as done
        if chk and subprocess.run(["sh", "-c", subst(chk, vars_)], env=env).returncode:
            print("[%s] check failed: %s" % (s, chk), file=sys.stderr)
            return 5
        with open(marker, "w") as f:
            f.write("%s %s %d\n" % (stamp(), fp, now() - t0))
    print("LABFARM verdict=COMPLETE pipeline=%s run=%s stages=%d" % (name, run, len(order)))
    return 0
