#!/usr/bin/env python3
"""Several supervisors decide at once, each from its own reading, some of them old: at most one job ends for one shortage, and never do all
stand still for ever (lib/runkit_jobs.py, Watch.stand and claim_end).

The supervisors of one play are Watch objects in this process, over real records in a folder of its own. The clock is a counter, the memory a sum, and the
order of the steps and the age of each reading come from a seed: how fast the machine is changes nothing. Each rule is also tried with a seeded fault."""
import os, random, shutil, subprocess, sys
HERE = os.path.dirname(os.path.realpath(__file__))
LIB = os.path.join(os.path.dirname(HERE), "lib")
WORK = os.path.join(os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(os.path.dirname(HERE), "scratch"), "room-%d" % os.getpid())
sys.path.insert(0, LIB)
os.environ.update(MPK_RUNKIT_HOME=os.path.join(WORK, "home"), MPK_HOME=WORK, MPK_RUNKIT_CONFIG=os.path.join(WORK, "none.toml"), MPK_RUNKIT_MEM_FAKE_FILE=os.path.join(WORK, "mem.txt"))
os.makedirs(WORK, exist_ok=True)
open(os.environ["MPK_RUNKIT_CONFIG"], "w").close()
MIB, GB = 1 << 20, 1024
passed = failed = 0


def ok(name, good, note=""):
    global passed, failed
    passed, failed = passed + bool(good), failed + (not good)
    print("%s room: %s%s" % ("ok  " if good else "FAIL", name, "" if good else "  -- %s" % (note,)), flush=True)


def module(faults=()):
    path = os.path.join(LIB, "runkit_jobs.py")
    s = open(path).read()
    for old, new in faults:
        assert s.count(old) == 1, "the fault does not match the code once: %r (%d)" % (old, s.count(old))
        s = s.replace(old, new)
    ns = {"__name__": "jobs_under_test", "__file__": path}
    exec(compile(s, path, "exec"), ns)
    return ns


class Play(object):
    """n jobs that grew over all that was known. used: MB of each, foreign: MB of other programs; readings: the past, newest last."""

    def __init__(self, faults, seed, n, used, room, again):
        self.J, self.r, self.tick, self.sleep = module(faults), random.Random(seed), 0.0, []
        shutil.rmtree(os.path.join(WORK, "home"), ignore_errors=True)
        self.J["now"] = lambda: 1.8e9 + self.tick
        self.room, self.used, self.phase, self.ended, self.most = room, {}, {}, [], 0
        self.w = {}
        me = os.getpid()
        for i in range(n):
            p = subprocess.Popen(["sleep", "3600"])
            self.sleep.append(p)
            jid = "j%d" % i
            rec = self.J["make_record"](dict(cmd=["sleep", "3600"], cls="cpu", kind=jid, id=jid, need_mb=used // 2, again=again and i % 2 == 0, idle_min=0))
            rec.update(waiter=me, waiter_start=self.J["sched"].start_of(me), pid=p.pid, pid_start=self.J["sched"].start_of(p.pid), state="running",
                       started_at=1.8e9 - 100 + i, admitted_at=1.8e9 - 100 + i, over={"reserved": used // 2, "peak": used},
                       reserve=dict(mem=int(used * 1.3) * MIB, worst=int(used * 1.3) * MIB, first=used // 2 * MIB, wired=0, cores=1, basis="declared", uses_gpu=False, expect_s=None))
            j = self.J["Job"](rec)
            j._save()
            self.used[jid], self.phase[jid] = used, 0
            self.w[jid] = self.J["Watch"](j, p.pid, 0, None, "")
        self.J["say"] = lambda *a: None
        table = self.J["sched"].procs()                 # no process begins or ends while the play goes on
        self.J["sched"].procs, self.procs = lambda: table, self.J["sched"].procs
        self.past = []
        self.read()

    def read(self):
        """What a reading gives now; the figures of the jobs are in the made-up memory file, always the newest."""
        with open(os.environ["MPK_RUNKIT_MEM_FAKE_FILE"], "w") as f:
            f.write("ncpu=15," + ",".join("use_%s=%d" % x for x in self.used.items()))
        snap = dict(memsize=64 * GB * MIB, wired=0, avail=(self.floor() + self.room - sum(self.used.values())) * MIB, clean=0, ready=9 * GB * MIB)
        self.past = (self.past + [snap])[-8:]
        return snap

    def floor(self):
        st = self.J["mem"].settings()
        return self.J["mem"].floor_bytes(64 * GB * MIB, st["rt_gb"], st["rt_pct"]) // MIB

    def step(self):
        """One thing happens: a supervisor looks (its reading can be old), or the end of a job goes on by one stage."""
        self.tick += 1
        jid = self.r.choice(sorted(self.w))
        w = self.w[jid]
        if self.phase[jid] == 0:
            old = self.r.choice(self.past)
            w.light = self.read                         # what is read under the lock is new
            w.stand(old, self.tick)
            if w.end_me:
                self.phase[jid] = 1
                self.ended.append(jid)
        elif self.phase[jid] == 1:                      # SIGTERM was sent, it still holds its memory; then the record says that it is over
            w.job.set(ending=None, room_at=self.J["now"](), state="queued", admitted_at=None, pid=None, pid_start=None, held_mem="", started_at=None)
            self.phase[jid] = 2
            self.back = self.tick + self.r.randint(5, 60)
        elif self.phase[jid] == 2 and self.tick >= self.back:                      # the memory comes back after the record
            self.used[jid], self.phase[jid] = 0, 3
        self.read()
        self.most = max(self.most, sum(p in (1, 2) for p in self.phase.values()))

    def on(self):
        return [j for j in self.w if self.phase[j] == 0]

    def going(self):
        return [j for j in self.on() if not self.w[j].hold]

    def close(self):
        self.J["sched"].procs = self.procs
        for p in self.sleep:
            p.kill()
            p.wait()


def plays(seeds, room, steps=300, again=True):
    """room: MB for all jobs. At the end somebody goes on, or one is left."""
    def f(faults):
        bad = []
        os.environ["MPK_RUNKIT_JOBS_GUARD_GAP_S"] = "120"       # steps of the counter: longer than memory takes to come back here
        for seed in range(seeds):
            p = Play(faults, seed, 3 + seed % 3, 6000, room(3 + seed % 3), again)
            try:
                for _ in range(steps):
                    p.step()
                if p.most > 1 or not p.going() or not p.ended or (again and int(p.ended[0][1:]) % 2):
                    bad.append((seed, "at once: %d" % p.most, "go on: %s" % p.going(), "ended: %s" % p.ended))
            finally:
                p.close()
        return not bad, bad[:4]
    return f


def lock_taken(faults):
    """Another supervisor holds the lock of this decision: nobody ends now, and the next look can."""
    import fcntl
    p = Play(faults, 1, 2, 6000, 12500, False)
    try:
        w = p.w["j1"]
        w.light = p.read
        fd = os.open(os.path.join(os.environ["MPK_RUNKIT_HOME"], "room.lock"), os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
        for _ in range(9):
            w.stand(p.read(), 0)
        first = w.end_me
        os.close(fd)
        w.stand(p.read(), 0)
        return not first and bool(w.end_me), (first, w.end_me)
    finally:
        p.close()


def one_blip(faults):
    """Another program takes much for one look and gives it back: no job ends."""
    p = Play(faults, 1, 2, 6000, 30000, False)
    try:
        w = p.w["j1"]
        w.light = p.read
        for k in range(12):
            snap = p.read()
            w.stand(dict(snap, avail=snap["avail"] - 17500 * MIB) if k % 3 == 0 else snap, 0)
        return not w.end_me and not w.hold, (w.end_me, w.hold)
    finally:
        p.close()


def slot_stays_open(faults):
    """The first timing job of a quiet slot has ended and the second has not started: the slot is open, a build does not come between them."""
    shutil.rmtree(os.path.join(WORK, "home"), ignore_errors=True)
    J, t, me = module(faults), 1.8e9, os.getpid()
    J["now"] = lambda: t
    start = J["sched"].start_of(me)
    J["classify"] = lambda r, reap=True: (r["state"], "")
    recs = [("one", "timing", dict(state="finished", asked_at=t - 60, started_at=t - 30, finished_at=t - 1)), ("two", "timing", dict(asked_at=t - 50)), ("build", "cpu", {})]
    for jid, cls, more in recs:
        r = J["make_record"](dict(cmd=["true"], cls=cls, kind=jid, id=jid, timeout=20))
        r.update(dict(queued_at=t - 60, heartbeat=t, waiter=me, waiter_start=start, short=True if cls == "timing" else None), **more)
        J["Job"](r)._save()
    what, why = J["Admission"](J["Job"](J["read_rec"]("build"))).quiet_slot()
    return what == "wait" and "is open" in why, (what, why)


SEEN = ('                if r["id"] != self.job["id"] and (now()', '                if False and (now()')
RULES = [
    ("a quiet slot stays open between two of its jobs", slot_stays_open, [("in live_recs() + [r for r in _done.values() if (r.get(\"finished_at\") or 0) > t - 6 * 3600]:", "in live_recs():")]),
    ("one shortage, several supervisors, old readings: one job ends at a time", plays(12, lambda n: 6000 * n + 500), [SEEN]),
    ("under the floor, where the memory guard has nothing to say: they do not all stand still for ever", plays(6, lambda n: 6000 * n - 700),
     [("if end == me and not self.why else 0", "if end == me and not self.why and free >= 0 else 0")]),
    ("nobody may run twice: still one at a time, and somebody goes on", plays(6, lambda n: 6000 * n + 500, again=False), [SEEN]),
    ("the last word is taken under a lock", lock_taken, [("                return \"\"                       # another one decides: look again", "                pass")]),
    ("one bad reading ends nothing", one_blip, [("END_LOOKS = 5 ", "END_LOOKS = 1 "), ("            if end != self.job[\"id\"]:\n                return \"\"\n", "")]),
]


def main():
    try:
        for name, f, faults in RULES:
            good, note = f(())
            ok(name, good, note)
            bad, _ = f(faults)
            ok("seeded fault caught: " + name, not bad, "passes with the fault")
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
    print("room tests: %d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
