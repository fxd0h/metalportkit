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
machine_state()           what a measurement ran on, reported by quiet() and never judged: the power source, the power
                          mode that is set (macOS `pmset`), the one powerd applies (`notifyutil -g`; both unknown
                          elsewhere) and the processes stuck exiting (ps state ?E...).
PowerWatch                the applied mode during one run, for a caller that asks for a mode (runkit-experiment).
"""
import fcntl
import os
import re
import subprocess
import sys
import threading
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


# The mode in force, as powerd publishes it in notify states (macOS; Apple documents them for no program). `pmset` says what is SET.
# A name that nobody has published reads 0 as well: "automatic" from two zeros cannot be told from that.
APPLIED_NAMES = (("high", "com.apple.system.highpowermode"), ("low", "com.apple.system.lowpowermode"))
POWER_RECORD = 'process == "powerd" AND category == "lowPowerMode"'
POWER_ASKED = "power_mode: "          # every reason that drops a run for its power mode begins so


def parse_notify(text, name):
    """The state in the answer of `notifyutil -g NAME` ("NAME 1"): 0 or 1, else None."""
    m = re.match(r"%s[ \t]+([01])\s*$" % re.escape(name), text)
    return int(m.group(1)) if m else None


def read_applied():
    """high | low | automatic | unknown: unknown when a name cannot be read, or both say on."""
    v = {mode: parse_notify(_out(["notifyutil", "-g", name]), name) for mode, name in APPLIED_NAMES}
    if None in v.values() or all(v.values()):
        return "unknown"
    return next((mode for mode, on in v.items() if on), "automatic")


def parse_power_record(text, want, t0, t1):
    """The lines of powerd's record (`log show --style compact`) between t0 and t1 that say another mode than `want`."""
    out = []
    for line in text.splitlines():
        m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(\.\d+)? .*?(com\.apple\.system\.(high|low)powermode) = (\d+)\s*$", line)
        if not m:
            continue
        t = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")) + float(m.group(2) or 0)
        if t0 <= t <= t1 and int(m.group(5)) != int(want == m.group(4)):
            out.append("%s %s = %s" % (m.group(1), m.group(3), m.group(5)))
    return out


def read_power_record(want, t0, t1):
    """parse_power_record of `log show` for that stretch; None when the record cannot be read."""
    at = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
    try:
        r = subprocess.run(["log", "show", "--start", at(t0), "--end", at(t1 + 1), "--style", "compact", "--predicate", POWER_RECORD],
                           capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode or not r.stdout.startswith("Timestamp"):
        return None
    return parse_power_record(r.stdout, want, t0, t1)


class PowerWatch:
    """The applied mode during one run: asked at the start, every every_s while it lasts and at the end; powerd's record of
    the stretch is read after it, for a change and back between two asks."""

    def __init__(self, want, every_s=2.0, log=None):
        self.want, self.log, self.t0, self.done = want, log or (lambda s: None), time.time(), threading.Event()
        start = read_applied()
        self.rec, self.last = {"start": start, "changes": []}, start
        self.thread = threading.Thread(target=self._loop, args=(every_s,), daemon=True)
        self.thread.start()

    def _note(self, mode):
        if mode != self.last:
            t = round(time.time() - self.t0, 1)
            self.rec["changes"].append({"t": t, "mode": mode})
            self.log("POWER MODE %s %.0f s after the launch" % (mode, t))
            self.last = mode

    def _loop(self, every_s):
        while not self.done.wait(every_s):
            mode = read_applied()
            if not self.done.is_set():
                self._note(mode)

    def stop(self):
        if not self.done.is_set():
            self.done.set()
            self.thread.join(60)
            self.rec["end"] = read_applied()
            self._note(self.rec["end"])
            self.rec["record"] = read_power_record(self.want, self.t0, time.time())
        return self.rec


def power_judged(rec, want):
    """(reason that drops the run, warning) for a run that asked for the mode `want`."""
    if not want:
        return "", ""
    if not rec:
        return POWER_ASKED + "%s was asked for and the applied mode was not recorded" % want, ""
    seen = [rec.get("start", "unknown")] + [c["mode"] for c in rec.get("changes") or []] + [rec.get("end", "unknown")]
    if any(m != want for m in seen):
        said = [m for i, m in enumerate(seen) if not i or m != seen[i - 1]]
        return POWER_ASKED + "%s was asked for, applied: %s" % (want, " -> ".join(said)), ""
    if rec.get("record"):
        return POWER_ASKED + "%s was asked for and powerd's record has another during the run: %s" % (want, "; ".join(rec["record"][:3])), ""
    if rec.get("record") is None:
        return "", POWER_ASKED + "powerd's record was not read; a change and back between two asks is not seen"
    return "", ""


def machine_state():
    power = parse_power(_out(["pmset", "-g", "batt"]), _out(["pmset", "-g"]))
    power["applied"] = read_applied()
    return {"power": power,
            "stuck": parse_stuck(_out(["ps", "-A", "-o", "pid=,state=,comm="]))}


def state_line(s):
    stuck = ", ".join("%d %s" % x for x in s["stuck"][:5]) + (" ..." if len(s["stuck"]) > 5 else "")
    p = s["power"]
    applied = p.get("applied", "unknown")
    # set and applied differ, or the applied one is not known on a machine that says the rest
    warn = p["source"] == "battery" or "low" in (p["mode"], applied) or applied != p["mode"] or (applied == "unknown" and p["source"] != "unknown") or s["stuck"]
    return "MACHINE %spower source=%s mode=%s applied=%s stuck_exiting=%d%s" % (
        "WARN " if warn else "", p["source"], p["mode"], applied, len(s["stuck"]),
        " (%s)" % stuck if stuck else "")


def folder_of(pid):
    """Where a process works: the git repository around its working directory, else that directory; "" for / or when it is not known."""
    if not pid:
        return ""
    try:
        if sys.platform == "darwin":
            r = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fn", "-p", str(pid)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, errors="replace", timeout=5)
            d = next((l[1:] for l in r.stdout.splitlines() if l.startswith("n/")), "")
        else:
            d = os.readlink("/proc/%d/cwd" % int(pid))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return ""
    up = d
    while up not in ("", "/"):
        if os.path.exists(os.path.join(up, ".git")):
            return up
        up = os.path.dirname(up)
    return "" if d == "/" else d


class HeldUp:
    """Who keeps a measurement waiting: for each program and folder, for how long it was among those over the limit, and how much it took."""

    def __init__(self):
        self.t0, self.rows, self.folders = time.time(), {}, {}

    def add(self, kind, users, seconds, top=4):
        """One look: the programs on `kind` (cpu, gpu), and how long this look stands for."""
        d = {}
        for u in users:
            pct = float(u.get(kind + "_pct") or 0)
            if pct < 1:
                continue
            pid = u.get("pid")
            if pid not in self.folders:
                self.folders[pid] = folder_of(pid)
            k = (kind, runkit_machine.called(u), self.folders[pid])
            d[k] = d.get(k, 0.0) + pct
        for k, pct in sorted(d.items(), key=lambda x: -x[1])[:top]:
            r = self.rows.setdefault(k, [0.0, 0.0])
            r[0] += seconds
            r[1] += pct * seconds

    def table(self):
        return [{"on": k[0], "program": k[1], "folder": k[2], "seconds": round(v[0], 1), "mean_pct": round(v[1] / v[0], 1) if v[0] else 0.0}
                for k, v in sorted(self.rows.items(), key=lambda x: -x[1][1])]

    def line(self, n=4):
        rows = self.table()
        if not rows:
            return ""
        return "HELD UP for %.0f s by %s" % (time.time() - self.t0, "; ".join("%s%s: %s for %.0f s" % (
            r["program"], " in " + r["folder"] if r["folder"] else "", "%.1f cores" % (r["mean_pct"] / 100) if r["on"] == "cpu" else "%.0f %% of the GPU" % r["mean_pct"], r["seconds"]) for r in rows[:n]))


def quiet(q, exes=(), pid_files=(), log=lambda m: None):
    """Wait until the machine is quiet for q['window_s'] (0 = no check). Returns the samples; raises Busy after
    q['max_wait_s']. An unknown GPU reading is not quiet when gpu_max is set (fail closed)."""
    if not q or not float(q.get("window_s") or 0):
        return {"checked": False}
    deadline = time.time() + float(q.get("max_wait_s", 600))
    said, held, told = None, HeldUp(), time.time()
    while True:
        look = time.time()
        before = machine_state()                        # outside the window: on a loaded machine it takes longer than one
        samples, why, t0, d, kind = [], "", time.time(), None, ""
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
                kind = why.split()[0]
                d = runkit_machine.users()[0] if not app and kind in ("gpu", "cpu") else None
                who = runkit_machine.said(d[kind + "_users"], kind + "_pct") if d else ""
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
            if held.rows:
                log(held.line())
            return {"checked": True, "samples": samples, "machine": state, "waited_s": round(look - held.t0, 1), "held_up_by": held.table()[:8]}
        log("QUIET not yet: %s" % why)
        if time.time() > deadline:
            if d:
                held.add(kind, d[kind + "_users"], time.time() - look)
            raise Busy("machine not quiet within %ss: %s%s" % (q.get("max_wait_s"), why, ". " + held.line() if held.rows else ""))
        time.sleep(float(q.get("interval_s", 5)))
        if d:
            held.add(kind, d[kind + "_users"], time.time() - look)
        if held.rows and time.time() - told >= 60:
            told = time.time()
            log(held.line())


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
