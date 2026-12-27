"""A job stands still while a program of the person at this machine runs (--yield-to, [jobs] yield_to).

Before its start it waits; once it runs, it and everything below it is held (SIGSTOP) and goes on when the program has ended. The program is
found as `runkit running` finds it, by its file's name and never by the text of a command. One that a job of runkit or runkit-experiment
started is a measured run of ours and holds nobody: locks and classes keep the others away from that one."""
import os
import re
import signal
import time

import runkit_sched as sched

OURS = ("runkit", "runkit_jobs.py", "runkit-heavy", "runkit-experiment", "runkit_experiment.py")
EXPERIMENT = ("runkit-experiment", "runkit_experiment.py")
BORN_S = 1.0        # a shell held while it is being born never gives its command back: a process this young is held by the next look


def parse(spec):
    """'NAME' or 'NAME ARGS_REGEX' -> (name, regex or None). The regex is searched in a blank and the arguments, as in `runkit running --args`."""
    name, _, rx = spec.strip().partition(" ")
    if not name or "/" in name:
        raise ValueError("%r: say NAME or 'NAME ARGS_REGEX', NAME = the program's file name without its folder" % spec)
    try:
        return name, re.compile(rx.strip(" ") and rx) if rx.strip() else None
    except re.error as e:
        raise ValueError("%r: %s" % (spec, e))


def running(specs):
    """-> [(pid, name)] of the programs that hold us."""
    want = [parse(s) for s in specs]
    if not want:
        return []
    table, out = sched.procs(), []
    for pid in table:
        argv = None
        for name, rx in want:
            path = os.path.basename(sched.program_of(pid))
            argv = sched.argv_of(pid) if argv is None else argv
            if name not in (path, os.path.basename(argv[0]) if argv else ""):
                continue
            if rx and not rx.search(" " + " ".join((argv or [])[1:])):
                continue
            if not ours(table, pid):
                out.append((pid, name))
                break
    return sorted(out)


def is_experiment(pid):
    return any(os.path.basename(a) in EXPERIMENT for a in (sched.argv_of(pid) or [])[:3])


def ours(table, pid):
    seen = set()
    pid = table.get(pid, (0, ""))[0]
    while pid > 1 and pid not in seen:
        seen.add(pid)
        if any(os.path.basename(a) in OURS for a in (sched.argv_of(pid) or [])[:3]):
            return True
        pid = table.get(pid, (0, ""))[0]
    return False


class Yield(object):
    def __init__(self, specs, every_s=1.0):
        self.specs, self.every_s, self.next, self.got = list(specs or []), every_s, 0.0, ""
        self.since, self.total, self.held = None, 0.0, {}
        self.memory = ""        # another reason to stand still, set from outside: older jobs reach their peaks (runkit_book)

    def who(self):
        """'' or which program runs. Looks at most once per every_s."""
        t = time.monotonic()
        if self.specs and t >= self.next:
            self.next = t + self.every_s
            p = running(self.specs)
            self.got = "%s runs (pid %d)" % (p[0][1], p[0][0]) if p else ""
        return self.got

    def reason(self):
        return self.got or self.memory

    def step(self, pid):
        """Beside the running job `pid`: -> 'held', 'on' (it goes on now) or ''. While held every look takes what is new below it."""
        if self.who() or self.memory:
            self.stop(pid)
            if self.since is None:
                self.since = time.monotonic()
                return "held"
        elif self.since is not None:
            self.go(pid)
            return "on"
        return ""

    def stop(self, pid):
        me = os.getpid()
        for _ in range(3):
            new = []
            for p in sched.tree(sched.procs(), pid) - {me}:
                u = sched.start_of(p)
                if u is not None and self.held.get(p) != u and age(p) >= BORN_S:
                    new.append((p, u))
            if not new:
                return
            for p, u in new:
                self.held[p] = u
                send(p, signal.SIGSTOP)

    def go(self, pid):
        for p in set(self.held) | sched.tree(sched.procs(), pid):
            if p not in self.held or sched.same_process(p, self.held[p]):
                send(p, signal.SIGCONT)
        self.held = {}
        if self.since is not None:
            self.total += time.monotonic() - self.since
            self.since = None

    def seconds(self):
        """How long the job stood still so far: that time is not the job's."""
        return self.total + (time.monotonic() - self.since if self.since is not None else 0.0)


def age(pid):
    import subprocess
    e = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)], stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()
    if not e:
        return 0.0
    import runkit_hush
    return runkit_hush.seconds(e)


def send(pid, sig):
    try:
        os.kill(pid, sig)
    except OSError:
        pass
