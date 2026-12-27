#!/usr/bin/env python3
"""Ending a command for certain, and a leash that outlives the watcher. Shared by runkit-guard, runkit-lock and the jobs.

A time limit that fired and left a child alive (it did not listen to SIGTERM, or had a session of its own) is no limit, and a command
whose guard was killed runs with no guard at all.
  end_tree()  SIGTERM to the command, its process group and everything below it, in any session; each of them is remembered, so one whose
              parent went first is still found; SIGKILL after `grace` s to whatever is left. Not found: a daemon that had already left the
              tree (its parent gone) before the end began.
  Leash       a waiting shell (no interpreter, no polling) that holds the reading end of a pipe. The pipe closes when the watcher ends,
              however it ended; without the word `done` before it the leash takes over: mode `end` ends the command now, mode `watch`
              keeps the time limit and the memory floor until the command is over."""
import os
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

SHELL = 'trap "" TERM INT HUP; p=; while read -r l; do case $l in done) exit 0;; *) p=$l;; esac; done; [ -n "$p" ] && exec "$0" "$1" leash $p'


class Clock(object):
    """The wall clock at the start, moved on by the steady one: nobody can set it back under a running limit."""

    def __init__(self):
        self.t0, self.m0 = time.time(), time.monotonic()

    def __call__(self):
        return self.t0 + time.monotonic() - self.m0


def end_tree(root, pgid=0, grace=5.0, proc=None, start=None):
    """-> the pids that were signalled. Never this process or one above it. `start`: runkit_sched.start_of(root), when the caller knows it."""
    import runkit_lock as L
    import runkit_sched as S
    began, told = {}, set()                 # pid -> its start: a pid may be given to another program meanwhile
    start = S.start_of(root) if start is None else start

    def look():
        if proc is not None:
            proc.poll()
        tab = L.table()
        safe = L.ancestors(os.getpid(), tab) | {os.getpid()}
        found = L.tree(root if S.start_of(root) == start else -1, pgid, tab)
        for p, s in list(began.items()):
            if p in tab and S.start_of(p) == s:
                found |= L.tree(p, 0, tab)
        for p in found - set(began) - safe:
            began[p] = S.start_of(p)
        return [p for p in began if p in tab and tab[p][4][:1] != "Z" and S.start_of(p) == began[p]]

    def send(pids, sig):
        for p in pids:
            try:
                os.kill(p, sig)
            except OSError:
                pass
    end = time.monotonic() + grace
    while True:
        left = look()
        send([p for p in left if p not in told], signal.SIGTERM)
        told.update(left)
        if not left or time.monotonic() >= end:
            break
        time.sleep(0.1)
    for _ in range(20):                     # what forks while it is being ended is found by the next look
        if not left:
            break
        send(left, signal.SIGKILL)
        time.sleep(0.05)
        left = look()
        told.update(left)
    if pgid and pgid > 1 and pgid != os.getpgrp():
        try:                                # also when `ps` told nothing
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass
    return sorted(told)


class NotHeld(Exception):
    pass


class Leash(object):
    def __init__(self, mode="end"):
        """Before the command starts. Without a leash there is no command: an OSError here is the caller's refusal."""
        self.mode, (r, self.w) = mode, os.pipe()
        try:
            self.p = subprocess.Popen(["/bin/sh", "-c", SHELL, sys.executable, os.path.realpath(__file__)], stdin=r, stdout=subprocess.DEVNULL,
                                      start_new_session=True)
        finally:
            os.close(r)

    def hold(self, pid, pgid=0, until=0.0, floor=False):
        """`until`: the time limit on the steady clock (time.monotonic(), one for the whole machine), 0 = none. floor: also the memory floor."""
        import runkit_sched as S
        os.write(self.w, ("%s %d %d %s %.3f %d\n" % (self.mode, pid, pgid, S.start_of(pid) or 0, until, floor)).encode())

    def start(self, argv, until=0.0, floor=False, group=False, **kw):
        """Start the command and hold it. What goes wrong between the two (the shell of the leash is dead) ends the command: OSError `not held`."""
        p = subprocess.Popen(argv, start_new_session=group, **kw)
        try:
            self.hold(p.pid, p.pid if group else 0, until, floor)
        except BaseException as e:
            end_tree(p.pid, p.pid if group else 0, 1.0, p)
            p.wait()
            if isinstance(e, OSError):
                raise NotHeld("the leash of the command is gone (%s): the command was ended" % e)
            raise
        return p

    def done(self):
        if self.w is not None:
            try:
                os.write(self.w, b"done\n")
            except OSError:
                pass
            os.close(self.w)
            self.w = None
            self.p.wait()


def leash(argv):
    import runkit_mem as mem
    import runkit_sched as S
    mode, pid, pgid, start, until, floor = argv[0], int(argv[1]), int(argv[2]), int(argv[3]), float(argv[4]), argv[5] == "1"
    st, bad = mem.settings(), 0
    for p in S.tree(S.procs(), pid) if S.start_of(pid) == start else ():     # the watcher may have held it (--yield-to): nobody else lets it go on
        try:
            os.kill(p, signal.SIGCONT)
        except OSError:
            pass
    # a start of 0: the command was over before it could be asked, and only its group may be left
    same = lambda: start != 0 and S.start_of(pid) == start
    while mode == "watch" and same():
        if until and time.monotonic() >= until:
            break
        if floor:
            bad = bad + 1 if mem.runtime_low(mem.snapshot(gpu=False), st) else 0
            if bad >= 2:
                break
        time.sleep(st["poll_ms"] / 1000.0)
    else:
        if mode == "watch":
            return 0
    end_tree(pid, pgid, 2.0, start=start)
    try:                                    # after the deed: whoever read our words may be gone as well
        sys.stderr.write("runkit: the watcher of pid %d is gone; its command was ended\n" % pid)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] != ["leash"] or len(sys.argv) != 8:
        sys.exit("%s\nNot a command: runkit starts it." % __doc__)
    sys.exit(leash(sys.argv[2:]))
