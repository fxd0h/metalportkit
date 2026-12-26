"""What a run left behind: processes of its own tree that still live, and settings it moved and did not put back. Stdlib only, Python >= 3.9.

A program is started through a script, the script edits a settings file, starts helpers, and is then stopped half way: the next run
starts from a state nobody chose. So the state is written down before the first run and read again after every run and on request.
Used by runkit_experiment (adapter key "put_back") and by `runkit-experiment left DIR`.
"""
import hashlib
import json
import os
import shutil
import signal
import subprocess
import time

FORMAT = "runkit.experiment-state"


def procs():
    """pid -> {ppid, pgid, start, name}; zombies are left out (they hold nothing)."""
    r = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,state=,lstart=,comm="], stdout=subprocess.PIPE, universal_newlines=True,
                       errors="replace", env=dict(os.environ, LC_ALL="C"))
    out = {}
    for l in r.stdout.splitlines():
        f = l.split(None, 9)
        if len(f) == 10 and f[0].isdigit() and not f[3].startswith("Z"):
            out[int(f[0])] = {"ppid": int(f[1]), "pgid": int(f[2]), "start": " ".join(f[4:9]), "name": os.path.basename(f[9])}
    return out


def _sid(pid):
    try:
        return os.getsid(pid)
    except OSError:
        return None


def tree(root, known=()):
    """[{pid, start, name}] of the launch `root` (it leads its own session): its children, theirs, and every process of its session
    or group, also when the process in between has gone. `known`: what an earlier call gave; those still alive stay in."""
    tab = procs()
    kids = {}
    for p, v in tab.items():
        kids.setdefault(v["ppid"], []).append(p)
    got = {p for p, v in tab.items() if v["pgid"] == root or _sid(p) == root}
    got |= {k["pid"] for k in known if k["pid"] in tab and tab[k["pid"]]["start"] == k["start"]}
    todo = [root] + list(got)
    while todo:
        for k in kids.get(todo.pop(), []):
            if k not in got:
                got.add(k)
                todo.append(k)
    got -= {os.getpid(), 1}
    return [{"pid": p, "start": tab[p]["start"], "name": tab[p]["name"]} for p in sorted(got) if p in tab]


# MTLCompilerService is left out: the measured program itself has it compile.
COMPILERS = {"cargo", "rustc", "clang", "clang++", "cc", "c++", "gcc", "g++", "swiftc", "swift-frontend", "metal", "metallib", "ld", "ninja", "make", "xcodebuild"}


def compilers(own=()):
    """["rustc, started by cargo < bash (pid N)"]: every compiler that runs now and is not of the launch `own`, with who started it.
    A build on a machine that is being measured comes in by some door; the name of the parent says which."""
    tab, mine, out = procs(), {x["pid"] for x in own}, []
    for pid, v in sorted(tab.items()):
        if v["name"] not in COMPILERS or pid in mine:
            continue
        chain, p = [], v["ppid"]
        while p in tab and p > 1 and len(chain) < 4:
            if tab[p]["name"] not in COMPILERS:
                chain.append("%s (pid %d)" % (tab[p]["name"], p))
                if len(chain) >= 2:
                    break
            p = tab[p]["ppid"]
        said = "%s, started by %s" % (v["name"], " < ".join(chain) or "a process that has ended")
        if said not in out:
            out.append(said)
    return out


def ancestors(pid):
    tab, out = procs(), set()
    while pid in tab and pid > 1 and pid not in out:
        out.add(pid)
        pid = tab[pid]["ppid"]
    return out


def still(known, may_stay=()):
    """Those of `known` that live now: same pid and same start time, so that a pid used again is not taken for it."""
    if not known:
        return []
    tab = procs()
    return [k for k in known if k["pid"] in tab and tab[k["pid"]]["start"] == k["start"] and k["name"] not in may_stay]


def wait_gone(known, may_stay=(), wait_s=3.0):
    t_end = time.time() + wait_s
    left = still(known, may_stay)
    while left and time.time() < t_end:
        time.sleep(0.2)
        left = still(known, may_stay)
    return left


def path_state(p):
    """A word that changes when the path does: content of a file, target of a link, names and sizes of a directory."""
    if os.path.islink(p):
        return "link to " + os.readlink(p)
    if os.path.isfile(p):
        h = hashlib.sha256()
        try:
            with open(p, "rb") as f:
                for b in iter(lambda: f.read(1 << 20), b""):
                    h.update(b)
        except OSError as x:
            return "cannot be read (%s)" % x.strerror
        return "file %s" % h.hexdigest()[:16]
    if os.path.isdir(p):
        rows = []
        for n in sorted(os.listdir(p)):
            try:
                rows.append("%s %d" % (n, os.lstat(os.path.join(p, n)).st_size))
            except OSError:
                rows.append(n + " ?")
        return "dir of %d, %s" % (len(rows), hashlib.sha256("\n".join(rows).encode()).hexdigest()[:16])
    return "not there"


def ask(argv):
    try:
        r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, errors="replace", timeout=30)
        return "exit %d: %s" % (r.returncode, r.stdout.strip()[:2000])
    except (OSError, subprocess.TimeoutExpired) as x:
        return "did not run: %s" % x


def state(paths, argvs):
    return {"format": FORMAT, "version": 1, "time": time.strftime("%FT%T"), "paths": {p: path_state(p) for p in paths},
            "commands": [{"argv": a, "says": ask(a)} for a in argvs]}


def moved(before):
    """What is not as `before` says, as texts."""
    out = []
    for p, was in before["paths"].items():
        now = path_state(p)
        if now != was:
            out.append("%s: was %s, is %s" % (p, was, now))
    for c in before["commands"]:
        now = ask(c["argv"])
        if now != c["says"]:
            out.append("`%s`: said %r, says %r" % (" ".join(c["argv"]), c["says"][:120], now[:120]))
    return out


def read(path):
    with open(path) as f:
        d = json.load(f)
    if d.get("format") != FORMAT or d.get("version") != 1:
        raise ValueError("%s is not %s 1" % (path, FORMAT))
    return d


# ---------------------------------------------------------------------------------------------- stop
# A series whose shell was killed leaves the arm's settings in place and the next one is refused. `stop DIR` ends what runs by the
# launcher's own way and puts back the files that "put_back" names, from the copies taken before the first run.
RUNNING = "running.json"
KEEP_MAX = 4 << 20


def keep_copies(out, st):
    """Copy of each watched file of `st` under out/before/, named in st["copies"]. Larger files and directories are not copied."""
    st["copies"] = {}
    for i, (p, was) in enumerate(sorted(st["paths"].items())):
        if was.startswith("file ") and os.path.getsize(p) <= KEEP_MAX:
            to = os.path.join(out, "before", "%d" % i)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copy2(p, to)
            st["copies"][p] = to
    return st


def now_running(out, pid, stop_argv, run_dir):
    tab = procs()
    d = {"engine": [os.getpid(), tab.get(os.getpid(), {}).get("start")], "launcher": [pid, tab.get(pid, {}).get("start")], "stop": stop_argv,
         "run_dir": run_dir, "tree": tree(pid)}
    with open(os.path.join(out, RUNNING), "w") as f:
        json.dump(d, f)


def none_running(out):
    try:
        os.remove(os.path.join(out, RUNNING))
    except OSError:
        pass


def _same(pid, start):
    return bool(start) and procs().get(pid, {}).get("start") == start


def stop(out, wait_s=150.0):
    """(what was done, what still stands) as two lists of texts."""
    before = read(os.path.join(out, "state.json"))
    done, stands = [], []
    try:
        with open(os.path.join(out, RUNNING)) as f:
            run = json.load(f)
    except (OSError, ValueError):
        run = None
    if run and _same(*run["engine"]):
        os.kill(run["engine"][0], signal.SIGTERM)          # the engine stops its launch and puts back by itself
        t = time.time() + wait_s
        while _same(*run["engine"]) and time.time() < t:
            time.sleep(0.2)
        done.append("asked the running engine (pid %d) to end" % run["engine"][0])
        if _same(*run["engine"]):
            stands.append("the engine (pid %d) still runs after %.0f s" % (run["engine"][0], wait_s))
            return done, stands
    if run:
        pid = run["launcher"][0]
        live = still(run["tree"] + tree(pid)) if _same(*run["launcher"]) else still(run["tree"])
        if live:
            if run.get("stop"):
                done.append("the launcher's stop command: " + ask(run["stop"])[:200])
                live = wait_gone(live, wait_s=min(wait_s, 60.0))
            for sig in (signal.SIGTERM, signal.SIGKILL):
                for x in live:
                    try:
                        os.kill(x["pid"], sig)
                        done.append("%s to %d %s" % (signal.Signals(sig).name, x["pid"], x["name"]))
                    except OSError:
                        pass
                live = wait_gone(live, wait_s=10.0)
            stands += ["process %d %s lives" % (x["pid"], x["name"]) for x in live]
    for p, was in sorted(before["paths"].items()):
        if path_state(p) == was:
            continue
        copy = before.get("copies", {}).get(p)
        if copy:
            shutil.copy2(copy, p)
            done.append("put back " + p)
        elif was == "not there" and os.path.isfile(p):
            aside = os.path.join(out, "put-aside")
            os.makedirs(aside, exist_ok=True)
            to = os.path.join(aside, "%d-%s" % (int(time.time()), os.path.basename(p)))
            shutil.move(p, to)
            done.append("moved %s (not there before the series) to %s" % (p, to))
    stands += moved(before)
    if not stands:
        none_running(out)
    return done, stands
