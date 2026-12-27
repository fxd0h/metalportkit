"""runkit-lock: locks that cannot be held by a stuck job, waits that cannot spin forever, ssh that cannot hang.

  run   --lock PATH [--shared] [--kind K] [--stall-min N] [--max-hold-min N] [--wait-max S] [--progress GLOB]... [--on-kill CMD]
        [--alert FILE]... [--label TEXT] [--cpu-min S] -- COMMAND...
        Take the exclusive lock PATH (flock; the wait has a deadline, exit 75), run COMMAND in its own session and
        record WHO holds it in PATH.holder (pid, command, start, limits) and a heartbeat in PATH.hb. The holder is
        killed (whole process tree, then --on-kill for remote legs) when it makes NO PROGRESS for --stall-min minutes
        or holds the lock longer than --max-hold-min (exit 124). Progress = the tree used >= --cpu-min CPU seconds
        (default 2) since the last progress, or a file matching --progress changed (size/mtime), or the holder touched
        $MPK_RUNKIT_LOCK_BEAT (`runkit-lock beat`, for a wait that is legitimate for an outside reason, e.g. a live game).
        A job that keeps working is never killed by the stall rule, nor one that wants a core and gets none. Time in which nobody
        looked (the machine slept, the watcher itself stood still) does not count as idle.
        --shared takes it shared (LOCK_SH): any number of shared holders run side by side, never beside an exclusive one;
        each has its own record, limits and heartbeat. A waiting exclusive job holds new shared ones back (PATH.gate) until
        it has the lock or its --wait-max passes, then gives the place back. --shared under a holder of the same lock does
        not take it again; exclusive under a shared holder of the same lock is refused (it would wait for itself).
  watchdog [--dir D]... [--legacy PATH:KIND[:STALL_MIN[:MAX_MIN]]]... [--alert FILE]... [--dry-run]
        One pass (run it every 2 min from launchd): for every PATH.holder in the dirs (and legacy lockf/flock
        holders found with lsof), decide the same way as `run` does and kill the tree of a stuck holder, free the lock,
        append one alert line. Also reaps orphans of a dead `run` wrapper. Waiters call the same check while they wait.
  wait  --deadline S (--pid P | --file F | --gone-name NAME | --lock PATH) [--poll S]
        A wait loop with a deadline (exit 75). --gone-name matches the process NAME exactly (never the command line,
        so a waiter cannot match itself). --lock waits until the lock is free (reaping a stuck holder meanwhile).
  beat  touch $MPK_RUNKIT_LOCK_BEAT (progress signal for the enclosing `run`)
  timeout SECS -- COMMAND...   run in its own session, kill the whole group at the deadline (exit 124)
  ssh   [--timeout S] [ssh args...]   ssh with BatchMode, ConnectTimeout, ServerAliveInterval/CountMax and a hard
        deadline (default 900 s; env MPK_RUNKIT_SSH_TIMEOUT), so a dropped link ends the call; env MPK_RUNKIT_SSH_BIN: another ssh program
  status [--dir D]... [--lock P]... [--clean]   list holders; every lock file FREE/HELD (flock test) and its stale record
No project names in here: project locks, kinds and alert files are passed in by the caller."""
import argparse, errno, fcntl, glob, json, os, re, signal, socket, subprocess, sys, time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "lib"))
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import runkit_secrets as secrets  # noqa: E402
try:
    import runkit_sched         # GPU time of a tree
except ImportError:
    runkit_sched = None         # this file copied to a machine on its own: CPU, output and child processes still count
try:
    from mpk_config import env as setting    # MPK_* names, and the names from before the prefix
except ImportError:               # this file copied alone to another machine
    setting = os.environ.get

KINDS = {  # kind -> (stall minutes, max hold minutes; 0 = none)
    "play": (5, 0), "heavy": (15, 150), "prebake": (10, 360), "probuild": (15, 90),
    "experiment": (20, 600), "default": (10, 240),
}
LOOK_S = 150.0               # the longest time between two looks that counts as watched (the watchdog comes every 2 minutes)
HOST = socket.gethostname().split(".")[0]


def now():
    return time.time()


def stamp(t=None):
    return time.strftime("%F %T", time.localtime(t or now()))


# ----------------------------------------------------------------------------------------------- processes
def parse_cpu(s):
    """ps TIME field -> seconds: [dd-]hh:mm:ss[.cc] or m:ss.cc"""
    d = 0
    if "-" in s:
        d, s = s.split("-", 1)
    parts = s.split(":")
    try:
        sec = 0.0
        for p in parts:
            sec = sec * 60 + float(p)
        return float(d) * 86400 + sec
    except ValueError:
        return 0.0


def table():
    """pid -> (ppid, pgid, cpu_s, comm, state)"""
    out = {}
    r = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,time=,state=,comm="], capture_output=True, text=True)
    for line in r.stdout.splitlines():
        f = line.split(None, 5)
        if len(f) < 6:
            continue
        try:
            out[int(f[0])] = (int(f[1]), int(f[2]), parse_cpu(f[3]), os.path.basename(f[5]), f[4])
        except ValueError:
            continue
    return out


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError as e:
        return e.errno == errno.EPERM


def ancestors(pid, tab):
    out, p = set(), pid
    while p > 1 and p in tab and p not in out:
        out.add(p)
        p = tab[p][0]
    return out


def tree(root, pgid, tab):
    """root + descendants (+ every process of the session group `pgid`, when given)."""
    kids = {}
    for p, v in tab.items():
        kids.setdefault(v[0], []).append(p)
    out, todo = set(), [root] if root in tab else []
    while todo:
        p = todo.pop()
        if p in out:
            continue
        out.add(p)
        todo.extend(kids.get(p, []))
    if pgid and pgid > 1:
        out |= {p for p, v in tab.items() if v[1] == pgid}
    return out


def kill_tree(root, pgid, grace=5.0):
    """TERM, wait, KILL. Never touches this process or its ancestors."""
    import runkit_end
    return runkit_end.end_tree(root, pgid, grace)


# ----------------------------------------------------------------------------------------------- holder records
def side(lock, ext):
    """Where the sidecar file of `lock` lives: next to it, or in $MPK_RUNKIT_LOCK_META_DIR (a directory the watchdog can read even
    when the lock itself sits in a place a launchd agent cannot, e.g. ~/Documents)."""
    lock = os.path.expanduser(lock)
    d = setting("MPK_RUNKIT_LOCK_META_DIR")
    if not d:
        return lock + ext
    d = os.path.expanduser(d)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, os.path.abspath(lock).strip("/").replace("/", "_") + ext)


def jload(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def jsave(path, obj):
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def drop(*paths):
    for p in paths:
        try:
            os.unlink(p)
        except OSError:
            pass


def register(lock, kind="default", pid=None, pgid=0, cmd="", stall_min=None, max_hold_min=None, progress=(), on_kill="",
             alerts=(), label="", cpu_min=2.0, tag=""):
    lock = os.path.expanduser(lock)
    ks, km = KINDS.get(kind, KINDS["default"])
    rec = {"lock": lock, "kind": kind, "pid": pid or os.getpid(), "pgid": pgid, "cmd": secrets.redact(cmd)[:300], "host": HOST,
           "start": now(), "mono": time.monotonic(), "stall_s": 60 * (ks if stall_min is None else stall_min),
           "max_hold_s": 60 * (km if max_hold_min is None else max_hold_min), "progress": list(progress),
           "on_kill": on_kill, "alerts": list(alerts), "label": label, "cpu_min": cpu_min,
           "beat": side(lock, tag + ".beat"), "tag": tag}
    jsave(side(lock, tag + ".holder"), rec)
    drop(side(lock, tag + ".hb"))
    return rec


def unregister(lock, tag=""):
    lock = os.path.expanduser(lock)
    drop(side(lock, tag + ".holder"), side(lock, tag + ".hb"))
    if tag:
        drop(side(lock, tag + ".beat"))


def shared_records(lock):
    """The records of the shared holders of `lock`, oldest first."""
    base = side(os.path.expanduser(lock), ".sh-")
    recs = [jload(p) for p in glob.glob(glob.escape(base) + "*.holder")]
    return sorted((r for r in recs if r), key=lambda r: r["start"])


def sig_of(globs):
    s = []
    for g in globs:
        for f in sorted(glob.glob(os.path.expanduser(g)))[:300]:
            try:
                st = os.stat(f)
                s.append((f, st.st_size, int(st.st_mtime)))
            except OSError:
                pass
    return s


def doing_more(hb, kids, tab):
    """Activity that CPU time does not show, since the last look: GPU time of the tree, or other child processes (not
    counting `sleep`: a loop that only sleeps is idle; nor `ps` and `ioreg`: this very look starts them as children of the
    holder, and they would make every holder look busy). Keeps its marks in hb."""
    now_kids = sorted(p for p in kids if p in tab and tab[p][3] not in ("sleep", "ps", "ioreg"))
    g = runkit_sched.gpu_times() if runkit_sched else {}
    gpu = sum(g.get(p, 0) for p in kids)
    more = ("kids" in hb and now_kids != hb["kids"]) or ("gpu_ns" in hb and gpu - hb["gpu_ns"] > 1e7)
    hb["kids"], hb["gpu_ns"] = now_kids, gpu
    return more


def verdict(rec, tab=None, t=None):
    """-> (reason or '', idle_s, held_s, hb). Updates PATH.hb. reason: 'orphan', 'stall', 'max-hold' or ''."""
    t = t or now()
    tab = tab if tab is not None else table()
    lock = rec["lock"]
    held = t - rec["start"]
    if rec.get("mono") is not None:         # the wall clock may have been set back since; after a restart of the machine this one is smaller
        held = max(held, time.monotonic() - rec["mono"])
    root, pgid = rec["pid"], rec.get("pgid", 0)
    members = tree(root, pgid, tab)
    if not alive(root):
        return ("orphan" if members else "dead"), 0, held, None
    cpu = sum(tab[p][2] for p in members if p in tab)
    tag = rec.get("tag", "")
    sig = sig_of(list(rec.get("progress", [])) + [rec.get("beat", side(lock, tag + ".beat"))])
    hb = jload(side(lock, tag + ".hb")) or {"last_progress": t, "mark": cpu, "sig": sig, "ts": t}
    # Only time that somebody watched counts as idle: when the machine slept, or the watcher got no core, the job most likely had none
    # either. So one look adds LOOK_S at most, and a stall takes several looks.
    if t < hb.get("ts", t):                 # the clock was set back: the silence before it still counts
        hb["last_progress"] -= hb["ts"] - t
        hb["ts"] = t
    look = min(LOOK_S, max(30.0, rec["stall_s"] / 2.0)) if rec["stall_s"] else LOOK_S
    hb["last_progress"] += max(0.0, t - hb.get("ts", t) - look)
    if sig != [tuple(x) for x in hb.get("sig", [])]:
        hb["last_progress"], hb["sig"] = t, sig
    if cpu - hb["mark"] >= rec.get("cpu_min", 2.0):
        hb["last_progress"], hb["mark"] = t, cpu
    elif doing_more(hb, members - {root}, tab):
        hb["last_progress"] = t             # near-zero CPU, but the GPU works for it or it runs one child after another
    elif any(tab[p][4][:1] == "R" and tab[p][3] not in ("ps", "ioreg") for p in members - {os.getpid(), root if pgid else 0} if p in tab):
        hb["last_progress"] = t             # it wants a core and gets none: the machine is full, the job is not stuck
    elif cpu < hb["mark"]:
        hb["mark"] = cpu                    # children exited: not progress, but do not mask later CPU use
    hb["ts"] = t
    hb["cpu"] = round(cpu, 2)
    try:
        jsave(side(lock, tag + ".hb"), hb)
    except OSError:
        pass
    idle = t - hb["last_progress"]
    if rec["stall_s"] > 0 and idle > rec["stall_s"]:
        return "stall", idle, held, hb
    if rec["max_hold_s"] > 0 and held > rec["max_hold_s"]:
        return "max-hold", idle, held, hb
    return "", idle, held, hb


def alert(rec, reason, idle, held, victims, extra=""):
    line = "%s LOCK-ALERT host=%s kind=%s reason=%s lock=%s pid=%s idle=%dm%02ds held=%dm killed=%d%s cmd=%s" % (
        stamp(), HOST, rec.get("kind"), reason, rec["lock"], rec["pid"], idle // 60, idle % 60, held // 60,
        len(victims), extra, (rec.get("cmd") or "")[:120].replace("\n", " "))
    outs = list(rec.get("alerts", [])) + [p for p in setting("MPK_RUNKIT_LOCK_ALERTS", "").split(":") if p]
    md = setting("MPK_RUNKIT_LOCK_META_DIR")
    outs.append(os.path.join(os.path.expanduser(md) if md else (os.path.dirname(rec["lock"]) or "."), "lock-watchdog.log"))
    for o in dict.fromkeys(outs):
        try:
            with open(os.path.expanduser(o), "a") as f:
                f.write(line + "\n")
        except OSError:
            pass
    print(line, file=sys.stderr)
    return line


def enforce(rec, reason, idle, held, dry=False):
    if dry:
        alert(rec, reason + "(dry-run)", idle, held, [])
        return []
    victims = kill_tree(rec["pid"], rec.get("pgid", 0))
    extra = ""
    if rec.get("on_kill"):
        try:
            r = subprocess.run(rec["on_kill"], shell=True, timeout=45, capture_output=True, text=True)
            extra = " on_kill_rc=%d" % r.returncode
        except subprocess.TimeoutExpired:
            extra = " on_kill_rc=timeout"
    alert(rec, reason, int(idle), int(held), victims, extra)
    return victims


def who_has(path, limit_s=None):
    """The pids that have `path` open, or None when nobody could tell. lsof can block for ever behind a process that is
    stuck in the kernel, and such an lsof may not die when killed, so nothing here waits for it without a limit."""
    limit_s = float(setting("MPK_RUNKIT_LOCK_LSOF_S", "10")) if limit_s is None else limit_s
    try:
        p = subprocess.Popen(["lsof", "-t", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             universal_newlines=True)
    except OSError:
        return None
    try:
        out = p.communicate(timeout=limit_s)[0]
    except subprocess.TimeoutExpired:
        p.kill()
        try:
            p.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            pass                # it is left behind rather than waited for
        return None
    return [int(x) for x in out.split() if x.isdigit()]


UNKNOWN = "could not tell who has it open"


def legacy_holder(path, kind, stall_min, max_min):
    """A lockf/flock holder that predates this tool: no sidecar, find the pid with lsof, ps-based tree."""
    seen = who_has(path)
    if seen is None:
        return UNKNOWN          # not "nobody": nothing may be freed or killed on this
    pids = [x for x in seen if x != os.getpid()]
    if not pids:
        return None
    tab = table()
    # lsof lists WAITERS too (they have the file open while blocked in flock). lockf(1) forks the command only after it got
    # the lock, so a holder is a pid with a child; a waiter has none. Without a child we cannot tell: leave it alone.
    parents = {v[0] for v in tab.values()}
    pids = [p for p in pids if p in parents]
    if not pids:
        return None
    pid = min(pids, key=lambda p: ancestors(p, tab).__len__())   # the outermost holder
    rec = jload(side(path, ".holder-legacy"))
    if not rec or rec.get("pid") != pid:
        et = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        age = parse_cpu(et) if et else 0
        rec = {"lock": path, "kind": kind, "pid": pid, "pgid": 0, "cmd": "legacy holder pid %d" % pid, "host": HOST,
               "start": now() - age, "stall_s": 60 * stall_min, "max_hold_s": 60 * max_min, "progress": [],
               "on_kill": "", "alerts": [], "cpu_min": 2.0, "beat": side(path, ".beat"), "legacy": True}
        try:
            jsave(side(path, ".holder-legacy"), rec)
        except OSError:
            pass
    return rec


def check_record(lock, rec, dry=False):
    reason, idle, held, _ = verdict(rec)
    if reason == "dead":
        if not rec.get("legacy"):
            unregister(lock, rec.get("tag", ""))
        return "cleared-stale"
    if reason:
        enforce(rec, reason, idle, held, dry)
        if not dry:
            time.sleep(0.5)
            if not alive(rec["pid"]):
                unregister(lock, rec.get("tag", ""))
                drop(side(lock, ".holder-legacy"))
        return reason
    return ""


def check_lock(lock, dry=False, legacy=None):
    """One decision per holder of one lock (one exclusive, or every shared one). -> action string or ''."""
    lock = os.path.expanduser(lock)
    shared = shared_records(lock)
    rec = jload(side(lock, ".holder"))
    if rec is None and legacy and not shared:
        rec = legacy_holder(lock, *legacy)
        if rec == UNKNOWN:
            return "%s: left as it is" % UNKNOWN
    acts = [check_record(lock, r, dry) for r in ([rec] if rec else []) + shared]
    return " ".join(x for x in acts if x)


# ----------------------------------------------------------------------------------------------- commands
def held_here(lock):
    """How a process above this one holds `lock` ('sh', 'ex' or ''), by what it handed down in the environment."""
    for e in (setting("MPK_RUNKIT_LOCK_NEST") or "").split("\n"):
        f = e.split("\t")
        if len(f) == 3 and f[0] == os.path.abspath(lock) and f[2].isdigit() and alive(int(f[2])) and lock_state(lock)[0] == "HELD":
            return f[1]
    return ""


def try_flock(fd, how):
    try:
        fcntl.flock(fd, how | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def gate_record(gate):
    """The waiting exclusive job that holds the gate: {pid, cmd, until}, or {}."""
    try:
        with open(gate) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def holders_text(lock):
    rec = jload(side(lock, ".holder"))
    if rec:
        return "holder pid %s, %s" % (rec.get("pid", "?"), rec.get("cmd", "?")[:80])
    shared = shared_records(lock)
    if shared:
        return "%d shared holder(s): %s" % (len(shared), "; ".join("pid %s, %s" % (r["pid"], r["cmd"][:40]) for r in shared[:4]))
    return "holder pid ?, ?"


def acquire(a, lock, cmd):
    """-> the fd that holds the lock, or None when --wait-max passed."""
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
    gate = lock + ".gate"
    gfd = os.open(gate, os.O_RDWR | os.O_CREAT, 0o644)
    t0, said, last_reap, mine = now(), False, 0, False
    try:
        while True:
            why = ""
            if a.shared:
                free = try_flock(gfd, fcntl.LOCK_SH)
                first = {} if free else gate_record(gate)
                # an exclusive waiter past its own maximum (stopped, so it cannot leave) holds nobody back
                if free or (first.get("until") and now() > first["until"] + 5):
                    got = try_flock(fd, fcntl.LOCK_SH)
                    if free:
                        fcntl.flock(gfd, fcntl.LOCK_UN)
                    if got:
                        return fd
                else:
                    why = "an exclusive job waits first, pid %s" % first.get("pid", "?")
            else:
                if not mine and try_flock(gfd, fcntl.LOCK_EX):
                    mine = True
                    os.ftruncate(gfd, 0)
                    os.pwrite(gfd, json.dumps({"pid": os.getpid(), "cmd": secrets.redact(" ".join(cmd))[:120],
                                               "until": t0 + a.wait_max if a.wait_max else 0}).encode(), 0)
                if mine and try_flock(fd, fcntl.LOCK_EX):
                    return fd
            if not said:
                print("runkit-lock: waiting for %s (%s)" % (lock, why or holders_text(lock)), file=sys.stderr)
                said = True
            if now() - last_reap >= float(setting("MPK_RUNKIT_LOCK_REAP_S", "20")):
                last_reap = now()
                check_lock(lock, legacy=(a.kind, a.stall_min or KINDS.get(a.kind, KINDS["default"])[0], 0))
            if a.wait_max and now() - t0 > a.wait_max:
                print("runkit-lock: gave up after %ds waiting for %s" % (a.wait_max, lock), file=sys.stderr)
                os.close(fd)
                return None
            time.sleep(float(setting("MPK_RUNKIT_LOCK_POLL_S", "0.5")))
    finally:
        if mine:
            os.ftruncate(gfd, 0)
        os.close(gfd)


def cmd_run(a):
    lock = os.path.expanduser(a.lock)
    os.makedirs(os.path.dirname(lock) or ".", exist_ok=True)
    cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
    if not cmd:
        print("runkit-lock: no command", file=sys.stderr)
        return 2
    above = held_here(lock)
    if above and a.shared:
        print("runkit-lock: %s is already held by a job above this one, running under it" % lock, file=sys.stderr)
        sys.stderr.flush()
        os.execvpe(cmd[0], cmd, os.environ)
    if above == "sh":
        print("runkit-lock: refused: a job above this one holds %s shared, so an exclusive take would wait for itself" % lock,
              file=sys.stderr)
        return 2
    fd = acquire(a, lock, cmd)
    if fd is None:
        return 75
    for r in shared_records(lock):       # a killed shared holder left its record, and maybe processes: end them now
        if not alive(r["pid"]):
            check_record(lock, r)
    tag = ".sh-%d" % os.getpid() if a.shared else ""
    nest = "\t".join((os.path.abspath(lock), "sh" if a.shared else "ex", str(os.getpid())))
    nest = "\n".join(x for x in (nest, setting("MPK_RUNKIT_LOCK_NEST")) if x)
    env = dict(os.environ, MPK_RUNKIT_LOCK_BEAT=side(lock, tag + ".beat"), MPK_RUNKIT_LOCK_HELD=lock,
               MPK_RUNKIT_LOCK_NEST=nest)
    child = subprocess.Popen(cmd, env=env, start_new_session=True)
    rec = register(lock, a.kind, os.getpid(), child.pid, " ".join(cmd), a.stall_min, a.max_hold_min, a.progress,
                   a.on_kill, a.alert, a.label, a.cpu_min, tag)
    print("runkit-lock: HOLD%s %s kind=%s pid=%d stall=%dm max=%dm" % (" shared" if a.shared else "", lock, a.kind, os.getpid(), rec["stall_s"] // 60,
                                                                     rec["max_hold_s"] // 60), file=sys.stderr)

    def fwd(sig, _f):
        try:
            os.killpg(child.pid, sig)
        except OSError:
            pass
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, fwd)
    killed, nxt = "", time.monotonic() + 5
    try:
        while child.poll() is None:
            time.sleep(0.5)
            if time.monotonic() >= nxt:
                nxt = time.monotonic() + 5
                reason, idle, held, _ = verdict(rec)
                if reason in ("stall", "max-hold"):
                    killed = reason
                    enforce(rec, reason, idle, held)
                    break
        rc = child.wait()
    finally:
        if child.poll() is None:            # the wrapper itself is leaving (exception): do not leave the job unlocked
            kill_tree(child.pid, child.pid, grace=2.0)
        unregister(lock, tag)
        os.close(fd)
    if killed:
        return 124
    return rc if rc >= 0 else 128 - rc


def cmd_watchdog(a):
    dirs = list(a.dir) + [d for d in setting("MPK_RUNKIT_LOCK_DIRS", "").split(":") if d]
    if a.alert:
        os.environ["MPK_RUNKIT_LOCK_ALERTS"] = ":".join([setting("MPK_RUNKIT_LOCK_ALERTS", "")] + a.alert)
    acted = 0
    locks = []
    for d in dirs:
        for h in sorted(glob.glob(os.path.join(os.path.expanduser(d), "*.holder"))):
            r0 = jload(h)
            if r0 and r0.get("lock"):
                locks.append((r0["lock"], None))
    for spec in a.legacy:
        p = spec.split(":")
        locks.append((p[0], (p[1] if len(p) > 1 else "default", float(p[2]) if len(p) > 2 and p[2] else 10,
                             float(p[3]) if len(p) > 3 and p[3] else 0)))
    for lock, leg in locks:
        try:
            r = check_lock(lock, a.dry_run, leg)
        except Exception as e:  # one bad record must not stop the pass
            print("runkit-lock watchdog: %s: %s" % (lock, e), file=sys.stderr)
            continue
        if r:
            acted += 1
            print("runkit-lock watchdog: %s -> %s" % (lock, r))
    return 0


def cmd_wait(a):
    end, me = time.monotonic() + a.deadline, os.getpid()
    last_reap = 0
    while True:
        if a.pid is not None and not alive(a.pid):
            return 0
        if a.file and os.path.exists(os.path.expanduser(a.file)):
            return 0
        if a.gone_name:
            tab = table()
            if not any(v[3] == a.gone_name for p, v in tab.items() if p != me):
                return 0
        if a.lock:
            lk = os.path.expanduser(a.lock)
            fd = os.open(lk, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_UN)
                return 0
            except OSError:
                if now() - last_reap > float(setting("MPK_RUNKIT_LOCK_REAP_S", "20")):
                    last_reap = now()
                    check_lock(lk)
            finally:
                os.close(fd)
        if time.monotonic() > end:
            print("runkit-lock: wait gave up after %ds" % a.deadline, file=sys.stderr)
            return 75
        time.sleep(a.poll)


def cmd_beat(a):
    p = setting("MPK_RUNKIT_LOCK_BEAT")
    if p:
        with open(p, "a"):
            os.utime(p, None)
    return 0


def cmd_timeout(a):
    cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
    import runkit_end
    leash, ch, came = runkit_end.Leash(), None, []

    def fwd(sig, _f):
        came.append(sig)                # until the command is held: passed on below
        if ch is not None:
            try:
                os.killpg(ch.pid, sig)
            except OSError:
                pass
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, fwd)
    try:
        try:
            ch = leash.start(cmd, group=True)
        except runkit_end.NotHeld as e:
            print("runkit-lock: %s" % e, file=sys.stderr)
            return 125
        for sig in list(came):
            fwd(sig, None)
        return timed(ch, cmd, a.secs)
    finally:
        leash.done()


def timed(ch, cmd, secs):
    try:
        rc = ch.wait(timeout=secs)
    except subprocess.TimeoutExpired:
        print("runkit-lock: timeout %ds, killing the group of %s" % (secs, cmd[0]), file=sys.stderr)
        kill_tree(ch.pid, ch.pid, grace=3.0)
        ch.wait()
        return 124
    return rc if rc >= 0 else 128 - rc


def cmd_ssh(a):
    secs = a.timeout if a.timeout is not None else float(setting("MPK_RUNKIT_SSH_TIMEOUT", "900"))
    opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3"]
    ns = argparse.Namespace(secs=secs, cmd=[setting("MPK_RUNKIT_SSH_BIN", "/usr/bin/ssh")] + opts + a.args)
    return cmd_timeout(ns)


def lock_state(path):
    """FREE or HELD by a non-blocking flock test (the kernel truth), plus the text record a holder may have left in the file.
    A FREE lock with a record means its last holder ended without cleaning it: the record is stale, never a holder."""
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError as e:
        return "MISSING", "", str(e)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            st = "HELD"
        else:
            st = "FREE"
            fcntl.flock(fd, fcntl.LOCK_UN)
        txt = os.pread(fd, 400, 0).decode(errors="replace").strip()
    finally:
        os.close(fd)
    return st, txt, ""


def clean_stale(path):
    """Empty the stale text record of a FREE lock, holding the lock while doing it (a new holder cannot race us)."""
    fd = os.open(path, os.O_RDWR)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        os.ftruncate(fd, 0)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    finally:
        os.close(fd)


def cmd_status(a):
    locks, listed = [os.path.expanduser(p) for p in (a.lock or [])], set()
    for d in a.dir:
        for h in sorted(glob.glob(os.path.join(os.path.expanduser(d), "*.holder"))):
            rec = jload(h)
            if not rec:
                continue
            held, hb = now() - rec["start"], jload(h[:-7] + ".hb")
            listed.add((rec["lock"], rec["pid"]))
            print("%s kind=%s pid=%s alive=%s held=%dm idle=%dm cmd=%s" % (
                rec["lock"] + (" shared" if rec.get("tag") else ""), rec["kind"], rec["pid"], alive(rec["pid"]), held // 60,
                (now() - (hb or {}).get("last_progress", now())) // 60, rec["cmd"][:80]))
        locks += sorted(p for p in glob.glob(os.path.join(os.path.expanduser(d), "*.lock")) if os.path.isfile(p))   # *.lock dirs = mkdir locks
    for p in dict.fromkeys(locks):
        st, txt, err = lock_state(p)
        if st == "MISSING":
            print("%s state=MISSING (%s)" % (p, err)); continue
        line = "%s state=%s" % (p, st)
        if txt:
            pid = txt.split()[0] if txt.split() and txt.split()[0].isdigit() else ""
            rec = "record=%r" % txt[:120]
            if pid:
                rec += " record_pid=%s alive=%s" % (pid, alive(int(pid)))
            if st == "FREE":
                rec = "STALE " + rec
                if a.clean and clean_stale(p):
                    rec += " (cleaned)"
            line += " " + rec
        first = gate_record(p + ".gate")
        if first and st == "HELD":
            fd = os.open(p + ".gate", os.O_RDWR)
            if not try_flock(fd, fcntl.LOCK_SH):
                line += " exclusive_waiting_pid=%s cmd=%r" % (first.get("pid"), first.get("cmd", "")[:80])
            os.close(fd)
        print(line)
        x = jload(side(p, ".holder")) if st == "HELD" else None    # not beside the lock under MPK_RUNKIT_LOCK_META_DIR
        if x and (x["lock"], x["pid"]) not in listed:
            print("  exclusive pid=%s alive=%s held=%dm kind=%s cmd=%s" % (
                x["pid"], alive(x["pid"]), (now() - x["start"]) // 60, x["kind"], x["cmd"][:80]))
        for r in shared_records(p):
            if (r["lock"], r["pid"]) not in listed:
                print("  shared pid=%s alive=%s held=%dm kind=%s cmd=%s" % (
                    r["pid"], alive(r["pid"]), (now() - r["start"]) // 60, r["kind"], r["cmd"][:80]))
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "ssh":      # ssh options start with '-': do not let argparse look at them
        rest, to = argv[1:], None
        if rest and rest[0] == "--timeout" and len(rest) > 1:
            to, rest = float(rest[1]), rest[2:]
        return cmd_ssh(argparse.Namespace(timeout=to, args=rest))
    ap = argparse.ArgumentParser(prog="runkit-lock", description=__doc__.split("\n")[0])
    sp = ap.add_subparsers(dest="c", required=True)
    r = sp.add_parser("run")
    r.add_argument("--lock", required=True)
    r.add_argument("--shared", action="store_true", help="LOCK_SH: run beside other shared holders")
    r.add_argument("--kind", default="default")
    r.add_argument("--stall-min", type=float)
    r.add_argument("--max-hold-min", type=float)
    r.add_argument("--wait-max", type=float, default=3600)
    r.add_argument("--progress", action="append", default=[])
    r.add_argument("--on-kill", default="")
    r.add_argument("--alert", action="append", default=[])
    r.add_argument("--label", default="")
    r.add_argument("--cpu-min", type=float, default=2.0)
    r.add_argument("cmd", nargs=argparse.REMAINDER)
    w = sp.add_parser("watchdog")
    w.add_argument("--dir", action="append", default=[])
    w.add_argument("--legacy", action="append", default=[])
    w.add_argument("--alert", action="append", default=[])
    w.add_argument("--dry-run", action="store_true")
    q = sp.add_parser("wait")
    q.add_argument("--deadline", type=float, required=True)
    q.add_argument("--pid", type=int)
    q.add_argument("--file")
    q.add_argument("--gone-name")
    q.add_argument("--lock")
    q.add_argument("--poll", type=float, default=5)
    sp.add_parser("beat")
    t = sp.add_parser("timeout")
    t.add_argument("secs", type=float)
    t.add_argument("cmd", nargs=argparse.REMAINDER)
    s = sp.add_parser("ssh")
    s.add_argument("--timeout", type=float)
    s.add_argument("args", nargs=argparse.REMAINDER)
    st = sp.add_parser("status")
    st.add_argument("--lock", action="append", default=[], help="a lock file: FREE/HELD by flock test + any stale record")
    st.add_argument("--clean", action="store_true", help="empty the stale record of FREE locks")
    st.add_argument("--dir", action="append", default=[])
    a = ap.parse_args(argv)
    return {"run": cmd_run, "watchdog": cmd_watchdog, "wait": cmd_wait, "beat": cmd_beat, "timeout": cmd_timeout,
            "ssh": cmd_ssh, "status": cmd_status}[a.c](a)


if __name__ == "__main__":
    sys.exit(main())
