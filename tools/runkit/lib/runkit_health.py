"""runkit health: is a run healthy, said while it runs and again at its end. Nobody has to read the log.

  runkit health watch --pid N --dir RUN --config FILE [--log F] [--scene NAME] [--cond K=V]... [--cond-file F]
                      [--power F] [--path P]... [--from-mark RE] [--max-s S] [--every S]
      Follow a program that runs (its whole process tree) until it ends, --max-s passes or SIGTERM comes. Prints every RED at once.
  runkit health check --log F --config FILE [--dir RUN] [--cond K=V]... [--cond-file F]     the log rules on a finished log
  runkit health show RUN [--json]                                                  the verdict kept in RUN/health.json
  runkit health media [--json] PATH...                                      does a PATH stand on a disk that can go away
`runkit run|start --health FILE [--log F] [--scene S] [--cond K=V]... [--run-dir D]` does `watch` for the job it starts.

What it writes: RUN/health.json (all of it) and RUN/HEALTH.txt (the end line and the reds).
The end line: HEALTH verdict=GREEN|RED|VOID reds=N warns=N scene=S ...; VOID = it could not measure or judge; never read it as good.

The config is a TSV; its first line is `# runkit.health 1`. Row types:
  rule    NAME  red|warn  never|max|count|must  LIMIT  PATTERN  MEANING  [WHEN]
            never  no line may match           max    group 1 of the pattern (a number, commas allowed) may not be over LIMIT
            count  not more than LIMIT lines   must   a line must match within LIMIT seconds (`end`: before the run ends);
                   seconds in which the watcher itself stood still do not count
            WHEN   K=V: only when the run has this condition
  limit   NUMBER  MAX|-  GROWTH_PCT|-  FLOOR  MEANING      over MAX, or more than GROWTH_PCT % and FLOOR above the last good
                                                          run of the scene = red. Built-in growth limits stand for the rest
  cond    NAME  matters|note  PATTERN|-      a condition of the run; with a PATTERN its value is group 1 of the last match in the log
  metric  NAME  UNIT  PATTERN                 a number of the log (group 1); the median is kept
Numbers, per second where it says _s: user_cores sys_cores sys_share_pct machine_user_pct machine_sys_pct csw_s fault_s bsd_s mach_s
msg_s threads foot_mb, and from the power log cpu_mhz gpu_mhz cpu_w gpu_w. A counter the kernel stopped at its largest value is left out.
Exit: 0 green | 80 red | 81 void | 2 usage | 3 input missing."""
import ctypes, json, os, re, shlex, signal, statistics, subprocess, sys, time

import runkit_config as cfg
import runkit_sched as sched
import runkit_secrets as secrets

EX_RED, EX_VOID = 80, 81
LOOK_S = 2.0            # looks are half a second apart
MAGIC = "# runkit.health 1"
I32 = 2 ** 31 - 1
COLOUR = re.compile(r"\x1b\[[0-9;]*m")
KINDS = ("never", "max", "count", "must")
# number: (growth %, floor): what is red against the last good run when the config says nothing
GROWTH = {"sys_share_pct": (30, 5), "sys_cores": (40, 0.5), "csw_s": (50, 5000), "fault_s": (100, 5000), "bsd_s": (50, 10000),
          "mach_s": (50, 10000), "msg_s": (50, 10000)}


class BadConfig(Exception):
    pass


# ------------------------------------------------------------------ config
def number(s, what):
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        raise BadConfig("%s is no number: %r" % (what, s))


def load(path):
    try:
        lines = open(path, encoding="utf8").read().splitlines()
    except OSError as e:
        raise BadConfig("cannot read %s: %s" % (path, e.strerror or e))
    if not lines or lines[0].strip() != MAGIC:
        raise BadConfig("%s: the first line must be `%s`" % (path, MAGIC))
    c = {"rules": [], "limits": {}, "conds": {}, "metrics": {}, "path": path}
    for n, l in enumerate(lines[1:], 2):
        if not l.strip() or l.startswith("#"):
            continue
        f, at = l.split("\t"), "%s:%d" % (path, n)
        try:
            if f[0] == "rule" and len(f) in (7, 8):
                if f[2] not in ("red", "warn") or f[3] not in KINDS:
                    raise BadConfig("%s: severity is red or warn, kind is one of %s" % (at, ", ".join(KINDS)))
                lim = None if f[3] == "never" or f[4] == "end" else number(f[4], at + " limit")
                rx = re.compile(f[5])
                if f[3] == "max" and rx.groups < 1:
                    raise BadConfig("%s: a `max` rule needs a group (...) around the number" % at)
                if len(f) == 8 and f[7] and "=" not in f[7]:
                    raise BadConfig("%s: WHEN is K=V" % at)
                c["rules"].append(dict(name=f[1], severity=f[2], kind=f[3], limit=lim, rx=rx, meaning=f[6], when=f[7] if len(f) == 8 else ""))
            elif f[0] == "limit" and len(f) == 6:
                c["limits"][f[1]] = dict(max=None if f[2] == "-" else number(f[2], at), growth=None if f[3] == "-" else number(f[3], at),
                                         floor=number(f[4], at), meaning=f[5])
            elif f[0] == "cond" and len(f) == 4 and f[2] in ("matters", "note"):
                c["conds"][f[1]] = dict(matters=f[2] == "matters", rx=None if f[3] == "-" else re.compile(f[3]))
            elif f[0] == "metric" and len(f) == 4:
                c["metrics"][f[1]] = dict(unit=f[2], rx=re.compile(f[3]))
            else:
                raise BadConfig("%s: not a row of this file (type %r, %d columns)" % (at, f[0], len(f)))
            for r in (c["conds"].get(f[1], {}).get("rx") if f[0] == "cond" else None, c["metrics"][f[1]]["rx"] if f[0] == "metric" else None):
                if r is not None and r.groups < 1:
                    raise BadConfig("%s: the pattern needs a group (...) around the value" % at)
        except re.error as e:
            raise BadConfig("%s: bad pattern: %s" % (at, e))
    if not (c["rules"] or c["limits"]):
        raise BadConfig("%s has no rule and no limit: it would judge nothing" % path)
    return c


def read_conds(pairs, files):
    out = {}
    for f in files:
        for l in open(f, encoding="utf8", errors="replace"):
            l = l.strip()
            if l.startswith("export "):
                l = l[7:]
            if l and not l.startswith("#") and "=" in l:
                k, v = l.split("=", 1)
                out[k.strip()] = v.strip().strip("'\"")
    for p in pairs:
        if "=" not in p:
            raise BadConfig("--cond is K=V: %r" % p)
        k, v = p.split("=", 1)
        out[k] = v
    return {k: secrets.MARK if secrets.is_secret(k) else secrets.redact(v) for k, v in out.items()}


# ------------------------------------------------------------------ log rules
class Rules(object):
    """Feed it lines; `say(severity, name, text)` is called once per rule, at the first breach."""

    def __init__(self, conf, conds, say):
        self.c, self.conds, self.say, self.t0 = conf, dict(conds), say, None
        self.r = [dict(r, hits=0, worst=None, line="", told=False) for r in conf["rules"] if self.wanted(r)]
        self.values = {k: [] for k in conf["metrics"]}
        self.seen, self.lines = {}, 0

    def wanted(self, r):
        if not r["when"]:
            return True
        k, v = r["when"].split("=", 1)
        return str(self.conds.get(k, "")) == v

    def breach(self, r, what):
        if not r["told"]:
            r["told"] = True
            self.say(r["severity"], r["name"], "%s: %s" % (what, r["meaning"]))

    def feed(self, line):
        self.lines += 1
        line = COLOUR.sub("", line)             # a coloured log: `ms` ESC[2m `=` ESC[0m `5` reads ms=5
        for r in self.r:
            m = r["rx"].search(line)
            if not m:
                continue
            r["hits"] += 1
            r["line"] = r["line"] or line.strip()[:240]
            if r["kind"] == "never":
                self.breach(r, "`%s`" % line.strip()[:160])
            elif r["kind"] == "count" and r["hits"] > r["limit"]:
                self.breach(r, "more than %g lines" % r["limit"])
            elif r["kind"] == "max":
                try:
                    v = float(m.group(1).replace(",", ""))
                except (ValueError, AttributeError):      # the line is there and its number cannot be read: that is no pass
                    self.breach(r, "no number in `%s`" % line.strip()[:160])
                    continue
                if r["worst"] is None or v > r["worst"]:
                    r["worst"] = v
                if v > r["limit"]:
                    self.breach(r, "%g, limit %g" % (v, r["limit"]))
        for k, d in self.c["metrics"].items():
            m = d["rx"].search(line)
            if m:
                try:
                    self.values[k].append(float(m.group(1).replace(",", "")))
                except (ValueError, AttributeError):
                    pass
        for k, d in self.c["conds"].items():
            m = d["rx"].search(line) if d["rx"] is not None else None
            if m:
                self.seen[k] = m.group(1)

    def clock(self, elapsed):
        for r in self.r:
            if r["kind"] == "must" and not r["hits"] and r["limit"] is not None and elapsed > r["limit"]:
                self.breach(r, "no such line after %g s" % r["limit"])

    def end(self, elapsed=None):
        for r in self.r:
            if r["kind"] == "must" and not r["hits"] and (r["limit"] is None or elapsed is None or elapsed > r["limit"]):
                self.breach(r, "the line never came")

    def summary(self):
        return [dict(name=r["name"], severity=r["severity"], kind=r["kind"], limit=r["limit"], hits=r["hits"], worst=r["worst"],
                     line=r["line"], breached=r["told"]) for r in self.r]


class Tail(object):
    """New whole lines of a file that may not exist yet."""

    def __init__(self, path):
        self.path, self.f, self.rest = path, None, b""

    def read(self, last=False):
        if self.f is None:
            try:
                self.f = open(self.path, "rb")
            except OSError:
                return []
        out = []
        while True:
            b = self.f.read(1 << 20)
            if not b:
                break
            parts = (self.rest + b).split(b"\n")
            self.rest = parts.pop()
            out += parts
        if last and self.rest:
            out.append(self.rest)
            self.rest = b""
        return [x.decode("utf8", "replace") for x in out]


# ------------------------------------------------------------------ the kernel's counts of a process tree (macOS)
class _TaskInfo(ctypes.Structure):          # struct proc_taskinfo
    _fields_ = [(n, ctypes.c_uint64) for n in ("vsize", "rsize", "user", "system", "tuser", "tsystem")] + [
        (n, ctypes.c_int32) for n in ("policy", "faults", "pageins", "cow", "sent", "received", "mach", "bsd", "csw", "threads", "running", "prio")]


COUNTS = {"csw": "csw_s", "faults": "fault_s", "bsd": "bsd_s", "mach": "mach_s", "sent": "msg_s"}
_lib = {}


def _proc():
    if not _lib:
        l = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        s = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        tb = (ctypes.c_uint32 * 2)()
        s.mach_timebase_info(tb)
        s.mach_host_self.restype = ctypes.c_uint32
        _lib.update(proc=l, sys=s, tick=tb[0] / float(tb[1]) / 1e9, host=s.mach_host_self())
    return _lib


def taskinfo(pid):
    if not sched.DARWIN:
        return None
    t = _TaskInfo()
    n = _proc()["proc"].proc_pidinfo(int(pid), 4, ctypes.c_uint64(0), ctypes.byref(t), ctypes.sizeof(t))    # 4 = PROC_PIDTASKINFO
    return {k: getattr(t, k) for k, _ in t._fields_} if n == ctypes.sizeof(t) else None


def machine_ticks():
    """(user, system, idle, nice) ticks of all cores, or None."""
    if not sched.DARWIN:
        return None
    v, n = (ctypes.c_uint32 * 4)(), ctypes.c_uint32(4)
    p = _proc()
    return tuple(v) if p["sys"].host_statistics(p["host"], 3, ctypes.byref(v), ctypes.byref(n)) == 0 else None   # 3 = HOST_CPU_LOAD_INFO


class Counter(object):
    """Rates between looks, per process, so that one that ends does not turn a rate negative."""

    def __init__(self, pid):
        self.pid, self.prev, self.t, self.ticks = pid, {}, None, None
        self.rows, self.full = [], set()

    def look(self):
        now = time.time()
        tree = sched.tree(sched.procs(), self.pid) if sched.DARWIN else set()
        cur = {p: i for p, i in ((p, taskinfo(p)) for p in tree) if i}
        ticks = machine_ticks()
        if cur and self.t is not None and now - self.t > 0.05:
            dt, tick = now - self.t, _proc()["tick"]
            row = {"t": now, "user_cores": 0.0, "sys_cores": 0.0}
            row.update({v: 0.0 for v in COUNTS.values()})
            for p, i in cur.items():
                o = self.prev.get(p)
                if not o:
                    continue                    # new since the last look: its counts start now
                row["user_cores"] += max(0, i["user"] - o["user"]) * tick / dt
                row["sys_cores"] += max(0, i["system"] - o["system"]) * tick / dt
                for k, name in COUNTS.items():
                    if i[k] >= I32:             # the kernel stops this count at its largest value: no rate any more
                        self.full.add(name)
                    else:
                        d = i[k] - o[k]
                        row[name] += (d if d >= 0 else d + 2 ** 32) / dt
            busy = row["user_cores"] + row["sys_cores"]
            row["sys_share_pct"] = 100.0 * row["sys_cores"] / busy if busy > 0.02 else 0.0      # of an idle program it says nothing
            row["threads"] = sum(i["threads"] for i in cur.values())
            us = [u for u in (sched.usage(p) for p in cur) if u]
            row["foot_mb"] = sum(u["mem"] for u in us) / 1048576.0
            if ticks and self.ticks:
                d = [(a - b) % 2 ** 32 for a, b in zip(ticks, self.ticks)]
                if sum(d):
                    row["machine_user_pct"], row["machine_sys_pct"] = 100.0 * (d[0] + d[3]) / sum(d), 100.0 * d[1] / sum(d)
            self.rows.append(row)
        self.prev, self.t, self.ticks = cur, now, ticks
        return bool(cur)

    def numbers(self, since=0):
        rows = [r for r in self.rows if r["t"] >= since]
        keys = sorted({k for r in rows for k in r} - {"t"} - self.full)
        return {k: round(statistics.median([r[k] for r in rows if k in r]), 3) for k in keys}, len(rows)


def power_numbers(text):
    """Clocks and watts of a powermetrics text."""
    out = {}
    for name, rx, k in (("cpu_mhz", r"^\s*(?:P\d*|S)-Cluster HW active frequency:\s*([\d.]+) MHz", 1), ("gpu_mhz", r"^\s*GPU HW active frequency:\s*([\d.]+) MHz", 1),
                        ("cpu_w", r"^\s*CPU Power:\s*([\d.]+) mW", 1000.0), ("gpu_w", r"^\s*GPU Power:\s*([\d.]+) mW", 1000.0)):
        v = [float(x) / k for x in re.findall(rx, text, re.M)]
        if v:
            out[name] = round(statistics.mean(v), 2)
    return out


# ------------------------------------------------------------------ disks that can go away
LOST = re.compile(r"media is not present|media not present|device is not configured|Device not configured|removed disk|"
                  r"\blost (?:device|media)\b|disk\d+\S*: .*I/O error|surprise removal|not properly ejected", re.I)
LOST_PREDICATE = ('(processID == 0 OR process == "diskarbitrationd") AND (eventMessage CONTAINS[c] "media is not present" OR eventMessage CONTAINS[c] "media not present" '
                  'OR eventMessage CONTAINS[c] "not configured" OR eventMessage CONTAINS[c] "removed disk" OR eventMessage CONTAINS[c] "I/O error" '
                  'OR eventMessage CONTAINS[c] "surprise removal" OR eventMessage CONTAINS[c] "not properly ejected")')


def media_of(path):
    """-> dict(path, volume, disk, state fixed|removable|network|unknown, why)."""
    import plistlib
    p = os.path.realpath(path)
    d = dict(path=path, volume="", disk="", state="unknown", why="")
    q = p
    while not os.path.exists(q) and os.path.dirname(q) != q:
        q = os.path.dirname(q)
    if p.startswith("/Volumes/") and q in ("/Volumes", "/"):
        return dict(d, state="removable", why="its volume is not mounted now")
    fake = os.environ.get("MPK_RUNKIT_MEDIA_CMD")        # tests: prints a `diskutil info -plist`
    try:
        r = subprocess.run(["/bin/df", "-P", q], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        c = r.stdout.splitlines()[1]
        dev, vol = c.split()[0], c[c.index("%") + 1:].strip()
        d.update(volume=vol, disk=os.path.basename(dev))
        if not dev.startswith("/dev/") and not fake:
            return dict(d, state="network", why="a volume that is no local disk")
        i = plistlib.loads(subprocess.run((shlex.split(fake) + [q]) if fake else ["/usr/sbin/diskutil", "info", "-plist", vol], capture_output=True, timeout=20, stdin=subprocess.DEVNULL).stdout)
    except (OSError, IndexError, ValueError, subprocess.TimeoutExpired, plistlib.InvalidFileException) as e:
        return dict(d, why="cannot tell: %s" % type(e).__name__)
    d["disk"] = i.get("DeviceIdentifier") or d["disk"]
    if i.get("Internal") is True and not i.get("RemovableMediaOrExternalDevice"):
        return dict(d, state="fixed")
    if "Internal" not in i:
        return dict(d, why="the disk does not say whether it is internal")
    return dict(d, state="removable", why="%s disk%s" % (i.get("BusProtocol") or "external", ", its link can drop" if not i.get("Internal") else ""))


def media_lost(start, end, timeout=30.0):
    """Kernel lines that say a disk went away between two times; None = the log could not be read."""
    c = os.environ.get("MPK_RUNKIT_MEDIA_LOG_CMD") or ("/usr/bin/log" if sched.DARWIN else "")
    if not c:
        return None
    when = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
    try:
        r = subprocess.run(shlex.split(c) + ["show", "--style", "compact", "--start", when(int(start)), "--end", when(int(end) + 2), "--predicate", LOST_PREDICATE],
                           capture_output=True, text=True, errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode or not re.search(r"^Timestamp\s", r.stdout, re.M):
        return None
    return [l.strip()[:240] for l in r.stdout.splitlines() if re.match(r"\d{4}-", l) and LOST.search(l)]


# ------------------------------------------------------------------ earlier runs of a scene
def history_path(scene):
    d = os.path.join(cfg.home(), "health")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, re.sub(r"[^\w.-]", "_", scene) + ".jsonl")


def history(scene):
    out = []
    try:
        for l in open(history_path(scene)):
            try:
                out.append(json.loads(l))
            except ValueError:
                pass
    except OSError:
        pass
    return out


def differing(a, b, conf):
    """Conditions that matter (rows `cond NAME matters`) and are not the same in both. A value nobody recorded counts as different."""
    out = []
    for k, d in conf["conds"].items():
        if d["matters"] and (a.get(k) is None or b.get(k) is None or str(a[k]) != str(b[k])):
            out.append(k)
    return out


def judge_numbers(nums, scene, conds, conf, machine):
    """-> (breaches [(name, text)], note)."""
    bad = []
    for k, l in conf["limits"].items():
        if l["max"] is not None and k in nums and nums[k] > l["max"]:
            bad.append((k, "%s %g, limit %g: %s" % (k, nums[k], l["max"], l["meaning"])))
    if not scene:
        return bad, "no --scene: not compared with an earlier run"
    good = [h for h in history(scene) if h.get("verdict") == "GREEN" and h.get("machine") == machine]
    same = [h for h in good if not differing(conds, h.get("conds") or {}, conf)]
    if not same:
        why = "no good run of this scene yet" if not good else "not compared: the last good run differs in %s" % ", ".join(differing(conds, good[-1].get("conds") or {}, conf))
        return bad, why
    named = {b[0] for b in bad}
    for k in sorted(set(GROWTH) | set(conf["limits"])):
        l = conf["limits"].get(k)
        pct, floor = (l["growth"], l["floor"]) if l else GROWTH[k]
        old = [h["numbers"][k] for h in same[-10:] if k in h.get("numbers", {})]
        if pct is None or k not in nums or not old or k in named:
            continue
        base = min(old[-1], statistics.median(old))       # the median too: small steps up, each under the limit, do not move it
        if nums[k] - base > floor and nums[k] > base * (1 + pct / 100.0):
            bad.append((k, "%s %g, the last good run of `%s` had %g (limit +%g %%)%s" % (k, nums[k], scene, base, pct, ": " + l["meaning"] if l else "")))
    return bad, "compared with %d good run(s)" % len(same)


# ------------------------------------------------------------------ one run
def notify(text):
    c = cfg.get("health", "notify_cmd", None)
    if c is None:
        c = "osascript" if sched.DARWIN and not os.environ.get("MPK_RUNKIT_TEST") else ""
    if not c:
        return
    a = ["/usr/bin/osascript", "-e", "on run a", "-e", "display notification (item 1 of a) with title \"runkit health\" sound name \"Basso\"", "-e", "end run", text] if c == "osascript" else shlex.split(c) + [text]
    try:
        subprocess.Popen(a, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


class Run(object):
    """The watcher of one run. step() from a loop, end() once."""

    def __init__(self, pid, conf, log=None, scene="", conds=None, rundir="", power="", paths=(), from_mark=None, every=5.0, out=None):
        self.conf, self.scene, self.conds, self.dir, self.power = conf, scene, dict(conds or {}), rundir, power
        self.out = out or (lambda m: (sys.stderr.write(m + "\n"), sys.stderr.flush()))
        self.reds, self.warns, self.t0, self.every = [], [], time.time(), every
        self.watched, self.last = 0.0, self.t0
        self.rules = Rules(conf, self.conds, self.say)
        self.tail = Tail(log) if log else None
        self.log, self.count, self.next = log, Counter(pid), 0.0
        self.mark, self.since = re.compile(from_mark) if from_mark else None, 0
        self.media = [m for m in (media_of(p) for p in paths) if m["state"] != "fixed"]
        for m in self.media:
            self.say("warn", "media", "%s is on %s (%s)" % (m["path"], m["volume"] or "?", m["why"] or m["state"]))

    def say(self, severity, name, text):
        (self.reds if severity == "red" else self.warns).append({"name": name, "text": text, "at": round(time.time() - self.t0, 1)})
        self.out("%s %s %s" % ("RED" if severity == "red" else "WARN", name, text))
        if severity == "red":
            notify("%s: %s" % (name, text))

    def lines(self, last=False):
        for l in self.tail.read(last) if self.tail else []:
            if self.mark and not self.since and self.mark.search(COLOUR.sub("", l)):
                self.since = time.time()
                self.count.look()
            self.rules.feed(l)

    def clock(self):
        """Seconds that this watcher really watched. A look long after the last one means that it stood still itself (a full machine, a sleep),
        and the program most likely did too: such a gap counts as LOOK_S, or `must ... within` would blame the program for it."""
        t = time.time()
        self.watched += min(max(0.0, t - self.last), LOOK_S)
        self.last = t
        return self.watched

    def step(self):
        """-> does the program still run?"""
        self.lines()
        self.rules.clock(self.clock())
        if time.time() >= self.next:
            self.next = time.time() + (self.every if time.time() - self.t0 > 3 else min(1.0, self.every))     # a short run has numbers too
            self.alive = self.count.look()
        return getattr(self, "alive", True)

    def end(self, died="", judge=True):
        """died: how the program ended when that was no good end. judge=False: it was stopped too early to compare numbers."""
        self.lines(True)
        el = time.time() - self.t0
        watched = self.clock()
        self.rules.end(watched)
        void = []
        late = [r["name"] for r in self.rules.r if r["kind"] == "must" and not r["hits"] and r["limit"] is not None and watched <= r["limit"] < el]
        if late:
            void.append("the watcher stood still for %d of %d s: not judged: %s" % (el - watched, el, ", ".join(late)))
        if self.tail and self.tail.f is None:
            void.append("the log %s never appeared: no rule was applied" % self.log)
        elif self.conf["rules"] and not self.tail:
            void.append("no log was given: no rule was applied")
        if self.mark and not self.since:
            void.append("the start mark never came: the numbers are of the whole run")
        nums, n = self.count.numbers(self.since)
        if self.power:
            try:
                nums.update(power_numbers(open(self.power, errors="replace").read()))
            except OSError:
                void.append("the power log %s cannot be read" % self.power)
        for k in self.count.full:
            self.say("warn", k, "the kernel's count reached its largest value: no rate")
        self.conds.update(self.rules.seen)
        metrics = {k: {"unit": self.conf["metrics"][k]["unit"], "value": round(statistics.median(v), 3), "n": len(v)} for k, v in self.rules.values.items() if v}
        note = "not compared"
        if n and judge and not died:
            bad, note = judge_numbers(nums, self.scene, self.conds, self.conf, machine())
            for k, text in bad:
                self.say("red", k, text)
            missing = [k for k in self.conf["limits"] if k not in nums and k not in self.count.full]
            if missing:
                void.append("no value for %s" % ", ".join(missing))
        elif not n and (self.conf["limits"] or self.scene):
            void.append("no number could be read from the process")
        lost = media_lost(self.t0, time.time()) if died or self.media else []
        cause = ""
        if lost:
            cause = "media lost"
            self.say("red", "media lost", "%s (a disk went away while the program ran; this is no crash)" % lost[0])
        elif died:
            cause = died
            self.say("red", "died", died + ("; the kernel log could not be read, so a lost disk is not excluded" if lost is None else ""))
        v = "RED" if self.reds else "VOID" if void else "GREEN"
        d = dict(format="runkit.health", version=1, verdict=v, reds=self.reds, warns=self.warns, void=void, cause=cause, scene=self.scene, machine=machine(), at=round(time.time(), 1),
                 seconds=round(el, 1), samples=n, numbers=nums, metrics=metrics, conds=self.conds, rules=self.rules.summary(), note=note, media=self.media, config=self.conf["path"], log=self.log)
        if self.scene and n:
            with open(history_path(self.scene), "a") as f:
                f.write(json.dumps({k: d[k] for k in ("verdict", "at", "machine", "numbers", "metrics", "conds")}, sort_keys=True) + "\n")
        if self.dir:
            os.makedirs(self.dir, exist_ok=True)
            with open(os.path.join(self.dir, "health.json"), "w") as f:
                json.dump(d, f, indent=1, sort_keys=True)
            with open(os.path.join(self.dir, "HEALTH.txt"), "w") as f:
                f.write("\n".join([line(d)] + ["RED %s %s" % (r["name"], r["text"]) for r in self.reds] + ["VOID " + x for x in void]) + "\n")
        return d


def machine():
    return sched.machine()


def line(d):
    n = d["numbers"]
    s = "HEALTH verdict=%s reds=%d warns=%d scene=%s" % (d["verdict"], len(d["reds"]), len(d["warns"]), d["scene"] or "-")
    if d["reds"]:
        s += " red=%s" % ",".join(sorted({r["name"].replace(" ", "-") for r in d["reds"]}))
    if d["cause"]:
        s += ' cause="%s"' % d["cause"]
    s += "".join(" %s=%g" % (k, n[k]) for k in ("user_cores", "sys_cores", "sys_share_pct", "csw_s", "cpu_mhz", "gpu_mhz", "cpu_w", "gpu_w") if k in n)
    return s + ' note="%s"' % "; ".join(d["void"] + [d["note"]])


def code(d):
    return {"GREEN": 0, "RED": EX_RED}.get(d["verdict"], EX_VOID)


# ------------------------------------------------------------------ commands
def options(argv, one, many=(), flags=()):
    o, pos, i = {k: [] for k in many}, [], 0
    while i < len(argv):
        x = argv[i]
        if x in flags:
            o[x] = True
        elif x in one or x in many:
            if i + 1 >= len(argv):
                raise BadConfig("%s needs a value" % x)
            i += 1
            if x in many:
                o[x].append(argv[i])
            else:
                o[x] = argv[i]
        elif x.startswith("--"):
            raise BadConfig("unknown option %s" % x)
        else:
            pos.append(x)
        i += 1
    return o, pos


def cmd_watch(argv):
    o, pos = options(argv, ("--pid", "--dir", "--config", "--log", "--scene", "--power", "--from-mark", "--max-s", "--every"), ("--cond", "--cond-file", "--path"))
    if pos or not o.get("--pid") or not o.get("--config") or not o.get("--dir"):
        raise BadConfig("watch needs --pid N, --dir RUN and --config FILE")
    pid, stop = int(o["--pid"]), []
    r = Run(pid, load(o["--config"]), o.get("--log"), o.get("--scene", ""), read_conds(o["--cond"], o["--cond-file"]), o["--dir"], o.get("--power", ""),
            o["--path"], o.get("--from-mark"), float(o.get("--every", 5)))
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *a: stop.append(1))
    end = time.time() + float(o["--max-s"]) if o.get("--max-s") else None
    start = sched.start_of(pid)
    gone = start is None
    while not (stop or gone or (end and time.time() >= end)):
        r.step()
        # a process that ended and that its parent has not collected yet still answers by its number: procs() leaves it out
        gone = not sched.same_process(pid, start) or pid not in sched.procs()
        if not gone:
            time.sleep(0.5)
    d = r.end()
    print(line(d), flush=True)
    return code(d)


def cmd_check(argv):
    o, pos = options(argv, ("--log", "--config", "--dir"), ("--cond", "--cond-file"), ("--json",))
    if pos or not o.get("--log") or not o.get("--config"):
        raise BadConfig("check needs --log F and --config FILE")
    if not os.path.isfile(o["--log"]):
        sys.stderr.write("runkit health: no log %s\n" % o["--log"])
        return 3
    conf, found = load(o["--config"]), []
    rules = Rules(conf, read_conds(o["--cond"], o["--cond-file"]), lambda s, n, t: found.append(dict(severity=s, name=n, text=t)))
    with open(o["--log"], "rb") as f:
        for l in f:
            rules.feed(l.decode("utf8", "replace").rstrip("\n"))
    rules.end()
    reds = [x for x in found if x["severity"] == "red"]
    v = "RED" if reds else "GREEN" if rules.r and rules.lines else "VOID"
    if o.get("--json"):
        print(json.dumps(dict(format="runkit.health-check", version=1, verdict=v, found=found, lines=rules.lines, rules=rules.summary())))
    else:
        for x in found:
            print("%s %s %s" % (x["severity"].upper(), x["name"], x["text"]))
        print("HEALTH-CHECK verdict=%s reds=%d warns=%d rules=%d lines=%d" % (v, len(reds), len(found) - len(reds), len(rules.r), rules.lines))
    return {"GREEN": 0, "RED": EX_RED}.get(v, EX_VOID)


def read_run(path):
    p = os.path.join(path, "health.json") if os.path.isdir(path) else path
    with open(p) as f:
        d = json.load(f)
    if d.get("format") != "runkit.health":
        raise ValueError("%s is no runkit.health file" % p)
    return d


def cmd_show(argv):
    o, pos = options(argv, (), (), ("--json",))
    if len(pos) != 1:
        raise BadConfig("show needs one RUN directory")
    try:
        d = read_run(pos[0])
    except (OSError, ValueError) as e:
        sys.stderr.write("runkit health: %s\n" % e)
        return 3
    if o.get("--json"):
        print(json.dumps(d, sort_keys=True))
    else:
        for r in d["reds"]:
            print("RED %s %s" % (r["name"], r["text"]))
        for r in d["warns"]:
            print("WARN %s %s" % (r["name"], r["text"]))
        print(line(d))
    return code(d)


def cmd_media(argv):
    o, pos = options(argv, (), (), ("--json",))
    if not pos:
        raise BadConfig("media needs a PATH")
    ms = [media_of(p) for p in pos]
    bad = [m for m in ms if m["state"] != "fixed"]
    if o.get("--json"):
        print(json.dumps(dict(format="runkit.media", version=1, verdict="WARN" if bad else "OK", paths=ms)))
    else:
        for m in ms:
            print("%s %s volume=%s disk=%s%s" % ("ok  " if m["state"] == "fixed" else "WARN", m["path"], m["volume"], m["disk"], " (%s: %s)" % (m["state"], m["why"]) if m["state"] != "fixed" else ""))
        print("MEDIA verdict=%s paths=%d at_risk=%d" % ("WARN" if bad else "OK", len(ms), len(bad)))
    return 1 if bad else 0


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        sys.stdout.write(__doc__ + "\n")
        return 0 if argv else 2
    c = {"watch": cmd_watch, "check": cmd_check, "show": cmd_show, "media": cmd_media}.get(argv[0])
    if not c:
        sys.stderr.write("runkit health: unknown command %s (watch, check, show, media)\n" % argv[0])
        return 2
    try:
        return c(argv[1:])
    except (BadConfig, OSError) as e:
        sys.stderr.write("runkit health: %s\n" % e)
        return 2
