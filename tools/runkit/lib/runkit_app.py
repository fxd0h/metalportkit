"""Is the application running? The one answer for every runkit tool, and the queue-ordered application lock.
Stdlib only, Python >= 3.9.

running(exes, pid_files)  the processes of the application, found by PROCESS NAME (`pgrep -x NAME`: the kernel's
                          process name, never the command-line text) and by pid files (the pid must be alive and, when
                          names are given, carry one of them: a reused pid does not count). A waiter whose command line
                          merely contains the run command (`bash -c "... app run ..."`, `ssh host 'app run'`) is never
                          the application. This process and its ancestors are always excluded.
AppLock                   one application at a time on a machine: tickets in <lock>.queue/ give first-come order, an
                          flock on <lock> is the lock itself, and the application must not be running (another copy
                          started without the lock) before the holder starts. Dead waiters' tickets are removed.
quiet(q, ...)             the machine is quiet for q.window_s: the application not running and GPU / CPU below the
                          limits (macOS: ioreg GPU 'Device Utilization %', ps %cpu of everything else).
machine_state()           what a measurement ran on, reported by quiet() and never judged: the power source and power
                          mode (macOS `pmset`; unknown elsewhere) and the processes stuck exiting (ps state ?E...).
"""
import fcntl
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import runkit_machine

MAXCOMLEN = 16   # macOS keeps 16 bytes of a process name; pgrep -x compares against that


class Busy(Exception):
    """Gave up waiting (exit 75 for the caller)."""


def _ancestors():
    out, pid = {os.getpid()}, os.getpid()
    for _ in range(64):
        r = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not r.isdigit() or int(r) <= 1 or int(r) in out:
            break
        pid = int(r)
        out.add(pid)
    return out


def comm(pid):
    r = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return os.path.basename(r) if r else None


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _names(exes):
    out = []
    for e in exes:
        b = os.path.basename(e)
        out.append(b)
        if len(b) > MAXCOMLEN - 1:
            out.append(b[:MAXCOMLEN - 1])
            out.append(b[:MAXCOMLEN])
    return list(dict.fromkeys(out))


def running(exes=(), pid_files=(), exclude=None):
    """[(pid, name, how)] of the running application (empty = not running)."""
    exclude = _ancestors() if exclude is None else exclude
    names = _names(exes)
    found = {}
    for n in names:
        r = subprocess.run(["pgrep", "-x", n], capture_output=True, text=True)
        for p in r.stdout.split():
            if p.isdigit() and int(p) not in exclude:
                found[int(p)] = (int(p), n, "process name %s" % n)
    for pf in pid_files:
        try:
            p = int(open(os.path.expanduser(pf)).read().split()[0])
        except (OSError, ValueError, IndexError):
            continue
        if p in exclude or p in found or not alive(p):
            continue
        c = comm(p)
        if names and c not in names:
            continue                                   # a reused pid: another program now
        found[p] = (p, c or "?", "pid file %s" % pf)
    return sorted(found.values())


# ---------------------------------------------------------------------------------------------- machine quiet
def probe(probe_argv=None):
    if probe_argv:
        r = subprocess.run(probe_argv, capture_output=True, text=True)
        d = dict(re.findall(r"([a-z_]+)=([0-9.]+|unknown)", r.stdout))
        return {k: (None if v == "unknown" else float(v)) for k, v in d.items()}
    gpu = None
    if sys.platform == "darwin":
        r = subprocess.run(["ioreg", "-r", "-d", "1", "-c", "IOAccelerator"], capture_output=True, text=True)
        m = re.findall(r'"Device Utilization %"=([0-9]+)', r.stdout)
        gpu = float(max(int(x) for x in m)) if m else None
    me = str(os.getpid())
    rows = [l.split() for l in subprocess.run(["ps", "-A", "-o", "pid=,%cpu="], capture_output=True, text=True).stdout.splitlines()]
    cpu = sum(float(r[1]) for r in rows if len(r) == 2 and r[0] != me)
    return {"gpu": gpu, "cpu": cpu}


# ---------------------------------------------------------------------------------------------- what the run is on
POWER_MODES = {"0": "automatic", "1": "low", "2": "high"}


def _out(argv):
    """stdout of a command, "" when it cannot run."""
    try:
        return subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def parse_power(batt_text, settings_text):
    """{"source": ac|battery|unknown, "mode": automatic|low|high|unknown} from `pmset -g batt` and `pmset -g` (the
    settings in use: `powermode 0|1|2`, or `lowpowermode 0|1` on machines without the high mode)."""
    m = re.search(r"drawing from '([^']+)'", batt_text)
    source = {"AC Power": "ac", "Battery Power": "battery"}.get(m.group(1), "unknown") if m else "unknown"
    mode = "unknown"
    m = re.search(r"^\s*powermode\s+([0-9]+)", settings_text, re.M)
    if m:
        mode = POWER_MODES.get(m.group(1), "unknown")
    else:
        m = re.search(r"^\s*lowpowermode\s+([01])", settings_text, re.M)
        if m:
            mode = "low" if m.group(1) == "1" else "automatic"
    return {"source": source, "mode": mode}


def parse_stuck(ps_text):
    """[(pid, name)] of the processes stuck exiting in `ps -A -o pid=,state=,comm=`: state ?E (no run state, exiting).
    Such a process takes no signal and can keep memory and GPU resources until a restart."""
    out = []
    for line in ps_text.splitlines():
        f = line.split(None, 2)
        if len(f) >= 2 and f[0].isdigit() and f[1].startswith("?") and "E" in f[1]:
            out.append((int(f[0]), os.path.basename(f[2].strip()) if len(f) > 2 else "?"))
    return out


def machine_state():
    return {"power": parse_power(_out(["pmset", "-g", "batt"]), _out(["pmset", "-g"])),
            "stuck": parse_stuck(_out(["ps", "-A", "-o", "pid=,state=,comm="]))}


def state_line(s):
    stuck = ", ".join("%d %s" % x for x in s["stuck"][:5]) + (" ..." if len(s["stuck"]) > 5 else "")
    warn = s["power"]["source"] == "battery" or s["power"]["mode"] == "low" or s["stuck"]
    return "MACHINE %spower source=%s mode=%s stuck_exiting=%d%s" % (
        "WARN " if warn else "", s["power"]["source"], s["power"]["mode"], len(s["stuck"]),
        " (%s)" % stuck if stuck else "")


def named(why):
    """The programs behind "gpu 46 > 10" or "cpu 300 > 200", "" when the recorder cannot tell."""
    d, _ = runkit_machine.users()
    key = "gpu" if why.startswith("gpu") else "cpu"
    return runkit_machine.said(d[key + "_users"], key + "_pct") if d else ""


def quiet(q, exes=(), pid_files=(), log=lambda m: None):
    """Wait until the machine is quiet for q['window_s'] (0 = no check). Returns the samples; raises Busy after
    q['max_wait_s']. An unknown GPU reading is not quiet when gpu_max is set (fail closed)."""
    if not q or not float(q.get("window_s") or 0):
        return {"checked": False}
    deadline = time.time() + float(q.get("max_wait_s", 600))
    said = None
    while True:
        before = machine_state()                        # outside the window: on a loaded machine it takes longer than one
        samples, why, t0 = [], "", time.time()
        while not samples or time.time() - t0 < float(q["window_s"]):     # a window with no sample proves nothing
            app = running(exes, pid_files) if (exes or pid_files) else []
            s = probe(q.get("probe_argv"))
            s["app"] = len(app)
            samples.append(s)
            if app:
                why = "the application is running (%s)" % app[0][2]
            elif q.get("gpu_max") is not None and (s.get("gpu") is None or s["gpu"] > float(q["gpu_max"])):
                why = "gpu %s > %s" % (s.get("gpu"), q["gpu_max"])
            elif q.get("cpu_max") is not None and (s.get("cpu") is None or s["cpu"] > float(q["cpu_max"])):
                why = "cpu %s > %s" % (s.get("cpu"), q["cpu_max"])
            if why:
                # the number says that the machine is not quiet, the name says what to close
                who = named(why) if not app else ""
                why += " (%s)" % who if who else ""
                break
            time.sleep(float(q.get("interval_s", 5)))
        state = machine_state()
        # a process is stuck when it was exiting at both ends of the window: a normal exit passes through ?E too
        state["stuck"] = [x for x in state["stuck"] if x in before["stuck"]]
        line = state_line(state)
        if line != said:
            log(line)
            said = line
        if not why:
            log("QUIET ok %d samples over %ss" % (len(samples), q["window_s"]))
            return {"checked": True, "samples": samples, "machine": state}
        log("QUIET not yet: %s" % why)
        if time.time() > deadline:
            raise Busy("machine not quiet within %ss: %s" % (q.get("max_wait_s"), why))
        time.sleep(float(q.get("interval_s", 5)))


# ---------------------------------------------------------------------------------------------- the lock
def holder(path):
    """What the holder of a lock wrote about itself ("pid time label"), "" when nobody holds it."""
    try:
        fd = os.open(os.path.expanduser(path), os.O_RDONLY)
    except OSError:
        return ""
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return ""
    except OSError:
        return os.read(fd, 1000).decode("utf-8", "replace").strip() or "somebody"
    finally:
        os.close(fd)


class AppLock:
    """with AppLock(path, exes=..., pid_files=..., wait_s=..., label=...): one holder at a time, first come first served,
    and never while the application runs outside the lock."""

    def __init__(self, path, exes=(), pid_files=(), wait_s=3600.0, poll_s=1.0, label="", log=lambda m: None):
        self.path = os.path.expanduser(path)
        self.qdir = self.path + ".queue"
        self.exes, self.pid_files = list(exes), list(pid_files)
        self.wait_s, self.poll_s, self.label, self.log = float(wait_s), float(poll_s), label, log
        self.fd, self.ticket = None, None

    def _tickets(self):
        out = []
        for t in os.listdir(self.qdir):
            m = re.match(r"^(\d+)-(\d+)$", t)
            if not m:
                continue
            if not alive(int(m.group(2))):
                try:
                    os.remove(os.path.join(self.qdir, t))        # a dead waiter's ticket
                except OSError:
                    pass
                continue
            out.append(t)
        return sorted(out, key=lambda t: int(t.split("-")[0]))

    def __enter__(self):
        os.makedirs(self.qdir, exist_ok=True)
        self.ticket = "%d-%d" % (time.time_ns(), os.getpid())
        with open(os.path.join(self.qdir, self.ticket), "w") as f:
            f.write(self.label + "\n")
        deadline, said = time.time() + self.wait_s, ""
        try:
            while True:
                ts = self._tickets()
                why = ""
                if ts and ts[0] != self.ticket:
                    why = "queued behind %d earlier waiter(s)" % ts.index(self.ticket) if self.ticket in ts else "queued"
                else:
                    fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        app = running(self.exes, self.pid_files)
                        if app:
                            fcntl.flock(fd, fcntl.LOCK_UN)
                            os.close(fd)
                            why = "the application runs outside the lock (pid %d, %s)" % (app[0][0], app[0][2])
                        else:
                            self.fd = fd
                            os.ftruncate(fd, 0)
                            os.write(fd, ("%d %s %s\n" % (os.getpid(), time.strftime("%FT%T"), self.label)).encode())
                            try:    # who holds it, and when it counts as stuck (runkit-lock watchdog reads this)
                                import runkit_lock as RL
                                RL.register(self.path, "experiment", cmd=" ".join(sys.argv)[:300], label=self.label,
                                            alerts=[a for a in RL.setting("MPK_RUNKIT_LOCK_ALERTS", "").split(":") if a])
                            except Exception:
                                pass
                            self.log("LOCK held %s" % self.path)
                            return self
                    except OSError:
                        os.close(fd)
                        why = "lock %s held" % self.path
                        try:    # a waiter reaps a stuck holder instead of waiting for it forever
                            import runkit_lock as RL
                            if time.time() - getattr(self, "_reap", 0) > 30:
                                self._reap = time.time()
                                RL.check_lock(self.path)
                        except Exception:
                            pass
                if why != said:
                    self.log("LOCK waiting: %s" % why)
                    said = why
                if time.time() > deadline:
                    raise Busy("gave up after %ss: %s" % (self.wait_s, why))
                time.sleep(self.poll_s)
        except BaseException:
            self._drop_ticket()
            raise

    def _drop_ticket(self):
        if self.ticket:
            try:
                os.remove(os.path.join(self.qdir, self.ticket))
            except OSError:
                pass
            self.ticket = None

    def __exit__(self, *x):
        if self.fd is not None:
            try:
                import runkit_lock as RL
                RL.unregister(self.path)
            except Exception:
                pass
            try:    # leave no holder text behind: a FREE lock with a pid in it reads as held to a person
                os.ftruncate(self.fd, 0)
            except OSError:
                pass
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None
        self._drop_ticket()
