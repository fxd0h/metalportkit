"""runkit job engine: the job registry, admission (exclusive lock / parallel slots), the run supervisor, `wait`.

One engine behind `runkit start`, `runkit wait`, `runkit jobs` and `runkit-heavy`. Python >= 3.9, standard library only.

A job is a JSON record in $MPK_RUNKIT_HOME/jobs/<id>.json, written atomically by ONE process, its supervisor:

  state    queued | running | finished | lost
  outcome  (when finished/lost) ok | void | failed | signal | cap | idle-killed | refused | gave-up | stopped | exec-failed | lost
  rc       the job's OWN exit status (null when it never ran or was killed); `exit` is what the wrapper returns
  reason   one sentence for every outcome that is not ok/failed: a kill is never silent
  waiter   pid of the supervisor while queued; pid / pgid of the job while running; heartbeat (unix s) every few seconds

`lost` is never written by the job itself: it is concluded by whoever reads the record and finds that the supervisor
process is gone (queued with a dead waiter, or running with a dead supervisor and no rc).

Admission. An exclusive job (default) takes the heavy lock exclusively, so it waits for every slot job to drain and for
a measured run to end. A slot job (`--slots N`) takes the same lock SHARED plus one of N tokens of its class, so up to N
run side by side (tokens in order of priority, then arrival) and none starts beside an exclusive job. A gate lock held by a waiting exclusive job keeps new slot
jobs out, so slot jobs cannot starve it. Slot jobs also wait for `min_free_mb` of available memory.

Admission by memory (runkit_sched.py). The classes `timing`, `gpu` and `cpu` have no slots: each job reserves what its
kind needed before (peak memory, wired memory, cores) and starts when the machine keeps its floors with every reservation
counted. The decision is taken under one lock, $MPK_RUNKIT_HOME/sched.lock, and the reservation is written in the job's
record before the lock is let go. `timing` runs alone. They hold the heavy lock too (timing exclusively, the others
shared), so jobs of the older classes and these respect each other. Every such job runs under the wired guard (exit 76).

Exit codes of the wrapper (a job's own status is in `rc`, never mixed up with these):
  job's own rc 0..123 | 75 gave up waiting | 78 refused by pre_hook | 124 wall cap | 71 killed as idle | 70 lost
  (wait only) | 76 stopped by the wired guard | 77 no room for it (or ended to make room and not allowed to run twice) | 79 void (a measured or
timing job while the GPU restarted) | 80 red by --health | 81 --health could not judge | 128+N died of signal N.
"""
import errno, fcntl, fnmatch, json, os, re, shlex, signal, stat, subprocess, sys, threading, time

_here = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, _here)
import runkit_config as cfg  # noqa: E402
import runkit_end
import runkit_gpurestart as gpurestart  # noqa: E402
import runkit_health as health  # noqa: E402
import runkit_judges as judges  # noqa: E402
import runkit_book as book  # noqa: E402
import runkit_mem as mem  # noqa: E402
import runkit_memwatch
import runkit_secrets as secrets  # noqa: E402
import runkit_gather
import runkit_sched as sched  # noqa: E402
import runkit_yield

EX_OK, EX_NEG, EX_USAGE, EX_INPUT = 0, 1, 2, 3
EX_LOST, EX_IDLE, EX_BUSY, EX_NOROOM, EX_REFUSED, EX_CAP = 70, 71, 75, 77, 78, 124
CLASS_CAPS = {"build": 0, "check": 1800, "test": 3600, "heavy": 3600, "timing": 1800}   # seconds; 0 = no cap
FINAL = ("finished", "lost")
END_LOOKS = 5       # so many looks in a row must name a job before it is ended to make room: one short growth of another program ends nothing


# ------------------------------------------------------------------ config and paths
def conf(section, key, default):
    v = cfg.get(section, key, None)
    if v is None or v == "":
        return default
    if isinstance(default, bool):
        return str(v).lower() in ("1", "true", "yes", "on")
    if isinstance(default, int) and not isinstance(default, bool):
        return int(float(v))
    if isinstance(default, float):
        return float(v)
    return cfg.expand(v)


def home():
    return cfg.home()


def jobs_dir():
    d = os.path.join(home(), "jobs")
    os.makedirs(d, exist_ok=True)
    return d


def rec_path(jid):
    return os.path.join(jobs_dir(), jid + ".json")


def lock_path():
    return cfg.heavy_lock()


def now():
    return time.time()


def new_id():
    return time.strftime("%Y%m%d-%H%M%S") + "-" + os.urandom(2).hex()


def say(prefix, msg):
    try:
        sys.stderr.write("%s%s\n" % (prefix, msg))
        sys.stderr.flush()
    except OSError:     # the caller went away (a closed connection): the job stays queued and runs
        fd = os.open(os.devnull, os.O_WRONLY)
        os.dup2(fd, sys.stderr.fileno())
        os.close(fd)


# ------------------------------------------------------------------ the record
def write_json(path, obj):
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w") as f:
        json.dump(obj, f, sort_keys=True)
    os.replace(tmp, path)


def read_rec(jid):
    try:
        with open(rec_path(jid)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


class Job(object):
    """The in-memory record of the job a process supervises; save() is the only writer (thread safe)."""

    def __init__(self, d, argv=None):
        self.d = d
        self.argv = list(argv or d.get("cmd") or [])     # what runs; d["cmd"] is what is written (no secret values)
        self.mu = threading.Lock()

    def __getitem__(self, k):
        return self.d.get(k)

    def set(self, **kw):
        with self.mu:
            self.d.update(kw)
            self._save()

    def _save(self):
        write_json(rec_path(self.d["id"]), self.d)

    def beat(self):
        with self.mu:
            self.d["heartbeat"] = now()
            self._save()


def health_opts(a):
    """The options of `--health`, checked now: a config that cannot be read must not be found out after the run."""
    if a.get("health_rec"):         # a relaunch: as recorded
        return a["health_rec"]
    if not a.get("health"):
        for k in ("log", "scene", "cond", "cond_file", "run_dir", "power", "path", "from_mark"):
            if a.get(k):
                sys.stderr.write("--%s belongs to --health FILE. Fix: add --health FILE\n" % k.replace("_", "-"))
                sys.exit(EX_USAGE)
        return None
    try:
        health.load(a["health"])
        conds = health.read_conds(a.get("cond") or [], a.get("cond_file") or [])
    except (health.BadConfig, OSError) as e:
        sys.stderr.write("--health: %s. Fix: see `runkit health -h`\n" % e)
        sys.exit(EX_USAGE)
    if health.load(a["health"])["rules"] and not (a.get("log") or a.get("out")):
        sys.stderr.write("--health FILE has log rules and there is no log. Fix: add --log FILE (what the program writes) or --out FILE\n")
        sys.exit(EX_USAGE)
    full = lambda p: os.path.abspath(p) if p else ""
    return {"config": full(a["health"]), "log": full(a.get("log") or a.get("out")), "scene": a.get("scene") or "", "conds": conds, "dir": full(a.get("run_dir")),
            "power": full(a.get("power")), "paths": [full(p) for p in a.get("path") or []], "from_mark": a.get("from_mark")}


def yield_specs(a):
    """--yield-to of the command line, else [jobs] yield_to; checked now, not when the program comes up."""
    v = [] if a.get("no_yield") else a.get("yield_to")
    if v is None:
        v = cfg.get("jobs", "yield_to", None) or []
        v = [v] if isinstance(v, str) else v
    try:
        for x in v:
            runkit_yield.parse(x)
    except ValueError as e:
        sys.stderr.write("--yield-to %s\n" % e)
        sys.exit(EX_USAGE)
    return list(v)


def never_still(a):
    """Why this job is never stopped in the middle to let another one reach its peak, or ''. Not the question of --yield-to."""
    if a.get("no_hold"):
        return "--no-hold"
    if any(os.path.basename(x) in runkit_yield.EXPERIMENT for x in a["cmd"][:3]):
        return "an experiment"
    if any(runkit_yield.is_experiment(p) for p in tree_up(os.getpid())):
        return "started by an experiment"
    return ""


def may_again(a, cls):
    """May the command run twice? Only its owner knows: it can push, send or delete. --again, or [jobs] again = ["KIND", "class:CLASS"]."""
    if a.get("again"):
        return True
    v = cfg.get("jobs", "again", None) or []
    kind = a.get("kind") or a.get("name") or sched.kind_of(a["cmd"])
    return any(fnmatch.fnmatchcase(kind, x) or x == "class:" + cls for x in ([v] if isinstance(v, str) else v))


def default_cap(cls):
    """The wall cap of a class when a job names none."""
    env = cfg.get("caps", cls, None)
    if env not in (None, ""):
        return int(float(env))
    return conf("heavy", "timeout", 3600) if cls == "heavy" else CLASS_CAPS.get(cls, conf("heavy", "timeout", 3600))


def make_record(a):
    """a: dict of parsed options -> a fresh queued record (not yet owned by any process)."""
    cls = a.get("cls") or ("check" if a.get("slots") else a.get("default_class") or "heavy")
    fit = cls in sched.CLASSES and not a.get("slots")
    if cls == "timing" and a.get("slots"):
        sys.stderr.write("--class timing runs alone: it cannot take --slots. Fix: leave --slots out\n")
        sys.exit(EX_USAGE)
    if cls == "measured" and a.get("slots"):
        sys.stderr.write("--class measured is exclusive: it cannot take --slots. Fix: leave --slots out\n")
        sys.exit(EX_USAGE)
    drain = a.get("drain_max")
    if drain is not None and (not 0 <= drain < float("inf") or not (cls == "timing" if fit else not a.get("slots"))):
        sys.stderr.write("--drain-max SECONDS (0 = no limit) is for a job that runs alone: --class measured or timing, or a job "
                         "without --slots of class heavy. Fix: leave it out\n")
        sys.exit(EX_USAGE)
    if drain is None and cls in ("timing", "measured"):
        drain = max(0.0, conf("jobs", "drain_max_s", 120.0)) or None      # a 0 of the command line stays 0: relaunch keeps it
    cap = a.get("timeout")
    if cap is None:
        cap = default_cap(cls)
    return {
        "id": a.get("id") or new_id(), "name": a.get("name") or "", "owner": a.get("owner") or owner_name(), "cmd": secrets.redact_argv(a["cmd"]), "cwd": os.getcwd(),
        "class": cls, "slots": a.get("slots") or 0, "exclusive": cls == "timing" if fit else not a.get("slots"), "cap_s": cap,
        "fit": fit, "kind": a.get("kind") or a.get("name") or sched.kind_of(a["cmd"]), "need_mb": a.get("need_mb"),
        "force_need": bool(a.get("force_need")), "need_wired_mb": a.get("need_wired_mb"), "need_cores": a.get("need_cores"), "admitted_at": None, "reserve": None, "use": None,
        "priority": a.get("priority") or 0, "relaunch_of": a.get("relaunch_of") or "",
        "cases_re": a.get("cases_re") or "",
        "idle_min": a["idle_min"] if a.get("idle_min") is not None else conf("jobs", "idle_min", 20.0),
        "kill_idle": bool(a.get("kill_idle")),
        "output_visible": None, "output_at": None, "min_free_mb": a.get("min_free_mb") if a.get("min_free_mb") is not None
        else conf("heavy", "min_free_mb", 1024 if a.get("slots") else 0),
        "wait_max": a.get("wait_max") if a.get("wait_max") is not None else conf("heavy", "wait_max", 7200),
        "out": a.get("out") or "", "kept": [], "result": a.get("result") or "", "state": "queued", "outcome": "", "reason": "",
        "rc": None, "sig": None, "exit": None, "queued_at": now(), "started_at": None, "finished_at": None,
        "heartbeat": now(), "waiter": None, "pid": None, "pgid": None, "ready": False, "waiting": "",
        "waiting_for": [], "expected_start": None, "fix": "",
        "asked_at": None, "closing": None, "short": None, "no_room": False, "drain_max": drain, "held_since": None, "asides": 0, "asking_since": None, "holds": None,   # asides: the next drain is 2^asides longer
        # --after-mark: until the mark is there the job asks for nothing; `aside` makes older copies pass it too
        "after_mark": [os.path.abspath(a["after_mark"][0]), a["after_mark"][1]] if a.get("after_mark") else None,
        "mark_wait": bool(a.get("after_mark") or a.get("after_jobs")),
        # --after ID: the jobs that must have ended (after_ok: ended well) before this one asks for the machine
        "after_jobs": a.get("after_jobs") or [], "after_ok": bool(a.get("after_ok")),
        "aside": {"since": now(), "ids": [], "after_limit": False} if a.get("after_mark") or a.get("after_jobs") else None,
        "idle": None, "idle_events": 0, "host_pid": os.getpid(),
        "health": health_opts(a), "yield_to": yield_specs(a), "yielding": "", "yielded_s": 0, "no_hold": never_still(a), "held_mem": "", "still_s": 0,
        "may_again": may_again(a, cls), "again": "", "ending": None, "room_at": None,     # again: why it was ended once and queued once more
    }


# ------------------------------------------------------------------ process helpers
def ps_rows():
    """-> list of (pid, ppid, state, cputime_s, command)."""
    out = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,state=,time=,command="], stdout=subprocess.PIPE,
                         universal_newlines=True).stdout
    rows = []
    for l in out.splitlines():
        f = l.split(None, 4)
        if len(f) < 4:
            continue
        try:
            rows.append((int(f[0]), int(f[1]), f[2], cpu_seconds(f[3]), f[4] if len(f) > 4 else ""))
        except ValueError:
            pass
    return rows


def cpu_seconds(s):
    """ps TIME: [[DD-]HH:]MM:SS[.ff] -> seconds."""
    d = 0
    if "-" in s:
        dd, s = s.split("-", 1)
        d = int(dd)
    parts = [float(x) for x in s.split(":")]
    t = 0.0
    for p in parts:
        t = t * 60 + p
    return t + d * 86400


def pid_alive(pid, need=None):
    """Alive and not a zombie. `need`: a substring the command line must contain (guards against pid reuse)."""
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError as e:
        if e.errno != errno.EPERM:
            return False
    r = subprocess.run(["ps", "-ww", "-o", "state=,command=", "-p", str(pid)], stdout=subprocess.PIPE,
                       universal_newlines=True).stdout.strip()
    if not r or r.startswith("Z"):
        return False
    return need is None or need in r


def tree_of(rows, root):
    kids = {}
    for p, pp, st, cpu, cmd in rows:
        kids.setdefault(pp, []).append(p)
    seen, todo = set([root]), [root]
    while todo:
        for k in kids.get(todo.pop(), []):
            if k not in seen:
                seen.add(k)
                todo.append(k)
    return seen


def tree_up(pid):
    """This process and all above it."""
    t, out = sched.procs(), set()
    while pid > 1 and pid not in out:
        out.add(pid)
        pid = t.get(pid, (0, ""))[0]
    return out


def group_gone(pgid):
    try:
        os.killpg(pgid, 0)
        return False
    except OSError as e:
        return e.errno == errno.ESRCH


def kill_group(pgid, proc, grace):
    """TERM the group and everything below it, wait up to `grace` s for them to end, then KILL whatever is left."""
    runkit_end.end_tree(pgid, pgid, grace, proc)
    if proc is not None:
        try:
            proc.wait(timeout=5)
        except Exception:
            pass


def free_mb():
    f = os.environ.get("MPK_RUNKIT_FREE_MB_FAKE_FILE")
    if f:
        try:
            return float(open(f).read().split()[0])
        except (OSError, ValueError, IndexError):
            pass
    v = os.environ.get("MPK_RUNKIT_FREE_MB_FAKE")
    if v:
        return float(v)
    s = mem.snapshot(gpu=False)
    a = s["avail"] + s["clean"]
    return a / 1048576.0 if a else float("inf")


# ------------------------------------------------------------------ admission
class Admission(object):
    """Holds the locks of one job. try_admit() is all-or-nothing per call, except that a waiting exclusive job keeps
    the gate lock between calls (so slot jobs cannot starve it)."""

    def __init__(self, job):
        self.job = job
        lk = lock_path()
        os.makedirs(os.path.dirname(lk) or ".", exist_ok=True)
        self.lock, self.gate = lk, lk + ".gate"
        self.slotdir = os.path.join(os.path.dirname(lk) or ".", "slots")
        self.fds = {}
        self.hold_file = conf("heavy", "hold_file", os.path.join(home(), "batch-hold"))
        self.busy_re = conf("heavy", "busy_pattern", "")
        self.busy_exe = [x for x in str(conf("heavy", "busy_exe", "") or "").split(",") if x]
        self.busy_at, self.busy_val = 0, ""
        self.pri_at, self.pri_val = 0, ""

    def _open(self, path):
        return os.open(path, os.O_RDWR | os.O_CREAT, 0o644)

    def _flock(self, name, path, how):
        fd = self.fds.get(name) or self._open(path)
        try:
            fcntl.flock(fd, how | fcntl.LOCK_NB)
        except OSError as e:
            if name not in self.fds:
                os.close(fd)
            if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                return False
            raise
        self.fds[name] = fd
        return True

    def _drop(self, name):
        fd = self.fds.pop(name, None)
        if fd is not None:
            os.close(fd)      # closing the descriptor releases its flock

    def release(self):
        for n in list(self.fds):
            self._drop(n)

    def measured_run(self):
        """Reason string while a measured run is active, else ''. The busy pattern is matched against the command
        lines of other processes, never our own, our ancestors or another runkit supervisor (a pattern that happens to
        occur in this job's own command line must not block it forever)."""
        t = time.time()
        if t - self.busy_at < max(1.0, float(conf("heavy", "poll", 10))) and self.busy_at:
            return self.busy_val
        self.busy_at, self.busy_val = t, ""
        try:
            hp = int(open(self.hold_file).read().split()[0])
            if pid_alive(hp) and hp not in tree_up(os.getpid()):        # a job started from inside the batch does not wait for it
                self.busy_val = "a measured batch holds %s (pid %d)" % (self.hold_file, hp)
        except (OSError, ValueError, IndexError):
            pass
        old = cfg.old_heavy_lock()
        if not self.busy_val and old and cfg.lock_held(old):
            self.busy_val = "an older runkit holds %s" % old
        if not self.busy_val and not self.job["no_hold"] == "started by an experiment":
            self.busy_val = judges.closes(tree_up(os.getpid()))
        if not self.busy_val and self.busy_exe:
            import runkit_app
            app = runkit_app.running(self.busy_exe)
            if app:
                self.busy_val = "a measured run is active (pid %d, %s)" % (app[0][0], app[0][2])
        if not self.busy_val and self.busy_re:
            rows = ps_rows()
            mine, p = set(), os.getpid()
            byp = dict((r[0], r[1]) for r in rows)
            while p and p not in mine:
                mine.add(p)
                p = byp.get(p, 0)
            rx = re.compile(self.busy_re)
            exempt = self.unmeasured_pids(rows)
            for pid, pp, st, cpu, cmd in rows:
                if pid in mine or pid in exempt or "runkit_jobs.py" in cmd or " _supervise " in cmd or "runkit-heavy" in cmd:
                    continue
                if rx.search(cmd):
                    self.busy_val = "a measured run is active (pid %d: %s)" % (pid, cmd[:60])
                    break
        return self.busy_val

    def unmeasured_pids(self, rows):
        """Pids of the process trees of running registered jobs whose class is not `measured`. Their command lines
        never count as a measured run, whatever they contain (a `check` job run with --bench is still a check)."""
        out = set()
        for r in live_recs():
            if r["id"] == self.job["id"] or r.get("state") != "running" or r.get("class") in ("measured", "timing"):
                continue
            if r.get("pid"):
                out |= tree_of(rows, r["pid"])
        for x in judges.running():              # its times are not judged: others may run beside its program
            if x["judges"] != "time":
                out |= tree_of(rows, x["pid"])
        return out

    def not_asking(self, r):
        """Is the queued job `r` held by its own memory gate, so that others need not wait behind it? The same test it
        applies to itself, made by whoever looks, so it counts again the moment the memory is there. After pass_s it
        does hold back new ones while jobs of its class still run: else small ones would keep the memory taken for ever."""
        if r.get("mark_wait"):
            return True
        need = r.get("min_free_mb")
        if not (r.get("slots") and need and free_mb() < need):
            return False
        if now() - r["queued_at"] < sched.settings()["pass_s"]:
            return True
        return not any(x.get("state") == "running" and x.get("slots") and x.get("class") == r.get("class")
                       and classify(x, reap=False)[0] == "running" for x in live_recs())

    def higher_priority_waiter(self):
        """'' or the id of a queued job with a strictly higher priority that contends for the same admission pool
        (an exclusive job contends with everything, slot jobs with exclusive jobs and slot jobs of their class)."""
        t = time.time()
        if self.pri_at and t - self.pri_at < 0.4:
            return self.pri_val
        self.pri_at, self.pri_val = t, ""
        j, mine = self.job, self.job["priority"] or 0
        for r in live_recs():
            if r["id"] == j["id"] or r.get("state") != "queued" or r.get("aside") or (r.get("priority") or 0) <= mine:
                continue
            if not (j["exclusive"] or r.get("exclusive") or r.get("class") == j["class"]):
                continue
            if r.get("holds") and j["slots"] and can_backfill(j, r):
                continue
            if (r.get("fit") and not r.get("exclusive") and not j["fit"]) or self.not_asking(r):
                continue            # it takes no lock of ours, or waits for its own memory
            if classify(r, reap=False)[0] == "queued":
                self.pri_val = r["id"]
                break
        return self.pri_val

    def queue_place(self, holder=None):
        """A slot job's place among the waiting jobs of its class -> (place from 1, how many, id of the one before it).
        Tokens go in order of priority, then arrival. A waiter that died or stopped beating does not count. A job started
        from inside a running job of the class does not queue: the ones before it may be waiting for that very job."""
        j, cls = self.job, self.job["class"]
        outer = read_rec(os.environ.get("MPK_RUNKIT_JOB_ID", "")) if os.environ.get("MPK_RUNKIT_JOB_ID") else None
        if outer and outer.get("state") == "running" and outer.get("class") == cls:
            return 1, 1, ""
        key = lambda r: (-(r.get("priority") or 0), r["queued_at"], r["id"])
        fresh = max(6 * float(conf("jobs", "heartbeat", 5.0)), 30)
        same = [r for r in live_recs() if r.get("state") == "queued" and r.get("class") == cls and r.get("slots")
                and r["id"] != j["id"] and now() - (r.get("heartbeat") or 0) < fresh and classify(r, reap=False)[0] == "queued"]
        ahead = sorted((r for r in same if key(r) < key(j.d) and not self.not_asking(r)
                        and not (holder and not can_backfill(r, holder))), key=key)     # those wait behind the holder
        return len(ahead) + 1, len(same) + 1, ahead[-1]["id"] if ahead else ""

    def _beaten(self):
        """The locks are taken: look once more, not from the cache. A job of higher priority queued a moment ago gets them."""
        self.pri_at = 0
        hp = self.higher_priority_waiter()
        if not hp:
            return ""
        for n in ("slot", "heavy", "gate"):
            self._drop(n)
        return "job %s has a higher priority and is queued" % hp

    def _sched_lock(self, limit_s=5.0):
        """The one lock of the memory decisions. Waits a little, never for ever: a stopped holder must not stop the queue."""
        path = os.path.join(home(), "sched.lock")
        fd, end = self._open(path), time.time() + limit_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.ftruncate(fd, 0)
                os.write(fd, b"%d\n" % os.getpid())
                return fd, ""
            except OSError:
                if time.time() > end:
                    pid = os.pread(fd, 32, 0).decode("ascii", "replace").strip()
                    os.close(fd)
                    return None, "the scheduler lock has been busy for %ds (holder pid %s)" % (limit_s, pid or "?")
            time.sleep(0.01)

    def _try_fit(self):
        """Admission by memory: decide under the lock, write the reservation, take the heavy lock in the right mode."""
        j = self.job
        why = self.measured_run()
        if why:
            if j["asking"]:
                j.set(asking=False)     # out of the plan: no cores are held for a job that a measured run holds back
            return why
        if not j["asking"]:
            j.set(asking=True)
        if j["drain_max"] and not j["held_since"]:
            j.set(held_since=now())
        fd, why = self._sched_lock()
        if fd is None:
            return why
        try:
            st = sched.settings()
            waiting, running, w = decision_state(st)
            why = sched.plan(waiting, running, w, st, now()).get(j["id"], "its record is not readable")
            timing = j["class"] == "timing"
            if why:
                # a timing job that waits closes the gate to jobs of the older classes; the plan holds back the others
                if timing and running and why.startswith("timing runs alone"):
                    j.d["gate"] = self._flock("gate", self.gate, fcntl.LOCK_EX)
                else:
                    self._drop("gate")
                    j.d["gate"] = False
                return why
            if not self._flock("gate", self.gate, fcntl.LOCK_EX if timing else fcntl.LOCK_SH):
                if timing or not any(r.get("gate") and r["id"] != j["id"] for r in live_fit()[0]):
                    q = sorted((r for r in live_recs() if r.get("state") == "queued" and r.get("exclusive") and
                                not r.get("aside") and r["id"] != j["id"]), key=lambda r: r["queued_at"])
                    return sched.Why("an exclusive job closes the queue%s" % (
                        ": %s (%s) since %s" % (q[0]["id"], what_is(q[0]), sched.at(q[0]["queued_at"])) if q else ""),
                        [q[0]["id"]] if q else [])
            if not self._flock("heavy", self.lock, fcntl.LOCK_EX if timing else fcntl.LOCK_SH):
                self._drop("gate")
                h = [r for r in live_recs() if r.get("state") == "running" and r["id"] != j["id"] and
                     (timing or r.get("exclusive"))]
                return sched.Why("the heavy lock is held by %s" % (", ".join("%s (class %s, %s) since %s" % (
                    r["id"], r.get("class"), what_is(r), sched.at(r["started_at"])) for r in h[:3]) or "a process outside the registry"), [r["id"] for r in h])
            self._drop("gate")
            me = [sched.shrink_guess(q, w, st) for q in waiting if q["id"] == j["id"]][0]
            j.set(admitted_at=now(), gate=False, reserve=dict((k, me[k]) for k in (
                "mem", "wired", "cores", "cores_all", "basis", "uses_gpu", "expect_s")), )
            j.d["reserve"].update(first=me["mem"], first_wired=me["wired"], worst=me["mem"])
            j.set(reserve=j.d["reserve"])
            return ""
        finally:
            os.close(fd)

    def drain_group(self):
        """The waiting jobs with --drain-max that are asking now, this one included, the first in line first. They share
        one drain: the first one closes the queue, and the others run right after it."""
        j, fresh = self.job, max(6 * float(conf("jobs", "heartbeat", 5.0)), 30)
        others = [r for r in live_recs() if r["id"] != j["id"] and r.get("state") == "queued" and r.get("exclusive")
                  and r.get("drain_max") and not r.get("mark_wait") and now() - (r.get("heartbeat") or 0) < fresh
                  and not (r.get("min_free_mb") and free_mb() < r["min_free_mb"]) and classify(r, reap=False)[0] == "queued"]
        return sorted(others + [j.d], key=lambda r: (-(r.get("priority") or 0), r["queued_at"], r["id"]))

    def quiet_slot(self):
        """(what, why) of runkit_gather for this job. A short timing job writes down once when it asked."""
        if not float(conf("jobs", "gather_s", 240.0)):
            return "", ""
        j, t = self.job, now()
        if is_short(j.d) and not j["asked_at"]:
            j.set(asked_at=t)
        s, others = slot_now(t, j.d)
        what, text, ids, start = runkit_gather.decide(j.d, known_s(j.d), s, others, t, patience_s(), sched.at)
        if what == "go" and others and not s["begun"] and not j["closing"]:
            j.set(closing=t)
        return what, sched.Why(text, ids, start) if text else ""

    def _give_up_place(self):
        self._drop("gate")
        if self.job["fit"]:
            self.job.set(asking=False, gate=False)      # out of the plan: it holds nobody back

    def stand_aside(self):
        """--drain-max: -> '' when this job may take (or keep) its place and close the queue, else why it stands aside.
        It does not close the queue while a running job may go on for longer than its limit; every drain it gives up, and
        every time the jobs it waited for are replaced by new long ones, doubles the limit. Standing aside is not for ever:
        after patience_s() it holds the queue until the running jobs end, and only jobs that end before them still start."""
        j, t = self.job, now()
        held = [r for r in live_recs() if r.get("state") == "running" and r["id"] != j["id"] and r.get("started_at")
                and not r.get("inside") and still_runs(r)]
        group = self.drain_group()
        lead = group[0]
        a = j["aside"]
        if a and a.get("shared") and lead["id"] == j["id"]:
            j.set(aside=None)
            a = None
        alone = any(r.get("exclusive") for r in held)   # one that runs alone runs now: standing aside lets nobody start
        if lead["id"] != j["id"]:
            theirs = None if alone else lead.get("aside")
            mine = dict(since=t, ids=[], after_limit=False, limit=theirs.get("limit"), shared=lead["id"]) if theirs else None
            if bool(mine) != bool(a) or j["held_since"]:
                j.set(aside=mine, held_since=None)
            self._give_up_place()
            return sched.Why("shares the drain of job %s, which %s" % (
                lead["id"], "stands aside; others may start" if theirs else "is first in line"), [lead["id"]])
        if alone:
            if a or j["held_since"]:
                j.set(aside=None, held_since=None)
            return ""
        if not j["asking_since"]:
            j.set(asking_since=t)
        since = min(r.get("asking_since") or t for r in group)
        if patience_s() and t - since >= patience_s():
            if not j["holds"]:
                rest = dict((r["id"], drain_rest(r, t)) for r in held)
                j.set(holds=dict(since=t, waited=round(t - since), ids=sorted(rest),
                                 until=t + max([v for v in rest.values() if v is not None] or [0])), aside=None,
                      held_since=None)
            return ""
        n = max(r.get("asides") or 0 for r in group)
        if n != j["asides"]:
            j.set(asides=n)
        limit = a["limit"] if a else j["drain_max"] * 2 ** min(n, 20)
        left = dict((r["id"], drain_rest(r, t)) for r in held)
        long_ones = sorted((i for i in left if left[i] is not None and left[i] > limit), key=lambda i: -left[i])
        if long_ones and a and not a.get("after_limit") and not set(a["ids"]) & set(left):
            # what it waited for has ended and new long jobs took the slots: the next limit is twice as long
            n += 1
            limit = j["drain_max"] * 2 ** min(n, 20)
            long_ones = [i for i in long_ones if left[i] > limit]
            a = dict(a, since=t, ids=long_ones, limit=limit) if long_ones else None
            j.set(aside=a, asides=n)
        if not long_ones:
            if a and a.get("after_limit") and (set(a["ids"]) & set(left) or (not a["ids"] and t - a["since"] < limit)):
                self._give_up_place()
                return sched.Why("stands aside (--drain-max %gs passed): tries again when %s ended; others may start" % (
                    limit, ", ".join(a["ids"]) + " has" if a["ids"] else "as long again has"), a["ids"])
            if not (j["held_since"] and t - j["held_since"] >= limit):
                if a:
                    j.set(aside=None)
                return ""
            ids, why = sorted(left), "stands aside (--drain-max %gs passed without the machine being free); others may start" % limit
        else:
            ids = long_ones
            why = "waits for %s, which may run %d s more (over --drain-max %gs): does not hold the queue" % (
                ids[0], left[ids[0]], limit)
        if not a:
            j.set(aside=dict(since=t, ids=ids, after_limit=not long_ones, limit=limit), held_since=None,
                  asides=n if long_ones else n + 1)      # only a drain that was given up counts
        self._give_up_place()
        return sched.Why(why, ids)

    def try_admit(self):
        """-> '' when admitted (locks held), else why it has to wait."""
        j = self.job
        why = runkit_memwatch.hold()
        if why:
            self._drop("gate")      # held back for memory: do not keep others behind a gate this job cannot pass
            return why
        what, why = self.quiet_slot()
        if what == "wait":
            if is_short(j.d) or j["aside"] or j["held_since"]:
                if j["aside"] or j["held_since"]:
                    j.set(aside=None, held_since=None)
            self._give_up_place()
            return why
        if j["drain_max"] and what != "go":
            why = self.stand_aside()
            if why:
                return why
        if j["fit"]:
            why = self._try_fit()
            if what == "go":        # held back by the memory of other programs: then its slot must not hold back everybody else
                stuck = bool(why) and not str(why).startswith(("timing ", "the heavy lock", "the scheduler lock", "an exclusive job"))
                if stuck != bool(j["no_room"]):
                    j.set(no_room=stuck)
            return why
        hp = self.higher_priority_waiter()
        if hp:
            self._drop("gate")      # a waiting exclusive job holds the gate: let the higher-priority job take it
            return "job %s has a higher priority and is queued" % hp
        why = self.measured_run()
        if why:
            return why
        if j["exclusive"]:
            if not self._flock("gate", self.gate, fcntl.LOCK_EX):
                return "another exclusive job is queued ahead of this one"
            if j["drain_max"] and not j["held_since"]:
                j.set(held_since=now())
            if not self._flock("heavy", self.lock, fcntl.LOCK_EX):
                h = j["holds"]
                if h:
                    return ("holds the queue until the running jobs end (it stood aside for %d s, over the patience of "
                            "%g s); only jobs that end before them still start" % (h["waited"], patience_s()))
                return "the heavy lock is busy (slot jobs draining or another exclusive job running)"
            why = self._beaten()
            self._drop("gate")
            return why
        need = j["min_free_mb"]
        if need and free_mb() < need:
            return "free RAM below the gate (%d MB needed)" % need
        holder = None
        if not self._flock("gate", self.gate, fcntl.LOCK_SH):
            holder = holder_of_queue()
            if not (holder and can_backfill(j, holder)):
                return "an exclusive job is waiting for the slots to drain"
        if not self._flock("heavy", self.lock, fcntl.LOCK_SH):
            self._drop("gate")
            return "an exclusive job is running"
        self._drop("gate")
        os.makedirs(self.slotdir, exist_ok=True)
        cls = re.sub(r"[^A-Za-z0-9_.-]", "_", j["class"])
        place, queued, before = self.queue_place(holder)
        if place == 1:
            for i in range(j["slots"]):
                if self._flock("slot", os.path.join(self.slotdir, "%s.%d" % (cls, i)), fcntl.LOCK_EX):
                    j.d["slot"] = i
                    return self._beaten()
        self._drop("heavy")
        return "all %d slots of class %s are in use%s: place %d of %d in the queue%s" % (
            j["slots"], j["class"], "" if place == 1 else " or due to earlier jobs", place, queued,
            ", behind job %s" % before if before else "")


# ------------------------------------------------------------------ admission by memory: what the plan is made from
def live_fit():
    """-> (waiting records, holding records) of the jobs admitted by memory. Read from the processes, not from the state:
    a job whose supervisor died holds its reservation only while its own process still runs."""
    waiting, holding = [], []
    for r in live_recs():
        if not r.get("fit") or r.get("state") == "finished":
            continue
        up = r.get("state") != "lost" and sched.same_process(r.get("waiter"), r.get("waiter_start"))
        if r.get("admitted_at"):
            if up or sched.same_process(r.get("pid"), r.get("pid_start")):
                holding.append(r)
        elif up and r.get("asking") and now() - (r.get("heartbeat") or 0) < max(6 * float(conf("jobs", "heartbeat", 5.0)), 30):
            waiting.append(r)
    return waiting, holding


def as_running(r, table):
    """The plan's view of an admitted job, with the memory its tree holds now."""
    v, u, t = r["reserve"], r.get("use") or {}, now()
    tr = sched.tree(table, r["pid"]) if r.get("pid") else set()
    led = sched.same_process(r.get("waiter"), r.get("waiter_start"))
    if not led:
        let_go(r)
    fk = mem._fake().get("use_" + re.sub(r"\W", "_", r["kind"]))
    real = sum(u["mem"] for u in (sched.usage(p) for p in tr) if u) if fk is None else fk * mem.MIB
    # taken back: seen here from its use, before its own supervisor has written it
    regrown = bool(v.get("regrown") or v.get("back") and real > v["back"])
    if regrown:
        claim = book.claim_again(v.get("first", v["mem"]), real, sched.settings())
        v = dict(v, mem=claim, worst=claim, wired=v.get("first_wired", v["wired"]))
    return dict(v, regrown=regrown, id=r["id"], kind=r["kind"], cls=r["class"], prio=r.get("priority") or 0, queued_at=r["queued_at"],
                started=r.get("started_at") or r["admitted_at"], real=real, tree=tr,
                worst=v.get("worst", v["mem"]), held=led and bool(r.get("held_mem")), may_hold=led and may_hold(r), may_end=led and may_end(r),
                may_again=bool(r.get("may_again")) and not r.get("again"), quiet_s=max(0.0, t - u.get("busy_at", t)),
                over=bool(r.get("over")), age=max(0.0, t - (r.get("started_at") or t) - (r.get("still_s") or 0)), curves=[] if regrown else curves_of(r["kind"]))


def too_big(job):
    """Why this machine can never run this job, or None."""
    snap = mem.snapshot()
    st = sched.settings()
    v = sched.needs(job["class"], sched.profile(job["kind"], sched.machine(snap)), snap["memsize"], sched.ncpu(), job["need_mb"],
                    job["need_wired_mb"], job["need_cores"], st, job["force_need"])
    return sched.too_big(v, snap["memsize"], snap["gpu_limit"], st)


def may_hold(r):
    """May this job stand still while an older one reaches its peak? Not one whose times count, an experiment, or one that said --no-hold."""
    return r.get("class") not in ("timing", "measured") and not r.get("no_hold")


def may_end(r):
    """May it be ended to make room? What must not stand still must not be cut off either, unless its owner said that it may run again."""
    return may_hold(r) or bool(r.get("may_again")) and r.get("class") not in ("timing", "measured")


def let_go(r):
    """A job that stood still when its supervisor died goes on: nobody else would ever tell it to. Its leash does the same; this is for when
    that one is gone as well. Whoever looks at the queue does it."""
    if (r.get("held_mem") or r.get("yielding")) and sched.same_process(r.get("pid"), r.get("pid_start")):
        for p in sched.tree(sched.procs(), r["pid"]):
            runkit_yield.send(p, signal.SIGCONT)


_curves = {}


def booked_peak(prof):
    """MB: the peak a kind is booked for (need_mb; a profile of before has only its highest)."""
    return (prof or {}).get("need_mb") or (prof or {}).get("peak_mb") or 0


def curves_of(kind):
    """The recorded curves of a kind; the file is read again when it changed."""
    p = sched.profile_path(kind, sched.machine())
    try:
        s = os.stat(p)
    except OSError:
        return []
    if _curves.get(p, (None,))[0] != (s.st_mtime_ns, s.st_size):
        _curves[p] = ((s.st_mtime_ns, s.st_size), book.curves(sched.profile(kind, sched.machine())))
    return _curves[p][1]


def decision_state(st, note_base=True):
    """-> (waiting, running, world) for sched.plan(). note_base: with no job running, note what the others use."""
    waiting, holding = live_fit()
    table = sched.procs()
    running = [as_running(r, table) for r in holding]
    snap = dict(mem.snapshot(), ncpu=sched.ncpu())
    ours = set().union(*[r["tree"] for r in running]) if running else set()
    fk = mem._fake()
    foreign = fk["foreign_mb"] * mem.MIB if "foreign_mb" in fk else sched.foreign_bytes(table, ours)
    bp, base = os.path.join(home(), "sched-base.json"), None
    if running:
        try:
            with open(bp) as f:
                base = json.load(f)
        except (OSError, ValueError):
            pass
    elif note_base:
        write_json(bp, dict(wired=snap["wired"], gpu=snap["gpu_inuse"], foreign=foreign, at=now()))
    mach = sched.machine(snap)
    gather = float(conf("jobs", "gather_s", 240.0)) > 0
    todo = [dict(sched.needs(r["class"], sched.profile(r["kind"], mach), snap["memsize"], snap["ncpu"], r.get("need_mb"),
                             r.get("need_wired_mb"), r.get("need_cores"), st, r.get("force_need")), curves=curves_of(r["kind"]), again=bool(r.get("again")), gathered=gather and is_short(r),
                 id=r["id"], kind=r["kind"], cls=r["class"], prio=r.get("priority") or 0, queued_at=r["queued_at"])
            for r in waiting]
    return todo, running, sched.world(snap, running, base, foreign)


def seconds_left(r, t):
    """How long a running job is expected to go on: from its reservation, else from the profile of its kind (the earlier
    runs of the same command). None = no history. A job past its expected time counts as about to end; --drain-max bounds that."""
    e = (r.get("reserve") or {}).get("expect_s")
    if e is None:
        p = sched.profile(r.get("kind") or sched.kind_of(r.get("cmd") or []), sched.machine()) or {}
        e = p["seconds"] * 1.2 + 2 if p.get("n") and p.get("seconds") is not None else None
    return None if e is None else max(0.0, r["started_at"] + e - t)


def slot_now(t, me=None):
    """(the slot of short timing jobs that counts now or None, [(running job, seconds left at most)]). me: the record of the job that asks."""
    recs, waiting, others, more = [], set(), [], False
    fresh = max(6 * float(conf("jobs", "heartbeat", 5.0)), 30)
    for r in live_recs() + [r for r in _done.values() if (r.get("finished_at") or 0) > t - 6 * 3600]:     # a slot is told by its ended jobs too
        mine = bool(me) and r["id"] == me["id"]
        r = me if mine else r
        if r["state"] == "running" and r.get("started_at") and not r.get("inside") and still_runs(r):
            others.append((r, drain_rest(r, t)))
        if r["state"] == "queued" and not mine and (r.get("mark_wait") or t - (r.get("heartbeat") or 0) > fresh or classify(r, reap=False)[0] != "queued"):
            continue                    # its waiter is gone, or it asks for nothing yet: it holds nobody
        if t - r["queued_at"] > 6 * 3600 or not runkit_gather.known(r) or not is_short(r) or r.get("mark_wait"):
            more = more or r["state"] == "queued"
            continue
        if r["state"] == "queued" or r.get("started_at"):
            recs.append(dict(r, expect_s=known_s(r)) if r["state"] == "queued" else r)
            if r["state"] == "queued":
                waiting.add(r["id"])
    return runkit_gather.slot(recs, waiting, others, t, float(conf("jobs", "gather_s", 240.0)), float(conf("jobs", "slot_every_s", 1200.0)), patience_s(),
                              float(conf("jobs", "slot_worth_s", 60.0)), more), others


def slot_line():
    if not float(conf("jobs", "gather_s", 240.0)):
        return ""
    s, _ = slot_now(now())
    return runkit_gather.line(s, now(), patience_s(), sched.at) if s else ""


def drain_rest(r, t):
    """How long a running job may go on, for --drain-max: what its earlier runs say, and once there is none or it is past
    that, its wall cap. None only when there is no history and no cap."""
    left = seconds_left(r, t)
    if not left and r.get("cap_s"):
        return max(0.0, r["started_at"] + r["cap_s"] - t)
    return left


def patience_s():
    """How long a job with --drain-max stands aside before it holds the queue whatever still runs. 0 = never."""
    return float(conf("jobs", "drain_patience_s", 1200.0))


def still_runs(r):
    """A record can say `running` for a job whose supervisor was killed: nobody waits for that one, unless it was admitted
    by memory and its own process lives on (then it still holds its reservation, see live_fit)."""
    return classify(r, reap=False)[0] == "running" or bool(r.get("fit") and sched.same_process(r.get("pid"), r.get("pid_start")))


def over_usual(r, t):
    """The longest of the last complete runs of this kind of job (s), when this run is well past it; else None."""
    p = sched.profile(r.get("kind") or sched.kind_of(r.get("cmd") or []), sched.machine()) or {}
    s = p.get("seconds")
    return s if p.get("n") and s is not None and t - r["started_at"] > s * 1.2 + 2 else None


def over_text(s):
    return "" if s is None else ", LONGER THAN USUAL (at most %s in its last runs)" % mins(s)


def aside_s():
    """How long a job that stands aside does not count as one that waits behind another, for the queue report."""
    return patience_s() or 1200.0


def can_backfill(job, holder):
    """May the queued slot job `job` start although `holder` holds the queue? Only when it ends before the longest job
    that `holder` waits for: by its earlier runs, else by its wall cap, and only while one of those jobs still runs."""
    h = holder.get("holds")
    if not h or not any((read_rec(i) or {}).get("state") == "running" for i in h["ids"]):
        return False
    p = sched.profile(job["kind"], sched.machine()) or {}
    need = p["seconds"] * 1.2 + 2 if p.get("n") and p.get("seconds") is not None else None
    if job["cap_s"]:
        need = min(need, job["cap_s"]) if need is not None else job["cap_s"]
    return need is not None and now() + need <= h["until"]


def holder_of_queue():
    """The record of the waiting job that holds the queue after its patience ran out, or None."""
    fresh = max(6 * float(conf("jobs", "heartbeat", 5.0)), 30)
    return next((r for r in live_recs() if r.get("holds") and r.get("state") == "queued"
                 and now() - (r.get("heartbeat") or 0) < fresh and classify(r, reap=False)[0] == "queued"), None)


def looked(job):
    """MPK_RUNKIT_LOOKS: one mark in jobs/ID.looks for every look the job's supervisor finishes, whether it still waits or runs. A test
    that says "nothing happened" waits for marks made after its event, not for a time: see test/looks.sh."""
    if os.environ.get("MPK_RUNKIT_LOOKS"):
        with open(rec_path(job["id"])[:-len(".json")] + ".looks", "a") as f:
            f.write(".")


def outer_job():
    """The registered job this command runs inside (its process is one of our ancestors), or None. Such a command must not
    queue: the job around it would wait for itself."""
    r = read_rec(os.environ.get("MPK_RUNKIT_JOB_ID", "")) if os.environ.get("MPK_RUNKIT_JOB_ID") else None
    if not r or r.get("state") != "running" or not r.get("pid"):
        return None
    table, p = sched.procs(), os.getpid()
    while p in table and p > 1:
        if p == r["pid"]:
            return r
        p = table[p][0]
    return None


# ------------------------------------------------------------------ the queue report (reported, never killed)
# A job that holds the lock or a slot longer than hold_min while others have waited wait_min behind it. CPU use is not
# the question (the idle watchdog counts it as activity): one thread at full speed holds a slot just as well. The limits
# are the reader's ([jobs] in the config), so they apply to jobs that are already running.
def limits():
    """(hold_s, wait_s, again_s, every_s). hold_min 0 turns the report off."""
    return (float(conf("jobs", "hold_min", 6.0)) * 60.0, float(conf("jobs", "wait_min", 2.0)) * 60.0,
            float(conf("jobs", "again_min", 15.0)) * 60.0, max(0.1, float(conf("jobs", "watch_every", 60.0))))


def after_why(job):
    """--after ID / --after-ok ID -> '' once those jobs have ended, else what the job waits for; with .never when --after-ok can no longer hold."""
    for i in job["after_jobs"]:
        r = read_rec(i)
        st = classify(r, reap=False)[0] if r else "gone"
        if st in ("queued", "running"):
            return "for job %s (%s) to end; it is %s" % (i, what_is(r), st)
        r = read_rec(i) or r                               # it may have ended between the two reads
        if job["after_ok"] and not (r and r.get("outcome") == "ok"):
            w = Never("it was to start after job %s had ended well, and that one %s" % (i, "is not in the registry any more" if not r else "is lost" if st == "lost" else
                      "ended with outcome %s%s" % (r.get("outcome"), " (%s)" % r["reason"][:120] if r.get("reason") else "")))
            w.fix = "mend that job and start both again, or use --after to start whatever its end was"
            return w
    return ""


class Never(str):
    """A reason to wait that will never go away: the job is refused."""
    never, fix, ids, start = True, "", [], None


def mark_why(mark, seen):
    """--after-mark FILE:PREFIX -> '' once a line of FILE starts with PREFIX, else what the job waits for. `seen` is the
    caller's memory: the file is read again only when its size or time changed."""
    path, prefix = mark
    try:
        st = os.stat(path)
        at = (st.st_size, st.st_mtime_ns)
        if seen.get("at") != at:
            with open(path, errors="replace") as f:
                seen["hit"] = any(line.startswith(prefix) for line in f)
            seen["at"] = at
        if seen["hit"]:
            return ""
        state = ""
    except OSError:
        state = " (the file is not there yet)"
    return "for a line starting with '%s' in %s%s" % (prefix, path, state)


def what_is(r):
    # paths cut to their last part: the script that matters is often behind two wrappers
    return r.get("name") or " ".join(shlex.quote(os.path.basename(c.rstrip("/")) if c.startswith("/") else c)
                                     for c in r.get("cmd") or [])[:90]


def owner_name():
    """Who starts and may cancel a job: a name the caller chose, "" = none."""
    return " ".join(cfg.env("MPK_RUNKIT_OWNER", "").split())


def cancelled_by(jid):
    """What `runkit cancel` wrote about itself before it asked the supervisor to stop, or ""."""
    try:
        with open(os.path.join(jobs_dir(), jid + ".cancel")) as f:
            return f.read().strip()
    except OSError:
        return ""


def timing_report(records, t, wait_s=120.0, least=3):
    """Jobs that run alone (timing, measured) and keep `least` or more others waiting for wait_s, or None. Pure."""
    alone = [(r, st) for r, st in records if r.get("class") in ("timing", "measured") and st in ("running", "queued")]
    front = [r for r, st in alone if st == "running" or not r.get("aside") and not r.get("mark_wait")]
    others = [r for r, st in records if st == "queued" and r.get("class") not in ("timing", "measured") and not r.get("mark_wait") and t - r["queued_at"] >= wait_s]
    ids = {r["id"] for r in front}
    others = [r for r in others if not r.get("waiting_for") or ids & set(r["waiting_for"])]     # one that waits for memory only is not kept by them
    if len(others) < least or not (any(st == "running" for _, st in alone) or any(r.get("held_since") for r in front)):
        return None
    return {"timing": [{"id": r["id"], "what": what_is(r), "owner": r.get("owner") or "", "cwd": r["cwd"], "state": "running" if r.get("started_at") else "queued",
                        "for_s": t - (r.get("started_at") or r["queued_at"]), "left_s": seconds_left(r, t) if r.get("started_at") else None} for r in front],
            "waiting": [r["id"] for r in others], "longest_wait_s": max(t - r["queued_at"] for r in others)}


def timing_line(x):
    return "TIMING %d job(s) that run alone keep %d others waiting, the longest %s: %s. Choice: let them end, or their owner withdraws one: runkit cancel ID" % (
        len(x["timing"]), len(x["waiting"]), mins(x["longest_wait_s"]), "; ".join("%s (%s) of %s, %s %s%s" % (
            r["id"], r["what"], r["owner"] or r["cwd"], r["state"], mins(r["for_s"]), "" if r["left_s"] is None else ", about %s left" % mins(r["left_s"])) for r in x["timing"][:6]))


def known_s(r):
    """How long a job will run at most, as far as it is known: its earlier runs, bounded by its cap; without earlier runs its cap when somebody gave
    it one (the default cap of a class says nothing). None = not known."""
    p = sched.profile(r.get("kind") or sched.kind_of(r.get("cmd") or []), sched.machine()) or {}
    cap = r.get("cap_s") or None
    if p.get("n") and p.get("seconds") is not None:
        return min(p["seconds"] * 1.2 + 2, cap or float("inf"))
    return cap if cap and cap != default_cap(r["class"]) else None


def known_left(r, t):
    e = known_s(r)
    return None if e is None else max(0.0, r["started_at"] + e - t)


def is_short(r):
    """A timing job that belongs into a quiet slot (runkit_gather): known to run for at most [jobs] short_s seconds. What was found out stays: a job
    must not leave its slot because its kind got a new longest run meanwhile."""
    if r.get("class") != "timing" or not r.get("fit"):
        return False
    if r.get("short") is None:
        e = known_s(r)
        r["short"] = e is not None and e <= float(conf("jobs", "short_s", 180.0))
    return r["short"]


def queue_report(records, t, hold_s, wait_s, aside=1200.0):
    """records: [(record, state)] with the state `classify` gives. -> one dict per job that has held for hold_s while at
    least one job behind it has waited for wait_s. A job that stands aside (--drain-max) closes no queue, and waits by its
    own rule: it counts as waiting only after `aside` seconds. Pure: nothing is read, written or signalled."""
    if not hold_s:
        return []
    queued = [r for r, st in records if st == "queued" and not r.get("mark_wait")]   # those wait for a file, not for h
    exclusive = sorted((r for r in queued if r.get("exclusive") and not r.get("aside")), key=lambda r: r["queued_at"])
    out = []
    for h, st in records:
        if st != "running" or not h.get("started_at") or t - h["started_at"] < hold_s:
            continue
        # behind this job: everything when it or a queued job is exclusive (a queued exclusive job closes the gate to
        # every job that comes after it), else the jobs of its class
        behind = [q for q in queued if exclusive or h.get("exclusive") or q.get("exclusive") or q.get("class") == h.get("class")
                  or (q.get("fit") and h.get("fit"))]
        behind = [q for q in behind if not q.get("aside") or t - q["queued_at"] >= aside]
        waiting = sorted((q for q in behind if t - q["queued_at"] >= wait_s), key=lambda q: q["queued_at"])
        if not waiting:
            continue
        if not h.get("output_visible"):
            last = "not visible"
        else:
            last = None if h.get("output_at") is None else t - h["output_at"]
        out.append({"format": "runkit-queue-report", "id": h["id"], "what": what_is(h), "class": h.get("class"),
                    "exclusive": bool(h.get("exclusive")), "pid": h.get("pid"), "held_s": t - h["started_at"],
                    "last_output_s": last, "cores": None,
                    "waiting": [{"id": q["id"], "what": what_is(q), "class": q.get("class"),
                                 "exclusive": bool(q.get("exclusive")), "waited_s": t - q["queued_at"]} for q in waiting],
                    "blocking_exclusive": exclusive[0]["id"] if exclusive and not h.get("exclusive") else None})
    return out


def cores_used(pids, interval=1.0):
    """{pid: cores} really used by each process tree over `interval` s: CPU time, not ps's decaying %cpu."""
    a = dict((r[0], r[3]) for r in ps_rows())
    t0 = time.time()
    time.sleep(interval)
    rows = ps_rows()
    dt = max(time.time() - t0, 1e-6)
    return dict((p, sum(max(0.0, r[3] - a.get(r[0], r[3])) for r in rows if r[0] in tree_of(rows, p)) / dt) for p in pids)


def place_report():
    """Every queued job with --drain-max: whether it holds its place or stands aside, for how long, and behind whom."""
    t = now()
    recs = [(r, classify(r, reap=False)[0]) for r in all_recs()]
    running = dict((r["id"], r) for r, st in recs if st == "running" and r.get("started_at"))
    out = []
    for q, st in recs:
        if st != "queued" or not q.get("drain_max"):
            continue
        a = q.get("aside")
        since = a["since"] if a else q.get("held_since")
        if not since:
            continue
        behind = [] if a else [r["id"] for r, s in recs if s == "queued" and r["id"] != q["id"]]
        ids = [i for i in (a["ids"] if a else sorted(running)) if i in running]
        out.append({"format": "runkit-queue-place", "id": q["id"], "what": what_is(q), "state": "aside" if a else "holds",
                    "for_s": t - since, "drain_max": q["drain_max"], "behind": behind,
                    "after": [{"id": i, "what": what_is(running[i]), "held_s": t - running[i]["started_at"],
                               "left_s": seconds_left(running[i], t), "usual_s": over_usual(running[i], t)} for i in ids]})
    return out


def place_line(x):
    after = ", ".join("%s (%s) running %s%s, %s" % (h["id"], h["what"], mins(h["held_s"]), over_text(h.get("usual_s")),
                      "time left unknown" if h["left_s"] is None else "about %s left" % mins(h["left_s"])) for h in x["after"][:4])
    head = "QUEUE job %s (%s) --drain-max %gs" % (x["id"], x["what"], x["drain_max"])
    if x["state"] == "aside":
        return "%s stands aside for %s, blocks nobody; waits for %s" % (head, mins(x["for_s"]), after or "the machine")
    return "%s closes the queue for %s; waits for %s; %d behind it%s" % (
        head, mins(x["for_s"]), after or "the machine", len(x["behind"]), ": " + ", ".join(x["behind"][:6]) if x["behind"] else "")


def free_report(records, w, room_mb, t, wait_s):
    """'' or the line for a machine that is half free while jobs wait. Pure. records: [(record, state)], w: sched.world(), room_mb: available now."""
    waits = [r for r, s in records if s == "queued" and not r.get("mark_wait") and t - r["queued_at"] >= wait_s]
    if not waits or room_mb * mem.MIB < w["memsize"] / 2.0:
        return ""
    why = {}
    for r in waits:
        k = re.sub(r"\d{8}-\d{6}-\w+", "a job", re.split(r"[:;(]", r.get("waiting") or "not known")[0]).strip()
        why.setdefault(k, []).append(r["id"])
    top = sorted(why.items(), key=lambda x: -len(x[1]))
    return "half the machine is free (%d of %d MB) and %d wait, because: %s" % (
        room_mb, w["memsize"] // mem.MIB, len(waits), "; ".join("%d x %s (%s)" % (len(v), k, v[0]) for k, v in top[:4]))


def free_line():
    recs = [(r, classify(r, reap=False)[0]) for r in all_recs()]
    if not any(s == "queued" for _, s in recs):
        return ""
    snap = mem.snapshot(gpu=False)
    return free_report(recs, snap, (snap["avail"] + snap.get("clean", 0)) // mem.MIB, now(), limits()[1])


def current_report():
    """The report over the registry now. Reads only: a lost job is not recorded as lost here."""
    hold_s, wait_s = limits()[:2]
    if not hold_s:
        return []
    out = queue_report([(r, classify(r, reap=False)[0]) for r in live_recs()], now(), hold_s, wait_s, aside_s())
    if out:
        used = cores_used([x["pid"] for x in out if x["pid"]])
        for x in out:
            x["cores"] = used.get(x["pid"])
            x["usual_s"] = over_usual(read_rec(x["id"]) or {"started_at": now()}, now())
    return out


def mins(s):
    return "%d min" % (s / 60.0) if s >= 600 else "%.1f min" % (s / 60.0)


def report_line(x):
    last = x["last_output_s"]
    last = ("output not visible" if last == "not visible" else
            "no output since it started" if last is None else "last output %s ago" % mins(last))
    w = x["waiting"]
    line = "QUEUE job %s (%s) class=%s%s has held its %s %s%s, cores=%s, %s; %d waiting: %s" % (
        x["id"], x["what"], x["class"], " (exclusive)" if x["exclusive"] else "",
        "lock" if x["exclusive"] else "slot", mins(x["held_s"]), over_text(x.get("usual_s")), "?" if x["cores"] is None else "%.2f" % x["cores"],
        last, len(w), ", ".join("%s (class=%s%s) %s" % (q["id"], q["class"], " exclusive" if q["exclusive"] else "",
                                                      mins(q["waited_s"])) for q in w[:6]) + (", ..." if len(w) > 6 else ""))
    if x["blocking_exclusive"]:
        line += "; exclusive job %s is queued: nothing that queues after it starts before it has run" % x["blocking_exclusive"]
    return line


def due(reports, said, t, again_s):
    """The reports to say now: a holder once, then again only after again_s. `said` is the caller's memory."""
    out = [x for x in reports if x["id"] not in said or t - said[x["id"]] >= again_s]
    for x in out:
        said[x["id"]] = t
    return out


# ------------------------------------------------------------------ what the supervisor sees of a job's output
class Keep(object):
    """The output of a job without --out. A regular file is only noted. A pipe or a terminal gets everything as before,
    and runkit_tee.py keeps its end (at most [jobs] keep_output_mb, 0 = off) in jobs/<id>.out."""

    def __init__(self, job):
        self.files, self.kw, self.tee, self.ours, self.log, self.start = [], {}, None, [], "", {}
        cap, pairs, ends = int(float(conf("jobs", "keep_output_mb", 16)) * 1048576), [], {}
        for fd in (1, 2):
            try:
                st = os.fstat(fd)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                p = fd_path(fd)                     # others may write there too: the part from here on is this job's
                if p and p not in self.files:
                    self.files.append(p)
                    self.start[p] = st.st_size
                continue
            if cap <= 0:
                continue
            same = (st.st_dev, st.st_ino, st.st_rdev)
            if same not in ends:                    # 2>&1: one stream, so that the order of the lines stays
                r, w = pty_like(fd) if os.isatty(fd) else os.pipe()
                ends[same] = w
                self.ours += [r, w]
                pairs.append((r, fd))
            self.kw["stdout" if fd == 1 else "stderr"] = ends[same]
        if pairs:
            log = os.path.join(jobs_dir(), job["id"] + ".out")
            try:
                open(log, "ab").close()
                self.tee = subprocess.Popen([sys.executable, "-I", os.path.join(os.path.dirname(os.path.realpath(__file__)), "runkit_tee.py"),
                                             log, str(cap)] + ["%d:%d" % x for x in pairs], pass_fds=[x for q in pairs for x in q],
                                            stdin=subprocess.DEVNULL, start_new_session=True)
                self.files.insert(0, log)
                self.log = log
            except OSError:                         # no copy: the job writes straight to its caller
                self.kw = {}
        for x in [r for r, _ in pairs] if self.tee else self.ours:
            os.close(x)
        self.ours = list(ends.values()) if self.tee else []

    def started(self):
        """The job holds the write ends now: let go of ours, so that the copy ends with the job."""
        for x in self.ours:
            os.close(x)
        self.ours = []

    def record(self, ended=False):
        """For the job's record: [path, first byte, last byte or None], the job's own copy first."""
        size = lambda p: os.path.getsize(p) if os.path.exists(p) else 0
        return [[p, self.start.get(p, 0), size(p) if ended and p != self.log else None] for p in self.files]

    def end(self, limit_s=5.0):
        """Everything the job wrote has reached the caller before runkit returns. A child the job left behind does not hold it."""
        self.started()
        if self.tee:
            try:
                self.tee.wait(limit_s)
            except subprocess.TimeoutExpired:
                pass


def fd_path(fd):
    if sys.platform == "darwin":
        try:
            return fcntl.fcntl(fd, 50, b"\0" * 1024).split(b"\0")[0].decode("utf-8", "replace")      # F_GETPATH
        except OSError:
            return ""
    try:
        return os.readlink("/proc/self/fd/%d" % fd)
    except OSError:
        return ""


def pty_like(fd):
    """A terminal of the same size for the job, so that it still sees a terminal. The line ends are left to the real one."""
    import termios
    r, w = os.openpty()
    a = termios.tcgetattr(w)
    a[1] &= ~termios.OPOST
    termios.tcsetattr(w, termios.TCSANOW, a)
    try:
        fcntl.ioctl(w, termios.TIOCSWINSZ, fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
    except OSError:
        pass
    return r, w


def output_signature(targets):
    sig = []
    for t in targets:
        try:
            st = os.fstat(t) if isinstance(t, int) else os.stat(t)
            sig.append((st.st_size, st.st_mtime_ns))
        except OSError:
            sig.append(None)
    return sig


# ------------------------------------------------------------------ how many cases ran
# A step that names no test or arm ends well and has run nothing: fourteen green results of one day. The test summaries say how many ran.
CASE_LINES = (r"^Ran (\d+) tests? in ", r"^test result: \w+\. (\d+) passed; (\d+) failed", r"^=+ (?:(\d+) failed, )?(\d+) passed.* in [0-9.]+s",
              r"^collected (\d+) items?\b", r"^=+ (no tests ran)\b")


def cases_of(text, asked=""):
    """The cases that ran, as the output's own summaries count them; None = it has no summary. asked: --cases REGEX, one group, the number."""
    n = None
    for rx in ([asked] if asked else CASE_LINES):
        for m in re.finditer(rx, text, re.M):
            n = (n or 0) + sum(int(x) for x in m.groups() if x and x.isdigit())
    return 0 if asked and n is None else n


def output_of(records, most=4 << 20):
    """The end of the job's own output, from a Keep record [path, first byte, last byte or None]."""
    if not records:
        return None
    path, start, end = records[0]
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            end = f.tell() if end is None else end
            f.seek(max(start, end - most))
            return f.read(end - f.tell()).decode("utf-8", "replace")
    except OSError:
        return None


# ------------------------------------------------------------------ the supervisor
def gpu_restarts(job, outcome, exit_code, reason, ended):
    """Once per job that ran, after its timed part: did the GPU restart meanwhile? A job that runs alone to be measured
    is then VOID (its numbers count for nothing); any other gets a warning. -> (outcome, exit, reason)"""
    how = os.environ.get("MPK_RUNKIT_GPULOG")
    if how == "0" or (how is None and not conf("jobs", "gpu_log", True)):
        return outcome, exit_code, reason
    got = gpurestart.look(job["started_at"], ended, os.environ.get("MPK_RUNKIT_GPULOG_CMD"),
                          float(os.environ.get("MPK_RUNKIT_GPULOG_TIMEOUT", "20")))
    n, by = got if got else (None, [])
    job.set(gpu_restarts=n, gpu_by=by)
    if n:
        what = "%s: the GPU restarted while this job ran, its GPU work may be lost or wrong" % gpurestart.words(n, by)
        if conf("jobs", "gpu_void", True) and (job["class"] in ("measured", "timing", "gpu") or used_gpu(job)):
            if outcome == "ok":
                outcome, exit_code = "void", gpurestart.EX_VOID
            reason = (reason + "; " if reason else "") + "VOID, " + what
            say("", "job %s VOID, %s" % (job["id"], what))
        else:
            say("", "job %s WARNING %s" % (job["id"], what))
    return outcome, exit_code, reason


def used_gpu(job):
    """Did this run, or a recorded one of its kind, use the GPU? The use is read every few seconds: a short one can be missed."""
    return bool((job["use"] or {}).get("gpu") or (sched.profile(job["kind"], sched.machine()) or {}).get("gpu"))


def finish(job, outcome, exit_code, reason="", rc=None, sig=None, state="finished"):
    ended = now()
    if state == "finished" and job["started_at"]:
        outcome, exit_code, reason = gpu_restarts(job, outcome, exit_code, reason, ended)
        if job["yielded_s"] and outcome == "ok" and job["class"] in ("measured", "timing"):
            outcome, exit_code = "void", gpurestart.EX_VOID
            reason = "VOID: held still for %d s in the middle (--yield-to)" % job["yielded_s"]
            say("", "job %s %s" % (job["id"], reason))
    job.set(state=state, outcome=outcome, exit=exit_code, reason=reason, rc=rc, sig=sig, finished_at=ended,
            heartbeat=now(), waiting="")
    if job["result"]:
        write_json_kv(job["result"], job)
    return exit_code


def write_json_kv(path, job):
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w") as f:
        for k in ("id", "outcome", "rc", "exit", "reason", "class"):
            v = job[k]
            f.write("%s=%s\n" % (k if k != "rc" else "job_rc", "" if v is None else v))
        for x in job["beside"] or []:
            f.write("beside=%s\n" % x)
        if job.d.get("cases") is not None:
            f.write("cases=%d\n" % job["cases"])
        if "gpu_restarts" in job.d:
            n = job["gpu_restarts"]
            f.write("gpu_restarts=%s\ngpu_by=%s\n" % ("not known" if n is None else n, ",".join(job["gpu_by"])))
    os.replace(tmp, path)


def execute(job, foreground, pfx=""):
    """Own the job from queued to finished. Returns the wrapper's exit code."""
    stop = {"sig": 0}

    def on_sig(n, frm):
        stop["sig"] = n
    old = [(s, signal.signal(s, on_sig)) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)]
    hb_stop = threading.Event()
    hb = float(conf("jobs", "heartbeat", 5.0))

    def beater():
        while not hb_stop.wait(hb):
            job.beat()
    job.set(waiter=os.getpid(), waiter_start=sched.start_of(os.getpid()), heartbeat=now())
    threading.Thread(target=beater, daemon=True).start()
    adm = Admission(job)
    try:
        return _execute(job, foreground, pfx, adm, stop)
    finally:
        hb_stop.set()
        adm.release()
        for s, h in old:
            signal.signal(s, h)


def _execute(job, foreground, pfx, adm, stop):
    pre = conf("heavy", "pre_hook", "")
    if pre:
        r = subprocess.run(shlex.split(pre) + job.argv, stdin=subprocess.DEVNULL)
        if r.returncode:
            return finish(job, "refused", r.returncode, "pre_hook refused (exit %d)" % r.returncode)
    poll = min(0.5, float(conf("heavy", "poll", 10)))
    clock = runkit_end.Clock()
    t0, last = clock(), None
    said, look, marks = {}, 0.0, {}
    yields = runkit_yield.Yield(job["yield_to"])
    key = lambda s: re.sub(r"[\d.:]+", "#", s or "")       # a new number in the same reason is not a new reason
    if job["fit"]:
        poll = min(sched.settings()["poll"], float(conf("heavy", "poll", 10)))
    outer = outer_job() if foreground and job["fit"] else None
    never = None if outer or not job["fit"] else too_big(job)       # said now, not when its turn comes
    if never:
        say(pfx, "job %s refused: %s. Fix: %s" % (job["id"], never, never.fix))
        job.set(ready=True, fix=never.fix)
        return finish(job, "refused", EX_REFUSED, str(never))
    if job["fit"] and not outer and job["reserve"] is None:
        near = sched.near_kind(sched.file_kind(job["kind"]), sched.known_kinds(sched.machine()))
        if near:
            say(pfx, "job %s: the kind `%s` is new and looks like `%s` with a tag or a number. A new name each time is a first run each time, "
                "nothing is learnt from it. Fix: --kind %s" % (job["id"], job["kind"], near, near))
    full_since, no_room_s = None, float(conf("jobs", "no_room_s", 60.0))
    if outer:
        say(pfx, "inside job %s: runs within its reservation, without queueing%s" % (
            outer["id"], "; it does NOT run alone, so its timings are not valid"
            if job["class"] == "timing" and outer.get("class") not in ("timing", "measured") else ""))
        job.set(fit=False, exclusive=False, inside=outer["id"])
    while True:
        if stop["sig"]:
            by = cancelled_by(job["id"])
            return finish(job, "cancelled" if by else "stopped", 128 + stop["sig"], "cancelled by " + by + ", while queued" if by else "runkit stopped by signal %d while queued" % stop["sig"])
        why = (after_why(job) or (mark_why(job["after_mark"], marks) if job["after_mark"] else "")) if job["mark_wait"] else ""
        if job["mark_wait"] and not why:
            job.set(mark_wait=False, aside=None)
        if not why and yields.who():
            adm._give_up_place()
            why = "stands still while %s (--yield-to)" % yields.who()
        if not why and not outer:
            why = adm.try_admit()
        # ready = "start may report": an admitted job is ready when it is running, not in the gap before (start said queued)
        if why and (not job["ready"] or why != (last or "")):
            job.set(ready=True, waiting=str(why), waiting_for=getattr(why, "ids", []), expected_start=getattr(why, "start", None),
                    fix=getattr(why, "fix", ""))
        looked(job)
        if getattr(why, "never", False):
            say(pfx, "job %s refused: %s. Fix: %s" % (job["id"], why, why.fix))
            return finish(job, "refused", EX_REFUSED, str(why))
        if not why:
            break
        # a small lack goes away by itself (a cache, a program that ends): such a job waits to its --wait-max
        full_since = (full_since or clock()) if getattr(why, "alone", False) and not why.near else None
        if full_since and no_room_s and clock() - full_since >= no_room_s:
            why = "for %d s other programs have left too little memory for it, with no job of ours in the way: %s" % (clock() - full_since, why)
            say(pfx, "job %s ends without a start: %s. Fix: close one of them, or say less with --need-mb" % (job["id"], why))
            return finish(job, "no-room", EX_NOROOM, why)
        if key(why) != key(last):
            say(pfx, "job %s waiting (%s) before: %s" % (job["id"], why, " ".join(job["cmd"])))
            last = why
        if clock() >= look:
            hold_s, wait_s, again_s, every_s = limits()
            look = clock() + min(every_s, 10.0)
            if hold_s and now() - job["queued_at"] >= wait_s:
                mine = [x for x in current_report() if job["id"] in [q["id"] for q in x["waiting"]]]
                for x in due(mine, said, now(), again_s):
                    say(pfx, "job %s waiting: %s" % (job["id"], report_line(x)))
        if clock() - t0 >= job["wait_max"]:
            say(pfx, "waited %ds, giving up. Fix: `runkit jobs relaunch %s`, or --wait-max S to wait longer" % (job["wait_max"], job["id"]))
            return finish(job, "gave-up", EX_BUSY, "waited %ds: %s" % (job["wait_max"], why))
        time.sleep(poll)
    # ---- run
    # MPK_RUNKIT_HEAVY_HELD: the heavy lock this job holds, so nested tools do not read their own lock as "another heavy job".
    env = dict(os.environ, MPK_RUNKIT_JOB_ID=job["id"], MPK_RUNKIT_HEAVY_HELD=lock_path())
    if job["reserve"]:      # what the job may use: a build passes it on as its number of parallel jobs
        env.update(MPK_RUNKIT_CORES=str(max(1, int(round(job["reserve"].get("cores_all") or job["reserve"]["cores"])))),
                   MPK_RUNKIT_MEM_MB=str(job["reserve"]["first"] // mem.MIB))
    light = lambda: mem.snapshot(gpu=False)
    wired0 = light()["wired"]
    kw = {}
    outf = None
    if job["out"]:
        outf = open(job["out"], "ab", buffering=0)
        out_start = os.fstat(outf.fileno()).st_size
        kw = dict(stdin=subprocess.DEVNULL, stdout=outf, stderr=subprocess.STDOUT)
        keep = None
    else:
        keep = Keep(job)
        kw = keep.kw
    seen = [job["out"]] if job["out"] else keep.files
    out_sig = output_signature(seen)            # before the start: a first line written at once counts as output
    beside = Beside(job, pfx)
    beside.look(clock())
    leash = runkit_end.Leash("watch")           # keeps the cap and the memory floor when this supervisor is killed
    try:
        p = leash.start(job.argv, time.monotonic() + job["cap_s"] if job["cap_s"] else 0.0, bool(job["fit"]), group=True, env=env,
                        cwd=job["cwd"] if os.path.isdir(job["cwd"]) else None, **kw)
    except runkit_end.NotHeld as e:
        leash.done()
        if keep:
            keep.end()
        say(pfx, "job %s: %s" % (job["id"], e))
        return finish(job, "failed", 125, str(e), rc=125)
    except OSError as e:
        leash.done()
        if keep:
            keep.end()
        code = 126 if e.errno == errno.EACCES else 127
        say(pfx, "cannot execute %s: %s" % (job["cmd"][0], e.strerror))
        return finish(job, "exec-failed", code, "cannot execute %s: %s" % (job["cmd"][0], e.strerror), rc=code)
    try:
        code = supervise(job, p, pfx, stop, clock, beside, wired0, light, outf, out_start if job["out"] else 0, keep, seen, out_sig, yields, leash)
        if code is not None:
            return code
    finally:
        if yields.since is not None:
            yields.go(p.pid)
        leash.done()
    adm.release()                       # ended to make room: once more, from the start
    return _execute(job, foreground, pfx, adm, stop)


def supervise(job, p, pfx, stop, clock, beside, wired0, light, outf, out_start, keep, seen, out_sig, yields, leash):
    """The command runs: its guards, and how it ended. Returns the wrapper's exit code."""
    pgid = p.pid
    if keep:
        keep.started()
        job.set(kept=keep.record())
    watch = Watch(job, p.pid, wired0, light, pfx)
    job.set(ready=True, state="running", pid=p.pid, pid_start=sched.start_of(p.pid), pgid=pgid, started_at=now(), waiting="",
            waiting_for=[], expected_start=None, fix="", output_visible=bool(seen), output_at=None)
    grace = float(os.environ.get("MPK_RUNKIT_HEAVY_GRACE", "5"))
    cap = job["cap_s"]
    idle_s = (job["idle_min"] or 0) * 60.0
    idle_poll = float(conf("jobs", "idle_poll", 10.0))
    t_run = clock()
    nxt = t_run + idle_poll
    idle = sched.Idle(idle_poll, t_run)
    verdict = None      # (outcome, exit, reason)
    act = sched.Activity() if idle_s else None
    out_nxt = t_run
    while p.poll() is None:
        try:
            p.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
        t = clock()             # a limit and a look of the memory guard never wait for a wall clock that was set back
        beside.look(t)
        turn = yields.step(p.pid)
        if turn:
            job.set(yielding=yields.reason() if turn == "held" else "", yielded_s=round(yields.total))
            say(pfx, "job %s %s" % (job["id"], "held still while %s" % yields.reason() if turn == "held" else "goes on after %d s" % yields.total))
            if turn == "on":                    # the time it stood still is not its own: neither for the cap nor for the idle watch
                idle, nxt = sched.Idle(idle_poll, t), t + idle_poll
                if cap:
                    leash.hold(p.pid, pgid, time.monotonic() + cap + yields.total - (t - t_run), bool(job["fit"]))
        watch.meter.still = yields.seconds()
        low = watch.step(t)
        yields.memory = watch.hold
        looked(job)
        if watch.end_me and not low:
            verdict = ("no-room", EX_NOROOM, watch.end_me)
            grace = min(grace, 2.0)
            break
        if low:
            verdict = ("wired-guard", mem.EXIT_ABORT, "wired guard: %s; job group stopped before the machine suffers" % low)
            grace = min(grace, 2.0)
            break
        if stop["sig"]:
            by = cancelled_by(job["id"])
            verdict = ("cancelled" if by else "stopped", 128 + stop["sig"], "cancelled by " + by if by else "runkit received signal %d; the job group was terminated" % stop["sig"])
            break
        if yields.since is not None:
            continue
        if cap and t - t_run - yields.total >= cap:
            verdict = ("cap", EX_CAP, "wall cap of class %s exceeded: %ds (cap %ds); job group killed" % (
                job["class"], int(t - t_run), cap))
            break
        if seen and t >= out_nxt:
            out_nxt = t + min(idle_poll, 10.0)
            s_now = output_signature(seen)
            if s_now != out_sig:
                out_sig = s_now
                job.set(output_at=now())
        if idle_s and t >= nxt:
            nxt = t + idle_poll
            rows = ps_rows()
            tr = tree_of(rows, p.pid)
            cpu = sum(r[3] for r in rows if r[0] in tr)
            other = act.look(p.pid)
            osz = output_signature([job["out"] or keep.log])     # only a file of the job alone tells that the job works
            quiet = idle.step(t, cpu, other, osz, any(r[2][:1] == "R" for r in rows if r[0] in tr))
            if quiet >= idle_s:
                if not job["idle"]:
                    msg = "idle: ~0%% CPU in the whole tree, no GPU work, no new child process and no output growth for %.1f min" % (quiet / 60.0)
                    job.set(idle={"since": t - quiet, "msg": msg}, idle_events=(job["idle_events"] or 0) + 1)
                    say(pfx, "job %s %s%s" % (job["id"], msg, "; killing (--kill-idle)" if job["kill_idle"] else
                                              " (reported only; --kill-idle to kill)"))
                    out_sig = output_signature(seen)        # our own line is not the job's output
                if job["kill_idle"]:
                    verdict = ("idle-killed", EX_IDLE, "idle watchdog: ~0%% CPU and no output growth for %.1f min; "
                               "job group killed (--kill-idle)" % (quiet / 60.0))
                    for o in [x for x in cfg.env("MPK_RUNKIT_LOCK_ALERTS", "").split(":") if x]:
                        try:    # same alert line format as runkit-lock
                            with open(os.path.expanduser(o), "a") as f:
                                f.write("%s LOCK-ALERT kind=heavy reason=idle lock=%s pid=%s idle=%.0fm cmd=%s\n" % (
                                    time.strftime("%F %T"), lock_path(), p.pid, quiet / 60.0, " ".join(job["cmd"])[:120]))
                        except OSError:
                            pass
                    break
            elif job["idle"]:
                job.set(idle=None)
    if verdict:
        if yields.since is not None:            # a held process does not hear SIGTERM
            yields.go(p.pid)
        kill_group(pgid, p, grace)
        if job["ending"]:
            job.set(ending=None, room_at=now())     # from here on its memory comes back
        watch.end("cut")
        if verdict[0] == "no-room" and job["may_again"] and not job["again"]:
            say(pfx, "job %s %s; it may run again (--again): it is queued once more and starts from its beginning" % (job["id"], verdict[2]))
            for f in (outf, keep):
                if f:
                    f.close() if f is outf else f.end(1.0)
            job.set(again=verdict[2], state="queued", ready=False, admitted_at=None, reserve=None, started_at=None, pid=None, pid_start=None, pgid=None,
                    gave_back=None, over=None, use=None, held_mem="", still_s=0, yielding="")
            return None
        if verdict[0] == "no-room":
            verdict = verdict[:2] + (verdict[2] + ("; it had been started again once already" if job["again"] else
                                                   "; not started again, a command may do its work twice (--again allows it)"),)
        watch.judge(verdict[2])
        say(pfx, verdict[2])
        if outf:
            outf.close()
        if keep:
            keep.end(1.0)
            job.set(kept=keep.record(True))
        return finish(job, verdict[0], verdict[1], verdict[2], sig=None)
    s = p.returncode
    beside.next = 0.0
    beside.look(clock())
    watch.end(sched.how_it_ended(s, stopped=bool(stop["sig"])))
    if outf:
        outf.close()
    if keep:
        keep.end()
        job.set(kept=keep.record(True))
    died = "job died of signal %d" % -s if s < 0 else "exit code %d" % s if s else ""
    hc, words = watch.judge(died)
    gone = lost_disk(job, words) if died else ""
    if s < 0:
        return finish(job, "signal", 128 - s, "; ".join(x for x in (gone, died, words) if x), sig=-s)
    if s == 0 and hc:
        say(pfx, words)
        return finish(job, "red" if hc == health.EX_RED else "not-judged", hc, words, rc=s)
    if s == 0:
        text = output_of(keep.record(True) if keep else [[job["out"], out_start, None]])
        n = None if text is None else cases_of(text, job["cases_re"])
        if n is not None:
            job.set(cases=n)
        if n == 0:
            why = ("0 cases ran%s: a step that runs nothing is red, not green. Check the name or filter it was given"
                   % (" (no line matches --cases %r)" % job["cases_re"] if job["cases_re"] else ""))
            say(pfx, "job %s %s" % (job["id"], why))
            return finish(job, "red", health.EX_RED, why, rc=s)
    return finish(job, "ok" if s == 0 else "failed", s, "; ".join(x for x in (gone, words) if x), rc=s)


def program(name):
    import shutil
    return os.path.abspath(shutil.which(name) or name)


def lost_disk(job, words):
    """A job that died while its program or folder stood on a disk that can go away: what the kernel says about the disk."""
    if "media lost" in words:
        return ""
    try:
        if all(health.media_of(p)["state"] == "fixed" for p in {program(job.argv[0]), job["cwd"]}):
            return ""
        lost = health.media_lost(job["started_at"], now())
    except Exception as e:                  # the job has ended: its own verdict must come out in any case
        return "disk events not read (%s)" % type(e).__name__
    if lost is None:
        return "disk events not read: a lost disk is not excluded"
    return "media lost, no crash: %s" % lost[0] if lost else ""


# ------------------------------------------------------------------ who else runs beside a measurement
BESIDE_CLASSES = ("timing", "measured")


def beside_roots():
    """The folders whose processes count as the project's: [jobs] beside_roots, else the memory watcher's roots."""
    v = conf("jobs", "beside_roots", None)
    if v is None:
        v = conf("memwatch", "roots", [])
    return runkit_memwatch.good_roots(v.split(":") if isinstance(v, str) else v)[0]


def beside_scan(job, roots):
    """-> ["PID command"] of the processes under `roots` that are no child of a job: not in the tree of a registered job,
    not a job's waiter or anything that started one. Such a process runs beside the measurement and nobody admitted it."""
    procs = runkit_memwatch.processes()
    up, kids = {p.pid: p.ppid for p in procs}, {}
    for p in procs:
        kids.setdefault(p.ppid, []).append(p.pid)
    ours = set(runkit_memwatch.protected_pids())

    def down(pid):
        todo = [pid]
        while todo:
            x = todo.pop()
            if x > 1 and x not in ours:
                ours.add(x)
                todo.extend(kids.get(x, ()))

    def above(pid):
        seen = set()
        while pid > 1 and pid not in seen:
            seen.add(pid)
            pid = up.get(pid, 0)
        ours.update(seen)

    for r in [job.d] + all_recs():
        if r.get("state") == "finished":
            continue
        for key in ("waiter", "pid"):
            if r.get(key) and sched.same_process(r[key], r.get(key + "_start")):
                down(r[key])
                above(r[key])
    watcher = runkit_memwatch.read_state() or {}
    if watcher.get("pid") and runkit_memwatch.running():
        down(watcher["pid"])
    found = [p for p in procs if p.pid not in ours and p.uid == os.getuid() and p.name() != "sleep" and
             (runkit_memwatch.under(p.exe, roots) or runkit_memwatch.under(p.cwd, roots))]
    out = []
    for p in found[:20]:
        try:
            cmd = subprocess.run(["ps", "-o", "command=", "-p", str(p.pid)], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            cmd = ""
        out.append("%d %s" % (p.pid, secrets.redact(" ".join(cmd.split()))[:200] or p.name()))
    return out


class Beside(object):
    """Looks before a measurement starts, every half minute while it runs and when it ends; what it saw stays in the
    record (`beside`), so that such a run cannot pass as alone."""

    def __init__(self, job, pfx):
        self.job, self.pfx, self.seen, self.next = job, pfx, {}, 0.0
        self.roots = beside_roots() if job["class"] in BESIDE_CLASSES else []

    def look(self, t):
        if not self.roots or t < self.next:
            return
        self.next = t + float(conf("jobs", "beside_poll", 30.0))
        new = [x for x in beside_scan(self.job, self.roots) if x.split(" ", 1)[0] not in self.seen]
        for x in new[:max(0, 20 - len(self.seen))]:
            self.seen[x.split(" ", 1)[0]] = x
            say(self.pfx, "job %s is not alone, beside: %s" % (self.job["id"], x))
        if new:
            self.job.set(beside=list(self.seen.values()))


def give_back_after(v, waited_for):
    """Seconds after which a job gives back what it reserved and did not use; 0 = never. waited_for() -> does another job wait?"""
    s, g = float(conf("sched", "give_back_s", 180.0)), float(conf("sched", "give_back_guess_s", 45.0))
    return g if 0 < g < s and v and v["basis"] == "guess" and waited_for() else s


def guess_text(v):
    """What to say of a reservation that nobody named and no run has measured, or ''."""
    return "reserves %d MB, a guess: name it with --need-mb N (and --cores N)" % (v["mem"] // mem.MIB) if v.get("basis") == "guess" else ""


class Watch(object):
    """Beside a running job: its meter (every job), the wired guard and the reservation check (jobs admitted by memory)."""

    def __init__(self, job, pid, wired0, light, pfx):
        self.job, self.light, self.pfx = job, light, pfx
        self.meter = sched.Meter(pid, job["kind"], wired0)
        self.st = mem.settings()
        self.danger = mem.Danger(self.st)
        self.next_sample = self.next_guard = 0.0
        self.low, self.low_since, self.told, self.named = 0, None, False, False
        self.hold = self.end_me = self.why = ""
        self.want_end, self.looked_at = 0, {}
        self.mach = sched.machine()
        self.flat, self.flat_at, self.settings = 0, time.time(), sched.settings()
        self.recent, self.recent_from = [], None        # (time, bytes) of the last unused_s, and since when they are whole
        self.count, self.next_count, self.health = health.Counter(pid), 0.0, None
        h = job["health"]
        if h:
            self.health = health.Run(pid, health.load(h["config"]), h["log"], h["scene"], h["conds"], h["dir"], h["power"],
                                     h["paths"] + [program(job.argv[0])], h["from_mark"], out=lambda m: say(pfx, "job %s %s" % (job["id"], m)))
            self.count = self.health.count

    def others_gpu(self):
        for r in live_recs():
            if r["id"] != self.job["id"] and r.get("state") == "running" and r["id"] != self.job["inside"] and (
                    (r.get("use") or {}).get("gpu") or r.get("class") == "gpu"):
                return True
        return False

    def step(self, t):
        """-> '' or why this job must stop now."""
        if self.health:
            self.health.step()
        elif t >= self.next_count:
            self.next_count = t + (5.0 if t - self.meter.t0 > 3 else 1.0)
            self.count.look()
        if t >= self.next_guard:
            self.next_guard = t + self.st["poll_ms"] / 1000.0
            snap = self.light()
            self.why = self.danger.why(snap) if self.job["fit"] else ""
            if t >= self.next_sample:
                young = t - self.meter.t0 < 2
                self.next_sample = t + (0.2 if young else 1.0)
                self.meter.sample(snap["wired"], self.meter.gpu > 0 and self.others_gpu())
                m = self.meter
                with self.job.mu:        # written with the next heartbeat
                    self.job.d["use"] = dict(mem=m.now_mem, peak=m.peak, cores=round(m.cores[-1], 2) if m.cores else None,
                                             gpu=m.gpu > 0, busy_at=round(m.busy_at, 1))
                if m.n == 1:
                    self.job.beat()
                self.find_experiment()
                self.book(snap, t)
                self.name_hoarder(t)
            if self.job["fit"]:
                return self.guard(snap, t)
        return ""

    def name_hoarder(self, t):
        """One job that books nearly all the memory and uses little holds every other one: it is named once, early, to whoever
        started it (one day 62 jobs stood 30 min behind such a one)."""
        v, m = self.job["reserve"], self.meter
        if self.named or not self.job["fit"] or not v or t - m.t0 < float(conf("jobs", "name_unused_s", 60.0)):
            return
        if v["mem"] < 2 * m.peak or v["mem"] - m.peak < 2048 * mem.MIB:      # what it gave back holds nobody
            return
        waiting = sum(1 for r in live_recs() if r.get("state") == "queued")
        if not waiting:
            return
        self.named = True
        say(self.pfx, "job %s booked %d MB and has used at most %d MB after %.0f s, while %d job(s) wait: say less for it (--need-mb %d), "
            "or its `%s` profile is wrong" % (self.job["id"], v["mem"] // mem.MIB, m.peak // mem.MIB, t - m.t0, waiting, m.peak * 1.3 // mem.MIB, self.job["kind"]))

    def book(self, snap, t):
        """What this job may still ask for, read again at every sample, and whether it must stand still (runkit_book)."""
        v, m, st = self.job["reserve"], self.meter, self.settings
        if not self.job["fit"] or not v:
            return
        if m.peak > self.flat * 1.05:
            self.flat, self.flat_at = m.peak, t
        first = v.get("first", v["mem"])
        v = dict(v, first=first)
        if m.peak > first:
            self.job.set(over={"reserved": self.job["over"]["reserved"] if self.job["over"] else first, "peak": m.peak})
            if not self.told:
                self.told = True
                say(self.pfx, "job %s uses %d MB, more than the %d MB reserved for `%s`: reservation raised, profile updated" % (
                    self.job["id"], m.peak // mem.MIB, first // mem.MIB, self.job["kind"]))
                sched.record(self.job["kind"], self.mach, m.run_record(self.job["id"], False, False))
        wait_s = give_back_after(v, lambda: any(r.get("state") == "queued" for r in live_recs()))
        worst = book.worst_now(v, curves_of(self.job["kind"]), m.now_mem, m.peak, m.age(t), t - self.flat_at, st, wait_s,
                               booked_peak(sched.profile(self.job["kind"], self.mach)) * mem.MIB if wait_s else 0)
        worst, back, regrown, recent = self.unused(v, worst, t)
        wired = min(v.get("first_wired", v["wired"]), worst) if worst <= first else max(v["wired"], worst if v["uses_gpu"] else 0)
        new = dict(v, mem=worst, worst=worst, wired=wired, back=back, regrown=regrown)
        if abs(worst - v["mem"]) >= 32 * mem.MIB or worst > v["mem"] or (back, regrown) != (v.get("back"), bool(v.get("regrown"))):
            self.job.set(reserve=new)
        if first - worst >= max(256 * mem.MIB, first // 10) and not self.job["gave_back"]:
            self.job.set(gave_back={"from": first, "wired": v.get("first_wired", v["wired"]), "to": worst, "at": now()})
            say(self.pfx, "job %s reserved %d MB and used at most %d MB%s: %d MB given back" % (
                self.job["id"], first // mem.MIB, (recent or m.peak) // mem.MIB, " in the last %g s" % self.unused_s() if recent else "",
                (first - worst) // mem.MIB))
        self.stand(snap, t)

    @staticmethod
    def unused_s():
        return float(conf("sched", "unused_s", 60.0))

    def unused(self, v, worst, t):
        """[sched] unused_s: what was not used for so long is given back, and booked again when the job grows into it (runkit_book).
        -> (worst, back, regrown, the recent use when it was given back now, else None)"""
        m, st, span = self.meter, self.settings, self.unused_s()
        first, back, regrown, gave = v["first"], v.get("back"), bool(v.get("regrown")), None
        if back and not regrown and m.now_mem > back:
            regrown, self.recent, self.recent_from = True, [], None
            say(self.pfx, "job %s grows past the %d MB it had given back to: it books %d MB again, and stands still when there is no room" % (
                self.job["id"], back // mem.MIB, book.claim_again(first, m.peak, st) // mem.MIB))
        if regrown:
            worst = book.claim_again(first, m.peak, st)
        elif back:
            worst = back
        # who cannot be held later cannot lend now; a job that stands still does not use because it may not
        if span <= 0 or not st["hold"] or not may_hold(self.job.d) or self.job["held_mem"]:
            self.recent, self.recent_from = [], None
            return worst, back, regrown, None
        if self.recent_from is None:
            self.recent_from = t
        self.recent = [x for x in self.recent if x[0] >= t - span] + [(t, m.now_mem)]
        if t - self.recent_from >= span:
            use = max(x[1] for x in self.recent)
            small = book.unused(worst, use, None if regrown else back, st)
            if small:
                worst, back, regrown, gave = small, small, False, use
        return worst, back, regrown, gave

    def stand(self, snap, t):
        """Sets self.hold (why this job stands still, "" = it goes on) and self.end_me (why it ends to make room)."""
        self.hold, me = "", self.job["id"]
        jobs, free, still, end = self.together(snap, self.meter.table) if self.settings["hold"] else ([], 0, [], None)
        if self.job["no_hold"]:                 # found a moment ago: the others read it in the record at their next look
            still = []
            end = end if may_end(self.job.d) else None
        if me in still:
            self.hold = "the peaks of older jobs pass (%s)" % ", ".join(j["id"] for j in jobs if j["id"] not in still) if len(still) < len(jobs) else "memory comes back"
        # The memory guard goes first (self.why). Its floors are others: under the floor of `free` it may have nothing to say, and all would stand still for ever.
        self.want_end = self.want_end + 1 if end == me and not self.why else 0
        if self.want_end >= END_LOOKS and not self.end_me:
            self.end_me = self.claim_end()
        if bool(self.hold) != bool(self.job["held_mem"]) or self.meter.still:
            self.job.set(held_mem=self.hold, still_s=round(self.meter.still, 1))

    def together(self, snap, table=None):
        """-> (the admitted jobs, bytes above the floor, ids that stand still, id to end or None), read now."""
        holding = live_fit()[1]
        if len(holding) < 2:
            return [], 0, [], None
        table = table or sched.procs()
        jobs = [as_running(r, table) for r in holding]
        free = snap["avail"] + snap.get("clean", 0) - mem.floor_bytes(snap["memsize"], self.st["rt_gb"], self.st["rt_pct"])
        return (jobs, free) + book.decide(jobs, free, self.settings)

    def claim_end(self):
        """-> why this job ends now, or ''. Every supervisor decides from its own reading, and two readings can name two jobs. So the last word
        is taken under a lock, from figures read under it, and written in the record before the lock is let go: the next one sees it, and
        waits until the memory of the first is back."""
        fd = os.open(os.path.join(home(), "room.lock"), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return ""                       # another one decides: look again
            gap_s = float(conf("jobs", "guard_gap_s", 3.0))
            for r in all_recs():
                if r["id"] != self.job["id"] and (now() - (r.get("room_at") or 0) < gap_s or r.get("ending") and
                                                  sched.same_process(r.get("waiter"), r.get("waiter_start"))):
                    return ""
            _, free, _, end = self.together(self.light())
            if end != self.job["id"]:
                return ""
            self.job.set(ending=now())
            return "ended to make room: together the running jobs want more than there is and standing still does not help (%d MB %s the floor)" % (
                abs(free) // mem.MIB, "above" if free >= 0 else "under")
        finally:
            os.close(fd)

    def find_experiment(self):
        """A script of any name can run an experiment: it is found among the processes of the job."""
        if self.job["no_hold"]:
            return
        for x in [(p, sched.start_of(p)) for p in self.meter.tree]:
            n = self.looked_at.get(x, 0)
            if n < 2:                           # twice: between fork and exec a process still has the arguments of its parent
                self.looked_at[x] = n + 1
                if runkit_yield.is_experiment(x[0]):
                    self.job.set(no_hold="an experiment runs in it")
                    return

    def guard(self, snap, t):
        """Several jobs see the same low memory. One stops at a time, in sched.stop_order(); the next one only when the
        machine is still low after the first had time to end."""
        why = self.why
        self.low = self.low + 1 if why else 0
        if self.low < 2:
            self.low_since = None
            return ""
        self.low_since = self.low_since or t
        table = sched.procs()
        ids = sched.stop_order([as_running(r, table) for r in live_fit()[1]])
        rank = ids.index(self.job["id"]) if self.job["id"] in ids else 0
        gap_s = float(conf("jobs", "guard_gap_s", 3.0))    # the memory of a stopped job has this long to come back
        if any(r.get("outcome") == "wired-guard" and now() - r["finished_at"] < gap_s for r in all_recs()):
            self.low_since = t              # one has just been stopped: give its memory time to come back
            return ""
        if t - self.low_since >= rank * 4.0:
            return why
        return ""

    def judge(self, died):
        """The numbers of every job go into its record; with --health -> (exit code, end line)."""
        if not self.health:
            nums, n = self.count.numbers()
            if n:
                self.job.set(numbers=nums)
            return 0, ""
        d = self.health.end(died)
        self.job.set(numbers=d["numbers"], health_verdict=d["verdict"], reds=d["reds"])
        return health.code(d), health.line(d)

    def end(self, how):
        """how: sched.how_it_ended()."""
        if not self.meter.n:
            return              # it ended before it could be measured: nothing is known, nothing is recorded
        settled = self.meter.settle(lambda: self.light()["wired"])
        run = self.meter.run_record(self.job["id"], how == "ok", settled, end=how)
        self.job.set(measured=run)
        try:
            sched.record(self.job["kind"], self.mach, run, sched.settings()["history"])
        except OSError as e:
            say(self.pfx, "the profile of `%s` could not be written: %s" % (self.job["kind"], e))


# ------------------------------------------------------------------ classification (jobs / wait)
def classify(rec, reap=True):
    """-> (state, note). Concludes `lost` and records it (reap) when the owner process is gone."""
    st = rec["state"]
    if st in FINAL:
        return st, rec.get("reason", "")
    me = rec["id"]
    owner = rec.get("waiter")
    if not owner and now() - rec["queued_at"] < 10:
        return "queued", "starting"
    alive = pid_alive(owner, need="runkit") if owner else False
    note = ""
    if rec.get("pid") and st == "running":
        if not alive:
            again = read_rec(me)
            if again and again["state"] in FINAL:
                return again["state"], again.get("reason", "")
            still = pid_alive(rec["pid"]) or (rec.get("pgid") and not group_gone(rec["pgid"]))
            why = ("supervisor process %s is gone and the job left no exit status; the job process %s" % (
                owner, "is STILL RUNNING (orphan pid %s)" % rec["pid"] if still else "is gone too"))
            if reap:
                lose(again or rec, why)
            return "lost", why
        age = now() - (rec.get("heartbeat") or 0)
        if age > max(3 * float(conf("jobs", "heartbeat", 5.0)), 30):
            note = "heartbeat stale %ds" % age
        if rec.get("idle"):
            note = (note + "; " if note else "") + rec["idle"]["msg"]
        return "running", note
    if not alive:
        again = read_rec(me)
        if again and again["state"] in FINAL:
            return again["state"], again.get("reason", "")
        why = "queued but its waiter process %s is gone: the job never started and nothing will start it" % owner
        if reap:
            lose(again or rec, why)
        return "lost", why
    return "queued", rec.get("waiting", "")


def lose(rec, why):
    let_go(rec)
    rec.update(state="lost", outcome="lost", reason=why, finished_at=now(), exit=EX_LOST)
    write_json(rec_path(rec["id"]), rec)


_done = {}      # a finished record never changes: read it once per process, however long the registry


def live_recs():
    """The records of the jobs that have not finished, in order. Read by every supervisor each second: with thousands of finished ones only the new are opened."""
    out = []
    for fn in sorted(n for n in os.listdir(jobs_dir()) if n not in _done and n.endswith(".json") and not n.endswith(".env.json")):
        try:
            with open(os.path.join(jobs_dir(), fn)) as f:
                r = json.load(f)
        except (OSError, ValueError):
            continue
        if r.get("state") == "finished":
            _done[fn] = r
        else:
            out.append(r)
    return out


def all_recs():
    out = []
    for fn in sorted(os.listdir(jobs_dir())):
        if fn.endswith(".json") and not fn.endswith(".env.json"):
            if fn in _done:
                out.append(_done[fn])
                continue
            try:
                with open(os.path.join(jobs_dir(), fn)) as f:
                    out.append(json.load(f))
                if out[-1].get("state") == "finished":
                    _done[fn] = out[-1]
            except (OSError, ValueError):
                pass
    return out


# ------------------------------------------------------------------ command line: shared option parsing
def parse_run_opts(argv, usage):
    a = {"cmd": None}
    i = 0
    flags = {"--timeout": ("timeout", int), "--wait-max": ("wait_max", int), "--slots": ("slots", int),
             "--class": ("cls", str), "--min-free-mb": ("min_free_mb", int), "--idle-min": ("idle_min", float),
             "--result": ("result", str), "--name": ("name", str), "--owner": ("owner", str), "--priority": ("priority", int), "--out": ("out", str),
             "--start-timeout": ("start_timeout", float), "--kind": ("kind", str), "--need-mb": ("need_mb", int),
             "--need-wired-mb": ("need_wired_mb", int), "--cores": ("need_cores", float), "--drain-max": ("drain_max", float),
             "--after-mark": ("after_mark", str), "--after": ("after", str), "--after-ok": ("after_only_ok", str), "--health": ("health", str), "--log": ("log", str), "--scene": ("scene", str),
             "--run-dir": ("run_dir", str), "--power": ("power", str), "--cases": ("cases_re", str), "--from-mark": ("from_mark", str), "--tail": ("tail", int)}
    several = {"--yield-to": "yield_to", "--cond": "cond", "--cond-file": "cond_file", "--path": "path"}
    while i < len(argv):
        x = argv[i]
        if x == "--":
            a["cmd"] = argv[i + 1:]
            break
        if x in flags:
            if i + 1 >= len(argv):
                sys.stderr.write("missing value for %s. Fix: %s VALUE, before `-- COMMAND`\n" % (x, x))
                sys.exit(EX_USAGE)
            k, ty = flags[x]
            try:
                a[k] = ty(argv[i + 1])
            except ValueError:
                sys.stderr.write("bad value for %s: %s. Fix: give a number, for example %s 4\n" % (x, argv[i + 1], x))
                sys.exit(EX_USAGE)
            i += 2
        elif x in several:
            if i + 1 >= len(argv):
                sys.stderr.write("missing value for %s. Fix: %s VALUE, before `-- COMMAND`\n" % (x, x))
                sys.exit(EX_USAGE)
            a.setdefault(several[x], []).append(argv[i + 1])
            i += 2
        elif x == "--kill-idle":
            a["kill_idle"] = True
            i += 1
        elif x in ("--no-yield", "--no-hold", "--again"):
            a[x[2:].replace("-", "_")] = True
            i += 1
        elif x == "--force-need":
            a["force_need"] = True
            i += 1
        elif x == "--json":
            a["json"] = True
            i += 1
        elif x in ("-h", "--help"):
            sys.stdout.write(usage)
            sys.exit(0)
        elif x.startswith("-"):
            import difflib
            near = difflib.get_close_matches(x, list(flags) + list(several) + ["--kill-idle", "--force-need", "--no-yield", "--no-hold", "--again", "--json", "--help"], 1, 0.5)
            sys.stderr.write("unknown option %s. Fix: %s\n" % (x, "use " + near[0] if near else "-h lists the options; the command comes after `--`"))
            sys.exit(EX_USAGE)
        else:
            a["cmd"] = argv[i:]
            break
    if not a["cmd"]:
        sys.stderr.write("no command given. Fix: runkit start -- COMMAND...\n")
        sys.stderr.write(usage)
        sys.exit(EX_USAGE)
    if a.get("after") or a.get("after_only_ok"):
        if a.get("after") and a.get("after_only_ok"):
            sys.stderr.write("give one of --after and --after-ok\n")
            sys.exit(EX_USAGE)
        a["after_ok"], a["after_jobs"] = bool(a.get("after_only_ok")), [x for x in (a.get("after") or a["after_only_ok"]).split(",") if x]
        for x in a["after_jobs"]:
            if not read_rec(x):
                sys.stderr.write("--after %s: no such job. Fix: `runkit jobs` lists the ids; a name or a pattern is not one\n" % x)
                sys.exit(EX_INPUT)
    if a.get("after_mark") is not None:
        path, _, prefix = a["after_mark"].partition(":")
        if not (path and prefix):
            sys.stderr.write("--after-mark FILE:PREFIX needs both. Fix: --after-mark gate.out:GATE-END\n")
            sys.exit(EX_USAGE)
        a["after_mark"] = (path, prefix)
    if a.get("slots") is not None and a["slots"] < 1:
        sys.stderr.write("--slots needs N >= 1. Fix: --slots 1, or leave it out\n")
        sys.exit(EX_USAGE)
    return a


HEAVY_USAGE = """runkit-heavy [options] [--] COMMAND...
  Run COMMAND once the machine allows it, in its own process group, registered as a job (see `runkit jobs`).
  --timeout S      wall cap in seconds (0 = none). Default by class: build none, check 1800, test 3600, other 3600.
  --class C        job class: picks the default cap and names the slot pool. Standard classes: measured (exclusive,
                   everything else on the host waits; only this class counts as a measured run), check, build, io.
                   Other names (test, ...) are allowed. A command line containing --bench does not make a job measured.
                   Admission by memory, no slots: auto (the default of runkit start and runkit run), gpu, cpu: start as soon as what this kind of job needs fits beside the
                   jobs that run; timing: runs alone and waits for quiet. Correctness tests that use the GPU are `gpu`.
  --kind K         names the profile (peak memory, wired memory, cores, seconds) this job reads and updates; default
                   --name, else the program and its sub-command. `runkit jobs --profiles` lists them
  --need-mb M      gpu/cpu/timing: peak memory, used until the kind has been measured once (--need-wired-mb: its wired part)
                   Once a run of the kind has ended well its measured peak counts, also over --need-mb; --force-need keeps
                   the declared number. A job that uses much less than it declared gives the rest back after 3 minutes
  --cores C        gpu/cpu/timing: cores it will use at most (say it for a build that gets -j C). The job finds its share in
                   MPK_RUNKIT_CORES and MPK_RUNKIT_MEM_MB
  --cases REGEX    one group, the number of cases that ran (a test step): none found, or 0, and the job is red. Without it the usual
                   summaries are read (unittest, cargo test, pytest); one that says 0 ran is red too
  --priority P     integer, default 0: when the machine frees up, the highest priority queued job starts first
  --slots N        non-exclusive: up to N jobs of this class run side by side; never beside an exclusive job
  --min-free-mb M  slot jobs wait until M MB are available (default 1024; exclusive jobs: off)
  --wait-max S     give up waiting for the machine after S seconds (exit 75)
  --after ID[,ID]  start only when those jobs have ended, however they ended; --after-ok ID[,ID]: only when they ended well, else this
                   job is refused. An unknown ID is an error at once. This is how steps are chained: no loop that looks for a name
  --after-mark FILE:PREFIX
                   do not ask for the machine before a line of FILE starts with PREFIX (the text after the first ':').
                   Meanwhile it holds nobody back, and `runkit jobs` says what it waits for. --wait-max counts this wait
                   too. A mark already in the file counts: name one that only this run can write
  --drain-max S    for a job that runs alone: while it waits it closes the queue, and this is how long that may last.
                   Default for measured and timing: [jobs] drain_max_s (120); 0 = no limit, it keeps the queue closed until
                   it starts. Class heavy has no limit unless you give one. While a running job may go on for longer (the earlier runs of the same command; without
                   them, or past them, its wall cap) it does not close the queue and says which job it waits for. When S
                   passes it gives its place back. Each drain given up, and each time new long jobs took the slots,
                   doubles S. Several such jobs share one drain and run one after the other. After
                   [jobs] drain_patience_s (1200; 0 = never) of this it holds the queue until the running jobs end; only
                   slot jobs that end before the longest of them (by earlier runs, else their cap) still start
  --idle-min M     report the job as idle after M minutes of ~0% CPU and no output growth (default 20; 0 = off)
  --kill-idle      kill an idle job (exit 71) instead of only reporting it
  --yield-to P     stand still while program P runs that somebody opened by hand: wait before the start; once started, the job and all
                   below it is held (SIGSTOP) and goes on when P has ended. That time counts neither for --timeout nor for the
                   idle watch; a timing job held in the middle is VOID (79). P = NAME or 'NAME ARGS_REGEX', as in
                   `runkit running`; repeatable. A P that a job or runkit-experiment started holds nobody. For every job of
                   this machine: [jobs] yield_to = ["NAME"]; --no-yield leaves one job out
  --no-hold        never stop this job in the middle to let an older one reach its memory peak: for a program with a window, a watchdog,
                   a network peer or a lease. It still stands aside for --yield-to. Always so for timing, measured and experiments
  --again          the command may run twice. When the running jobs want more memory than there is and standing still does not
                   help, one is ended: one with --again first, and it is queued once more and starts from its beginning; without
                   it the job ends with 77 (no-room). For kinds or classes: [jobs] again = ["KIND", "class:cpu"]
  --health FILE    judge the run while it runs and at its end by the rules of FILE (`runkit health -h`): a red ends in the
                   end line, a notification and exit 80 when the job itself returned 0. With --log F (default: --out),
                   --scene S (compare with its last good run), --cond K=V, --cond-file F, --run-dir D, --power F, --path P,
                   --from-mark RE
  --tail N         runkit run: print only the last N lines of the output and then `RUN rc=N`; the exit code stays the
                   command's own (a pipe into tail returns the code of tail)
  --out FILE       send the job's output to FILE (also watched for growth by the idle check)
  --result FILE    write id, outcome, job_rc, exit, reason as key=value lines when done
Exit: the job's own status 0..123 | 75 gave up waiting | 78 refused by pre_hook | 124 wall cap | 71 idle kill |
76 stopped by the wired guard | 77 no room: ended for memory, not started again | 80 red by --health (81: it could not judge) | 128+N signal N. `--result` tells a wrapper status from the job's own (job_rc is empty unless the job really exited).
"""
START_USAGE = """runkit start [options] [--] COMMAND...
  Start COMMAND in the background as a registered job. The normal case needs no option: `runkit start -- COMMAND`. What a
  kind of job needs (memory, wired memory, cores, time) comes from its earlier runs; an unknown one gets a careful share.
  Only a measurement must say so: --class timing (it runs alone).
  The first line is the answer: `STARTED <id> ...` or `WAITING <id> since T: for what; expected start T`, and `Fix: ...`
  when something can be corrected. Returns only when the job is running or queued behind a LIVE
  waiter, and prints that state: `JOB <id> state=running pid=N ...` or `JOB <id> state=queued waiter=N waiting=...`.
  Options: those of runkit-heavy, plus --name NAME, --start-timeout S (default 30), --json.
  Exit: 0 started/queued | 6 could not start (the job is recorded as lost) | 7 refused by pre_hook | 2 usage.
  Wait for it with `runkit wait --job ID`; list jobs with `runkit jobs`.
"""


def env_path(jid):
    return os.path.join(jobs_dir(), jid + ".env.json")


def save_env(jid):
    """The environment the job is started with, kept private (0600): `jobs relaunch` re-runs from this, never from ps."""
    write_env(env_path(jid), secrets.split_env(dict(os.environ))[0])


def write_env(path, env):
    tmp = "%s.%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(env, f, sort_keys=True)
    os.replace(tmp, path)


def default_class():
    """The class of a `runkit start` or `runkit run` that names none ([jobs] default_class). `heavy` = exclusive."""
    return conf("jobs", "default_class", "auto")


def cmd_heavy(argv, pfx, cls=None):
    a = parse_run_opts(argv, HEAVY_USAGE)
    a["default_class"] = cls
    tail = a.get("tail")
    if tail is not None and not a.get("out"):
        a["id"] = new_id()
        a["out"] = os.path.join(jobs_dir(), a["id"] + ".all")
    job = Job(make_record(a), a["cmd"])
    job._save()
    save_env(job["id"])
    rc = execute(job, True, pfx)
    if tail is not None:
        import collections
        try:
            with open(job["out"], errors="replace") as f:
                sys.stdout.write("".join(collections.deque(f, tail)))
        except OSError as e:
            print("no output: %s" % e)
        print("RUN rc=%d outcome=%s out=%s" % (rc, job["outcome"], job["out"]), flush=True)
    return rc


def cmd_supervise(jid):
    rec = read_rec(jid)
    if not rec or rec["state"] != "queued":
        return EX_INPUT
    sys.stdout = sys.stderr = open(os.path.join(jobs_dir(), jid + ".log"), "a", buffering=1)
    argv = os.environ.pop("MPK_RUNKIT_ARGV", None)     # the real command line, never written
    return execute(Job(rec, json.loads(argv) if argv else None), False, "runkit: ")


def cmd_start(argv):
    a = parse_run_opts(argv, START_USAGE)
    a["default_class"] = default_class()
    return start_job(a)


def start_job(a):
    rec = make_record(a)
    save_env(rec["id"])
    if not rec["out"]:
        rec["out"] = os.path.join(jobs_dir(), rec["id"] + ".out")
    rec["waiter"] = None
    write_json(rec_path(rec["id"]), rec)
    me = os.path.realpath(__file__)
    hand = dict(os.environ, MPK_RUNKIT_ARGV=json.dumps(a["cmd"])) if rec["cmd"] != a["cmd"] else None
    sup = subprocess.Popen([sys.executable, me, "_supervise", rec["id"]], stdin=subprocess.DEVNULL, env=hand,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.time() + a.get("start_timeout", 30.0)
    while True:
        r = read_rec(rec["id"]) or rec
        st, note = classify(r, reap=False)
        if st == "queued" and not r.get("ready"):
            if sup.poll() is not None:     # the supervisor died before it reported ready
                break
        elif st in ("running", "queued", "finished"):
            break
        elif st == "lost":
            break
        if time.time() > deadline:
            break
        sup.poll()
        time.sleep(0.05)
    r = read_rec(rec["id"]) or rec
    st, note = classify(r, reap=True)
    r = read_rec(rec["id"]) or r
    if (st == "queued" and not r.get("ready")) or (st == "lost" and r["state"] == "queued"):
        try:
            os.killpg(sup.pid, signal.SIGKILL)
        except OSError:
            pass
        lose(r, "the supervisor did not report ready within %ds" % a.get("start_timeout", 30))
        st, note = "lost", "supervisor never became ready"
    show(r, st, note, a.get("json"), first=True)
    if st == "lost":
        return 6
    if st == "finished" and r.get("outcome") == "refused":
        return 7
    return 0


def fix_of(r, st):
    """The exact next step for a job that waits, was refused, stopped or lost; '' when there is nothing to correct."""
    if r.get("fix"):
        return r["fix"]
    again = "runkit jobs relaunch %s" % r["id"]
    if st == "lost":
        return again
    return {"gave-up": again + " (or start it with --wait-max S to wait longer)",
            "cap": "start it with --timeout S above %s (0 = no limit)" % r.get("cap_s"),
            "idle-killed": "if it was working, start it with a larger --idle-min M, or without --kill-idle",
            "wired-guard": again + " (it reserves the peak it showed, so it waits until that fits)",
            "exec-failed": "check the path or PATH of `%s` in %s" % (r["cmd"][0], r["cwd"]),
            "refused": "the message of the pre-hook says what to change; then: " + again}.get(r.get("outcome"), "")


def answer(r, st, note):
    """One line that says it all: started, or waiting for what, since when and until when; and what to correct."""
    me = "%s (%s)" % (r["id"], r.get("kind") or what_is(r))
    v, when, fix = r.get("reserve") or {}, lambda t: sched.at(t) if t else "unknown", fix_of(r, st)
    if st == "running":
        s = "STARTED %s at %s, expected end %s" % (
            me, when(r["started_at"]), when(r["started_at"] + v["expect_s"]) if v.get("expect_s") is not None else "unknown (no complete run of this kind yet)")
        if v.get("basis", "").startswith("declared, "):
            s += " (%s)" % v["basis"]
        s += "; " + guess_text(v) if guess_text(v) else ""
    elif st == "queued":
        s = "WAITING %s since %s: %s; expected start %s" % (me, when(r["queued_at"]), note, when(r.get("expected_start")))
        s += "; " + guess_text(v) if guess_text(v) else ""
    elif st == "lost":
        s = "LOST %s: %s" % (me, note)
    elif r["outcome"] in ("ok", "failed", "signal"):
        s = "FINISHED %s: %s, exit %s" % (me, r["outcome"], r["exit"])
    else:
        s = "%s %s: %s" % ({"refused": "REFUSED", "void": "VOID"}.get(r["outcome"], "STOPPED"), me, r["reason"])
    if st == "finished" and "gpu_restarts" in r and r["outcome"] != "void":
        s += ", " + gpurestart.words(r["gpu_restarts"], r.get("gpu_by"))
    return s + (". Fix: " + fix if fix else "")


def show(r, st, note, as_json=False, first=False):
    """first: print the answer line before the JOB line. The JSON has the same content: answer, waiting_for, queued_at,
    expected_start, fix (as fields) and the whole record."""
    if as_json:
        d = dict(r, state=st, note=note, format="runkit-job", version=1, answer=answer(r, st, note), fix=fix_of(r, st))
        print(json.dumps(d, sort_keys=True))
        return
    if first:
        print(answer(r, st, note))
    bits = ["JOB %s state=%s" % (r["id"], st)]
    if st == "running":
        bits.append("pid=%s" % r["pid"])
        if r.get("yielding"):
            bits.append('held="%s"' % r["yielding"])
    if st in ("running", "queued"):
        bits.append("supervisor=%s" % r.get("waiter"))
    if st == "queued":
        bits.append('waiting="%s"' % r.get("waiting", ""))
    if st == "finished":
        bits.append("outcome=%s rc=%s exit=%s" % (r["outcome"], "" if r["rc"] is None else r["rc"], r["exit"]))
    if st == "lost":
        bits.append('reason="%s"' % note)
    bits.append("class=%s" % r["class"])
    if st == "finished" and r.get("reason"):
        bits.append('reason="%s"' % r["reason"][:300])
    if "gpu_restarts" in r:
        bits.append(gpurestart.words(r["gpu_restarts"], r.get("gpu_by")))
    if r.get("out"):
        bits.append("out=%s" % r["out"])
    print(" ".join(bits))


# ------------------------------------------------------------------ wait
WAIT_USAGE = """runkit wait --pid N | --done FILE | --job ID [--timeout S] [--poll S]
  THE way to wait for something. Never use `while pgrep -f PATTERN`: pgrep sees the command line of the very shell
  that runs the loop, which contains PATTERN, so the loop never ends (`runkit doctor --scripts DIR` finds those).
  --pid N      until process N is gone (a zombie counts as gone)
  --done FILE  until FILE exists
  --job ID     until the job is finished; prints `JOB <id> state=... outcome=... rc=...`
  --report     until the queue has something to report (see `runkit jobs -h`): prints the QUEUE line(s), exit 0.
               Looks every [jobs] watch_every seconds (default 60; --poll S overrides). Stops nothing.
               --host NAME (repeatable) looks at that machine too, through runkit-ssh, besides this one. Every line starts
               with the machine (`local:` is this one). It then also ends when a job is newly lost, and when a machine
               did not answer --misses N looks in a row ([jobs] host_misses, default 3).
               --host NAME=COMMAND when runkit is not `runkit` there ([jobs] remote_runkit), e.g. host-a=~/mpk/bin/runkit
               A job that stands aside blocks nobody and does not end the wait.
  --timeout S  give up after S seconds (default: wait forever)
Exit: 0 done (job: finished with its own rc 0) | 1 job finished with a non-zero rc | 70 job LOST | 71 job killed as
idle | 76 job stopped by the wired guard | 124 job killed by its wall cap | 75 --timeout expired, still waiting | 3 no such job | 2 usage.
Other job outcomes (refused 78, gave up 75, signal 128+N) are returned as that code; `rc=` in the line is the job's own.
"""


def cmd_wait(argv):
    sel, val, timeout, poll, hosts, misses = None, None, None, None, [], None
    i = 0
    while i < len(argv):
        x = argv[i]
        if x == "--report":
            if sel:
                sys.stderr.write("runkit wait: give exactly one of --pid, --done, --job, --report\n")
                return EX_USAGE
            sel = "report"
            i += 1
        elif x in ("--pid", "--done", "--job") and i + 1 < len(argv):
            if sel:
                sys.stderr.write("runkit wait: give exactly one of --pid, --done, --job, --report\n")
                return EX_USAGE
            sel, val = x[2:], argv[i + 1]
            i += 2
        elif x == "--host" and i + 1 < len(argv):
            hosts.append(argv[i + 1])
            i += 2
        elif x == "--misses" and i + 1 < len(argv) and argv[i + 1].isdigit() and int(argv[i + 1]) > 0:
            misses = int(argv[i + 1])
            i += 2
        elif x == "--timeout" and i + 1 < len(argv):
            timeout = float(argv[i + 1])
            i += 2
        elif x == "--poll" and i + 1 < len(argv):
            poll = float(argv[i + 1])
            i += 2
        elif x in ("-h", "--help"):
            sys.stdout.write(WAIT_USAGE)
            return 0
        else:
            sys.stderr.write("runkit wait: bad argument %s\n" % x)
            sys.stderr.write(WAIT_USAGE)
            return EX_USAGE
    if not sel:
        sys.stderr.write(WAIT_USAGE)
        return EX_USAGE
    if (hosts or misses) and not (hosts and sel == "report"):
        sys.stderr.write("runkit wait: --host NAME and --misses N go with --report. Fix: runkit wait --report --host NAME\n")
        return EX_USAGE
    if sel == "pid":
        try:
            val = int(val)
        except ValueError:
            sys.stderr.write("runkit wait: --pid needs a number\n")
            return EX_USAGE
    if sel == "job" and read_rec(val) is None:
        sys.stderr.write("runkit wait: no such job: %s\n" % val)
        return EX_INPUT
    end = None if timeout is None else time.time() + timeout
    if sel == "report":
        every = poll or limits()[3]
        if not limits()[0]:
            sys.stderr.write("runkit wait: the queue report is off ([jobs] hold_min = 0)\n")
            return EX_USAGE
        if hosts:
            import runkit_hosts
            hosts = parse_hosts(hosts)
            return EX_USAGE if hosts is None else runkit_hosts.wait(hosts, every, timeout, misses or max(1, conf("jobs", "host_misses", 3)))
        while True:
            found = current_report()
            if found:
                for x in found:
                    print(report_line(x))
                return 0
            if end is not None and time.time() >= end:
                print("WAIT report state=timeout after=%ss" % timeout)
                return EX_BUSY
            time.sleep(every if end is None else min(every, max(0.05, end - time.time())))
    poll = poll or 0.2
    said, look = {}, 0.0
    while True:
        if sel == "pid":
            if not pid_alive(val):
                print("WAIT pid=%d state=gone" % val)
                return 0
        elif sel == "done":
            if os.path.exists(val):
                print("WAIT done=%s state=present" % val)
                return 0
        else:
            r = read_rec(val)
            st, note = classify(r)
            if st in FINAL:
                r = read_rec(val) or r
                show(r, st, note)
                return wait_exit(r, st)
            if time.time() >= look:          # stderr: stdout keeps its one result line
                hold_s, _, again_s, every_s = limits()
                look = time.time() + min(every_s, 10.0)
                if hold_s and st == "queued":
                    mine = [x for x in current_report() if val in [q["id"] for q in x["waiting"]]]
                    for x in due(mine, said, now(), again_s):
                        sys.stderr.write("runkit wait: job %s: %s\n" % (val, report_line(x)))
        if end is not None and time.time() >= end:
            print("WAIT %s=%s state=timeout after=%ss" % (sel, val, timeout))
            return EX_BUSY
        time.sleep(poll)


def parse_hosts(texts):
    """--host values -> [(name, command)], each once, without this machine (it is always looked at). None = usage error, said."""
    import runkit_hosts
    try:
        return [h for h in dict(runkit_hosts.parse(x) for x in texts).items() if h[0] != runkit_hosts.LOCAL]
    except ValueError as e:
        sys.stderr.write("runkit: %s\n" % e)
        return None


def wait_exit(r, st):
    if st == "lost":
        return EX_LOST
    o = r.get("outcome")
    if o == "ok":
        return 0
    if o == "failed":
        return 1
    return r.get("exit") if r.get("exit") not in (None, 0) else 1


# ------------------------------------------------------------------ jobs
JOBS_USAGE = """runkit jobs relaunch ID    (see `runkit jobs relaunch -h`)
runkit jobs scrub [--apply]            take secret values out of the existing job files (dry run without --apply)
runkit jobs [--all] [--json] [--job ID] [--ack-lost] [--prune DAYS]
runkit jobs --profiles [--json]        what each kind of job needs on this machine, from its last runs
runkit jobs --report [--json]          only the queue report, one line (or JSON object) per holder; reads, changes nothing
runkit jobs --report --host NAME ...   the same for this machine and others, plus lost jobs not acknowledged and machines that
                                       do not answer (exit 1). NAME=COMMAND: see `runkit wait -h`
runkit jobs --watch [--every S]        print each report as it appears, again only after [jobs] again_min; ends on Ctrl-C
  Queue report: a job that has held the lock or a slot for [jobs] hold_min (default 6; 0 = off) while a job behind it has
  waited wait_min (default 2): minutes held (and whether that is longer than its last runs), cores really used (CPU time over 1 s), last output, class, who waits and for
  how long, and the queued exclusive job when one closes the queue. `runkit jobs` shows the same lines, and
  `runkit wait --report` ends at the first one. Nothing is ever stopped. A job
  that stands aside closes no queue and counts as waiting only after [jobs] drain_patience_s.
  --report and --watch also print one line per queued --drain-max job: closes the queue or stands aside, since when, after whom.
  The registry of jobs started through runkit (`runkit start`, `runkit-heavy`). One line per job:
    queued    waiting for the machine, with a LIVE waiter process (and why it waits)
    running   job pid, age, heartbeat; `idle` is shown when the watchdog flagged it
    lost      queued with no waiter alive, or running with its supervisor dead and no exit status. Recorded as `lost`.
    finished  outcome and the job's own rc; a cap or idle kill states its reason
  Default: unfinished jobs, lost jobs not yet acknowledged, and jobs finished in the last hour; --all lists everything.
  --ack-lost marks the lost jobs as seen. --prune DAYS deletes the records of jobs finished more than DAYS ago.
  Last line: JOBS queued=A running=B lost=C finished=D idle=E.   Exit 1 when an unacknowledged lost job exists.
"""


RELAUNCH_USAGE = """runkit jobs relaunch ID [--json] [--start-timeout S]
  Start the job again with what was RECORDED when it was started: its command line, working directory, environment
  (jobs/<id>.env.json, mode 0600), class, slots, priority, caps. Secret values are not recorded (names with TOKEN,
  SECRET, PASSWORD, API_KEY, ... or in [jobs] private_names): they come from the caller's environment, and it says which are missing. Never rebuilt from a `ps` line (which truncates,
  loses quoting and has no environment). Only a finished or lost job can be relaunched. Prints the new JOB line.
  Exit: as `runkit start`; 3 no such job, no recorded environment, recorded directory gone, or the job is still alive.
"""


def cmd_relaunch(argv):
    jid, rest = None, []
    for x in argv:
        if x in ("-h", "--help"):
            sys.stdout.write(RELAUNCH_USAGE)
            return 0
        if jid is None and not x.startswith("-"):
            jid = x
        else:
            rest.append(x)
    if not jid:
        sys.stderr.write(RELAUNCH_USAGE)
        return EX_USAGE
    r = read_rec(jid)
    if r is None:
        sys.stderr.write("runkit jobs relaunch: no such job: %s\n" % jid)
        return EX_INPUT
    st, _ = classify(r)
    if st not in FINAL:
        sys.stderr.write("runkit jobs relaunch: job %s is %s; wait for it or stop it first\n" % (jid, st))
        return EX_INPUT
    try:
        with open(env_path(jid)) as f:
            env = json.load(f)
    except (OSError, ValueError):
        sys.stderr.write("runkit jobs relaunch: job %s has no recorded environment; refusing to guess one from a "
                         "process listing\n" % jid)
        return EX_INPUT
    if not os.path.isdir(r["cwd"]):
        sys.stderr.write("runkit jobs relaunch: recorded directory is gone: %s\n" % r["cwd"])
        return EX_INPUT
    keep = dict((k, os.environ[k]) for k in ("MPK_RUNKIT_HOME", "MPK_RUNKIT_CONFIG") if k in os.environ)
    env.pop("MPK_RUNKIT_JOB_ID", None)
    env.pop("MPK_RUNKIT_HOME", None)
    env.pop("MPK_RUNKIT_CONFIG", None)
    env.update(keep)
    env, left = secrets.split_env(env)
    env.pop(secrets.LEFT_OUT, None)
    missing = [k for k in left if k not in os.environ]
    env.update((k, os.environ[k]) for k in left if k in os.environ)
    command, unfilled = secrets.restore(r["cmd"], os.environ)
    if missing or unfilled:
        sys.stderr.write("runkit jobs relaunch: not in this environment, the job runs without: %s\n" % ", ".join(sorted(set(missing + unfilled))))
    os.environ.clear()
    os.environ.update(env)
    os.chdir(r["cwd"])
    a = {"cmd": command, "cls": r["class"], "slots": r["slots"] or None, "timeout": r["cap_s"],
         "idle_min": r["idle_min"], "kill_idle": r["kill_idle"], "min_free_mb": r["min_free_mb"],
         "wait_max": r["wait_max"], "name": r["name"], "priority": r.get("priority") or 0, "relaunch_of": jid,
         "kind": r.get("kind"), "need_mb": r.get("need_mb"), "need_wired_mb": r.get("need_wired_mb"),
         "need_cores": r.get("need_cores"), "drain_max": r.get("drain_max"), "after_mark": r.get("after_mark"), "after_jobs": r.get("after_jobs"), "after_ok": r.get("after_ok"),
         "force_need": r.get("force_need"), "health_rec": r.get("health"), "cases_re": r.get("cases_re"), "yield_to": r.get("yield_to"),
         "no_hold": r.get("no_hold") == "--no-hold", "again": r.get("may_again")}
    if r.get("out") and r["out"] != os.path.join(jobs_dir(), jid + ".out"):
        a["out"] = r["out"]
    i = 0
    while i < len(rest):
        if rest[i] == "--json":
            a["json"] = True
        elif rest[i] == "--start-timeout" and i + 1 < len(rest):
            a["start_timeout"] = float(rest[i + 1])
            i += 1
        else:
            sys.stderr.write(RELAUNCH_USAGE)
            return EX_USAGE
        i += 1
    return start_job(a)


def mb(b):
    return "?" if b is None else "%d" % (b // mem.MIB)


def share_text(r):
    """` | reserved ... now ...` of a running job."""
    v, u = r.get("reserve"), r.get("use") or {}
    if not v:
        return ""
    return " | reserved mem=%sMB wired=%sMB cores=%g (%s); now mem=%sMB peak=%sMB cores=%s%s%s" % (
        mb(v["mem"]), mb(v["wired"]), v["cores"], v["basis"], mb(u.get("mem")), mb(u.get("peak")),
        "?" if u.get("cores") is None else u["cores"],
        "" if v["expect_s"] is None else "; expected end %s" % sched.at(r["started_at"] + v["expect_s"]),
        "; ABOVE ITS RESERVATION of %sMB" % mb(r["over"]["reserved"]) if r.get("over") else "") + unused_text(r, v, u) + may_text(r)


def may_text(r):
    """What may be done to a running job when memory runs out."""
    still = r.get("class") if r.get("class") in ("timing", "measured") else r.get("no_hold")
    return ("; STANDS STILL while %s" % r["held_mem"] if r.get("held_mem") else "; never held still (%s)" % still if still else "") + (
        "; may run again" if r.get("may_again") and not r.get("again") else "; started again once" if r.get("again") else "")


def unused_text(r, v, u):
    first = v.get("first", v["mem"])
    return "; gave back %sMB of the %sMB it was admitted with" % (mb(first - v["mem"]), mb(first)) if first - v["mem"] >= 256 * mem.MIB else ""


def cache_text(w):
    """The part of the memory room that is file cache in use, which admission counts (by admit_clean_share) and no guard does."""
    return "; of mem, %sMB are file cache counted for admission only (admit_clean_share=%g)" % (mb(w.get("clean", 0)), mem.admit_share())


def room_line():
    if not any(live_fit()):
        return ""
    st = sched.settings()
    _, running, w = decision_state(st, note_base=False)
    r = sched.room(w, running, st)
    return "ROOM mem=%sMB wired=%sMB gpu=%sMB cores=%.1f after %d reservation(s); other programs: wired=%sMB, GPU limit %sMB%s" % (
        mb(r["memory"]), mb(r["wired"]), mb(r["gpu"]), r["cores"], len(running), mb(w["wired"]), mb(w["gpu_limit"]), cache_text(w))


def show_profiles(as_json):
    d = os.path.join(home(), "profiles")
    for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if not fn.endswith(".json"):
            continue
        with open(os.path.join(d, fn)) as f:
            p = json.load(f)
        if as_json:
            print(json.dumps(p, sort_keys=True))
            continue
        q = lambda x, u="": "?" if x is None else "%s%s" % (x, u)
        print("PROFILE %-30s n=%d peak=%s booked=%s wired=%s (%s) cores=%s seconds=%s%s machine=%s" % (
            p["kind"], p["n"], q(p["peak_mb"], "MB"), q(p.get("need_mb"), "MB"), q(p["peak_wired_mb"], "MB"), p["wired_src"], q(p["cores"]),
            q(p["seconds"]), " gpu" if p["gpu"] else "", p["machine"]))
    return 0


def restart_line(recs, t, hours=6):
    """Who restarted the GPU lately: one entry per job that saw it, newest first."""
    seen = sorted((r for r in recs if r.get("gpu_restarts") and t - r.get("finished_at", 0) < hours * 3600),
                  key=lambda r: -r["finished_at"])
    if not seen:
        return ""
    return "GPU restarted in the last %d h, by job (a job sees every restart of the machine; by= is what the kernel blamed): %s%s" % (
        hours, "; ".join("%s class=%s %s" % (r["id"], r["class"], gpurestart.words(r["gpu_restarts"], r.get("gpu_by")))
                         for r in seen[:8]), "; and %d more" % (len(seen) - 8) if len(seen) > 8 else "")


def cmd_scrub(argv):
    """`runkit jobs scrub [--apply]`: take the secret values out of the job files that are already there. Names and
    counts are printed, values never."""
    if argv not in ([], ["--apply"]):
        sys.stderr.write("usage: runkit jobs scrub [--apply]   (without --apply: a dry run; this MPK_RUNKIT_HOME only)\n")
        return 0 if argv in (["-h"], ["--help"]) else EX_USAGE
    apply, names, n, bad = bool(argv), {}, {"env": 0, "record": 0, "log": 0}, []
    for fn in sorted(os.listdir(jobs_dir())) if os.path.isdir(jobs_dir()) else []:
        path = os.path.join(jobs_dir(), fn)
        try:
            if fn.endswith(".env.json"):
                with open(path) as f:
                    env = json.load(f)
                clean, left = secrets.split_env(env)
                hit = [k for k in env if secrets.is_secret(k)]
                if hit:
                    n["env"] += 1
                    for k in hit:
                        names[k] = names.get(k, 0) + 1
                    if apply:
                        write_env(path, clean)
            elif fn.endswith(".json"):
                r = read_rec(fn[:-5])
                if not r or classify(r, reap=False)[0] not in FINAL:
                    continue                            # a live supervisor owns it and would write it again
                clean = secrets.redact_argv(r.get("cmd") or [])
                if clean != (r.get("cmd") or []):
                    n["record"] += 1
                    if apply:
                        write_json(rec_path(r["id"]), dict(r, cmd=clean))
            elif fn.endswith(".log"):
                with open(path, encoding="utf-8", errors="surrogateescape") as f:
                    text = f.read()
                clean = secrets.redact(text)
                if clean != text:
                    n["log"] += 1
                    if apply:
                        with open(path, "r+", encoding="utf-8", errors="surrogateescape") as f:    # in place: a writer may hold it open
                            f.write(clean)
                            f.truncate()
        except (OSError, ValueError, AttributeError):
            bad.append(fn)
    for k in sorted(names):
        print("SCRUB name=%s env_files=%d" % (k, names[k]))
    print("SCRUB %s env_files=%d records=%d logs=%d unreadable=%d home=%s" % (
        "applied" if apply else "dry-run", n["env"], n["record"], n["log"], len(bad), home()))
    for fn in bad:
        print("SCRUB unreadable=%s" % fn)
    return 1 if bad else 0


def cmd_jobs(argv):
    if argv and argv[0] == "relaunch":
        return cmd_relaunch(argv[1:])
    if argv and argv[0] == "scrub":
        return cmd_scrub(argv[1:])
    allj, as_json, one, ack, prune = False, False, None, False, None
    report, watch, every, profiles, hosts = False, False, None, False, []
    i = 0
    while i < len(argv):
        x = argv[i]
        if x == "--report":
            report = True
        elif x == "--watch":
            watch = True
        elif x == "--profiles":
            profiles = True
        elif x == "--host" and i + 1 < len(argv):
            hosts.append(argv[i + 1])
            i += 1
        elif x == "--every" and i + 1 < len(argv):
            every = float(argv[i + 1])
            i += 1
        elif x == "--all":
            allj = True
        elif x == "--json":
            as_json = True
        elif x == "--ack-lost":
            ack = True
        elif x == "--job" and i + 1 < len(argv):
            one = argv[i + 1]
            i += 1
        elif x == "--prune" and i + 1 < len(argv):
            prune = float(argv[i + 1])
            i += 1
        elif x in ("-h", "--help"):
            sys.stdout.write(JOBS_USAGE)
            return 0
        else:
            sys.stderr.write(JOBS_USAGE)
            return EX_USAGE
        i += 1
    if hosts and (watch or not report):
        sys.stderr.write("runkit jobs: --host goes with --report. Fix: runkit jobs --report --host NAME, or runkit wait --report --host NAME\n")
        return EX_USAGE
    if profiles:
        return show_profiles(as_json)
    if watch:
        _, _, again_s, every_s = limits()
        said = {}
        try:
            while True:
                for x in due(current_report() + place_report(), said, now(), again_s):
                    print(json.dumps(x, sort_keys=True) if as_json else
                          (place_line if x["format"] == "runkit-queue-place" else report_line)(x), flush=True)
                time.sleep(every or every_s)
        except KeyboardInterrupt:
            return 0
    if hosts:
        import runkit_hosts
        hosts = parse_hosts(hosts)
        return EX_USAGE if hosts is None else runkit_hosts.report(hosts, as_json)
    if report:
        half = "" if as_json else free_line()
        if half:
            print(half)
        for x in current_report():
            print(json.dumps(x, sort_keys=True) if as_json else report_line(x))
        for x in place_report():
            print(json.dumps(x, sort_keys=True) if as_json else place_line(x))
        return 0
    cnt = {"queued": 0, "running": 0, "lost": 0, "finished": 0, "idle": 0}
    unacked = 0
    t = now()
    rows = []
    for r in all_recs():
        if one and r["id"] != one:
            continue
        st, note = classify(r)
        r = read_rec(r["id"]) or r
        if st == "lost" and ack and not r.get("acked"):
            r["acked"] = True
            write_json(rec_path(r["id"]), r)
        if prune is not None and st in FINAL and t - (r.get("finished_at") or t) > prune * 86400:
            for ext in (".json", ".log", ".out", ".env.json", ".cancel"):
                p = os.path.join(jobs_dir(), r["id"] + ext)
                if os.path.exists(p) and (ext != ".out" or p in [r.get("out")] + [k[0] for k in r.get("kept") or []]):
                    os.unlink(p)
            continue
        cnt[st] += 1
        if st == "running" and r.get("idle"):
            cnt["idle"] += 1
        if st == "lost" and not r.get("acked"):
            unacked += 1
        recent = st == "finished" and t - (r.get("finished_at") or 0) < 3600
        if allj or one or st in ("queued", "running") or (st == "lost" and not r.get("acked")) or recent:
            rows.append((r, st, note))
    for r, st, note in rows:
        if as_json:
            show(r, st, note, True)
            continue
        age = int(t - (r.get("started_at") or r["queued_at"]))
        if st == "running":
            extra = "pid=%s age=%ds heartbeat=%ds ago%s" % (r["pid"], age, int(t - r["heartbeat"]),
                                                          " IDLE" if r.get("idle") else "") + share_text(r)
        elif st == "queued":
            extra = "waiter=%s waiting %ds: %s" % (r.get("waiter"), age, note)
            if r.get("fit"):
                extra += "; expected start %s" % (sched.at(r["expected_start"]) if r.get("expected_start") else "unknown")
            if r.get("fix"):
                extra += ". Fix: " + r["fix"]
        elif st == "lost":
            extra = note
        else:
            extra = "outcome=%s rc=%s exit=%s%s" % (r["outcome"], "" if r["rc"] is None else r["rc"], r["exit"],
                                                    (" reason: " + r["reason"]) if r["reason"] else "")
        if note and st == "running":
            extra += " [%s]" % note
        if r.get("gpu_restarts"):
            extra += " " + gpurestart.words(r["gpu_restarts"], r.get("gpu_by"))
        print("%-22s %-8s %-6s %s | %s" % (r["id"], st.upper(), r["class"], " ".join(shlex.quote(c) for c in r["cmd"])[:60],
                                            extra))
    if not as_json:
        if not one:
            for x in current_report():
                print(report_line(x))
            x = timing_report([(r, classify(r, reap=False)[0]) for r in all_recs()], now())
            if x:
                print(timing_line(x))
            import runkit_loosewatch
            line = runkit_loosewatch.line()
            if line:
                print(line)
            line = slot_line()
            if line:
                print(line)
            line = room_line()
            if line:
                print(line)
            line = restart_line(all_recs(), now())
            if line:
                print(line)
        print("JOBS queued=%d running=%d lost=%d finished=%d idle=%d" % (cnt["queued"], cnt["running"], cnt["lost"],
                                                                         cnt["finished"], cnt["idle"]))
    return 1 if unacked and not ack else 0


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "_supervise":
        sys.exit(cmd_supervise(sys.argv[2]))
    if len(sys.argv) >= 2 and sys.argv[1] == "_heavy":
        sys.exit(cmd_heavy(sys.argv[2:], os.environ.get("MPK_RUNKIT_TOOL_PREFIX", "runkit-heavy: ")))
    sys.stderr.write("runkit_jobs.py is a library; use bin/runkit\n")
    sys.exit(EX_USAGE)


# ----------------------------------------------------------------------------------------------- running
RUNNING_USAGE = """runkit running --name NAME [--args REGEX] [--quiet | --json]
  Is a program running? Matches the BASE NAME of the program's file, or of the name it was started with, exactly (and
  REGEX against a blank and its arguments), so a shell, an agent or a script whose command line merely CONTAINS the text never matches (the `pgrep -f` trap).
  Exit 0 = running (pids on stdout unless --quiet), 1 = not running, 2 = usage."""


def running_pids(name, args_re=None):
    """The program is the file that runs, as the system names it, or the name it was started with (a link, `python3`). The text of `ps` is no
    source for either: a path may hold a blank, and cut there `/x/Foo Launcher.app/.../foo-launcher` reads as Foo."""
    rx, hits = re.compile(args_re) if args_re else None, []
    for pid in sorted(sched.procs()):
        if pid == os.getpid():
            continue
        argv = sched.argv_of(pid)
        if name not in (os.path.basename(sched.program_of(pid)), os.path.basename(argv[0]) if argv else ""):
            continue
        if rx and not rx.search(" " + " ".join((argv or [])[1:])):
            continue
        hits.append(pid)
    return hits


def cmd_running(argv):
    name = args_re = None
    quiet = as_json = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--json":
            as_json = True; i += 1; continue
        if a == "--name" and i + 1 < len(argv):
            name = argv[i + 1]; i += 2; continue
        if a == "--args" and i + 1 < len(argv):
            args_re = argv[i + 1]; i += 2; continue
        if a == "--quiet":
            quiet = True; i += 1; continue
        sys.stdout.write(RUNNING_USAGE + "\n")
        return 0 if a in ("-h", "--help") else 2
    if not name:
        sys.stdout.write(RUNNING_USAGE + "\n")
        return 2
    pids = running_pids(name, args_re)
    if as_json:
        print(json.dumps({"format": "runkit.running", "version": 1, "name": name, "args": args_re or "", "running": bool(pids), "pids": pids}))
        return 0 if pids else 1
    if pids and not quiet:
        sys.stdout.write(" ".join(str(p) for p in pids) + "\n")
    return 0 if pids else 1
