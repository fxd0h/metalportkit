"""What an experiment judges, and so what may run beside it (adapter key `judges`).

  time      its figures are times: nothing may start beside it, so it closes the queue while it holds the experiment lock
  picture   it compares pictures: other jobs change nothing in them
  memory    it compares memory: the same
The last two are booked in the queue by the memory they need, like any other job, and exclude only a second experiment (the lock of the adapter). They
give no verdict on speed. An adapter without the key is as before: the busy pattern of the queue decides.

A running experiment writes HOME/experiments/PID.json; one whose process is gone counts for nothing."""
import json
import os
import sys

import runkit_config as cfg
import runkit_sched as sched

WORDS = ("time", "picture", "memory")
TIMES = ("ns", "us", "ms", "s", "fps", "mhz", "mcycles")


def wrong(a):
    """'' or what is wrong with the key in adapter `a`."""
    j = a.get("judges")
    if j is None:
        return ""
    if j not in WORDS:
        return "judges is one of %s, got %r" % (", ".join(WORDS), j)
    if j == "picture" and not a.get("picture"):
        return "judges is picture and there is no key `picture` that says how to compare them"
    if j == "memory" and is_time(a):
        return "judges is memory and the metric is a time (%s). Fix: metric {\"field\": ..., \"unit\": \"MB\"}" % (a["metric"].get("field"))
    queue = cfg.heavy_lock()
    if j != "time" and (a.get("lock") or {}).get("path") and os.path.realpath(os.path.expanduser(a["lock"]["path"])) == os.path.realpath(queue):
        return "judges is %s and lock.path is the lock of the queue, which would stop every job. Fix: a lock of its own" % j
    return ""


def is_time(a):
    m = a.get("metric") or {}
    return m.get("by") == "cycles" or str(m.get("unit", "")).lower() in TIMES


def no_speed(a):
    """Must this experiment say nothing about speed? Others ran beside it."""
    return a.get("judges") in ("picture", "memory") and is_time(a)


def book(a, argv):
    """The command line that runs this experiment as a job of the queue, or None: it is in one, or closes the queue by itself."""
    if a.get("judges") not in ("picture", "memory") or os.environ.get("MPK_RUNKIT_JOB_ID"):
        return None
    need = ["--need-mb", str(int(a["need_mb"]))] if a.get("need_mb") else []
    me = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "bin")
    return [sys.executable, os.path.join(me, "runkit"), "run", "--class", "auto", "--kind", "experiment-%s" % (a.get("name") or "unnamed")] + need + [
        "--", sys.executable, os.path.join(me, "runkit-experiment")] + list(argv)


def folder():
    return os.path.join(cfg.home(), "experiments")


class Told(object):
    """with Told(adapter): the queue knows of this experiment."""

    def __init__(self, a):
        self.a, self.path = a, os.path.join(folder(), "%d.json" % os.getpid())

    def __enter__(self):
        if self.a.get("judges"):
            os.makedirs(folder(), exist_ok=True)
            with open(self.path + ".new", "w") as f:
                json.dump({"pid": os.getpid(), "start": sched.start_of(os.getpid()), "judges": self.a["judges"], "name": self.a.get("name") or ""}, f)
            os.replace(self.path + ".new", self.path)
        return self

    def __exit__(self, *a):
        try:
            os.unlink(self.path)
        except OSError:
            pass


def running():
    """[{pid, start, judges, name}] of the experiments that run now."""
    out = []
    try:
        names = os.listdir(folder())
    except OSError:
        return out
    for n in names:
        if n.endswith(".json"):
            try:
                with open(os.path.join(folder(), n)) as f:
                    r = json.load(f)
            except (OSError, ValueError):
                continue
            if sched.same_process(r.get("pid"), r.get("start")):
                out.append(r)
    return out


def closes(mine):
    """'' or which experiment closes the queue. mine: this process and those above it: a job inside the experiment does not wait for it."""
    for r in running():
        if r["judges"] == "time" and r["pid"] not in mine:
            return "an experiment that judges time runs (%s, pid %d)" % (r["name"] or "no name", r["pid"])
    return ""
