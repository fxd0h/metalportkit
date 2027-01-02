"""Admission by memory for the runkit job engine: start every job that fits, not a fixed number of slots.

Used by runkit_jobs.py for the classes `auto` (the default of runkit start), `timing`, `gpu` and `cpu` (runkit-heavy / runkit start --class gpu ...). Parts:

  probes     per-process memory (phys_footprint), CPU time, GPU time (macOS: libproc and ioreg, no root needed)
  profiles   what each kind of job needed in its last runs: $MPK_RUNKIT_HOME/profiles/<kind>.<machine>.json
  Meter      samples a running job's process tree and writes its profile when it ends
  plan()     PURE: (waiting jobs, running jobs, world) -> who starts now, and why each other one waits

Accounting (plan). A job takes minutes to reach its peak, so each admitted job RESERVES its known peak plus a margin.
What is in use now already contains the memory the jobs hold, so that part (the credit) is taken out before the
reservations are added: each job counts once, as the larger of its reservation and its real use. Kept apart:
  wired     system wired + reservations leaves the pre-flight floor of runkit_mem.py (wired memory cannot be paged out)
  gpu       GPU memory in use + reservations of the GPU jobs stays in the GPU limit (iogpu.wired_limit_mb, read each time)
  memory    available memory - what the jobs may still grow leaves the runtime floor of runkit_mem.py
  cores     cores of the jobs side by side <= the cores of the machine + cpu_over_pct
Everything other programs use is in the first number, and nobody touches those programs.

What a job wires cannot be read per process. The wired credit is therefore never more than what the system's wired memory
grew since the jobs began, minus what the other programs' memory grew: an error makes a job wait, it does not start one.
For the profile, wired growth is attributed to a job only when no other registered GPU job ran beside it and wired
memory came back when it ended; otherwise the figure is `null` ("not attributable") and the job's whole footprint is
reserved as wired.

Order: priority, then arrival. A job may pass an older one that cannot start yet:
  - an older job that waits for memory or cores: freely for pass_s seconds; after that only a job that leaves room for
    the older one, or that is expected to end before any job the older one waits for;
  - a timing job (runs alone, waits until the others end): only a job whose expected time ends before the PROMISE, the
    moment the last job the timing job waits for is expected to end. Jobs that passed do not move the promise. While a job
    of unknown duration runs, the promise is pass_s after the timing job was queued. An unknown duration never passes.
Cores that come free are HELD for a job that lacks cores and nothing else, against every job of lower priority at once and
against the others after cores_wait_s: one of them starts only when it surely ends before the held job could start, or takes
cores that job will not need then. While the end of a job it waits for is not known, none passes. Nothing is held for a job
that waits for memory, for a timing job, or for something outside this plan (a program it yields to, a measured run).
Jobs older than a timing job go before it, so a stream of timing jobs cannot starve the others either.

Settings: env MPK_RUNKIT_SCHED_<KEY> or [sched]: give_back_s 180, give_back_guess_s 45, unused_s 60 (memory not used for so long is given back; 0 = never), margin_pct 10, margin_mb 128, unknown_mb (0 = 25 % of RAM, at most 8192),
large_pct 12.5 (a job above this share of RAM is large: it does not run beside a first run), cpu_over_pct 15,
pass_s 120, cores_wait_s 120 (a job that waits for cores alone holds the ones that come free after this long), poll 1.0, history 10,
red_min_s 60 (a red run shorter than this is no proof of what a kind needs), hold 1 (0: no job is ever held still, so all known peaks
must fit side by side), hold_step_mb 1024 (what one job may grow between two looks), hold_idle_s 30, slow_pct 70 (a job may be this much slower
than its recorded runs), core_share_pct 50 (no job books more of the cores than this), small_pct 6.25 and starve_s 600 (a job below this share of
RAM with at most 2 cores passes an older one that waits, for this long). The memory floors are those of [memguard] (runkit_mem.py)."""
import ctypes, fcntl, glob, hashlib, json, os, platform, re, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import runkit_config as cfg
import runkit_mem as mem
import runkit_book as book

MIB = 1 << 20
CLASSES = ("auto", "timing", "gpu", "cpu")
DARWIN = sys.platform == "darwin"


def settings():
    g = lambda k, d: float(cfg.get("sched", k, d))
    return dict(margin_pct=g("margin_pct", 10), margin_mb=g("margin_mb", 128), unknown_mb=g("unknown_mb", 0),
                large_pct=g("large_pct", 12.5), cpu_over_pct=g("cpu_over_pct", 15), pass_s=g("pass_s", 120),
                cores_wait_s=g("cores_wait_s", 120),
                poll=g("poll", 1.0), history=int(g("history", 10)),
                red_min_s=g("red_min_s", 60), hold=g("hold", 1), hold_step_mb=g("hold_step_mb", 1024), hold_idle_s=g("hold_idle_s", 30),
                slow=g("slow_pct", 70) / 100.0, core_share=g("core_share_pct", 50) / 100.0, small_pct=g("small_pct", 6.25),
                starve_s=g("starve_s", 600), near_pct=g("near_pct", 10), guard=mem.settings())


# ------------------------------------------------------------------ probes: processes
class _Short(ctypes.Structure):          # struct proc_bsdshortinfo
    _fields_ = [("pid", ctypes.c_uint32), ("ppid", ctypes.c_uint32), ("pgid", ctypes.c_uint32),
                ("status", ctypes.c_uint32), ("comm", ctypes.c_char * 16), ("rest", ctypes.c_uint32 * 8)]


class _Rusage(ctypes.Structure):         # struct rusage_info_v4
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in (
        "user", "system", "pkg", "intr", "pageins", "wired", "resident", "footprint", "start", "exit", "c_user",
        "c_system", "c_pkg", "c_intr", "c_pageins", "c_elapsed", "dread", "dwrite", "q0", "q1", "q2", "q3", "q4", "q5",
        "q6", "billed", "serviced", "lwrites", "peak_footprint", "instr", "cycles", "benergy", "senergy", "ipeak",
        "runnable")]


_lib, _tick = None, 0.0
if DARWIN:
    try:
        _lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        _tb = (ctypes.c_uint32 * 2)()
        ctypes.CDLL(None).mach_timebase_info(ctypes.byref(_tb))
        _tick = _tb[0] / _tb[1] / 1e9      # seconds per mach time unit (what proc_pid_rusage counts in)
    except (OSError, AttributeError):
        _lib = None


def _stat(pid):
    try:
        s = open("/proc/%d/stat" % pid).read()
    except OSError:
        return None
    return [s[s.index("(") + 1:s.rindex(")")]] + s[s.rindex(")") + 2:].split()


def procs():
    """{pid: (ppid, name)} of every process that is not a zombie."""
    out = {}
    if _lib:
        n = _lib.proc_listallpids(None, 0) + 256
        buf = (ctypes.c_int * n)()
        n = _lib.proc_listallpids(buf, ctypes.sizeof(buf))
        i = _Short()
        for pid in buf[:max(n, 0)]:
            if pid and _lib.proc_pidinfo(pid, 13, ctypes.c_uint64(0), ctypes.byref(i), ctypes.sizeof(i)) > 0 and i.status != 5:
                out[pid] = (i.ppid, i.comm.decode("utf-8", "replace"))
        if out:
            return out
    if os.path.isdir("/proc/self"):
        for d in os.listdir("/proc"):
            s = _stat(int(d)) if d.isdigit() else None
            if s and s[1] != "Z":
                out[int(d)] = (int(s[2]), s[0])
        return out
    r = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], stdout=subprocess.PIPE, universal_newlines=True).stdout
    for l in r.splitlines():
        f = l.split(None, 2)
        out[int(f[0])] = (int(f[1]), os.path.basename(f[2]) if len(f) > 2 else "")
    return out


def program_of(pid):
    """The path of the file that a process runs, or '' (gone, or not ours to read)."""
    if _lib:
        b = ctypes.create_string_buffer(4096)
        n = _lib.proc_pidpath(pid, b, ctypes.sizeof(b))
        return os.fsdecode(b.raw[:n]) if n > 0 else ""
    try:
        p = os.readlink("/proc/%d/exe" % pid)
    except OSError:
        return ""
    return p[:-len(" (deleted)")] if p.endswith(" (deleted)") else p


def argv_of(pid):
    """The arguments of a process one by one, argv[0] first, or None (gone, or not ours to read)."""
    if not _lib:
        try:
            with open("/proc/%d/cmdline" % pid, "rb") as f:
                b = f.read()
        except OSError:
            return None
        return [os.fsdecode(x) for x in b[:-1].split(b"\0")] if b else None
    mib, size = (ctypes.c_int * 3)(1, 49, pid), ctypes.c_size_t(1 << 20)       # KERN_PROCARGS2: argc, path, zeros, argv
    b = ctypes.create_string_buffer(size.value)
    if ctypes.CDLL(None).sysctl(mib, 3, b, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0 or size.value < 5:
        return None
    raw = b.raw[:size.value]
    return [os.fsdecode(x) for x in raw[raw.index(b"\0", 4):].lstrip(b"\0").split(b"\0")[:int.from_bytes(raw[:4], sys.byteorder)]] if b"\0" in raw[4:] else None


def usage(pid):
    """-> dict(mem, rss, peak: bytes; cpu: seconds with reaped children; start) or None (gone, or not ours to read)."""
    if _lib:
        u = _Rusage()
        if _lib.proc_pid_rusage(pid, 4, ctypes.byref(u)) != 0:
            return None
        return dict(mem=u.footprint, rss=u.resident, peak=u.peak_footprint, start=u.start,
                    cpu=(u.user + u.system + u.c_user + u.c_system) * _tick)
    s = _stat(pid)
    if not s:
        return None
    try:
        rss = int(open("/proc/%d/statm" % pid).read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, IndexError, ValueError):
        rss = 0
    return dict(mem=rss, rss=rss, peak=rss, start=int(s[20]), cpu=sum(map(int, s[12:16])) / float(os.sysconf("SC_CLK_TCK")))


def start_of(pid):
    u = usage(pid) if pid else None
    return u["start"] if u else None


def same_process(pid, start):
    """Is `pid` still the process that began at `start`? (a reused pid is not)"""
    return bool(pid) and start is not None and start_of(pid) == start


def tree(table, root):
    kids = {}
    for p, (pp, _) in table.items():
        kids.setdefault(pp, []).append(p)
    seen, todo = set(), [root]
    while todo:
        p = todo.pop()
        if p not in seen and p in table:
            seen.add(p)
            todo.extend(kids.get(p, []))
    return seen


def gpu_times():
    """{pid: GPU nanoseconds so far} from the GPU driver's client list. Test hook: MPK_RUNKIT_GPU_TIMES_FAKE=F, `pid ns` lines."""
    f = os.environ.get("MPK_RUNKIT_GPU_TIMES_FAKE")
    if f:
        try:
            return dict((int(a), int(b)) for a, b in (l.split() for l in open(f) if len(l.split()) == 2))
        except (OSError, ValueError):
            return {}
    out = {}
    if DARWIN:
        for part in mem._run(["ioreg", "-l", "-w0", "-r", "-c", "AGXDeviceUserClient"]).split("+-o ")[1:]:
            m = re.search(r'"IOUserClientCreator" = "pid (\d+)', part)
            if m:
                p = int(m.group(1))
                out[p] = out.get(p, 0) + sum(map(int, re.findall(r'"accumulatedGPUTime"=(\d+)', part)))
    return out


class Activity(object):
    """Is a job doing anything a CPU reading does not show? GPU work done for its tree, or its child processes change
    (a runner that starts one short test after another). `sleep` children do not count: a loop that only sleeps is idle."""

    def __init__(self):
        self.kids, self.gpu, self.t = None, None, time.time()

    def look(self, root):
        """-> '' or what was seen since the last look."""
        t = procs()
        tr = tree(t, root)
        kids = set(p for p in tr if t[p][1] not in ("sleep", "ps", "ioreg"))
        g = gpu_times()
        gpu = sum(g.get(p, 0) for p in tr)
        now, why = time.time(), ""
        if self.kids is not None:
            if kids != self.kids:
                why = "child processes change"
            elif gpu - self.gpu > 0.002 * 1e9 * max(now - self.t, 1e-3):       # 0.2 % of the time
                why = "GPU work"
        self.kids, self.gpu, self.t = kids, gpu, now
        return why


class Idle(object):
    """For how long has a job done nothing? Only watched time counts: a gap between two looks (the machine slept, the watcher got no
    core) adds two looks at most, and CPU work in a gap is measured against that, not against the whole gap."""

    def __init__(self, every, t):
        self.every, self.quiet, self.prev, self.t = every, 0.0, None, t

    def step(self, t, cpu, other, out, wants_core):
        """cpu: CPU seconds of the tree so far; other: activity of another kind; out: the output's signature; wants_core: a process of the tree
        is ready to run, so it waits for the machine. -> idle seconds."""
        dt = min(max(t - self.t, 1e-6), 2.0 * self.every)
        if self.prev is None:
            busy = True
        else:
            dcpu, was = cpu - self.prev[0], self.prev[1]
            busy = other or wants_core or dcpu < 0 or dcpu / dt >= 0.02 or (out is not None and was is not None and out != was)
        self.quiet = 0.0 if busy else self.quiet + dt
        self.prev, self.t = (cpu, out), t
        return self.quiet


# ------------------------------------------------------------------ profiles
WRAPPERS = ("env", "nice", "nohup", "time", "caffeinate", "sudo", "exec", "command")
SHELLS = ("sh", "bash", "zsh", "dash", "python", "python3", "perl", "ruby")


def kind_of(cmd):
    """A stable name for the kind of job a command line is, when --kind does not give one: program and sub-command,
    without paths; a script text (`sh -c TEXT`) is named by a hash of it."""
    a = list(cmd)
    while a and (os.path.basename(a[0]) in WRAPPERS or re.match(r"^\w+=", a[0]) or (a[0].startswith("-") and len(a) > 1)):
        a = a[1:]
        while a and re.match(r"^\d+$", a[0]):         # nice -n 10
            a = a[1:]
    if not a:
        return "job"
    out = [os.path.basename(a[0])]
    if re.sub(r"[\d.]+$", "", out[0]) in SHELLS:
        if len(a) > 2 and re.match(r"^-\w*[ce]$", a[1]):
            return "%s-%s" % (out[0], hashlib.sha1(a[2].encode()).hexdigest()[:8])
        a = [x for x in a[1:] if not x.startswith("-")]
        out = [os.path.basename(a[0])] if a else out
    if len(a) > 1 and re.match(r"^[A-Za-z][\w.:-]*$", a[1]):
        out.append(a[1])
    return " ".join(out)


def stem(kind):
    """A kind without what changes from one try to the next: numbers, hashes, a tag like v2 or try3."""
    words = [w for w in re.split(r"[-_ .:/]+", kind) if not re.match(r"^(v|try|run|t|r|pr)?\d+$|^(?=.*\d)[0-9a-f]{6,}$", w)]
    return "-".join(re.sub(r"\d+$", "", w) for w in words).lower()


def near_kind(kind, known):
    """The known kind that this new one seems to be, or None. A new name for each try is a first run each time: nothing is learnt."""
    s = stem(kind)
    return None if kind in known or not s else next((k for k in sorted(known, key=len) if stem(k) == s), None)


def known_kinds(mach):
    try:
        names = os.listdir(os.path.dirname(profile_path("x", mach)))
    except OSError:
        return []
    out = []
    for n in names:
        if n.endswith("." + mach + ".json"):
            out.append(n[:-len("." + mach + ".json")][:-7])         # without the hash of profile_path
    return out


def machine(snap=None):
    ms = (snap or mem.snapshot(gpu=False))["memsize"] // MIB
    return "%s-%dMB-%dc" % (platform.machine(), ms, ncpu())


def ncpu():
    return mem._fake().get("ncpu") or os.cpu_count() or 1


def file_kind(kind):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", kind)[:60]


def profile_path(kind, mach):
    d = os.path.join(cfg.home(), "profiles")
    os.makedirs(d, exist_ok=True)
    k = file_kind(kind)
    return os.path.join(d, "%s-%s.%s.json" % (k, hashlib.sha1(kind.encode()).hexdigest()[:6], mach))


def _locked(path, fn):
    """Read-change-write of a JSON file under its own lock."""
    with open(path + ".lock", "a") as l:
        fcntl.flock(l, fcntl.LOCK_EX)
        try:
            with open(path) as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = None
        d = fn(d)
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "w") as f:
            json.dump(d, f, sort_keys=True, indent=1)
        os.replace(tmp, path)
    return d


def record(kind, mach, run, keep=10):
    """Add one run: dict(id, mem_mb, wired_mb|None, wired_src, cores, seconds, gpu, full, end, at). `full` = it ended by
    itself with success; a run that failed or was stopped only shows a lower limit: it can raise the figures, never set
    them. `end`: how_it_ended(), absent in a sample taken while it runs; red_proofs() counts the red ones."""
    def change(d):
        d = d or {"format": "runkit-job-profile", "version": 1, "kind": kind, "machine": mach, "n": 0, "runs": []}
        # the peaks of complete runs, longer than the runs themselves are kept: a percentile of ten is their maximum
        peaks = d.get("peaks") or [[r["id"], r["mem_mb"]] for r in d["runs"] if r["full"]]
        peaks = [x for x in peaks if x[0] != run["id"]] + ([[run["id"], run["mem_mb"]]] if run["full"] else [])
        d["runs"] = [r for r in d["runs"] if r.get("id") != run["id"]] + [run]
        full = [r for r in d["runs"] if r["full"]]
        red = [r for r in d["runs"] if not r["full"] and r.get("end") == "red"]
        part = [r for r in d["runs"] if not r["full"] and r.get("end") != "red"]
        for r in full[:-10] + red + part:
            r.pop("curve", None)            # these files are read often: the curves of the last ten complete runs are enough
        d["runs"] = sorted(full[-keep:] + red[-keep:] + part[-3:], key=lambda r: r["at"])     # stops do not push reds out
        if run["full"]:
            d["n"] += 1
        d.update(summary(d["runs"]))
        d["peaks"] = peaks[-PEAKS:]
        d["need_mb"] = need_mb(d["peaks"], d["runs"], run)
        return d
    return _locked(profile_path(kind, mach), change)


PEAKS = 40


def need_mb(peaks, runs, last):
    """The peak that admission books for a kind (MB): the 95th percentile (nearest rank) of its last complete runs, so one
    outlier of twenty does not book the machine for all that follow. At once larger when the newest run, however it ended,
    went over that; and never under a run that was stopped or failed and is still kept, which only shows a lower limit."""
    v = sorted(x[1] for x in peaks)
    over = [last["mem_mb"]] + [r["mem_mb"] for r in runs if not r["full"]]
    return max([v[(len(v) * 95 + 99) // 100 - 1] if v else 0] + [x for x in over if x is not None])


def summary(runs):
    """The figures admission uses: the highest of the kept runs, so one light run does not hide a heavy one."""
    full = [r for r in runs if r["full"]]
    top = lambda rs, k: max([r[k] for r in rs if r.get(k) is not None] or [None], key=lambda x: x if x is not None else -1)
    last = [r for r in runs if r.get("wired_mb") is not None]
    gpu = any(r.get("gpu") for r in runs)
    return {"peak_mb": top(runs, "mem_mb"), "peak_wired_mb": top(last, "wired_mb"), "gpu": gpu,
            "wired_src": last[-1]["wired_src"] if last else ("not attributable" if gpu else "no GPU use seen"),
            "cores": top(full, "cores"), "cores_mean": top(full, "cores_mean"), "seconds": top(full, "seconds")}


def how_it_ended(status, stopped=False):
    """'ok', 'red' (ended by itself with a code of its own) or 'cut' (killed, timed out, guard-stopped, not started).
    status: as Popen.returncode. 124 and up (a shell's timeout, not found, 128+signal) and runkit's own stop codes,
    which a nested runkit passes on, are no code of the job's own."""
    if stopped or status < 0 or status >= 124 or status in (71, 75, mem.EXIT_ABORT):
        return "cut"
    return "red" if status else "ok"


def red_proofs(prof, declared_mb, st):
    """How many red runs vouch for a declared need: 0 unless at least two do and no run of the kind, however it ended,
    went over it by more than 10 %. A run much shorter than the others (a compile error) proves nothing."""
    runs = (prof or {}).get("runs") or []
    if any((r.get("mem_mb") or 0) > declared_mb * 1.1 for r in runs):
        return 0
    longest = max([r.get("seconds") or 0 for r in runs] or [0])
    n = len([r for r in runs if r.get("end") == "red" and (r.get("seconds") or 0) >= max(st["red_min_s"], longest / 2.0)])
    return n if n >= 2 else 0


def profile(kind, mach):
    try:
        with open(profile_path(kind, mach)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def needs(cls, prof, memsize, cores_n, declared_mb=None, declared_wired_mb=None, declared_cores=None, st=None, force=False):
    """What to reserve for one job -> dict(mem, wired: bytes; cores; expect_s|None; basis: measured|declared|guess|
    "declared, N red runs measured")."""
    st = st or settings()
    with_margin = lambda mb: int(mb * (1 + st["margin_pct"] / 100.0) + st["margin_mb"]) * MIB
    p = dict(prof or {})
    if p.get("need_mb"):                     # peak_mb stays what the kind reached; a profile of before has only that
        p["peak_mb"] = p["need_mb"]
    # auto: the profile knows whether this kind uses the GPU; before the first run assume that it does (the careful side)
    gpu = cls == "gpu" or bool(p.get("gpu")) or (cls == "auto" and not p.get("n"))
    if p.get("n"):
        basis, m = "measured", with_margin(p["peak_mb"])
    elif declared_mb:
        basis, m = "declared", with_margin(max(declared_mb, p.get("peak_mb") or 0))
        k = red_proofs(p, declared_mb, st)
        if k:
            basis = "declared, %d red runs measured" % k
    else:
        basis = "guess"
        g = int((st["unknown_mb"] or min(memsize / MIB * 0.25, 8192))) * MIB
        m = max(g, with_margin(p["peak_mb"]) if p.get("peak_mb") else 0)
    if force and declared_mb:
        basis, m = "forced", with_margin(declared_mb)
    if p.get("n") and p.get("peak_wired_mb") is not None:
        w = with_margin(p["peak_wired_mb"])
    elif declared_wired_mb is not None:
        w = with_margin(declared_wired_mb)
    else:
        w = m if gpu else max(int(m * 0.05), 64 * MIB)
    # memory that is not there ends a program, cores that are not there make it slower: book what it uses on average, not its busiest tenth
    c = declared_cores or p.get("cores_mean") or p.get("cores") or (1.0 if cls == "gpu" else cores_n / 2.0)
    full = max(float(declared_cores or 0), float(p.get("cores") or 0), float(c))       # what the job is told it may use
    s = p.get("seconds") if p.get("n") else None
    share = cores_n if cls == "timing" else max(1.0, cores_n * st["core_share"])
    return dict(mem=max(m, w), wired=w, cores=round(min(float(c), share), 2), cores_all=round(min(full, cores_n), 2), basis=basis, uses_gpu=gpu,
                expect_s=None if s is None else round(s * 1.2 + 2, 1))


# ------------------------------------------------------------------ the meter of one running job
class Meter(object):
    """Samples a job's tree: footprint (it includes the job's own GPU allocations), CPU, GPU time, and the growth of the
    system's wired memory. `others_gpu` is told by the caller at each sample: did another registered job use the GPU?"""

    def __init__(self, pid, kind, wired0):
        self.pid, self.kind, self.wired0, self.t0 = pid, kind, wired0, time.time()
        self.peak = self.wired_peak = self.now_mem = 0
        self.cores, self.cpu, self.t = [], None, None
        self.gpu, self.gpu_t, self.shared, self.n = 0, 0.0, False, 0
        self.tree, self.table = set(), {}
        self.curve, self.cpu0, self.busy_at, self.still = book.Curve(), None, time.time(), 0.0     # still: seconds held still

    def sample(self, wired, others_gpu=False):
        t = time.time()
        table = procs()
        self.table, tr = table, tree(table, self.pid)
        self.tree = tr
        us = [u for u in (usage(p) for p in tr) if u]
        if not us:
            return
        fk = mem._fake().get("use_" + re.sub(r"\W", "_", self.kind))
        self.now_mem = sum(u["mem"] for u in us) if fk is None else fk * MIB
        self.peak = max(self.peak, self.now_mem, 0 if fk is not None else max(u["peak"] for u in us))
        cpu = sum(u["cpu"] for u in us)
        if self.cpu is not None and t > self.t and cpu >= self.cpu:
            self.cores.append((cpu - self.cpu) / (t - self.t))
            if self.cores[-1] > 0.02:
                self.busy_at = t
        self.cpu0 = cpu if self.cpu0 is None else self.cpu0
        self.cpu, self.t, self.n = cpu, t, self.n + 1
        self.curve.add(self.age(t), self.now_mem if self.n > 1 else max(self.now_mem, 0))
        if t - self.gpu_t >= 5 or t - self.t0 < 2:
            self.gpu_t, g = t, gpu_times()
            self.gpu = max(self.gpu, sum(v for p, v in g.items() if p in tr))
        self.wired_peak = max(self.wired_peak, wired - self.wired0)
        self.shared = self.shared or others_gpu

    def age(self, t):
        """Seconds the job has had: the time it was held still is not its own."""
        return max(0.0, t - self.t0 - self.still)

    def mean_cores(self):
        a = self.age(self.t) if self.t else 0
        return round((self.cpu - self.cpu0) / a, 2) if a > 2 else None

    def busy_cores(self):
        c = sorted(self.cores)
        return round(c[int(0.9 * (len(c) - 1))], 2) if c else 0.0

    def settle(self, read_wired, limit_s=1.0):
        """After the job ended: did wired memory come back? If not, somebody else wired memory meanwhile."""
        if not self.gpu or self.shared:
            return False
        tol, end = max(256 * MIB, self.wired_peak // 4), time.time() + limit_s
        while True:
            if read_wired() - self.wired0 <= tol:
                return True
            if time.time() >= end:
                return False
            time.sleep(0.1)

    def run_record(self, jid, full, settled, attributable=True, end=None):
        gpu = self.gpu > 0
        ok = gpu and attributable and settled and not self.shared
        src = ("system growth, no other registered GPU job" if ok else
               "not attributable" if gpu else "no GPU use seen")
        return dict(id=jid, mem_mb=self.peak // MIB, wired_mb=self.wired_peak // MIB if ok else None, wired_src=src,
                    cores=self.busy_cores(), cores_mean=self.mean_cores(), curve=self.curve.record() if full else None, seconds=round(self.age(time.time()), 1), gpu=gpu, full=bool(full),
                    at=round(time.time(), 1), **({"end": end} if end else {}))


# ------------------------------------------------------------------ the world at one decision
def foreign_bytes(table, ours):
    """Memory of every process that is not in `ours`: footprint or resident size, whichever is larger. Only its growth is
    used (shared pages are counted more than once), and only to keep that growth from being taken for our jobs'."""
    s = 0
    for p in table:
        if p not in ours:
            u = usage(p)
            if u:
                s += max(u["mem"], u["rss"])
    return s


def world(snap, running, base, foreign):
    """What other programs use, seen without the jobs. base: dict(wired, gpu, foreign) noted when no job was running."""
    base = base or dict(wired=snap["wired"], gpu=snap["gpu_inuse"], foreign=foreign)
    grew = max(0, foreign - base["foreign"])
    held_w = sum(min(r["wired"], r.get("real", 0)) for r in running)
    credit = lambda now, was: max(0, min(held_w, now - was - grew))
    return dict(memsize=snap["memsize"], gpu_limit=snap["gpu_limit"], ncpu=snap["ncpu"],
                wired=snap["wired"] - credit(snap["wired"], base["wired"]),
                gpu=snap["gpu_inuse"] - credit(snap["gpu_inuse"], base["gpu"]),
                avail=snap["avail"] + snap.get("clean", 0) + sum(r.get("real", 0) for r in running),
                clean=snap.get("clean", 0))          # of avail: file cache that only admission counts; said apart in ROOM


# ------------------------------------------------------------------ the decision
def _mb(b):
    return "%d MB" % (b // MIB)


def room(w, jobs, st):
    """What is left beside `jobs` -> dict of bytes (cores: number). Each job counts once, at its reservation."""
    fw = mem.floor_bytes(w["memsize"], st["guard"]["margin_gb"], st["guard"]["margin_pct"])
    fa = mem.floor_bytes(w["memsize"], st["guard"]["rt_gb"], st["guard"]["rt_pct"])
    return dict(wired=w["memsize"] - fw - w["wired"] - sum(j["wired"] for j in jobs),
                gpu=int(w["gpu_limit"] * st["guard"]["gpu_pct"] / 100) - w["gpu"] - sum(j["wired"] for j in jobs if j.get("uses_gpu")),
                memory=w["avail"] - fa - sum(max(j["mem"], j.get("real", 0)) for j in jobs),
                cores=w["ncpu"] * (1 + st["cpu_over_pct"] / 100.0) - sum(j["cores"] for j in jobs))


def shrink_guess(j, w, st):
    """A guess must not keep a job out of a machine it may well fit: it shrinks to the room there is, down to a quarter."""
    if j["basis"] != "guess":
        return j
    r = room(w, [], st)
    top = max(j["mem"] // 4, min(j["mem"], r["memory"]))
    lim = min(r["wired"], r["gpu"]) if j.get("uses_gpu") else r["wired"]
    return dict(j, mem=top, wired=max(j["wired"] // 4, min(j["wired"], top, lim)))


def fits_beside(j, others, w, st):
    """-> '' when j can run beside `others`, else what is short."""
    r = room(w, others, st)
    if j["wired"] > r["wired"]:
        return "wired memory: needs %s, %s left above the floor" % (_mb(j["wired"]), _mb(max(0, r["wired"])))
    if j.get("uses_gpu") and j["wired"] > r["gpu"]:
        return "GPU memory: needs %s, %s left of the limit %s" % (_mb(j["wired"]), _mb(max(0, r["gpu"])), _mb(w["gpu_limit"]))
    if j["mem"] > (r["memory"] if not st["hold"] or not others else room(w, [], st)["memory"]):
        return "memory: needs %s, %s left above the floor" % (_mb(j["mem"]), _mb(max(0, r["memory"])))
    if others and j["cores"] > r["cores"]:
        return "cores: needs %g, %.1f left of %d" % (j["cores"], max(0, r["cores"]), w["ncpu"])
    big = w["memsize"] * st["large_pct"] / 100.0
    first = lambda x: x["basis"] == "guess" and x.get("age", 0) < 60      # nobody said and nobody knows what it needs; after a minute it shows
    for o in others:
        if (first(j) and o["mem"] >= big) or (first(o) and j["mem"] >= big):
            a, b = (j, o) if first(j) else (o, j)
            return "first run of `%s`: nothing large beside it (%s is %s)" % (a["kind"], b["id"], _mb(b["mem"]))
    return ""


def at(t):
    return time.strftime("%H:%M:%S", time.localtime(t))


def ends(r):
    """When a running job is expected to end, or None."""
    return None if r.get("expect_s") is None else r["started"] + r["expect_s"]


def who(j):
    return "%s (%s)" % (j["id"], j["kind"])


def promise(q, running, st):
    """The latest expected start of a waiting timing job, from the jobs that did not pass it."""
    held = [r for r in running if not passed_by(r, q)]
    if not held:
        return q["queued_at"]
    e = [ends(r) for r in held]
    return q["queued_at"] + st["pass_s"] if None in e else max(e)


def after(t, busy, st):
    """When waiting timing job t is expected to have ended, or None."""
    if t.get("expect_s") is None or None in [ends(r) for r in busy]:
        return None
    return max([promise(t, busy, st)] + [ends(r) for r in busy]) + t["expect_s"]


def passed_by(r, q):
    """Did running job r start ahead of waiting job q although q comes first?"""
    return r["started"] > q["queued_at"] and order(r) > order(q)


def prio(j):
    return j.get("prio") or 0


def order(j):
    return (-prio(j), j["queued_at"], j["id"])


class Why(str):
    """The reason a job waits: text, plus `ids` (the jobs it waits for), `start` (when it is expected to start; None =
    not known), `fix` (what would let it start sooner or at all), `never` (this machine cannot run it), `alone` (no job of ours is in its way)
    and `near` (what it lacks is at most near_pct of its need)."""

    def __new__(cls, text, ids=(), start=None, fix="", never=False, alone=False, near=False):
        s = str.__new__(cls, text)
        s.ids, s.start, s.fix, s.never, s.alone, s.near = list(ids), start, fix, never, alone, near
        return s


UNKNOWN = "nothing to correct; after one complete run of this kind its duration is known"


def frees_at(q, busy, w, st):
    """-> (jobs that must end, expected time) until q fits beside the rest: they end in the order expected."""
    left, gone = sorted(busy, key=lambda r: ends(r) or float("inf")), []
    while left and fits_beside(q, left, w, st):
        gone.append(left.pop(0))
    return [r["id"] for r in gone], (ends(gone[-1]) if gone else None)


def no_room(q, alone, w, st):
    """Why a job does not fit with no other job running, and the exact correction."""
    never = too_big(q, w["memsize"], w["gpu_limit"], st)
    if never:
        return never
    r = room(w, [], st)
    short = max(q["mem"] - r["memory"], q["wired"] - r["wired"], q["wired"] - r["gpu"] if q.get("uses_gpu") else 0)
    return Why("does not fit even with no other job running (%s)" % alone,
               fix="other programs hold the memory: close one that uses at least %s; the job then starts by itself" % _mb(short), alone=True,
               near=short * 100 <= q["mem"] * st.get("near_pct", 10))


def free_now(w, busy, st):
    """Bytes above the runtime floor at this moment (w["avail"] has the memory of the jobs in it)."""
    return w["avail"] - mem.floor_bytes(w["memsize"], st["guard"]["rt_gb"], st["guard"]["rt_pct"]) - sum(r.get("real", 0) for r in busy)


def small(q, w, st):
    return q["mem"] <= w["memsize"] * st["small_pct"] / 100.0 and q["cores"] <= 2


def too_big(q, memsize, gpu_limit, st):
    """Why this machine can never give job q what it asks for, with nothing else running, or None."""
    g = st["guard"]
    top = memsize - max(mem.floor_bytes(memsize, g["margin_gb"], g["margin_pct"]), 0)
    if q.get("uses_gpu"):
        top = min(top, int(gpu_limit * g["gpu_pct"] / 100))
    most = max(q["mem"], q["wired"])
    if most <= top or q["basis"] == "guess":
        return None
    declared = int(max(0, top // MIB - st["margin_mb"]) / (1 + st["margin_pct"] / 100.0))
    return Why("needs %s and this machine can give a job %s at most" % (_mb(most), _mb(top)), never=True,
               fix="run it on a machine with more memory, or make the job smaller; if it needs less, say so: --need-mb %d or lower%s" % (
                   declared, "" if q["basis"].startswith("declared") else " with --force-need"))


def held_for(o, q, busy, w, st, now):
    """-> None when job q may start beside `busy` although the cores that come free are held for job o, else when o is
    expected to start, as (time or None,)."""
    if not (prio(o) > prio(q) or now - o["queued_at"] >= st["cores_wait_s"]):
        return None
    ids, t = frees_at(o, busy, w, st)
    if t is not None:                   # not known: nobody can say what q would delay
        if q.get("expect_s") is not None and now + q["expect_s"] <= t:
            return None                 # it has ended by then
        if not fits_beside(o, [r for r in busy if r["id"] not in ids] + [q], w, st):
            return None                 # it takes cores that o will not need
    return (t,)


def plan(waiting, running, w, st, now):
    """-> {id: '' (starts now) or the reason it waits}. Every waiting job calls this with the same data and acts only on
    its own line. Jobs: id kind cls prio queued_at mem wired cores uses_gpu basis expect_s; running ones also started, real."""
    out, busy = {}, list(running)
    drain, older = None, []            # drain: the timing job that waits; older: aged jobs that must not be delayed
    wide = []                          # jobs that wait for cores alone
    for q in sorted(waiting, key=order):
        q = shrink_guess(q, w, st)
        alone = fits_beside(q, [], w, st)
        timing = [r for r in busy if r["cls"] == "timing"]
        if alone:
            # not our jobs' doing: other programs hold the memory. It waits, and it holds nobody back.
            out[q["id"]] = no_room(q, alone, w, st)
            continue
        why = ""
        if timing:
            why = Why("timing job %s runs alone since %s" % (who(timing[0]), at(timing[0]["started"])), [timing[0]["id"]], ends(timing[0]))
        elif q["cls"] == "timing":
            if drain:
                why = Why("timing job %s is queued ahead since %s" % (who(drain), at(drain["queued_at"])), [drain["id"]], after(drain, busy, st))
            elif busy:
                last = max(busy, key=lambda r: ends(r) or float("inf"))
                p = promise(q, busy, st)
                why = "timing runs alone: waits for %d job(s), the last is %s, running since %s, expected end %s; start promised by %s" % (
                    len(busy), who(last), at(last["started"]), at(ends(last)) if ends(last) else "unknown", at(max(p, now)))
                if p < now:
                    why += " (late: a job runs longer than expected)"
                why = Why(why, [r["id"] for r in busy], None if ends(last) is None else max(p, now),
                          "" if ends(last) else "%s: %s" % (last["id"], UNKNOWN))
        else:
            why = fits_beside(q, busy, w, st)
            if why:
                ids, t = frees_at(q, busy, w, st)
                why = Why("%s; waits for %s" % (why, ", ".join("%s since %s" % (who(r), at(r["started"])) for r in busy if r["id"] in ids)), ids, t)
            if not why and st["hold"] and not book.may_start(q, busy, free_now(w, busy, st), st):
                r = max(busy, key=lambda r: book.more(r))
                why = Why("memory: its peak may meet that of %s, which may still grow by %s" % (who(r), _mb(book.more(r))), [r["id"]], ends(r))
            if not why and drain:
                p = promise(drain, busy, st)
                if q.get("expect_s") is None or now + q["expect_s"] > p:
                    held = [r for r in busy if not passed_by(r, drain)] or busy
                    why = "timing job %s waits since %s for %s, running since %s; %s" % (
                        who(drain), at(drain["queued_at"]), who(held[0]), at(held[0]["started"]),
                        "this job has no known duration, so it does not pass" if q.get("expect_s") is None else
                        "this job would end after the promised start %s" % at(p))
                    why = Why(why, [drain["id"], held[0]["id"]], after(drain, busy, st),
                              UNKNOWN if q.get("expect_s") is None else "")
            for o in older if not why else []:
                passed = [r for r in busy if r["started"] > o["queued_at"] + st["pass_s"] and order(r) > order(o)]
                if not fits_beside(o, passed + [q], w, dict(st, hold=0)):       # it keeps its room only when all of them fit side by side
                    continue
                e = [ends(r) for r in busy if r not in passed]
                if small(q, w, st) and now - o["queued_at"] < st["starve_s"]:
                    continue                # it takes next to nothing, and only for so long
                if q.get("expect_s") is None or not e or None in e or now + q["expect_s"] > min(e):
                    why = Why("%s waits since %s and this job would delay it" % (who(o), at(o["queued_at"])), [o["id"]],
                              frees_at(o, busy, w, st)[1], UNKNOWN if q.get("expect_s") is None else "")
                    break
            for o in wide if not why else []:
                h = held_for(o, q, busy, w, st, now)
                if h:
                    why = Why("%s waits for %g cores since %s and the ones that come free are held for it" % (
                        who(o), o["cores"], at(o["queued_at"])), [o["id"]], h[0], UNKNOWN if q.get("expect_s") is None else "")
                    break
            if why.startswith("cores:") and not drain:       # behind a timing job it cannot start anyway
                wide.append(q)
        out[q["id"]] = why
        if not why:
            busy.append(dict(q, started=now, real=0, age=0))
        elif q["cls"] == "timing":
            drain = drain or (None if q.get("gathered") else q)     # a slot has said already who may still start (runkit_gather)
        elif not timing and now - q["queued_at"] >= st["pass_s"]:
            older.append(q)
    return out


def stop_order(jobs):
    """Whom the wired guard stops first: one that takes back what it had given back, then the job furthest above what it was admitted with, then the last one started."""
    return [j["id"] for j in sorted(jobs, key=lambda j: (not j.get("regrown"), -max(0, j.get("real", 0) - j.get("first", j["mem"])), -j["started"], j["id"]))]
