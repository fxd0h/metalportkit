"""Memory fit checks for wired-memory-heavy jobs (macOS). Shared by runkit-memfit and runkit-guard.

Why: on a machine with unified memory, buffers a GPU job keeps resident (Metal no-copy wraps, residency sets) are WIRED:
the kernel cannot page them out. A 24 GB Mac that reaches ~22.5 GB wired with 900 free pages stops answering and the
kernel watchdog panics it ("no checkins from watchdogd"). Compressor and swap being fine does not help.

Two decisions, both pure functions of a snapshot (so they are tested with fake numbers):
  fits(snap, need)      before the job: will `need` more wired bytes leave the system its floor?
  runtime_low(snap)     while it runs: is the system closer to the edge than the runtime floor?
Floors: pre-flight keeps max(margin_gb, margin_pct of RAM) unwired; runtime aborts below max(rt_gb, rt_pct of RAM)
unwired, at critical memory pressure or fast growing swap (Danger), or when ready memory (what macOS gives back without writing or compressing: ready_pages()) is below rt_avail_mb.
Settings (env MPK_RUNKIT_MEMGUARD_<KEY>, or [memguard] in runkit.toml): margin_gb 3, margin_pct 10, rt_gb 2, rt_pct 4,
rt_avail_mb 256 (the last line: a high one ends healthy programs, see Danger), rt_swap_mbs 500, rt_warn_swap_mbs 50, rt_swap_s 2, poll_ms 250, gpu_pct 95 (GPU in-use above this share of the GPU limit counts as not fitting).
Test hook: MPK_RUNKIT_MEM_FAKE=memsize_mb=..,wired_mb=..,avail_mb=..,gpu_limit_mb=..,gpu_inuse_mb=.. (ready_mb: as
avail_mb when not given; the other fields not given come from the machine), or MPK_RUNKIT_MEM_FAKE_FILE=F with the same pairs, re-read at every sample."""
import ctypes, os, re, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import runkit_config as cfg

MIB = 1 << 20
GIB = 1 << 30
EXIT_REFUSE = 75   # pre-flight: does not fit
EXIT_ABORT = 76    # runtime: below the floor, stopped
MEMINFO = "/proc/meminfo"
CLEAN_SHARE = 0.5  # share taken of the file-backed pages in use (see clean_pages, ready_pages)
_share = {}


def clean_share():
    """[memguard] clean_share, 0 to 1: how much of the file cache counts as memory to be had, for the guards and memwatch, and for
    the queue unless admit_share() says otherwise. More than the default is a guess about THIS machine and its programs (how much of the cache is dirty or
    running code): prove it with an eater that must be stopped and watch swap. A value that is none leaves the default."""
    return _share_of("clean_share", CLEAN_SHARE)


def admit_share():
    """[memguard] admit_clean_share: the same for the queue alone, when it lets a job in beside others; unset, clean_share().
    A machine whose guards may count the whole cache for one large program need not let several jobs in by the same count."""
    return _share_of("admit_clean_share", clean_share())


def _share_of(key, default):
    if key not in _share:
        v = cfg.get("memguard", key, default)
        try:
            f = float(v)
            if not 0 <= f <= 1:
                raise ValueError
        except (TypeError, ValueError):
            print("runkit: [memguard] %s = %r is no share from 0 to 1: %s is used" % (key, v, default), file=sys.stderr)
            f = default
        _share[key] = f
    return _share[key]


def clean_pages(file_backed, inactive, speculative, active=0):
    """macOS: pages of file cache the system can give back that free + inactive + speculative + purgeable leaves out: the
    file-backed pages on the active list, of which admit_share() counts when the queue lets a job in.

    The system does not say how many they are. At least file_backed - inactive - speculative, but that is 0 as soon as the
    inactive list (mostly anonymous pages) is longer than the whole file cache, and a Mac with 8 GB of cache then had none
    of it counted. So: the file-backed pages are taken as spread over both lists alike, and never fewer than the certain
    ones. The share is the margin for that guess and for dirty pages and running code."""
    backed = max(0, file_backed - speculative)
    likely = backed * active / float(active + inactive) if active + inactive > 0 else 0
    return int(max(0, file_backed - inactive - speculative, likely) * admit_share())


def ready_pages(free, purgeable, file_backed, speculative):
    """macOS: pages a program can have at once: free (speculative ones are in it), purgeable, and clean file cache.

    Not the inactive pages: most of them can be anonymous, and those must be compressed or swapped out first. Counted
    as available, they kept a 3 GB floor silent over 22 GB of dirty memory on a 24 GB Mac. The system does not say
    which file-backed pages are dirty or hold running code, so only clean_share() of them counts."""
    return int(free + purgeable + max(0, file_backed - speculative) * clean_share())


def _run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def settings():
    g = lambda k, d: float(cfg.get("memguard", k, d))
    return dict(margin_gb=g("margin_gb", 3), margin_pct=g("margin_pct", 10), rt_gb=g("rt_gb", 2), rt_pct=g("rt_pct", 4),
                rt_avail_mb=g("rt_avail_mb", 256), rt_swap_mbs=g("rt_swap_mbs", 500), rt_warn_swap_mbs=g("rt_warn_swap_mbs", 50), rt_swap_s=g("rt_swap_s", 2), poll_ms=g("poll_ms", 250), gpu_pct=g("gpu_pct", 95))


def _fake():
    txt = os.environ.get("MPK_RUNKIT_MEM_FAKE", "")
    f = os.environ.get("MPK_RUNKIT_MEM_FAKE_FILE")
    if f:
        try:
            txt = open(f).read()
        except OSError:
            pass
    d = {}
    for m in re.finditer(r"(\w+)=(\d+)", txt):
        d[m.group(1)] = int(m.group(2))
    return d


def _gpu_inuse_mb():
    m = re.search(r'"In use system memory"=(\d+)', _run(["ioreg", "-r", "-d", "1", "-c", "IOAccelerator"]))
    return int(m.group(1)) // MIB if m else 0


_host = []


def _vm_native():
    """-> (wired, avail, clean, ready) bytes from host_statistics64, the call behind vm_stat (some microseconds), or None."""
    if sys.platform != "darwin":
        return None
    try:
        if not _host:                       # once: every mach_host_self() call adds a port reference
            libc = ctypes.CDLL(None)
            libc.mach_host_self.restype = ctypes.c_uint32
            _host.extend((libc, libc.mach_host_self()))
        libc, host = _host
        buf, n = (ctypes.c_uint32 * 64)(), ctypes.c_uint32(38)      # HOST_VM_INFO64_COUNT
        if libc.host_statistics64(ctypes.c_uint32(host), 4, buf, ctypes.byref(n)) != 0 or n.value < 36:
            return None
    except (OSError, AttributeError):
        return None
    # free (with speculative) 0, active 1, inactive 2, wired 3, nine 64-bit counters (4..21), purgeable 22, speculative 23
    pg = os.sysconf("SC_PAGE_SIZE")
    # external (file-backed) 34
    return buf[3] * pg, (buf[0] + buf[2] + buf[22]) * pg, clean_pages(buf[34], buf[2], buf[23], buf[1]) * pg, ready_pages(buf[0], buf[22], buf[34], buf[23]) * pg


def snapshot(gpu=True):
    """-> dict of bytes: memsize, wired, avail (free+inactive+speculative+purgeable; Linux: MemAvailable), clean (file
    cache beyond avail that admission may count, clean_pages(); the guards do not), ready (ready_pages(): what the runtime floor looks at; Linux: avail), gpu_limit,
    gpu_inuse.
    gpu=False leaves the two GPU figures out: no process is started, so a guard can look several times a second."""
    fk = _fake()
    s = {}
    if "memsize_mb" in fk:
        s["memsize"] = fk["memsize_mb"] * MIB
    else:
        try:
            s["memsize"] = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        except (OSError, ValueError):
            s["memsize"] = 0
    s["clean"] = 0
    native = None if "wired_mb" in fk and "avail_mb" in fk else _vm_native()
    if "wired_mb" in fk and "avail_mb" in fk:
        s["wired"] = fk["wired_mb"] * MIB
        s["avail"] = s["ready"] = fk["avail_mb"] * MIB
    elif native:
        s["wired"], s["avail"], s["clean"], s["ready"] = native
        if "wired_mb" in fk: s["wired"] = fk["wired_mb"] * MIB
        if "avail_mb" in fk: s["avail"], s["clean"], s["ready"] = fk["avail_mb"] * MIB, 0, fk["avail_mb"] * MIB
    else:
        out = _run(["vm_stat"])
        ps = re.search(r"page size of (\d+) bytes", out)
        ps = int(ps.group(1)) if ps else 16384
        pg = lambda name: int((re.search(r"Pages %s:\s+(\d+)" % name, out) or [0, 0])[1])
        s["wired"] = pg("wired down") * ps
        s["avail"] = (pg("free") + pg("inactive") + pg("speculative") + pg("purgeable")) * ps
        backed = re.search(r"File-backed pages:\s+(\d+)", out)
        backed = int(backed.group(1)) if backed else 0
        s["clean"] = clean_pages(backed, pg("inactive"), pg("speculative"), pg("active")) * ps
        s["ready"] = ready_pages(pg("free") + pg("speculative"), pg("purgeable"), backed, pg("speculative")) * ps   # vm_stat's free is without them
        if not out:                                 # no vm_stat: Linux, whose own figure already counts its file cache
            try:
                with open(MEMINFO) as f:
                    s["avail"] = int(re.search(r"^MemAvailable:\s+(\d+)", f.read(), re.M).group(1)) * 1024
            except (OSError, AttributeError):
                pass
            s["ready"] = s["avail"]
        if "wired_mb" in fk: s["wired"] = fk["wired_mb"] * MIB
        if "avail_mb" in fk: s["avail"], s["clean"], s["ready"] = fk["avail_mb"] * MIB, 0, fk["avail_mb"] * MIB
    if "ready_mb" in fk: s["ready"] = fk["ready_mb"] * MIB
    if not gpu:
        return s
    if "gpu_limit_mb" in fk:
        s["gpu_limit"] = fk["gpu_limit_mb"] * MIB
    else:
        try:
            lim = int(_run(["sysctl", "-n", "iogpu.wired_limit_mb"]).strip() or 0)
        except ValueError:
            lim = 0
        ms = s["memsize"] // MIB
        # macOS default (0): 2/3 of RAM up to 36 GB, else 3/4 (the device's recommendedMaxWorkingSetSize is the exact
        # number; callers that can ask Metal pass it with gpu_limit_mb in the fake/override).
        s["gpu_limit"] = (lim if lim > 0 else (ms * 2 // 3 if ms <= 36864 else ms * 3 // 4)) * MIB
    s["gpu_inuse"] = (fk["gpu_inuse_mb"] if "gpu_inuse_mb" in fk else (_gpu_inuse_mb() if "gpu_limit_mb" not in fk else 0)) * MIB
    return s


def floor_bytes(memsize, gb, pct):
    return max(int(gb * GIB), int(memsize * pct / 100))


def fits(snap, need, st=None):
    """-> (ok, reason, detail). `need`: bytes the job will wire. Two limits: system (RAM minus floor) and GPU (limit)."""
    st = st or settings()
    fl = floor_bytes(snap["memsize"], st["margin_gb"], st["margin_pct"])
    sys_room = snap["memsize"] - fl - snap["wired"]
    gpu_room = int(snap["gpu_limit"] * st["gpu_pct"] / 100) - snap["gpu_inuse"]
    d = dict(need_mb=need // MIB, memsize_mb=snap["memsize"] // MIB, wired_mb=snap["wired"] // MIB, floor_mb=fl // MIB,
             system_room_mb=sys_room // MIB, gpu_limit_mb=snap["gpu_limit"] // MIB, gpu_inuse_mb=snap["gpu_inuse"] // MIB,
             gpu_room_mb=gpu_room // MIB)
    if need > sys_room:
        return False, "wired %d MB + need %d MB leaves less than the %d MB floor of %d MB RAM" % (d["wired_mb"], d["need_mb"], d["floor_mb"], d["memsize_mb"]), d
    if need > gpu_room:
        return False, "need %d MB exceeds the GPU room %d MB (limit %d MB, in use %d MB)" % (d["need_mb"], d["gpu_room_mb"], d["gpu_limit_mb"], d["gpu_inuse_mb"]), d
    return True, "fits", d


def runtime_low(snap, st=None):
    """-> reason string when the system is under the runtime floor, else ''."""
    st = st or settings()
    fl = floor_bytes(snap["memsize"], st["rt_gb"], st["rt_pct"])
    head = snap["memsize"] - snap["wired"]
    if head < fl:
        return "unwired headroom %d MB < runtime floor %d MB (wired %d MB of %d MB)" % (head // MIB, fl // MIB, snap["wired"] // MIB, snap["memsize"] // MIB)
    ready = snap.get("ready", snap["avail"])
    if ready < st["rt_avail_mb"] * MIB:
        return "available memory %d MB < %d MB (free, purgeable and clean file cache%s)" % (ready // MIB, st["rt_avail_mb"], "" if clean_share() == CLEAN_SHARE else ", of which %g counted" % clean_share())
    return ""


PRESSURE = {1: "normal", 2: "warning", 4: "critical"}


def kernel_memory():
    """{pressure: 1, 2 or 4, swap: bytes in use, None each where they cannot be read}: two reads of the kernel, no program is started."""
    out, fk = dict(pressure=None, swap=None), _fake()
    if sys.platform == "darwin" and "avail_mb" not in fk:           # made-up memory has made-up pressure, or none
        libc, v, n = ctypes.CDLL(None), ctypes.c_uint32(0), ctypes.c_size_t(4)
        if libc.sysctlbyname(b"kern.memorystatus_vm_pressure_level", ctypes.byref(v), ctypes.byref(n), None, ctypes.c_size_t(0)) == 0:
            out["pressure"] = v.value
        u, n = (ctypes.c_uint64 * 4)(), ctypes.c_size_t(32)             # struct xsw_usage: total, avail, used, page size and a flag
        if libc.sysctlbyname(b"vm.swapusage", ctypes.byref(u), ctypes.byref(n), None, ctypes.c_size_t(0)) == 0:
            out["swap"] = u[2]
    if "pressure" in fk: out["pressure"] = fk["pressure"]
    if "swap_mb" in fk: out["swap"] = fk["swap_mb"] * MIB
    return out


class Danger(object):
    """What brings a Mac down while a command runs: why(snap), asked four times a second -> why the
    command must stop, or ""; the caller acts at the second answer in a row.

    The floors of runtime_low (wired memory; available memory as the last line), and
      critical   the kernel says critical memory pressure
      growth     swap grew faster than rt_swap_mbs over rt_swap_s, or, with the kernel at warning, faster than rt_warn_swap_mbs.
    Seen on a 24 GB Mac: 23 GB of pages that compress well, touched once: 1.3 GB available, level normal, no swap, nothing slow. Noise that is touched again and
    again: at the same 1.3 GB warning, half a second later critical, and swap grew by 1.3 GB in that time. The available figure cannot tell them apart.
    A warning by itself, with swap standing still, ends nothing: a full Mac can stand there for hours."""

    def __init__(self, st=None, kernel=kernel_memory, clock=time.monotonic):
        self.st, self.kernel, self.clock, self.swaps, self.bad = st or settings(), kernel, clock, [], 0

    def why(self, snap):
        t, k, st = self.clock(), self.kernel(), self.st
        level, swap, grow, dt = k["pressure"], k["swap"], 0.0, 0.0
        if swap is not None:
            self.swaps.append((t, swap))
            while len(self.swaps) > 2 and t - self.swaps[1][0] >= st["rt_swap_s"]:
                self.swaps.pop(0)
            dt = t - self.swaps[0][0]
            grow = (swap - self.swaps[0][1]) / MIB / dt if dt >= st["rt_swap_s"] else 0.0
        low = runtime_low(snap, st)
        if not low and level is not None and level >= 4:
            low = "critical memory pressure, says the kernel"
        limit = st["rt_warn_swap_mbs"] if (level or 1) >= 2 else st["rt_swap_mbs"]
        if not low and grow > limit:
            low = "swap grows by %d MB/s for %.0f s (over %d, memory pressure %s)" % (grow, dt, limit, PRESSURE.get(level, "not known"))
        if not low:
            return ""
        return "%s; still to be had: %d MB available, %d MB with what would have to be compressed; wired %d MB; pressure %s; swap %s" % (
            low, snap.get("ready", snap["avail"]) // MIB, snap["avail"] // MIB, snap["wired"] // MIB, PRESSURE.get(level, "not known"),
            "not known" if swap is None else "%d MB, %+d MB/s" % (swap // MIB, grow))


_mach = {}


def snapshot_fast():
    """memsize, wired, avail and ready as snapshot() counts them, without starting a program: for a watcher that samples four
    times a second. Same test hook. macOS only (host_statistics64)."""
    fk = _fake()
    if "memsize_mb" in fk and "wired_mb" in fk and "avail_mb" in fk:
        return dict(memsize=fk["memsize_mb"] * MIB, wired=fk["wired_mb"] * MIB, avail=fk["avail_mb"] * MIB,
                    ready=fk.get("ready_mb", fk["avail_mb"]) * MIB)
    import ctypes
    if not _mach:
        L = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        L.mach_host_self.restype = ctypes.c_uint
        host, size, n = L.mach_host_self(), ctypes.c_uint64(0), ctypes.c_size_t(8)
        L.sysctlbyname(b"hw.memsize", ctypes.byref(size), ctypes.byref(n), None, ctypes.c_size_t(0))
        page = ctypes.c_size_t(0)
        L.host_page_size(host, ctypes.byref(page))
        _mach.update(lib=L, host=host, memsize=size.value, page=page.value)
    L = _mach["lib"]
    v = (ctypes.c_uint32 * 40)()                        # struct vm_statistics64 as 32-bit words
    count = ctypes.c_uint32(40)
    if L.host_statistics64(_mach["host"], 4, v, ctypes.byref(count)) != 0:     # HOST_VM_INFO64
        raise OSError("host_statistics64 failed")
    free, inactive, wired, purgeable = v[0], v[2], v[3], v[22]
    page = _mach["page"]
    s = dict(memsize=_mach["memsize"], wired=wired * page, avail=(free + inactive + purgeable) * page,
             ready=ready_pages(free, purgeable, v[34], v[23]) * page)
    if "avail_mb" in fk:
        s["ready"] = fk["avail_mb"] * MIB
    for k in ("memsize", "wired", "avail", "ready"):
        if k + "_mb" in fk:
            s[k] = fk[k + "_mb"] * MIB
    return s
