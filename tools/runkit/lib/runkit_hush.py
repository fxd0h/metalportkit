"""Holds the busy processes of one session still while a run is measured, and lets them go on after it.

Only descendants of the given session process, of the same user, are ever touched; never the measured run, its launcher, or what is above them.
Every held process goes on (SIGCONT) at the end, on any signal, and by a second process that waits for this one's end, so that a kill -9 leaves nothing held."""
import os
import re
import signal
import subprocess
import time

SHELLS = ("sh", "bash", "zsh", "dash")
SPARE = ("claude", "node", "ssh", "sleep", "caffeinate", "tail", "sudo", "powermetrics", "runkit-machine-bin")


# A shell held while it is being born never gives its command back: its caller waits for it for good (one was lost 37 min). Younger than
# this, nothing is held; the next look takes it.
BORN_S = 2


def seconds(etime):
    """ps's [[days-]hours:]minutes:seconds."""
    days, _, rest = etime.rpartition("-")
    n = 0
    for x in rest.split(":"):
        n = n * 60 + int(x)
    return int(days or 0) * 86400 + n


def table():
    out = subprocess.run(["ps", "-Ao", "pid=,ppid=,uid=,pcpu=,stat=,etime=,comm="], stdout=subprocess.PIPE, universal_newlines=True, errors="replace").stdout
    t = {}
    for l in out.splitlines():
        f = l.split(None, 6)
        if len(f) == 7:
            t[int(f[0])] = {"ppid": int(f[1]), "uid": int(f[2]), "cpu": float(f[3].replace(",", ".")), "stat": f[4], "age": seconds(f[5]),
                            "name": os.path.basename(f[6]).lstrip("-")}
    return t


def below(t, root):
    kids = {}
    for p, r in t.items():
        kids.setdefault(r["ppid"], []).append(p)
    out, todo = set(), [root]
    while todo:
        for k in kids.get(todo.pop(), []):
            if k not in out:
                out.add(k)
                todo.append(k)
    return out


def above(t, pid):
    out = set()
    while pid in t and pid > 1 and pid not in out:
        out.add(pid)
        pid = t[pid]["ppid"]
    return out


def alike(pattern):
    """Processes of this user whose command line matches: work of the session that no longer hangs below it (a compiler started by a cache server)."""
    if not pattern:
        return set()
    rx, uid = re.compile(pattern), os.getuid()
    out = subprocess.run(["ps", "-Ao", "pid=,uid=,args="], stdout=subprocess.PIPE, universal_newlines=True, errors="replace").stdout
    return {int(f[0]) for f in (l.split(None, 2) for l in out.splitlines()) if len(f) == 3 and int(f[1]) == uid and rx.search(f[2])}


def to_hold(t, session, keep, over=5.0, spare=SPARE, me=None, also=()):
    """Which processes of the session are held: its shells (they start new work) and whatever uses more than `over` % of a core."""
    safe = {session}
    for k in keep:
        safe |= above(t, k) | below(t, k) | {k}
    safe |= above(t, me or os.getpid())
    uid = os.getuid()
    return sorted(p for p in ((below(t, session) | (set(also) & set(t))) - safe) if t[p]["uid"] == uid and t[p]["name"] not in spare and "T" not in t[p]["stat"] and "Z" not in t[p]["stat"] and t[p].get("age", BORN_S) >= BORN_S
                  and (t[p]["name"] in SHELLS or t[p]["cpu"] > over))


def send(pids, sig):
    for p in pids:
        try:
            os.kill(p, sig)
        except OSError:
            pass


def hush(session, keep, until, max_s=120.0, every_s=1.0, over=5.0, also_re=None):
    """Holds until until() is true or max_s are over. Returns {pid: name} of what was held."""
    held, r = {}, os.pipe()
    guard = os.fork()
    if guard == 0:                                   # reads the pids; the end of the pipe = the holder is gone, however it ended
        os.setsid()
        os.close(r[1])
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(s, signal.SIG_IGN)
        data = b""
        while True:
            b = os.read(r[0], 4096)
            if not b:
                break
            data += b
        send([int(x) for x in data.split()], signal.SIGCONT)
        os._exit(0)
    os.close(r[0])
    try:
        end = time.time() + max_s
        while time.time() < end and not until():
            t = table()
            new = [p for p in to_hold(t, session, keep, over, also=alike(also_re)) if p not in held]
            if new:
                os.write(r[1], (" ".join(map(str, new)) + "\n").encode())     # first told to the guard, then held
                send(new, signal.SIGSTOP)
                held.update((p, t[p]["name"]) for p in new)
            time.sleep(every_s)
    finally:
        send(held, signal.SIGCONT)
        os.close(r[1])
        os.waitpid(guard, 0)
    return held


def main(argv):
    import argparse
    a = argparse.ArgumentParser(prog="runkit-hush", description=__doc__)
    a.add_argument("--session", type=int, required=True, help="pid of the session whose processes may be held")
    a.add_argument("--keep", type=int, action="append", default=[], help="pid that is never held, nor what is above or below it")
    a.add_argument("--log", required=True, help="the engine's log (engine.log of runkit-experiment)")
    a.add_argument("--from-re", default=r" WORLD ")
    a.add_argument("--until-re", default=r" MACHINE | RUN \d+ \S+ verdict=")
    a.add_argument("--max", type=float, help="longest hold; default: the window the engine writes into its log (HUSH-WINDOW), and 30 s on top")
    a.add_argument("--while-pid", type=int, required=True, help="ends when this process is gone")
    a.add_argument("--also-re", help="also hold this user's busy processes whose command line matches (compilers started by a cache server)")
    a.add_argument("--dry", action="store_true", help="only says what would be held now")
    o = a.parse_args(argv)
    if o.dry:
        t = table()
        for p in to_hold(t, o.session, o.keep + [o.while_pid], also=alike(o.also_re)):
            print(p, t[p]["cpu"], t[p]["name"])
        return 0
    alive = lambda: o.while_pid in table()
    seen = 0
    def fresh():
        nonlocal seen
        try:
            with open(o.log, errors="replace") as f:
                f.seek(seen)
                d = f.read()
                seen = f.tell()
        except OSError:
            d = ""
        return d
    fresh()
    with open(o.log + ".hush", "w") as f:         # the engine reads it, and launches nothing under a limit shorter than its window
        f.write("%d %s\n" % (os.getpid(), o.max if o.max is not None else "auto"))
    window = 0.0
    while alive():
        d = fresh()
        for m in re.finditer(r" HUSH-WINDOW (\d+)", d):
            window = float(m.group(1))
        if re.search(o.from_re, d) and not re.search(o.until_re, d[re.search(o.from_re, d).start() + 1:]):
            h = hush(o.session, o.keep + [o.while_pid], lambda: bool(re.search(o.until_re, fresh())) or not alive(), o.max if o.max is not None else max(120.0, window + 30), also_re=o.also_re)
            print("%s HUSH held %d processes: %s" % (time.strftime("%T"), len(h), ", ".join(sorted(set(h.values())))), flush=True)
        time.sleep(0.5)
    return 0
