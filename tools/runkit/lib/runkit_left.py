"""What a run left behind: processes of its own tree that still live, and settings it moved and did not put back. Stdlib only, Python >= 3.9.

A program is started through a script, the script edits a settings file, starts helpers, and is then stopped half way: the next run
starts from a state nobody chose. So the state is written down before the first run and read again after every run and on request.
Used by runkit_experiment (adapter key "put_back") and by `runkit-experiment left DIR`.
"""
import hashlib
import json
import os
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
