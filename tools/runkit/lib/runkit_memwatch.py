"""One memory watcher per machine: it protects the machine however a job was started (macOS).

Why: a guard around a command (runkit-guard --wired-guard) protects only what is started through it. Several GPU jobs
started by plain ssh can wire a machine to the point where the kernel watchdog panics it, and no guard sees them.

What it does, every memguard poll_ms (250), with the floors of runkit_mem (the same test runkit-guard uses):
  high mark   unwired headroom below max(high_gb, high_pct of RAM): a warning, and `level: high` in the state file
              (runkit's job admission reads it and new jobs wait).
  floor       runkit_mem.Danger (floors, critical pressure, growing swap) twice in a row: stop the biggest process that is OURS (SIGTERM, SIGKILL after
              grace_s), then sample again. The time from floor to stop is measured and logged.
OURS = the same user, and the executable path or the working directory under a prefix of [memwatch] roots. There is no
default: with no roots it only alerts. No other process is ever signalled, even when it is the cause: it is named in an
alert (only processes this user may inspect can be named). Also never signalled: this watcher and its parents, processes smaller than min_mb (unless all of ours are, and together they are not), and applications or system
programs that only have their working directory under a root (an editor or a terminal opened in a project).

Settings ([memwatch] in the config, or MPK_RUNKIT_MEMWATCH_<KEY>; roots in the variable is a ':' separated list):
  roots []  high_gb 4  high_pct 15  grace_s 1  min_mb 256  heavy_wired_pct 50  (the floors are [memguard])
State, under $MPK_RUNKIT_HOME/memwatch/: lock (single instance), state.json (heartbeat, level), watch.log, alerts.log.
state.json is current only while `heartbeat` is younger than STALE_S; a reader must treat an older one as no watcher."""
import fnmatch, ctypes
import fcntl
import json
import os
import signal
import struct
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import runkit_config as cfg
import runkit_mem as mem

FORMAT = "runkit-memwatch-state"
STALE_S = 5.0
BATCH_MB = 1024     # of many small processes, how much is stopped at once
HEARTBEAT_S = 1.0
# programs whose working directory alone never makes them ours
NOT_BY_CWD = ("/System/", "/Applications/")
DEVELOPER_DIRS = ("/Contents/Developer/",)       # tools inside an IDE bundle are not the application

USAGE = """runkit memwatch start | stop | status | run      (also: --status)
  runkit memwatch status [--json]
  start   start the watcher in the background (one per machine) and wait for its first heartbeat
  stop    stop it
  status  running or not, level, roots, last stop. Exit 0 running | 1 not running. --json: one object
  run     run it in the foreground
Settings and what it may stop: see lib/runkit_memwatch.py. Exit 4: not macOS.
"""


# ------------------------------------------------------------------ settings and state
# never stopped, whatever their folder: shells and remote sessions (they carry other work) and coding agents
NEVER = ("*/sh", "*/bash", "*/zsh", "*/dash", "*/fish", "*/tmux", "*/ssh", "*/sshd", "*/claude", "*/claude/*")


def good_roots(roots):
    """-> (the folders that mark a program as the project's, the ones refused)."""
    good, refused = [], []
    home = os.path.realpath(os.path.expanduser("~"))
    for r in roots:
        if not str(r).strip():
            continue
        p = os.path.realpath(cfg.expand(r))
        # a root that holds the whole home would make every program of the user ours
        if p == "/" or home == p or home.startswith(p + "/"):
            refused.append(p)
        else:
            good.append(p)
    return good, refused


def settings():
    g = lambda k, d: float(cfg.get("memwatch", k, d))
    roots = cfg.get("memwatch", "roots", [])
    if isinstance(roots, str):
        roots = roots.split(":")
    good, refused = good_roots(roots)
    never = cfg.get("memwatch", "never", [])
    if isinstance(never, str):
        never = never.split(":")
    return dict(roots=good, refused_roots=refused, never=list(NEVER) + [str(x) for x in never if str(x).strip()], high_gb=g("high_gb", 4), high_pct=g("high_pct", 15),
                grace_s=g("grace_s", 1), min_mb=g("min_mb", 256), heavy_wired_pct=g("heavy_wired_pct", 50))


def state_dir():
    return os.path.join(cfg.home(), "memwatch")


def paths():
    d = state_dir()
    return {k: os.path.join(d, v) for k, v in
            (("lock", "lock"), ("state", "state.json"), ("log", "watch.log"), ("alerts", "alerts.log"))}


def read_state():
    try:
        with open(paths()["state"]) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def running():
    """True while a watcher holds the lock: the kernel drops it when the process dies, however it dies."""
    try:
        fd = os.open(paths()["lock"], os.O_RDWR)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    else:
        return False
    finally:
        os.close(fd)


def health():
    """-> (ok, one line). ok = a live watcher with a fresh heartbeat."""
    s = read_state()
    age = time.time() - s["heartbeat"] if s else None
    if running():
        if age is None or abs(age) > STALE_S:            # also a heartbeat from the future: the clock was set back and the watcher has not looked since
            return False, "watcher holds the lock but its heartbeat is %s" % ("missing" if age is None else "%.0f s old" % age)
        return True, "watcher running pid=%d level=%s heartbeat %.1f s ago roots=%s" % (
            s["pid"], s["level"], age, ",".join(s["roots"]) or "none (alerts only)")
    if s and not s.get("stopped"):
        return False, "the watcher DIED (pid %d, last heartbeat %.0f s ago)" % (s["pid"], age)
    return False, "no watcher is running"


# ------------------------------------------------------------------ processes (libproc: no subprocess per sample)
class Proc:
    def __init__(self, pid, uid, ppid, exe, cwd, size, start):
        self.pid, self.uid, self.ppid, self.exe, self.cwd, self.size, self.start = pid, uid, ppid, exe, cwd, size, start

    def name(self):
        return os.path.basename(self.exe) or "?"


_lib = None


def lib():
    global _lib
    if _lib is None:
        _lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    return _lib


def proc_info(pid):
    """The process, or None when it is gone, a zombie or not readable."""
    if sys.platform != "darwin":
        return proc_info_linux(pid)
    L = lib()
    bsd = ctypes.create_string_buffer(136)                          # struct proc_bsdinfo
    if L.proc_pidinfo(pid, 3, ctypes.c_uint64(0), bsd, 136) != 136:
        return None
    status, ppid, uid = (struct.unpack_from("<I", bsd, o)[0] for o in (4, 16, 20))
    if status == 5:                                                  # SZOMB
        return None
    ru = ctypes.create_string_buffer(96)                             # struct rusage_info_v0
    if L.proc_pid_rusage(pid, 0, ru) != 0:
        return None
    wired, resident, footprint, start = struct.unpack_from("<4Q", ru, 56)
    path = ctypes.create_string_buffer(4096)
    n = L.proc_pidpath(pid, path, 4096)
    vn = ctypes.create_string_buffer(2352)                           # struct proc_vnodepathinfo
    cwd = ""
    if L.proc_pidinfo(pid, 9, ctypes.c_uint64(0), vn, 2352) == 2352:
        cwd = vn.raw[152:152 + 1024].split(b"\0", 1)[0].decode(errors="replace")
    # the footprint holds what a GPU job allocates; resident and wired cover mapped files it pins
    return Proc(pid, uid, ppid, path.raw[:max(n, 0)].decode(errors="replace"), cwd, max(wired, resident, footprint), start)


def proc_info_linux(pid):
    import runkit_sched as sched
    s, u = sched._stat(pid), sched.usage(pid)
    if not s or not u or s[1] == "Z":
        return None

    def link(name):
        try:
            return os.readlink("/proc/%d/%s" % (pid, name)).replace(" (deleted)", "")
        except OSError:
            return ""                       # of another user
    try:
        uid = os.stat("/proc/%d" % pid).st_uid
    except OSError:
        return None
    return Proc(pid, uid, int(s[2]), link("exe"), link("cwd"), u["mem"], u["start"])


def processes():
    if sys.platform != "darwin":
        return [p for p in (proc_info(int(d)) for d in os.listdir("/proc") if d.isdigit() and d != "1") if p]
    L = lib()
    pids = (ctypes.c_int * 16384)()
    n = L.proc_listallpids(pids, ctypes.sizeof(pids))
    return [p for p in (proc_info(pids[i]) for i in range(max(n, 0)) if pids[i] > 1) if p]


def under(path, roots):
    return bool(path) and any(path == r or path.startswith(r + "/") for r in roots)


def is_ours(p, roots, uid):
    if p.uid != uid:
        return False
    if under(p.exe, roots):
        return True
    if p.exe.startswith(NOT_BY_CWD) and not any(d in p.exe for d in DEVELOPER_DIRS):
        return False
    return under(p.cwd, roots)


def protected_pids():
    out, pid = {0, 1}, os.getpid()
    while pid > 1 and pid not in out:
        out.add(pid)
        p = proc_info(pid)
        pid = p.ppid if p else 0
    return out


def choose(procs, st, uid, skip):
    """-> (victim or None, biggest of all or None). Pure: the decision the tests check."""
    live = sorted((p for p in procs if p.pid not in skip), key=lambda p: -p.size)
    mine = [p for p in live if is_ours(p, st["roots"], uid) and p.size >= st["min_mb"] * mem.MIB
            and not any(fnmatch.fnmatch(p.exe, x) for x in st.get("never", NEVER))]
    return (mine[0] if mine else None), (live[0] if live else None)


def small_ones(procs, st, uid, skip):
    """When none of ours reaches min_mb and all together do: as many of them, biggest first, as make BATCH_MB. Many small ones fill a
    machine as one big one does, and one of them at a time would be slower than they grow."""
    mine, got, out = [], 0, []
    for p in sorted(procs, key=lambda p: -p.size):
        if p.pid not in skip and choose([p], dict(st, min_mb=0), uid, ())[0]:
            mine.append(p)
    if sum(p.size for p in mine) < st["min_mb"] * mem.MIB:
        return []
    for p in mine:
        if got >= BATCH_MB * mem.MIB:
            break
        out.append(p)
        got += p.size
    return out


# ------------------------------------------------------------------ the watcher
def high(snap, st):
    return snap["memsize"] - snap["wired"] < mem.floor_bytes(snap["memsize"], st["high_gb"], st["high_pct"])


class Watcher:
    def __init__(self):
        self.st, self.mst = settings(), mem.settings()
        self.danger = mem.Danger(self.mst)
        self.p = paths()
        self.level, self.bad, self.beat = "ok", 0, 0.0
        self.last_stop, self.last_alert, self.alerted = None, None, float("-inf")
        self.floor_at, self.unkillable, self.stop_requested = None, set(), False

    def log(self, line, alert=False):
        line = "%s %s" % (time.strftime("%F %T"), line)
        for f in [None, self.p["log"]] + ([self.p["alerts"]] if alert else []):
            try:                    # a full disk or a gone reader costs words, never the guard
                if f is None:
                    print(line, flush=True)
                else:
                    with open(f, "a") as h:
                        h.write(line + "\n")
            except OSError:
                pass
        if alert:
            self.last_alert = line

    def publish(self, snap, stopped=False):
        s = {"format": FORMAT, "version": 1, "pid": os.getpid(), "heartbeat": time.time(), "level": self.level,
             "roots": self.st["roots"], "stopped": stopped, "last_stop": self.last_stop, "last_alert": self.last_alert}
        if snap:
            s.update(memsize_mb=snap["memsize"] // mem.MIB, wired_mb=snap["wired"] // mem.MIB,
                     avail_mb=snap["avail"] // mem.MIB)
        tmp = "%s.%d" % (self.p["state"], os.getpid())
        try:
            with open(tmp, "w") as f:
                json.dump(s, f)
            os.replace(tmp, self.p["state"])
        except OSError:             # the heartbeat grows old, which tells that something is wrong; the watch goes on
            pass
        self.beat = time.monotonic()

    def stop_process(self, v):
        """SIGTERM, SIGKILL after grace_s. -> 'term' | 'kill' | 'stuck'."""
        def gone():
            now = proc_info(v.pid)
            return now is None or now.start != v.start               # the pid may be reused
        for sig, wait, how in ((signal.SIGTERM, self.st["grace_s"], "term"), (signal.SIGKILL, 2.0, "kill")):
            if gone():
                return how
            try:
                os.kill(v.pid, sig)
            except ProcessLookupError:
                return how
            except OSError:
                return "stuck"
            end = time.monotonic() + wait
            while time.monotonic() < end:
                if gone():
                    return how
                time.sleep(0.01)
        return "kill" if gone() else "stuck"

    def at_floor(self, why):
        procs, skip = processes(), protected_pids() | self.unkillable
        v, biggest = choose(procs, self.st, os.getuid(), skip)
        small = [] if v else small_ones(procs, self.st, os.getuid(), skip)
        v = v or (small[0] if small else None)
        cause = ""
        if biggest and (v is None or biggest.pid != v.pid) and not is_ours(biggest, self.st["roots"], os.getuid()):
            cause = "; the biggest process is NOT ours and is left alone: pid %d %s %d MB" % (
                biggest.pid, biggest.exe or "?", biggest.size // mem.MIB)
        if v is None:
            if time.monotonic() - self.alerted >= 5:                      # alerts repeat, but not four times a second
                self.alerted = time.monotonic()
                self.log("FLOOR %s; nothing of ours to stop%s%s" % (
                    why, "" if self.st["roots"] else " (no roots configured: alerts only)", cause), alert=True)
            return
        self.log("FLOOR %s; stopping pid %d %s %d MB (cwd %s)%s" % (
            why, v.pid, v.exe, v.size // mem.MIB, v.cwd or "?", cause), alert=True)
        if len(small) > 1:
            self.log("FLOOR all of ours are small: %d of them are stopped together, %d MB" % (len(small), sum(p.size for p in small) // mem.MIB), alert=True)
            for p in small[1:]:                                      # all begin to end now; stop_one sees to each
                try:
                    os.kill(p.pid, signal.SIGTERM)
                except OSError:
                    pass
        for p in small or [v]:
            self.stop_one(p)

    def stop_one(self, v):
        how = self.stop_process(v)
        ms = (time.monotonic() - self.floor_at) * 1000.0
        if how == "stuck":
            self.unkillable.add(v.pid)
            self.log("STUCK pid %d %s did not end after SIGKILL (%.0f ms after the floor)" % (v.pid, v.name(), ms), alert=True)
        else:
            self.last_stop = {"pid": v.pid, "exe": v.exe, "mb": v.size // mem.MIB, "signal": how,
                              "floor_to_stop_ms": round(ms), "at": time.time()}
            self.log("STOPPED pid %d %s by %s, floor_to_stop_ms=%.0f" % (
                v.pid, v.name(), "SIGKILL" if how == "kill" else "SIGTERM", ms), alert=True)

    def step(self):
        snap = mem.snapshot_fast()
        why = self.danger.why(snap)
        if why:
            self.floor_at = self.floor_at or time.monotonic()
            self.bad += 1
        else:
            self.floor_at, self.bad = None, 0
        level = "floor" if self.bad >= 2 else "high" if why or high(snap, self.st) else "ok"
        changed = level != self.level
        if changed:
            self.log("LEVEL %s -> %s (wired %d MB of %d MB, available %d MB)" % (
                self.level, level, snap["wired"] // mem.MIB, snap["memsize"] // mem.MIB, snap["avail"] // mem.MIB),
                alert=level != "ok")
            self.level = level
        if changed or time.monotonic() - self.beat >= HEARTBEAT_S:
            self.publish(snap)
        if level == "floor":
            self.at_floor(why)
            self.bad, self.floor_at = 0, None                        # sample again before the next one
            self.publish(mem.snapshot_fast())

    def run(self):
        os.makedirs(state_dir(), exist_ok=True)
        fd = os.open(self.p["lock"], os.O_RDWR | os.O_CREAT, 0o644)
        for attempt in range(20):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:                                          # running() holds it shared for a moment
                if attempt == 19:
                    sys.stderr.write("runkit memwatch: a watcher is already running\n")
                    return 75
                time.sleep(0.05)
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, lambda *a: setattr(self, "stop_requested", True))
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        self.log("START pid %d roots=%s poll=%d ms" % (os.getpid(), ",".join(self.st["roots"]) or "none", self.mst["poll_ms"]))
        for r in self.st["refused_roots"]:
            self.log("ROOT refused, it holds the whole home directory or the disk: %s" % r, alert=True)
        while not self.stop_requested:
            t = time.monotonic()
            try:
                self.step()
            except Exception as e:                                   # a watcher that dies protects nothing
                self.log("ERROR %s: %s" % (type(e).__name__, e), alert=True)
            time.sleep(max(0.0, self.mst["poll_ms"] / 1000.0 - (time.monotonic() - t)))
        self.publish(None, stopped=True)
        self.log("STOP pid %d" % os.getpid())
        return 0


# ------------------------------------------------------------------ what doctor says
def doctor_lines():
    """-> list of 'ok ...' / 'WARN ...' lines for `runkit doctor`."""
    if sys.platform != "darwin":
        return []
    ok, line = health()
    if ok:
        return ["ok   memwatch: " + line]
    st = settings()
    snap = mem.snapshot_fast()
    heavy = []
    if snap["memsize"] and snap["wired"] * 100 >= snap["memsize"] * st["heavy_wired_pct"]:
        heavy.append("wired %d MB of %d MB" % (snap["wired"] // mem.MIB, snap["memsize"] // mem.MIB))
    if st["roots"]:
        heavy += ["pid %d %s %d MB" % (p.pid, p.name(), p.size // mem.MIB) for p in processes()
                  if is_ours(p, st["roots"], os.getuid()) and p.size >= 2048 * mem.MIB][:4]
    if heavy:
        return ["WARN memwatch: %s, and this machine has wired-heavy work (%s). Start it: runkit memwatch start"
                % (line, "; ".join(heavy))]
    if "DIED" in line:
        return ["WARN memwatch: %s. Start it: runkit memwatch start" % line]
    return ["ok   memwatch: %s (no wired-heavy work now)" % line]


# ------------------------------------------------------------------ command
def start():
    if running():
        print("RUNKIT-MEMWATCH already running: " + health()[1])
        return 0
    os.makedirs(state_dir(), exist_ok=True)
    with open(paths()["log"], "a") as log:
        p = subprocess.Popen([sys.executable, os.path.realpath(__file__), "run"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=log, start_new_session=True, cwd="/")
    end = time.time() + 30
    while time.time() < end and p.poll() is None:
        s = read_state()
        if s and s.get("pid") == p.pid and not s.get("stopped"):
            print("RUNKIT-MEMWATCH started: " + health()[1])
            if not s["roots"]:
                print("RUNKIT-MEMWATCH WARN no [memwatch] roots: it will only alert, nothing will be stopped")
            return 0
        time.sleep(0.05)
    sys.stderr.write("runkit memwatch: did not start, see %s\n" % paths()["log"])
    return 1


def stop():
    s = read_state()
    if not running() or not s:
        print("RUNKIT-MEMWATCH not running")
        return 0
    os.kill(s["pid"], signal.SIGTERM)
    end = time.time() + 10
    while time.time() < end and running():
        time.sleep(0.05)
    if running():
        sys.stderr.write("runkit memwatch: pid %d did not stop\n" % s["pid"])
        return 1
    print("RUNKIT-MEMWATCH stopped")
    return 0


def hold():
    """-> why a new job has to wait for the watcher, or '': a live watcher says the machine is above its high mark."""
    s = read_state()
    if not s or s.get("level") == "ok" or s.get("stopped") or time.time() - s.get("heartbeat", 0) > STALE_S or not running():
        return ""
    return "the memory watcher reports level=%s (wired %d MB of %d MB)" % (s["level"], s.get("wired_mb", 0), s.get("memsize_mb", 0))


def status(as_json=False):
    ok, line = health()
    s = read_state() or {}
    if as_json:
        print(json.dumps({"format": "runkit-memwatch-status", "version": 1, "running": ok, "line": line,
                          "level": s.get("level") if ok else None, "pid": s.get("pid") if ok else None,
                          "roots": s.get("roots", []) if ok else settings()["roots"],
                          "heartbeat_age_s": round(time.time() - s["heartbeat"], 1) if s.get("heartbeat") else None,
                          "last_stop": s.get("last_stop"), "last_alert": s.get("last_alert")}))
        return 0 if ok else 1
    print("RUNKIT-MEMWATCH " + line)
    if s.get("last_stop"):
        x = s["last_stop"]
        print("  last stop: pid %d %s %d MB, floor_to_stop_ms=%d" % (x["pid"], x["exe"], x["mb"], x["floor_to_stop_ms"]))
    if s.get("last_alert"):
        print("  last alert: " + s["last_alert"])
    return 0 if ok else 1


def main(argv):
    as_json = argv[1:] == ["--json"] and argv[0] in ("status", "--status")
    cmd = argv[0] if len(argv) == 1 or as_json else ""
    if cmd in ("-h", "--help"):
        sys.stdout.write(USAGE)
        return 0
    if cmd not in ("start", "stop", "status", "--status", "run"):
        sys.stderr.write(USAGE)
        return 2
    if sys.platform != "darwin":
        sys.stderr.write("runkit memwatch: needs macOS\n")
        return 4
    show = lambda: status(as_json)
    return {"start": start, "stop": stop, "status": show, "--status": show, "run": lambda: Watcher().run()}[cmd]()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
