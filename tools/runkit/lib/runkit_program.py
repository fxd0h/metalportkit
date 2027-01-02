"""The program of a run, which is often not the launcher: a shell that starts it can live on long after it died, and the stop then reads the
shell's exit code. It is followed by itself, and its end before it was asked is said with signal and time. Stdlib only.

Which process it is:
  1. the adapter's `app` (process names, pid files), when it names one;
  2. else the process of the launch that holds the log open for writing (lsof); shells and `tee` only when nothing else does, and of
     those left the ones whose parent is not among them (a helper of the program is not the program);
  3. else the launcher: it is then the program.
macOS gives the exit status of a process that is no child of ours by kqueue (same user). Elsewhere only that it ended is known."""
import os
import select
import signal
import subprocess
import time

import runkit_app as A
import runkit_left as L

WRAPPERS = ("sh", "bash", "zsh", "dash", "fish", "env", "tee", "script")
NOTE_EXITSTATUS = 0x04000000           # <sys/event.h>: the event's data is the wait status; not in the select module


def how_of(status):
    """Words for a wait status."""
    if status is None:
        return "how is not known here", None
    if os.WIFSIGNALED(status):
        return "by %s" % name_of(os.WTERMSIG(status)), os.WTERMSIG(status)
    return "exit code %d" % os.WEXITSTATUS(status), None


def name_of(n):
    try:
        return signal.Signals(n).name
    except ValueError:
        return "signal %d" % n


def writers(path):
    """The pids that hold `path` open for writing."""
    try:
        r = subprocess.run(["lsof", "-F", "pa", "--", path], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return []
    got, pid = [], None
    for line in r.stdout.splitlines():
        if line[:1] == "p":
            pid = int(line[1:])
        elif line[:1] == "a" and line[1:2] in ("w", "u") and pid not in got:
            got.append(pid)
    return got


def pick(holders, table):
    """Which of the log's writers are the program."""
    real = [p for p in holders if table[p]["name"].lstrip("-") not in WRAPPERS] or list(holders)
    return [p for p in real if table[p]["ppid"] not in real]


class Follow(object):
    def __init__(self, popen, exes, pid_files, since):
        self.p, self.exes, self.pid_files, self.since = popen, exes, pid_files, since
        self.found, self.ends, self.kq, self.next = {}, [], None, 0.0       # pid -> {pid, start, name, by}
        if hasattr(select, "kqueue"):
            self.kq = select.kqueue()

    def _add(self, pid, name, start, by):
        if pid in self.found:
            return
        self.found[pid] = {"pid": pid, "start": start, "name": name, "by": by, "done": False}
        if self.kq is not None:
            try:
                self.kq.control([select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT | NOTE_EXITSTATUS)], 0)
            except OSError:
                self.found[pid]["blind"] = True             # gone already, or not ours: look whether it lives

    def find(self, log_path):
        if self.found or time.time() < self.next:
            return
        self.next = time.time() + 0.5
        table = L.procs()
        if self.exes or self.pid_files:
            for pid, name, how in A.running(self.exes, self.pid_files):
                if pid in table:
                    self._add(pid, table[pid]["name"], table[pid]["start"], "the adapter's app")
        elif log_path and os.path.isfile(log_path):
            tree = {x["pid"] for x in L.tree(self.p.pid)} - {self.p.pid}
            holders = [x for x in writers(log_path) if x in tree and x in table]
            for pid in pick(holders, table):
                self._add(pid, table[pid]["name"], table[pid]["start"], "it holds the log")

    def _ended(self, pid, status):
        x = self.found[pid]
        if x["done"]:
            return
        x["done"] = True
        how, sig = how_of(status)
        self.ends.append({"pid": pid, "name": x["name"], "how": how, "signal": sig, "after_s": round(time.time() - self.since, 1), "at": time.strftime("%T")})

    def look(self):
        if self.kq is not None:
            for e in self.kq.control(None, 16, 0):
                if e.ident in self.found:
                    self._ended(e.ident, e.data)
        live = None
        for pid, x in self.found.items():
            if not x["done"] and (self.kq is None or x.get("blind")):
                live = L.procs() if live is None else live
                if pid not in live or live[pid]["start"] != x["start"]:
                    self._ended(pid, None)

    def end(self):
        """The end of the program, or None while it runs: the first of its processes that a signal ended, else the last one when none is left."""
        self.look()
        if not self.found:              # the launcher is the program
            rc = self.p.poll()
            if rc is None:
                return None
            sig = -rc if rc < 0 else None
            return {"pid": self.p.pid, "name": "the launcher", "how": "by %s" % name_of(sig) if sig else "exit code %d" % rc, "signal": sig,
                    "after_s": round(time.time() - self.since, 1), "at": time.strftime("%T")}
        bad = [e for e in self.ends if e["signal"]]
        if bad:
            return bad[0]
        return self.ends[-1] if self.ends and all(x["done"] for x in self.found.values()) else None

    def who(self):
        """'' when only the launcher is followed."""
        return ", ".join("%s (pid %d, %s)" % (x["name"], x["pid"], x["by"]) for x in self.found.values())

    def close(self):
        if self.kq is not None:
            self.kq.close()
            self.kq = None


def words(e):
    return "the program ended before it was asked to: %s, %s, %.1f s after the launch (at %s)" % (e["name"], e["how"], e["after_s"], e["at"])
