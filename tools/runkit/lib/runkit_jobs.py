"""runkit job engine: the job registry, admission (exclusive lock / parallel slots), the run supervisor, `wait`.

One engine behind `runkit start`, `runkit wait`, `runkit jobs` and `runkit-heavy`. Python >= 3.9, standard library only.

A job is a JSON record in $MPK_RUNKIT_HOME/jobs/<id>.json, written atomically by ONE process, its supervisor:

  state    queued | running | finished | lost
  outcome  (when finished/lost) ok | failed | signal | cap | idle-killed | refused | gave-up | stopped | exec-failed | lost
  rc       the job's OWN exit status (null when it never ran or was killed); `exit` is what the wrapper returns
  reason   one sentence for every outcome that is not ok/failed: a kill is never silent
  waiter   pid of the supervisor while queued; pid / pgid of the job while running; heartbeat (unix s) every few seconds

`lost` is never written by the job itself: it is concluded by whoever reads the record and finds that the supervisor
process is gone (queued with a dead waiter, or running with a dead supervisor and no rc).

Admission. An exclusive job (default) takes the heavy lock exclusively, so it waits for every slot job to drain and for
a measured run to end. A slot job (`--slots N`) takes the same lock SHARED plus one of N tokens of its class, so up to N
run side by side and none starts beside an exclusive job. A gate lock held by a waiting exclusive job keeps new slot
jobs out, so slot jobs cannot starve it. Slot jobs also wait for `min_free_mb` of available memory.

Exit codes of the wrapper (a job's own status is in `rc`, never mixed up with these):
  job's own rc 0..123 | 75 gave up waiting | 78 refused by pre_hook | 124 wall cap | 71 killed as idle | 70 lost
  (wait only) | 128+N died of signal N.
"""
import errno, fcntl, json, os, re, shlex, signal, stat, subprocess, sys, threading, time

_here = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, _here)
import runkit_config as cfg  # noqa: E402

EX_OK, EX_NEG, EX_USAGE, EX_INPUT = 0, 1, 2, 3
EX_LOST, EX_IDLE, EX_BUSY, EX_REFUSED, EX_CAP = 70, 71, 75, 78, 124
CLASS_CAPS = {"build": 0, "check": 1800, "test": 3600, "heavy": 3600}   # seconds; 0 = no cap
FINAL = ("finished", "lost")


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
    return conf("heavy", "lock", os.path.join(home(), "heavy.lock"))


def now():
    return time.time()


def new_id():
    return time.strftime("%Y%m%d-%H%M%S") + "-" + os.urandom(2).hex()


def say(prefix, msg):
    sys.stderr.write("%s%s\n" % (prefix, msg))
    sys.stderr.flush()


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

    def __init__(self, d):
        self.d = d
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


def make_record(a):
    """a: dict of parsed options -> a fresh queued record (not yet owned by any process)."""
    cls = a.get("cls") or ("check" if a.get("slots") else "heavy")
    if cls == "measured" and a.get("slots"):
        sys.stderr.write("--class measured is exclusive: it cannot take --slots\n")
        sys.exit(EX_USAGE)
    cap = a.get("timeout")
    if cap is None:
        env = cfg.get("caps", cls, None)
        cap = int(float(env)) if env not in (None, "") else CLASS_CAPS.get(cls, conf("heavy", "timeout", 3600))
        if cls == "heavy" and env in (None, ""):
            cap = conf("heavy", "timeout", 3600)
    return {
        "id": a.get("id") or new_id(), "name": a.get("name") or "", "cmd": a["cmd"], "cwd": os.getcwd(),
        "class": cls, "slots": a.get("slots") or 0, "exclusive": not a.get("slots"), "cap_s": cap,
        "priority": a.get("priority") or 0, "relaunch_of": a.get("relaunch_of") or "",
        "idle_min": a["idle_min"] if a.get("idle_min") is not None else conf("jobs", "idle_min", 20.0),
        "kill_idle": bool(a.get("kill_idle")),
        "output_visible": None, "output_at": None, "min_free_mb": a.get("min_free_mb") if a.get("min_free_mb") is not None
        else conf("heavy", "min_free_mb", 1024 if a.get("slots") else 0),
        "wait_max": a.get("wait_max") if a.get("wait_max") is not None else conf("heavy", "wait_max", 7200),
        "out": a.get("out") or "", "result": a.get("result") or "", "state": "queued", "outcome": "", "reason": "",
        "rc": None, "sig": None, "exit": None, "queued_at": now(), "started_at": None, "finished_at": None,
        "heartbeat": now(), "waiter": None, "pid": None, "pgid": None, "ready": False, "waiting": "",
        "idle": None, "idle_events": 0, "host_pid": os.getpid(),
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


def group_gone(pgid):
    try:
        os.killpg(pgid, 0)
        return False
    except OSError as e:
        return e.errno == errno.ESRCH


def kill_group(pgid, proc, grace):
    """TERM the group, wait up to `grace` s for it to empty, then KILL whatever is left."""
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        pass
    end = time.time() + grace
    while time.time() < end:
        if proc is not None:
            proc.poll()
        if group_gone(pgid):
            return
        time.sleep(0.1)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass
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
    if sys.platform == "darwin":
        out = subprocess.run(["vm_stat"], stdout=subprocess.PIPE, universal_newlines=True).stdout
        ps = re.search(r"page size of (\d+) bytes", out)
        ps = int(ps.group(1)) if ps else 16384

        def pg(n):
            m = re.search(r"Pages %s:\s+(\d+)" % n, out)
            return int(m.group(1)) if m else 0
        return (pg("free") + pg("inactive") + pg("speculative") + pg("purgeable")) * ps / 1048576.0
    try:
        for l in open("/proc/meminfo"):
            if l.startswith("MemAvailable:"):
                return int(l.split()[1]) / 1024.0
    except OSError:
        pass
    return float("inf")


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
            if pid_alive(hp):
                self.busy_val = "a measured batch holds %s (pid %d)" % (self.hold_file, hp)
        except (OSError, ValueError, IndexError):
            pass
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
        for r in all_recs():
            if r["id"] == self.job["id"] or r.get("state") != "running" or r.get("class") == "measured":
                continue
            if r.get("pid"):
                out |= tree_of(rows, r["pid"])
        return out

    def higher_priority_waiter(self):
        """'' or the id of a queued job with a strictly higher priority that contends for the same admission pool
        (an exclusive job contends with everything, slot jobs with exclusive jobs and slot jobs of their class)."""
        t = time.time()
        if self.pri_at and t - self.pri_at < 0.4:
            return self.pri_val
        self.pri_at, self.pri_val = t, ""
        j, mine = self.job, self.job["priority"] or 0
        for r in all_recs():
            if r["id"] == j["id"] or r.get("state") != "queued" or (r.get("priority") or 0) <= mine:
                continue
            if not (j["exclusive"] or r.get("exclusive") or r.get("class") == j["class"]):
                continue
            if classify(r, reap=False)[0] == "queued":
                self.pri_val = r["id"]
                break
        return self.pri_val

    def try_admit(self):
        """-> '' when admitted (locks held), else why it has to wait."""
        j = self.job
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
            if not self._flock("heavy", self.lock, fcntl.LOCK_EX):
                return "the heavy lock is busy (slot jobs draining or another exclusive job running)"
            self._drop("gate")
            return ""
        need = j["min_free_mb"]
        if need and free_mb() < need:
            return "free RAM below the gate (%d MB needed)" % need
        if not self._flock("gate", self.gate, fcntl.LOCK_SH):
            return "an exclusive job is waiting for the slots to drain"
        if not self._flock("heavy", self.lock, fcntl.LOCK_SH):
            self._drop("gate")
            return "an exclusive job is running"
        self._drop("gate")
        os.makedirs(self.slotdir, exist_ok=True)
        cls = re.sub(r"[^A-Za-z0-9_.-]", "_", j["class"])
        for i in range(j["slots"]):
            if self._flock("slot", os.path.join(self.slotdir, "%s.%d" % (cls, i)), fcntl.LOCK_EX):
                j.d["slot"] = i
                return ""
        self._drop("heavy")
        return "all %d slots of class %s are in use" % (j["slots"], j["class"])


# ------------------------------------------------------------------ the queue report (reported, never killed)
# A job that holds the lock or a slot longer than hold_min while others have waited wait_min behind it. CPU use is not
# the question (the idle watchdog counts it as activity): one thread at full speed holds a slot just as well. The limits
# are the reader's ([jobs] in the config), so they apply to jobs that are already running.
def limits():
    """(hold_s, wait_s, again_s, every_s). hold_min 0 turns the report off."""
    return (float(conf("jobs", "hold_min", 6.0)) * 60.0, float(conf("jobs", "wait_min", 2.0)) * 60.0,
            float(conf("jobs", "again_min", 15.0)) * 60.0, max(0.1, float(conf("jobs", "watch_every", 60.0))))


def what_is(r):
    # paths cut to their last part: the script that matters is often behind two wrappers
    return r.get("name") or " ".join(shlex.quote(os.path.basename(c.rstrip("/")) if c.startswith("/") else c)
                                     for c in r.get("cmd") or [])[:90]


def queue_report(records, t, hold_s, wait_s):
    """records: [(record, state)] with the state `classify` gives. -> one dict per job that has held for hold_s while at
    least one job behind it has waited for wait_s. Pure: nothing is read, written or signalled."""
    if not hold_s:
        return []
    queued = [r for r, st in records if st == "queued"]
    exclusive = sorted((r for r in queued if r.get("exclusive")), key=lambda r: r["queued_at"])
    out = []
    for h, st in records:
        if st != "running" or not h.get("started_at") or t - h["started_at"] < hold_s:
            continue
        # behind this job: everything when it or a queued job is exclusive (a queued exclusive job closes the gate to
        # every job that comes after it), else the jobs of its class
        behind = [q for q in queued if exclusive or h.get("exclusive") or q.get("class") == h.get("class")]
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


def current_report():
    """The report over the registry now. Reads only: a lost job is not recorded as lost here."""
    hold_s, wait_s = limits()[:2]
    if not hold_s:
        return []
    out = queue_report([(r, classify(r, reap=False)[0]) for r in all_recs()], now(), hold_s, wait_s)
    if out:
        used = cores_used([x["pid"] for x in out if x["pid"]])
        for x in out:
            x["cores"] = used.get(x["pid"])
    return out


def mins(s):
    return "%d min" % (s / 60.0) if s >= 600 else "%.1f min" % (s / 60.0)


def report_line(x):
    last = x["last_output_s"]
    last = ("output not visible (a terminal or a pipe)" if last == "not visible" else
            "no output since it started" if last is None else "last output %s ago" % mins(last))
    w = x["waiting"]
    line = "QUEUE job %s (%s) class=%s%s has held its %s %s, cores=%s, %s; %d waiting: %s" % (
        x["id"], x["what"], x["class"], " (exclusive)" if x["exclusive"] else "",
        "lock" if x["exclusive"] else "slot", mins(x["held_s"]), "?" if x["cores"] is None else "%.2f" % x["cores"],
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
def output_targets(job):
    """The files where the supervisor can see the job's output: its --out file, else its own stdout/stderr when they
    are regular files. [] for a terminal or a pipe: nothing can be measured there."""
    if job["out"]:
        return [job["out"]]
    out = []
    for fd in (1, 2):
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                out.append(fd)
        except OSError:
            pass
    return out


def output_signature(targets):
    sig = []
    for t in targets:
        try:
            st = os.fstat(t) if isinstance(t, int) else os.stat(t)
            sig.append((st.st_size, st.st_mtime_ns))
        except OSError:
            sig.append(None)
    return sig


# ------------------------------------------------------------------ the supervisor
def finish(job, outcome, exit_code, reason="", rc=None, sig=None, state="finished"):
    job.set(state=state, outcome=outcome, exit=exit_code, reason=reason, rc=rc, sig=sig, finished_at=now(),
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
    job.set(waiter=os.getpid(), heartbeat=now())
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
        r = subprocess.run(shlex.split(pre) + job["cmd"], stdin=subprocess.DEVNULL)
        if r.returncode:
            return finish(job, "refused", r.returncode, "pre_hook refused (exit %d)" % r.returncode)
    poll = min(0.5, float(conf("heavy", "poll", 10)))
    t0, last = time.time(), None
    said, look = {}, 0.0
    while True:
        if stop["sig"]:
            return finish(job, "stopped", 128 + stop["sig"], "runkit stopped by signal %d while queued" % stop["sig"])
        why = adm.try_admit()
        if not job["ready"] or why != (last or ""):
            job.set(ready=True, waiting=why)
        if not why:
            break
        if why != last:
            say(pfx, "job %s waiting (%s) before: %s" % (job["id"], why, " ".join(job["cmd"])))
            last = why
        if time.time() >= look:
            hold_s, wait_s, again_s, every_s = limits()
            look = time.time() + min(every_s, 10.0)
            if hold_s and now() - job["queued_at"] >= wait_s:
                mine = [x for x in current_report() if job["id"] in [q["id"] for q in x["waiting"]]]
                for x in due(mine, said, now(), again_s):
                    say(pfx, "job %s waiting: %s" % (job["id"], report_line(x)))
        if time.time() - t0 >= job["wait_max"]:
            say(pfx, "waited %ds, giving up" % job["wait_max"])
            return finish(job, "gave-up", EX_BUSY, "waited %ds: %s" % (job["wait_max"], why))
        time.sleep(poll)
    # ---- run
    # MPK_RUNKIT_HEAVY_HELD: the heavy lock this job holds, so nested tools do not read their own lock as "another heavy job".
    env = dict(os.environ, MPK_RUNKIT_JOB_ID=job["id"], MPK_RUNKIT_HEAVY_HELD=lock_path())
    kw = {}
    outf = None
    if job["out"]:
        outf = open(job["out"], "ab", buffering=0)
        kw = dict(stdin=subprocess.DEVNULL, stdout=outf, stderr=subprocess.STDOUT)
    try:
        p = subprocess.Popen(job["cmd"], env=env, cwd=job["cwd"] if os.path.isdir(job["cwd"]) else None,
                             start_new_session=True, **kw)
    except OSError as e:
        code = 126 if e.errno == errno.EACCES else 127
        say(pfx, "cannot execute %s: %s" % (job["cmd"][0], e.strerror))
        return finish(job, "exec-failed", code, "cannot execute %s: %s" % (job["cmd"][0], e.strerror), rc=code)
    pgid = p.pid
    seen = output_targets(job)
    job.set(state="running", pid=p.pid, pgid=pgid, started_at=now(), waiting="", output_visible=bool(seen), output_at=None)
    grace = float(os.environ.get("MPK_RUNKIT_HEAVY_GRACE", "5"))
    cap = job["cap_s"]
    idle_s = (job["idle_min"] or 0) * 60.0
    idle_poll = float(conf("jobs", "idle_poll", 10.0))
    t_run, nxt = time.time(), time.time() + idle_poll
    prev_cpu, prev_t, prev_out, active_t = None, None, None, time.time()
    verdict = None      # (outcome, exit, reason)
    out_sig, out_nxt = output_signature(seen), time.time()
    while p.poll() is None:
        try:
            p.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
        t = time.time()
        if stop["sig"]:
            verdict = ("stopped", 128 + stop["sig"], "runkit received signal %d; the job group was terminated" % stop["sig"])
            break
        if cap and t - t_run >= cap:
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
            osz = os.path.getsize(job["out"]) if job["out"] and os.path.exists(job["out"]) else None
            if prev_cpu is None:
                active_t = t
            else:
                dcpu, dt = cpu - prev_cpu, max(t - prev_t, 1e-6)
                if dcpu < 0 or dcpu / dt >= 0.02 or (osz is not None and prev_out is not None and osz != prev_out):
                    active_t = t
            prev_cpu, prev_t, prev_out = cpu, t, osz
            quiet = t - active_t
            if quiet >= idle_s:
                if not job["idle"]:
                    msg = "idle: ~0%% CPU in the whole tree and no output growth for %.1f min" % (quiet / 60.0)
                    job.set(idle={"since": active_t, "msg": msg}, idle_events=(job["idle_events"] or 0) + 1)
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
        kill_group(pgid, p, grace)
        say(pfx, verdict[2])
        if outf:
            outf.close()
        return finish(job, verdict[0], verdict[1], verdict[2], sig=None)
    s = p.returncode
    if outf:
        outf.close()
    if s < 0:
        return finish(job, "signal", 128 - s, "job died of signal %d" % -s, sig=-s)
    return finish(job, "ok" if s == 0 else "failed", s, "", rc=s)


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
    rec.update(state="lost", outcome="lost", reason=why, finished_at=now(), exit=EX_LOST)
    write_json(rec_path(rec["id"]), rec)


def all_recs():
    out = []
    for fn in sorted(os.listdir(jobs_dir())):
        if fn.endswith(".json") and not fn.endswith(".env.json"):
            try:
                with open(os.path.join(jobs_dir(), fn)) as f:
                    out.append(json.load(f))
            except (OSError, ValueError):
                pass
    return out


# ------------------------------------------------------------------ command line: shared option parsing
def parse_run_opts(argv, usage):
    a = {"cmd": None}
    i = 0
    flags = {"--timeout": ("timeout", int), "--wait-max": ("wait_max", int), "--slots": ("slots", int),
             "--class": ("cls", str), "--min-free-mb": ("min_free_mb", int), "--idle-min": ("idle_min", float),
             "--result": ("result", str), "--name": ("name", str), "--priority": ("priority", int), "--out": ("out", str),
             "--start-timeout": ("start_timeout", float)}
    while i < len(argv):
        x = argv[i]
        if x == "--":
            a["cmd"] = argv[i + 1:]
            break
        if x in flags:
            if i + 1 >= len(argv):
                sys.stderr.write("missing value for %s\n" % x)
                sys.exit(EX_USAGE)
            k, ty = flags[x]
            try:
                a[k] = ty(argv[i + 1])
            except ValueError:
                sys.stderr.write("bad value for %s: %s\n" % (x, argv[i + 1]))
                sys.exit(EX_USAGE)
            i += 2
        elif x == "--kill-idle":
            a["kill_idle"] = True
            i += 1
        elif x == "--json":
            a["json"] = True
            i += 1
        elif x in ("-h", "--help"):
            sys.stdout.write(usage)
            sys.exit(0)
        else:
            a["cmd"] = argv[i:]
            break
    if not a["cmd"]:
        sys.stderr.write(usage)
        sys.exit(EX_USAGE)
    if a.get("slots") is not None and a["slots"] < 1:
        sys.stderr.write("--slots needs N >= 1\n")
        sys.exit(EX_USAGE)
    return a


HEAVY_USAGE = """runkit-heavy [options] [--] COMMAND...
  Run COMMAND once the machine allows it, in its own process group, registered as a job (see `runkit jobs`).
  --timeout S      wall cap in seconds (0 = none). Default by class: build none, check 1800, test 3600, other 3600.
  --class C        job class: picks the default cap and names the slot pool. Standard classes: measured (exclusive,
                   everything else on the host waits; only this class counts as a measured run), check, build, io.
                   Other names (test, ...) are allowed. A command line containing --bench does not make a job measured.
  --priority P     integer, default 0: when the machine frees up, the highest priority queued job starts first
  --slots N        non-exclusive: up to N jobs of this class run side by side; never beside an exclusive job
  --min-free-mb M  slot jobs wait until M MB are available (default 1024; exclusive jobs: off)
  --wait-max S     give up waiting for the machine after S seconds (exit 75)
  --idle-min M     report the job as idle after M minutes of ~0% CPU and no output growth (default 20; 0 = off)
  --kill-idle      kill an idle job (exit 71) instead of only reporting it
  --out FILE       send the job's output to FILE (also watched for growth by the idle check)
  --result FILE    write id, outcome, job_rc, exit, reason as key=value lines when done
Exit: the job's own status 0..123 | 75 gave up waiting | 78 refused by pre_hook | 124 wall cap | 71 idle kill |
128+N signal N. `--result` tells a wrapper status from the job's own (job_rc is empty unless the job really exited).
"""
START_USAGE = """runkit start [options] [--] COMMAND...
  Start COMMAND in the background as a registered job. Returns only when the job is running or queued behind a LIVE
  waiter, and prints that state: `JOB <id> state=running pid=N ...` or `JOB <id> state=queued waiter=N waiting=...`.
  Options: those of runkit-heavy, plus --name NAME, --start-timeout S (default 30), --json.
  Exit: 0 started/queued | 6 could not start (the job is recorded as lost) | 7 refused by pre_hook | 2 usage.
  Wait for it with `runkit wait --job ID`; list jobs with `runkit jobs`.
"""


def env_path(jid):
    return os.path.join(jobs_dir(), jid + ".env.json")


def save_env(jid):
    """The environment the job is started with, kept private (0600): `jobs relaunch` re-runs from this, never from ps."""
    p = env_path(jid)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(dict(os.environ), f, sort_keys=True)


def cmd_heavy(argv, pfx):
    a = parse_run_opts(argv, HEAVY_USAGE)
    job = Job(make_record(a))
    job._save()
    save_env(job["id"])
    return execute(job, True, pfx)


def cmd_supervise(jid):
    rec = read_rec(jid)
    if not rec or rec["state"] != "queued":
        return EX_INPUT
    sys.stdout = sys.stderr = open(os.path.join(jobs_dir(), jid + ".log"), "a", buffering=1)
    return execute(Job(rec), False, "runkit: ")


def cmd_start(argv):
    a = parse_run_opts(argv, START_USAGE)
    return start_job(a)


def start_job(a):
    rec = make_record(a)
    save_env(rec["id"])
    if not rec["out"]:
        rec["out"] = os.path.join(jobs_dir(), rec["id"] + ".out")
    rec["waiter"] = None
    write_json(rec_path(rec["id"]), rec)
    me = os.path.realpath(__file__)
    sup = subprocess.Popen([sys.executable, me, "_supervise", rec["id"]], stdin=subprocess.DEVNULL,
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
    show(r, st, note, a.get("json"))
    if st == "lost":
        return 6
    if st == "finished" and r.get("outcome") == "refused":
        return 7
    return 0


def show(r, st, note, as_json=False):
    if as_json:
        d = dict(r, state=st, note=note, format="runkit-job", version=1)
        print(json.dumps(d, sort_keys=True))
        return
    bits = ["JOB %s state=%s" % (r["id"], st)]
    if st == "running":
        bits.append("pid=%s" % r["pid"])
    if st in ("running", "queued"):
        bits.append("supervisor=%s" % r.get("waiter"))
    if st == "queued":
        bits.append('waiting="%s"' % r.get("waiting", ""))
    if st == "finished":
        bits.append("outcome=%s rc=%s exit=%s" % (r["outcome"], "" if r["rc"] is None else r["rc"], r["exit"]))
    if st == "lost":
        bits.append('reason="%s"' % note)
    bits.append("class=%s" % r["class"])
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
  --timeout S  give up after S seconds (default: wait forever)
Exit: 0 done (job: finished with its own rc 0) | 1 job finished with a non-zero rc | 70 job LOST | 71 job killed as
idle | 124 job killed by its wall cap | 75 --timeout expired, still waiting | 3 no such job | 2 usage.
Other job outcomes (refused 78, gave up 75, signal 128+N) are returned as that code; `rc=` in the line is the job's own.
"""


def cmd_wait(argv):
    sel, val, timeout, poll = None, None, None, None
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
runkit jobs [--all] [--json] [--job ID] [--ack-lost] [--prune DAYS]
runkit jobs --report [--json]          only the queue report, one line (or JSON object) per holder; reads, changes nothing
runkit jobs --watch [--every S]        print each report as it appears, again only after [jobs] again_min; ends on Ctrl-C
  Queue report: a job that has held the lock or a slot for [jobs] hold_min (default 6; 0 = off) while a job behind it has
  waited wait_min (default 2): minutes held, cores really used (CPU time over 1 s), last output, class, who waits and for
  how long, and the queued exclusive job when one closes the queue. `runkit jobs` shows the same lines, and
  `runkit wait --report` ends at the first one. Nothing is ever stopped. This machine's registry only: for another
  machine run the same command there (runkit-ssh HOST runkit jobs --report).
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
  (jobs/<id>.env.json, mode 0600), class, slots, priority, caps. Never rebuilt from a `ps` line (which truncates,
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
    os.environ.clear()
    os.environ.update(env)
    os.chdir(r["cwd"])
    a = {"cmd": list(r["cmd"]), "cls": r["class"], "slots": r["slots"] or None, "timeout": r["cap_s"],
         "idle_min": r["idle_min"], "kill_idle": r["kill_idle"], "min_free_mb": r["min_free_mb"],
         "wait_max": r["wait_max"], "name": r["name"], "priority": r.get("priority") or 0, "relaunch_of": jid}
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


def cmd_jobs(argv):
    if argv and argv[0] == "relaunch":
        return cmd_relaunch(argv[1:])
    allj, as_json, one, ack, prune = False, False, None, False, None
    report, watch, every = False, False, None
    i = 0
    while i < len(argv):
        x = argv[i]
        if x == "--report":
            report = True
        elif x == "--watch":
            watch = True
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
    if watch:
        _, _, again_s, every_s = limits()
        said = {}
        try:
            while True:
                for x in due(current_report(), said, now(), again_s):
                    print(json.dumps(x, sort_keys=True) if as_json else report_line(x), flush=True)
                time.sleep(every or every_s)
        except KeyboardInterrupt:
            return 0
    if report:
        for x in current_report():
            print(json.dumps(x, sort_keys=True) if as_json else report_line(x))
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
            for ext in (".json", ".log", ".out", ".env.json"):
                p = os.path.join(jobs_dir(), r["id"] + ext)
                if os.path.exists(p) and (ext != ".out" or r.get("out") == p):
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
                                                          " IDLE" if r.get("idle") else "")
        elif st == "queued":
            extra = "waiter=%s waiting %ds: %s" % (r.get("waiter"), age, note)
        elif st == "lost":
            extra = note
        else:
            extra = "outcome=%s rc=%s exit=%s%s" % (r["outcome"], "" if r["rc"] is None else r["rc"], r["exit"],
                                                    (" reason: " + r["reason"]) if r["reason"] else "")
        if note and st == "running":
            extra += " [%s]" % note
        print("%-22s %-8s %-6s %s | %s" % (r["id"], st.upper(), r["class"], " ".join(shlex.quote(c) for c in r["cmd"])[:60],
                                            extra))
    if not as_json:
        if not one:
            for x in current_report():
                print(report_line(x))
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
  Is a program running? Matches the BASENAME OF ARGV[0] exactly (and REGEX against the rest of its arguments), so a
  shell, an agent or a script whose command line merely CONTAINS the text never matches (the `pgrep -f` trap).
  Exit 0 = running (pids on stdout unless --quiet), 1 = not running, 2 = usage."""


def running_pids(name, args_re=None, table=None):
    rx = re.compile(args_re) if args_re else None
    if table is None:
        out = subprocess.run(["ps", "-axww", "-o", "pid=,args="], stdout=subprocess.PIPE, universal_newlines=True).stdout
        table = []
        for l in out.splitlines():
            parts = l.strip().split(None, 1)
            if len(parts) == 2 and parts[0].isdigit():
                table.append((int(parts[0]), parts[1]))
    me = os.getpid()
    hits = []
    for pid, args in table:
        if pid == me:
            continue
        a0, _, rest = args.partition(" ")
        if os.path.basename(a0) != name:
            continue
        if rx and not rx.search(" " + rest):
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
