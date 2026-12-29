#!/usr/bin/env python3
"""runkit-critpath: why a thread's frame takes as long as it does, from an xctrace System Trace.

  runkit-critpath --input thread-state.xml --thread NAME [--frames N | --frame-ms MS] [--depth 3] [--min-ms 0.3]
                  [--window T0,T1] [--format table|tsv] [--syscalls FILE] [--merge-us 30]       wait-for chain of one thread
  runkit-critpath waste DIR --frames N|--fps F [--config FILE] [...]    exact partition of the wall time (waste -h)
  runkit-critpath wakes DIR --frames N|--fps F [--config FILE] [...]    who wakes whom, per frame (wakes -h)
  runkit-critpath stretches INPUT --workers SPEC [...]                  when few of a pool's threads run, and why not more (stretches -h)
  runkit-critpath game PID SECONDS OUT.trace                            Apple's Game Performance template on a running program, and the size of the trace
  runkit-critpath export X.trace DIR [--tables A,B]                     the tables `waste` reads, exported side by side
  runkit-critpath options MODE FILE.json                                recording options for one CPU Counters mode
  runkit-critpath bottlenecks PID|NAME [--seconds S] [--modes ..]       why its cycles go: data, code, branches, work; by thread and function (bottlenecks -h)
  runkit-critpath threads PID SECONDS                                   instructions, cycles, IPC, GHz, W per thread, no trace (exit 4: no counters)
  runkit-critpath threads PID SECONDS [--config FILE] [--every S] [--split S] [--out DIR] [--frame-log LOG] [--frame-re RE]
                  the same per thread role and per frame (the number RE finds last in LOG; else per second): CPU ms, instructions,
                  cycles, IPC, GHz. --split S records S s of Time Profiler after the window and splits each role's cycles
                  into the classes of the config (needs --out; DIR gets where.tsv and series.tsv, one row a thread and interval).
                  Not `sample`: it stops the program, and it gave one class 9 to 43 points too much
  runkit-critpath profwin START.profraw END.profraw OUT.profraw         the counts of a window of a run, from two copies of its live profile
  runkit-critpath --selftest

Input of the chain: the `thread-state` table exported with
  runkit-critpath record X.trace --template 'System Trace' --attach PID --time-limit 10s     (records, and takes away xctrace's raw files)
  xctrace export --input X.trace --xpath '/trace-toc/run[@number="1"]/data/table[@schema="thread-state"]' --output thread-state.xml
(columns found by mnemonic: start, duration, thread, state, and the column whose mnemonic contains `runnable-by` = the
thread that made this one runnable; id/ref sharing in the XML is resolved), or a flat TSV with the same columns in the order
`start_ns, thread, state, duration_ns, ..., waker` (waker = last column; `--waker-col N` picks another; with a header line of
mnemonics the columns are found by name). Thread names may contain `(0xTID)`; the tid in parentheses identifies a thread,
--thread matches the name or tid by substring.

Method: for each Blocked/Idle/Waiting segment of the root in the window, the waker is the made-runnable-by of the Runnable
segment that follows; recurse into the waker over [block start, wake] to the given depth. Three waits have no such waker:
- the wait timed out (the trace notes a timer expiration, or its system call returned ETIMEDOUT) or nobody woke it: `timeout/none`.
  The trace still names a thread there, the one that happened to be on the core;
- the named waker's core was in an interrupt at that instant (a timer or a device woke the sleeper): `interrupt`;
- a loop that waits until all N are done wakes for each one and blocks again at once: wakes at one wait site less than
  --merge-us apart (default 30, 0 = off) are one wait, charged to the last waker.
The third (and the first, when the input has no `note` column) needs the `syscall` table: --syscalls FILE, or a syscall.xml /
syscall.tsv (with header) beside the input. Without it the tool warns and joins nothing.
Output: one row per link: depth, thread, how it relates to its parent (waits-on), ms/frame blocked on that waker (n/frame), and
the thread's own run / waiting-for-a-core / blocked split inside the windows, all ms per frame. Frames: --frames N divides the
window by N; --frame-ms MS divides the window length by MS (frames = len/MS).
Caveat: a blocked ms is shown once per link, parents and children overlap by construction (a child's time is part of its
parent's block); do not add rows across depths. `waste` is the mode whose rows do add up."""
import bisect, collections, json, os, re, subprocess, sys, time
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "lib"))
import mpk_config, mpk_exit  # noqa: E402
import runkit_critpath_counts as counts  # noqa: E402

CORE = ("Runnable", "Preempted", "Interrupted")
BLK = ("Blocked", "Idle", "Waiting", "Unknown", "Suspended")
TID = re.compile(r"\((0x[0-9a-fA-F]+)\)")
CPU = re.compile(r"CPU (\d+) \((\w+) Core\)")
CLUSTER = {"S": "Super", "P": "Performance", "E": "Efficiency"}
TIMEOUT, INTERRUPT = "timeout/none", "interrupt"
# Cells read as raw numbers; every other cell reads as its formatted text (decimal commas in `fmt` depend on the locale).
RAW = re.compile(r"(^|-)(time|duration|uint64|double|decimal|weight|boolean)$|^duration-")


class BadInput(Exception):
    """A table or trace that cannot be used: exit 3, never an empty result."""


class BadConfig(Exception):
    pass


# ---- the one trace reader -----------------------------------------------------------------------------------------

def rows(path, rename=None):
    """Rows of an exported table (XML, or TSV with a header line) as {mnemonic: value}; ids and refs are resolved.
    A backtrace is a tuple of frames (name, binary, path of the binary), leaf first; an empty cell is ''."""
    if path.endswith(".tsv"):
        yield from _rows_tsv(path, rename)
        return
    ids, cols = {}, []

    def frame(f):
        if f.get("ref"):
            return ids[f.get("ref")]
        b = f.find("binary")
        if b is None:
            b = ("?", "")
        elif b.get("ref"):
            b = ids.get(b.get("ref"), ("?", ""))
        else:
            ids[b.get("id")] = b = (b.get("name", "?"), b.get("path", ""))
        n = f.get("name") or f.get("addr") or "?"
        ids[f.get("id")] = v = (rename(n, b[0]) if rename else n,) + b
        return v

    def cell(c):
        ref = c.get("ref")
        if ref:
            return ids.get(ref, "")
        if c.tag == "sentinel":
            return ""
        if c.tag in ("tagged-backtrace", "backtrace"):
            v = tuple(frame(f) for f in c.iter("frame"))
        else:
            for q in c.iter():                      # a later row may refer to an element nested in this cell
                if q is not c and q.get("id"):
                    ids[q.get("id")] = value(q)
            v = value(c)
        if c.get("id"):
            ids[c.get("id")] = v
        return v

    def value(c):
        if RAW.search(c.tag):
            return (c.text or "").strip()
        return (c.get("fmt") or c.text or "").strip()

    node = None
    try:
        for ev, el in ET.iterparse(path, events=("start", "end")):
            if ev == "start":
                node = el if el.tag == "node" else node
            elif el.tag == "mnemonic":
                cols.append(el.text)
            elif el.tag == "row":
                yield dict(zip(cols, map(cell, el)))
                if node is not None:
                    node.clear()
    except (OSError, ET.ParseError) as e:
        raise BadInput("%s: %s" % (path, e))


def _rows_tsv(path, rename):
    with open(path, errors="replace") as f:
        cols = f.readline().rstrip("\n").split("\t")
        for ln in f:
            r = dict(zip(cols, ln.rstrip("\n").split("\t")))
            for k in ("backtrace", "stack"):
                if k in r:
                    r[k] = tuple((rename(n, "") if rename else n, "", "") for n in r[k].split(" < ") if n)
            yield r


def load_states(path, wcol=None):
    """thread-state rows as (start, duration, thread, state, waker, core, note)."""
    head = open(path, errors="replace").readline() if path.endswith(".tsv") else ""
    out = []
    if path.endswith(".tsv") and (wcol is not None or head[:1].isdigit() or "runnable-by" not in head):
        wcol = -1 if wcol is None else wcol
        for ln in open(path, errors="replace"):
            f = ln.rstrip("\n").split("\t")
            if len(f) >= 5 and f[0].isdigit():
                out.append((int(f[0]), int(f[3] or 0), f[1], f[2], f[wcol] if len(f) > abs(wcol) else "", None, ""))
        return out
    w = None
    for r in rows(path):
        if w is None:
            w = next((k for k in r if "runnable-by" in k or k == "waker"), None)
            st = "state" if "state" in r else "thread-state"
            if w is None or not {"start", "duration", "thread", st} <= set(r):
                raise BadInput("table lacks columns start/duration/thread/state/made-runnable-by (have %s)" % list(r))
        try:
            s0, du = int(r["start"]), int(r["duration"] or 0)
        except (KeyError, ValueError):
            continue
        m = CPU.search(r.get("core", "")) or CPU.search(r.get("summary", ""))   # xctrace fills the column only sometimes
        core = (int(m.group(1)), CLUSTER.get(m.group(2), m.group(2))) if m else None
        out.append((s0, du, r["thread"], r[st], r.get(w, ""), core, r.get("note", "")))
    return out


def beside(path):
    """syscall.xml / syscall.tsv in the directory of a thread-state export."""
    for n in ("syscall.xml", "syscall.tsv"):
        p = os.path.join(os.path.dirname(os.path.abspath(path)), n)
        if os.path.isfile(p):
            return p
    return None


def timed_out(errno):
    try:
        return int(errno, 0) & 0xFF == 0x3C        # ETIMEDOUT, also inside the packed value the psynch calls return
    except ValueError:
        return False


SYSTEM = re.compile(r"^(/usr/lib/|/System/)")


def default_label(frames):
    """Where a wait is, when no config says which functions are the program's own: its first frames outside the system."""
    own = [n for n, _, p in frames if p and not SYSTEM.match(p)][:3]
    return " < ".join(own or [n for n, _, _ in frames[1:4]])


class Trace:
    def __init__(self, states, pid=None):
        self.segs, self.names, foreign = collections.defaultdict(list), {}, {}
        for st0, du, thr, state, wk, *more in states:
            if pid and "pid: %s)" % pid not in thr:
                continue
            core, note = more if more else (None, "")
            m = TID.search(thr)
            key = m.group(1) if m else thr
            self.names[key] = thr.split(" (")[0] if m else thr
            w = TID.search(wk) if wk else None
            ext = wk or (note if state == "Runnable" else "")
            by = TIMEOUT if state == "Runnable" and "timer expiration" in note else w.group(1) if w else "ext:" + ext[:60] if ext else None
            if w:
                foreign[w.group(1)] = wk.split(" (")[0]
            self.segs[key].append((st0, st0 + du, state, by, core))
        if not self.segs:
            raise BadInput("no thread-state rows%s" % (" of pid %s" % pid if pid else ""))
        for v in self.segs.values():
            v.sort(key=lambda s: s[:3])
        self.names = {**foreign, **self.names}
        self.idx = {k: [s[0] for s in v] for k, v in self.segs.items()}
        self.t0 = min(v[0][0] for v in self.segs.values())
        self.t1 = max(v[-1][1] for v in self.segs.values())
        self.sys, self.yk, self.merge = {}, {}, 0

    def add_syscalls(self, path, merge_ns=30000, rename=None, label=default_label):
        d = collections.defaultdict(list)
        for r in rows(path, rename):
            m = TID.search(r.get("thread", ""))
            if m and m.group(1) in self.segs and r["start"].isdigit():
                s0 = int(r["start"])
                d[m.group(1)].append((s0, s0 + int(r["duration"] or 0), r.get("call", ""), r.get("arg1", ""),
                                      r.get("backtrace") or (), r.get("errno", "")))
        if not d:
            raise BadInput("%s: no system calls of the traced threads" % path)
        for v in d.values():
            v.sort(key=lambda s: s[:2])
        self.sys, self.yk, self.merge, self.label = d, {t: [x[0] for x in v] for t, v in d.items()}, merge_ns, label

    def t0_common(self):
        """The end of the first piece: the recording starts with one long piece per thread from before its own start."""
        return min(v[0][1] for v in self.segs.values())

    def find(self, sub):
        c = [k for k in self.segs if sub in k or sub in self.names[k]]
        if not c:
            raise SystemExit("critpath: no thread matches %r" % sub)
        return max(c, key=lambda k: sum(s[1] - s[0] for s in self.segs[k]))  # the busiest match

    def site(self, t, a, b):
        """The system call that covers the block [a, b]: (call, first argument = lock address, where, timed out)."""
        v = self.sys.get(t, ())
        j = bisect.bisect_right(self.yk.get(t, []), a + 20000) - 1
        for x in v[max(0, j - 39):j + 1][::-1]:
            if x[1] >= b - 20000 or x[1] >= a + (b - a) * .9:
                return x[2], x[3], self.label(x[4]), timed_out(x[5])
        return "?", "", "", False

    def in_irq(self, t, at):
        """Was t's core in an interrupt at that instant? Then a timer or a device woke the sleeper, not t."""
        v = self.segs.get(t, ())
        i = bisect.bisect_right(self.idx.get(t, []), at) - 1
        return i >= 0 and v[i][2] == "Interrupted" and v[i][0] < at <= v[i][1]

    def cause(self, tid, i, b, path=(), memo=None):
        """Who ended the block that is segment i of tid: (tid of the waker | ext:... | TIMEOUT | INTERRUPT | None at the end of
        the trace, site). b = end of the window; the threads in `path` are never taken as the last waker of a wait loop."""
        v = self.segs[tid]
        s0, s1 = v[i][:2]
        site = self.site(tid, s0, s1)
        nx = v[i + 1] if i + 1 < len(v) else None
        if nx is None:
            return None, site
        w = nx[3] if nx[2] == "Runnable" else None
        if w in (None, TIMEOUT) or site[3]:
            return TIMEOUT, site
        if w not in self.segs:
            return w, site
        if self.in_irq(w, s1):
            return INTERRUPT, site
        if w in path or not self.merge or not site[2]:
            return w, site
        memo = {} if memo is None else memo
        if (tid, i) in memo:
            return memo[tid, i], site
        joined, k = [i], i
        while True:
            n, run = k + 1, 0
            while n < len(v) and v[n][2] not in BLK:
                run += v[n][1] - v[n][0] if v[n][2] == "Running" else 0
                n += 1
            if n + 1 >= len(v) or run > self.merge or v[n][1] > b or v[n + 1][2] != "Runnable":
                break
            w2, s2 = v[n + 1][3], self.site(tid, v[n][0], v[n][1])
            if w2 not in self.segs or w2 in path or s2[2] != site[2] or s2[3] or self.in_irq(w2, v[n][1]):
                break
            joined.append(n)
            k, w = n, w2
        for q in joined:
            memo[tid, q] = w
        return w, site

    def split(self, tid, a, b):
        v = self.segs.get(tid, [])
        i = max(0, bisect.bisect_right(self.idx.get(tid, []), a) - 1)
        run = core = 0
        blks, memo = [], {}
        while i < len(v) and v[i][0] < b:
            s0, s1, state = v[i][:3]
            lo, hi = max(s0, a), min(s1, b)
            if hi > lo:
                if state == "Running":
                    run += hi - lo
                elif state in CORE:
                    core += hi - lo
                elif state in BLK:
                    blks.append((hi - lo, self.cause(tid, i, b, memo=memo)[0] or TIMEOUT, lo, hi))
            i += 1
        return run, core, blks


# ---- the wait-for chain -------------------------------------------------------------------------------------------

def chain(tr, root, wins, nfr, depth, min_ms, parent="", seen=None, lvl=0, rows=None):
    rows = [] if rows is None else rows
    seen = seen or {root}
    run = core = blk = 0
    byw = collections.defaultdict(list)
    for a, b in wins:
        r, c, bl = tr.split(root, a, b)
        run += r; core += c
        for d, wk, lo, hi in bl:
            byw[wk].append((lo, hi, d)); blk += d
    ms = lambda x: x / 1e6 / nfr
    return run, core, blk, byw, ms


def walk(tr, root, wins, nfr, depth, min_ms, rows, lvl=0, waits_ms=None, waits_n=None, parent_wk="", seen=None):
    seen = seen or {root}
    run, core, blk, byw, ms = chain(tr, root, wins, nfr, depth, min_ms)
    rows.append((lvl, tr.names.get(root, root), root, parent_wk, waits_ms, waits_n, ms(run), ms(core), ms(blk)))
    if depth == 0:
        return
    for wk, lst in sorted(byw.items(), key=lambda kv: -sum(x[2] for x in kv[1])):
        d = sum(x[2] for x in lst)
        if ms(d) < min_ms:
            continue
        if wk in tr.segs and wk not in seen:
            walk(tr, wk, [(lo, hi) for lo, hi, _ in lst], nfr, depth - 1, min_ms, rows, lvl + 1, ms(d), len(lst) / nfr, root, seen | {wk})
        else:
            rows.append((lvl + 1, wk if wk.startswith(("timeout", "interrupt", "ext:")) else tr.names.get(wk, wk), wk, root, ms(d), len(lst) / nfr, 0, 0, 0))


def render(rows, fmt):
    hdr = ["depth", "thread", "tid", "waits_on_by", "blocked_ms_f", "wakes_f", "run_ms_f", "core_wait_ms_f", "blocked_total_ms_f"]
    f = lambda x: "" if x is None else ("%.2f" % x if isinstance(x, float) else str(x))
    if fmt == "tsv":
        return "\n".join(["\t".join(hdr)] + ["\t".join(f(x) for x in r) for r in rows])
    out = []
    for lv, nm, tid, par, wms, wn, run, core, blk in rows:
        pre = "  " * lv
        link = ("blocked %6.2f ms/f (%4.1f/f) woken by this" % (wms, wn)) if wms is not None else "root"
        out.append("%s%-24s %-10s %s | run %6.2f core-wait %6.2f blocked %6.2f ms/f" % (pre, nm[:24], tid[:10], link, run, core, blk))
    return "\n".join(out)


# ---- waste: the exact partition -----------------------------------------------------------------------------------

WASTE_USAGE = """runkit-critpath waste DIR --frames N | --fps F [--config FILE] [--root ROLE=THREAD]... [--frames-of ROLE=N]...
                       [--pid P] [--window T0,T1] [--depth 8] [--merge-us 30] [--top 25] [--json OUT] [--no-counters]

DIR holds thread-state.xml, syscall.xml, time-profile.xml and, for the counters, MetricTableForThread.xml (`export` writes them).
Every ns of a root thread's wall time goes to exactly one row. Root running or waiting for a core = its own; root blocked = the
time belongs to the thread that woke it, over the same interval, recursively. What nobody can be charged with is `unassigned`.
Two roots cover the SAME wall time: never add their maps. --fps uses the real length of the recording (it is longer than its
time limit); --frames-of gives a root a frame count of its own.
Running time is split into classes by the Time Profiler samples that fall inside it (exact time x share of samples, n printed).
Waits: wake latency (runnable -> on a core), preempted, interrupts, timer/sleep (timed out, or nobody woke it), external wake (an
interrupt, the kernel or another process), unassigned (cycle, depth limit, no data, running without a sample).
Also per link: clusters and cores with their clock; wait sites with waker, call, lock and wake latency; functions; CPU counters.
Limits: the last waker is the cause (the critical path, not the total work); what it does for others during our wait is charged too.

--config (or the setting critpath.config of [runkit]): a TOML file with one table [waste];
docs/runkit/critpath-waste.example.toml explains every key. Without it all code outside the system is class `program` and --root is needed.
Exit: 0 done, 2 usage or config, 3 unusable input or a root thread that is not in the trace."""

NO_CONFIG = {"waste": {"classes": ["program"], "rule": {"program": {"class": "program", "path": r"^(?!/usr/lib/|/System/)."}}}}
LOCKS = r"mutexwait|rw_|lock_wait|unfair"
SPIN = r"swtch|thread_switch|sched_yield|_yield|spin"
UNASSIGNED = {"gap": "no thread-state data", "cycle": "cycle in the walk", "depth": "depth limit",
              "end": "blocked at the end of the trace"}


class Config:
    """The [waste] table: what a frame of a stack is called and which class it belongs to."""
    KEYS = {"": {"classes", "other", "functions", "wait_host", "locks", "spin", "roots", "roles", "rule", "rename", "display", "driver"},
            "rule": {"class", "symbol", "binary", "path", "fallback"}, "rename": {"match", "to", "tag_binary"},
            "display": {"match", "to"}, "driver": {"binary", "from", "class"}}

    def __init__(self, tree):
        t = tree.get("waste")
        if not isinstance(t, dict):
            raise BadConfig("no [waste] table")
        self.check("", t)
        for k in ("rule", "rename", "display"):
            for name, x in t.get(k, {}).items():
                self.check(k, x, "%s.%s" % (k, name))
        self.check("driver", t.get("driver", {}), "driver")
        self.classes, self.other = list(t.get("classes", [])), t.get("other", "system")
        self.functions, self.wait_host = self.rx(t.get("functions")), self.rx(t.get("wait_host"))
        self.locks, self.spin = self.rx(t.get("locks", LOCKS)), self.rx(t.get("spin", SPIN))
        self.roles = {r: [f] if isinstance(f, str) else list(f) for r, f in t.get("roles", {}).items()}
        self.roots = list(t.get("roots", []))
        self.rules, self.fallback = [], []
        for name, r in t.get("rule", {}).items():
            if r.get("class") not in self.classes:
                raise BadConfig("rule.%s: class %r is not in classes" % (name, r.get("class")))
            if not {"symbol", "binary", "path"} & set(r):
                raise BadConfig("rule.%s: needs symbol, binary or path" % name)
            (self.fallback if r.get("fallback") else self.rules).append((r["class"],) + tuple(self.rx(r.get(k)) for k in ("symbol", "binary", "path")))
        self.renames = [(self.rx(r["match"]), r["to"], self.rx(r.get("tag_binary"))) for r in t.get("rename", {}).values()]
        self.display = [(self.rx(r["match"]), r["to"]) for r in t.get("display", {}).values()]
        d = t.get("driver", {})
        self.driver, self.driver_from, self.driver_class = self.rx(d.get("binary")), set(d.get("from", [])), d.get("class")
        if self.driver and self.driver_class not in self.classes:
            raise BadConfig("driver: class %r is not in classes" % self.driver_class)
        if not self.classes or not self.rules:
            raise BadConfig("needs classes and at least one rule")
        for r in self.roots:
            if r not in self.roles:
                raise BadConfig("root %r has no entry functions in roles" % r)
        self.known = {}

    def check(self, kind, t, where="waste"):
        bad = set(t) - self.KEYS[kind] if isinstance(t, dict) else {"not a table"}
        if bad:
            raise BadConfig("%s: unknown key %s" % (where, ", ".join(sorted(bad))))

    @staticmethod
    def rx(p):
        try:
            return re.compile(p) if p else None
        except re.error as e:
            raise BadConfig("bad pattern %r: %s" % (p, e))

    def rename(self, name, binary):
        k = (name, binary)
        if k not in self.known:
            v = name
            for m, to, tag in self.renames:
                x = m.match(name)
                if x:
                    g = tag.search(binary) if tag else None
                    v = x.expand(to) + ("@" + g.group(1) if g else "")
                    break
            self.known[k] = v
        return self.known[k]

    def show(self, name):
        for m, to in self.display:
            name = m.sub(to, name)
        return name[:84]

    @staticmethod
    def hit(rules, frame):
        return next((c for c, *rx in rules if any(r and r.search(x) for r, x in zip(rx, frame))), None)

    def classify(self, bt):
        """(class, the frame that decided it, driver | spin | None) for one stack, leaf first."""
        if not bt:
            return "unassigned", "(no stack)", None
        drv, spin = False, bool(self.spin and self.spin.search(bt[0][0]))
        for f in bt:
            c = self.hit(self.rules, f)
            if c is None:
                drv = drv or bool(self.driver and self.driver.search(f[1]))
            elif drv and c in self.driver_from:
                return self.driver_class, f[0], "driver"
            else:
                return c, f[0], "spin" if spin else None
        for f in bt:
            c = self.hit(self.fallback, f)
            if c:
                return c, f[0], "driver" if drv else None
        return self.other, bt[0][0], "driver" if drv else ("spin" if spin else None)

    def label(self, frames):
        """Where a wait is: the host frame nearest to it, then up to three functions of the program."""
        if not self.functions:
            return default_label(frames)
        host = [self.show(n) for n, _, _ in frames if self.wait_host and self.wait_host.search(n)][:1]
        own = [n for n, _, _ in frames if self.functions.match(n)][:3]
        return " < ".join(host + own) or " < ".join(n for n, _, _ in frames[1:4])


class Waste:
    """A trace, its samples and counters, and the role of every thread."""

    def __init__(self, d, cfg, pid, merge_ns, counters):
        self.cfg = cfg
        f = {s: os.path.join(d, s + ".xml") for s in ("thread-state", "syscall", "time-profile", "MetricTableForThread")}
        self.tr = tr = Trace(load_states(f["thread-state"]), pid)
        tr.add_syscalls(f["syscall"], merge_ns, cfg.rename, cfg.label)
        self.smp = collections.defaultdict(list)
        for r in rows(f["time-profile"], cfg.rename):
            m = TID.search(r.get("thread", ""))
            if m and m.group(1) in tr.segs:
                self.smp[m.group(1)].append((int(r["time"] or 0), r.get("stack") or r.get("backtrace") or ()))
        if not self.smp:
            raise BadInput("%s: no samples of the traced threads" % f["time-profile"])
        for v in self.smp.values():
            v.sort(key=lambda x: x[0])
        self.sk = {t: [x[0] for x in v] for t, v in self.smp.items()}
        self.ctr, self.frac = {}, set()
        if counters and os.path.exists(f["MetricTableForThread"]):
            self.load_counters(f["MetricTableForThread"])
        # a thread's role = the role whose entry functions its stacks show most often
        votes = collections.defaultdict(collections.Counter)
        for table, col in ((self.smp, 1), (tr.sys, 4)):
            for t, v in table.items():
                for x in v:
                    names = {q[0] for q in x[col]}
                    for r, fs in cfg.roles.items():
                        if not names.isdisjoint(fs):
                            votes[t][r] += 1
        self.role = {t: c.most_common(1)[0][0] for t, c in votes.items()}

    def load_counters(self, path):
        """Per thread [(start, end, {metric: value})]; fractions stay fractions, counts stay counts."""
        d = collections.defaultdict(dict)
        for o in rows(path):
            m = TID.search(o.get("thread", ""))
            if not m or m.group(1) not in self.tr.segs:
                continue
            t, name = int(o["timestamp"]), o.get("metric-name")
            r = d[m.group(1)].setdefault((t, t + int(o.get("duration") or 0)), {})
            if o.get("average"):
                r[name] = float(o["average"])
                self.frac.add(name)
            elif o.get("sum"):
                r[name] = int(o["sum"])
            else:
                r.setdefault(name, 0)
        self.ctr = {t: sorted(((a, b, r) for (a, b), r in x.items()), key=lambda z: z[:2]) for t, x in d.items()}

    def R(self, t):
        return self.role.get(t) or self.tr.names.get(t, t)

    def find_root(self, role, given):
        """The thread of a root: a tid, a thread name or a function on its stacks when given, else the busiest of its role."""
        if given:
            if given in self.tr.segs:
                return given
            by_fn = next((t for t, v in self.smp.items() if any(q[0] == given for _, bt in v for q in bt)), None)
            named = [t for t in self.tr.segs if self.tr.names[t] == given]
            if len(named) > 1:
                raise BadInput("%d threads are named %r: give the tid" % (len(named), given))
            return by_fn or (named[0] if named else None)
        c = [t for t, r in self.role.items() if r == role]
        return max(c, key=lambda t: len(self.smp.get(t, ())) + len(self.tr.sys.get(t, ()))) if c else None

    def walk(self, root, t0, t1, maxd):
        """leaf: (kind, tid, path, lo, hi), a partition of [t0, t1]; waits: (tid, waker, lo, hi, site, depth)."""
        tr, leaf, waits = self.tr, [], []

        def go(tid, a, b, path):
            v, cur, memo = tr.segs.get(tid, ()), a, {}
            i = max(0, bisect.bisect_right(tr.idx.get(tid, []), a) - 1)
            while i < len(v) and v[i][0] < b:
                s0, s1, st = v[i][:3]
                lo, hi = max(s0, cur), min(s1, b)
                if hi > lo:
                    if lo > cur:
                        leaf.append(("gap", tid, path, cur, lo))
                    if st == "Running":
                        leaf.append(("run", tid, path, lo, hi))
                    elif st in CORE:
                        j = i
                        while j > 0 and v[j][2] == "Runnable" and v[j - 1][2] in ("Preempted", "Interrupted"):
                            j -= 1
                        k = "irq" if st == "Interrupted" else "wake" if st == v[j][2] == "Runnable" else "preempted"
                        leaf.append((k, tid, path, lo, hi))
                    else:
                        w, site = tr.cause(tid, i, b, path, memo)
                        waits.append((tid, w, lo, hi, site, len(path)))
                        if w is None:
                            leaf.append(("end", tid, path, lo, hi))
                        elif w == TIMEOUT or w == tid:
                            leaf.append(("timer", tid, path, lo, hi))
                        elif w in path:
                            leaf.append(("cycle", tid, path, lo, hi))
                        elif w not in tr.segs:
                            leaf.append(("external", tid, path, lo, hi))
                        elif len(path) >= maxd:
                            leaf.append(("depth", tid, path, lo, hi))
                        else:
                            go(w, lo, hi, path + (w,))
                    cur = hi
                i += 1
            if cur < b:
                leaf.append(("gap", tid, path, cur, b))
        go(root, t0, t1, (root,))
        return leaf, waits

    def report(self, role, root, nfr, t0, t1, depth, top):
        tr, cfg = self.tr, self.cfg
        ms = lambda x: x / 1e6 / nfr
        wall = t1 - t0
        leaf, waits = self.walk(root, t0, t1, depth)
        if sum(h - l for *_, l, h in leaf) != wall:
            raise BadInput("the partition of %s does not add up to the window: overlapping thread states" % root)
        print("\n================ %s %s %s: %.2f ms/frame of wall time, %s frames" % (role, root, tr.names.get(root), ms(wall), nfr))
        link, kinds, bylink = (collections.defaultdict(collections.Counter), collections.Counter(), collections.Counter())
        stacks, ivs = collections.defaultdict(list), collections.defaultdict(list)
        for k, t, p, l, h in leaf:
            key = " <- ".join(self.R(x) for x in p)
            link[key][k] += h - l
            if k == "run":
                bylink[key] += h - l
                ivs[t].append((l, h))
            else:
                kinds[k] += h - l
            if k in ("run", "irq"):     # the sampling interrupt is an `Interrupted` piece itself: its sample shows the code it stopped
                ks = self.sk.get(t, [])
                stacks[key] += [x[1] for x in self.smp[t][bisect.bisect_left(ks, l):bisect.bisect_left(ks, h)]] if ks else []
        cls, sub, cn, inc, inc_n, fself, fself_n = (collections.Counter() for _ in range(7))
        lcls = collections.defaultdict(collections.Counter)
        for key, d in bylink.items():       # samples are pooled per link: one with many short pieces still gets its share
            if not stacks[key]:
                cls["unassigned"] += d
                sub["unassigned", "running, no sample"] += d
                lcls[key]["unassigned"] += d
                continue
            w = d / len(stacks[key])
            for bt in stacks[key]:
                c, f, x = cfg.classify(bt)
                cls[c] += w; cn[c] += 1; lcls[key][c] += w
                fself[c, cfg.show(f)] += w; fself_n[c, cfg.show(f)] += 1
                if x:
                    sub[c, x] += w
                for f in {q[0] for q in bt if cfg.functions and cfg.functions.match(q[0])}:
                    inc[f] += w; inc_n[f] += 1
        for k, why in UNASSIGNED.items():
            cls["unassigned"] += kinds[k]
            sub["unassigned", why] += kinds[k]
        out = [(c, cls[c], cn[c]) for c in cfg.classes + [cfg.other]]
        out += [(n, kinds[k], None) for n, k in (("wake latency", "wake"), ("preempted", "preempted"), ("interrupts", "irq"),
                                                  ("timer/sleep", "timer"), ("external wake", "external"))]
        out.append(("unassigned", cls["unassigned"], None))
        locked, end = 0, t0
        for l, h in sorted((l, h) for t, w, l, h, si, d in waits if cfg.locks.search(si[0])):
            locked += max(0, h - max(l, end))
            end = max(end, h)
        print("## waste map (rows add up to the frame)")
        for c, d, n in out:
            print("%7.2f ms/f %5.1f %%  %s" % (ms(d), 100 * d / wall, c) + ("  (n=%d)" % n if n is not None else "") +
                  "".join("  [%s %.2f]" % (k[1], ms(v)) for k, v in sorted(sub.items(), key=lambda z: -z[1]) if k[0] == c and ms(v) >= .005))
        tot = sum(d for _, d, _ in out)
        print("%7.2f ms/f total; frame %.2f; difference %.4f" % (ms(tot), ms(wall), ms(tot - wall)))
        print("%7.2f ms/f of the above passed while a thread of the chain waited for a LOCK (overlay, not an extra row)" % ms(locked))
        print("## per link: thread path, root first (ms/f; each row = run+wake+preempted+irq+timer+external+unassigned; the rows add up to the frame)")
        print("%7s %7s %6s %6s %5s %6s %6s %6s  path   | run split" % ("total", "run", "wake", "preem", "irq", "timer", "ext", "unas"))
        small = 0
        for key, c in sorted(link.items(), key=lambda z: -sum(z[1].values())):
            s = sum(c.values())
            if ms(s) < .02:
                small += s
                continue
            v = [ms(x) for x in (s, c["run"], c["wake"], c["preempted"], c["irq"], c["timer"], c["external"], sum(c[k] for k in UNASSIGNED))]
            print("%7.2f %7.2f %6.2f %6.2f %5.2f %6.2f %6.2f %6.2f  " % tuple(v) + key + "   | " +
                  " ".join("%s=%.2f" % (k, ms(x)) for k, x in lcls[key].most_common()))
        print("%7.2f  (links under 0.02 ms/f together)" % ms(small))
        cores = self.cores(leaf, ms)
        self.sites(waits, ms, nfr, top)
        print("## functions in the charged running time: self (our code: nearest own frame), n = samples")
        for (c, f), d in fself.most_common(top):
            print("%7.2f n=%4d %-10s %s" % (ms(d), fself_n[c, f], c, f))
        print("## program functions, inclusive")
        for f, d in inc.most_common(top):
            print("%7.2f n=%4d %s" % (ms(d), inc_n[f], f))
        if self.ctr:
            self.counters(ivs, sum(bylink.values()))
        return {"role": role, "tid": root, "frame_ms": ms(wall), "classes": {c: ms(d) for c, d, _ in out}, "lock_overlay": ms(locked),
                "cores": cores, "links": {k: {q: ms(z) for q, z in v.items()} for k, v in link.items()}}

    def cores(self, leaf, ms):
        """Per link: running time by cluster and core, changes between consecutive pieces of a thread, clock by cluster."""
        tr = self.tr
        L, K, cyc = (collections.defaultdict(lambda: collections.defaultdict(int)) for _ in range(3))
        moves, last = collections.defaultdict(lambda: [0, 0]), {}
        ck = {t: [x[0] for x in v] for t, v in self.ctr.items()}
        for k, t, path, lo, hi in sorted((x for x in leaf if x[0] == "run"), key=lambda x: x[3]):
            c = tr.segs[t][bisect.bisect_right(tr.idx[t], lo) - 1][4]
            key, cl = " <- ".join(self.R(x) for x in path), c[1] if c else "core unknown"
            L[key][cl] += hi - lo
            if c:
                K[key][c] += hi - lo
                p = last.get(t)
                if p and p != c:
                    moves[key][0] += 1
                    moves[key][1] += p[1] != c[1]
                last[t] = c
            v = self.ctr.get(t, ())
            i = bisect.bisect_left(ck.get(t, []), lo - 1000)
            while i < len(v) and v[i][0] < hi:
                if v[i][0] < v[i][1] <= hi + 1000:
                    cyc[key, cl]["cycles"] += v[i][2].get("cycle", 0)
                    cyc[key, cl]["ns"] += v[i][1] - v[i][0]
                i += 1
        print("## cores: where each link of the chain ran (ms/f of its running time; GHz from the cycle counter, user mode, pieces that fit in one run)")
        out = {}
        for key, d in sorted(L.items(), key=lambda z: -sum(z[1].values())):
            s = sum(d.values())
            if ms(s) < .02:
                continue
            ghz = {c: cyc[key, c]["cycles"] / cyc[key, c]["ns"] for c in d if cyc[key, c]["ns"] >= 2e6}     # less time than 2 ms says nothing
            out[key] = {c: {"ms": ms(v), "GHz": ghz.get(c)} for c, v in d.items()}
            print("%7.2f  " % ms(s) + "  ".join("%s %.2f (%.0f %%%s)" % (c, ms(v), 100 * v / s, ", %.2f GHz" % ghz[c] if c in ghz else "")
                                                 for c, v in sorted(d.items(), key=lambda z: -z[1])) +
                  "  | %s | core changes %.1f/f, cluster changes %.1f/f | " % (key, ms(moves[key][0] * 1e6), ms(moves[key][1] * 1e6)) +
                  " ".join("cpu%d%s=%.2f" % (c[0], c[1][0], ms(v)) for c, v in sorted(K[key].items(), key=lambda z: -z[1])[:6]))
        return out

    def sites(self, waits, ms, nfr, top):
        tr, W = self.tr, collections.defaultdict(lambda: [0, 0, []])
        for t, w, l, h, si, d in waits:
            who = self.R(w) if w in tr.segs else "timeout" if w in (None, TIMEOUT) else "%s (%s)" % (tr.names[w], w) if w in tr.names else w
            x = W[d, self.R(t), who, si[0], si[1] if self.cfg.locks.search(si[0]) else "", si[2][:90]]
            x[0] += h - l
            x[1] += 1
            i = bisect.bisect_right(tr.idx[t], h) - 1
            if tr.segs[t][i][2] == "Runnable" and tr.segs[t][i][0] == h:
                x[2].append(tr.segs[t][i][1] - h)
        print("## waits on the chain, by site (nested waits overlap: do not add rows of different depth)")
        for k, (d, n, q) in sorted(W.items(), key=lambda z: -z[1][0])[:top]:
            q.sort()
            lat = "wake us median %.1f p99 %.1f" % (q[len(q) // 2] / 1e3, q[int(len(q) * .99)] / 1e3) if q else "no wake"
            print("%7.2f ms/f %5.1f/f  d%d %s waits for %s in %s" % ((ms(d), n / nfr) + k[:4]) + (" LOCK " + k[4] if k[4] else "") +
                  " %s | %s" % (k[5], lat))

    def fold(self, rs):
        """Counter intervals together: fractions weighted by cycles, counts per 1000 cycles."""
        cy = sum(r.get("cycle", 0) for r in rs)
        o = []
        for m in sorted({k for r in rs for k in r if k != "cycle"}):
            if m in self.frac:
                o.append("%s=%.1f%%" % (m, sum(r.get(m, 0) * r.get("cycle", 0) for r in rs) / cy * 100 if cy else 0))
            else:
                o.append("%s=%.2f/kcycle" % (m, sum(r.get(m, 0) for r in rs) / cy * 1000 if cy else 0))
        return cy, " ".join(o)

    def counters(self, ivs, runtot):
        print("## CPU counters inside the charged running time (user mode, weighted by cycles)")
        by, busy, fr = collections.defaultdict(list), collections.Counter(), collections.defaultdict(list)
        for t, L in ivs.items():
            L.sort()
            st, ks = [x[0] for x in L], self.sk.get(t, [])
            for a, b, r in self.ctr.get(t, ()):
                i = bisect.bisect_right(st, (a + b) // 2) - 1
                if i < 0 or L[i][1] < (a + b) // 2:
                    continue
                by[self.R(t)].append(r)
                busy[self.R(t)] += b - a
                j = bisect.bisect_left(ks, a)          # the sample taken in or at the end of this interval names the code
                if j < len(ks) and ks[j] <= b + 2000:
                    c, f, _ = self.cfg.classify(self.smp[t][j][1])
                    fr["class", c].append(r)
                    fr["fn", self.cfg.show(f)].append(r)
        for k, rs in sorted(by.items(), key=lambda z: -busy[z[0]]):
            cy, o = self.fold(rs)
            print("thread %-14s GHz=%.2f covers %.0f ms | %s" % (k, cy / max(1, busy[k]), busy[k] / 1e6, o))
        print("covered %.0f %% of the charged running time" % (100 * sum(busy.values()) / max(1, runtot)))
        for kind, n in (("class", 9), ("fn", 15)):
            for k, rs in sorted((z for z in fr.items() if z[0][0] == kind), key=lambda z: -sum(r.get("cycle", 0) for r in z[1]))[:n]:
                cy, o = self.fold(rs)
                print("%-5s %-60s n=%5d Mcycles=%8.1f | %s" % (kind, k[1][:60], len(rs), cy / 1e6, o))


def options(argv, known, flags=()):
    """argv as (positional, {option: [values]}); an unknown option or a missing value is a usage error."""
    pos, o, i = [], collections.defaultdict(list), 0
    while i < len(argv):
        a = argv[i]
        if a in flags:
            o[a].append(True)
        elif a in known and i + 1 < len(argv):
            i += 1
            o[a].append(argv[i])
        elif a.startswith("--"):
            raise ValueError("unknown option or missing value: %s" % a)
        else:
            pos.append(a)
        i += 1
    return pos, o


def config(given):
    path = mpk_config.get("runkit", "critpath.config", flag=given, default=None)
    if path and not os.path.isfile(path):
        raise BadConfig("no config file %s" % path)
    try:
        return Config(mpk_config.parse_file(path) if path else NO_CONFIG)
    except (ValueError, KeyError, AttributeError, TypeError) as e:
        raise BadConfig("%s: %s" % (path, e))


def window(w, o):
    one = lambda k: o[k][-1] if o[k] else None
    t0, t1 = (int(x) for x in one("--window").split(",")) if one("--window") else (w.tr.t0_common(), w.tr.t1)
    if t1 <= t0:
        raise ValueError("empty window %d,%d" % (t0, t1))
    nfr = float(one("--fps")) * (t1 - t0) / 1e9 if one("--fps") else float(one("--frames"))
    if not nfr > 0:
        raise ValueError("the number of frames must be positive")
    return t0, t1, nfr


def opened(pos, o, merge_ns, counters):
    if len(pos) != 1 or bool(o["--frames"]) == bool(o["--fps"]):
        raise ValueError("needs one DIR and either --frames or --fps")
    w = Waste(pos[0], config(o["--config"][-1] if o["--config"] else None), o["--pid"][-1] if o["--pid"] else None, merge_ns, counters)
    return (w,) + window(w, o)


def cmd_waste(argv):
    pos, o = options(argv, ("--frames", "--fps", "--config", "--root", "--frames-of", "--pid", "--window", "--depth", "--merge-us",
                            "--top", "--json"), ("--no-counters",))
    one = lambda k, d=None: o[k][-1] if o[k] else d
    pair = lambda k: dict(x.split("=", 1) for x in o[k])
    if len(pos) != 1 or bool(o["--frames"]) == bool(o["--fps"]):
        raise ValueError("needs one DIR and either --frames or --fps")
    roots, frames_of = pair("--root"), {k: float(v) for k, v in pair("--frames-of").items()}
    cfg = config(one("--config"))
    names = cfg.roots + [r for r in roots if r not in cfg.roots]
    if not names:
        raise ValueError("no root thread: --root ROLE=THREAD or `roots` in the config")
    w = Waste(pos[0], cfg, one("--pid"), int(float(one("--merge-us", 30)) * 1000), not o["--no-counters"])
    t0, t1, nfr = window(w, o)
    print("# %s: window %.1f ms, %d threads, %d samples; roles %s" % (pos[0], (t1 - t0) / 1e6, len(w.tr.segs), sum(map(len, w.smp.values())),
          " ".join("%s=%d" % x for x in collections.Counter(w.role.values()).items())))
    if not w.ctr:
        print("# no CPU counters (%s)" % ("--no-counters" if o["--no-counters"] else "no rows in MetricTableForThread.xml"))
    bad, out = mpk_exit.OK, []
    for role in names:
        r = w.find_root(role, roots.get(role))
        if not r:
            print("\n%s: NOT FOUND (%s); give --root %s=TID" % (role, roots.get(role) or "no stack with " + " or ".join(cfg.roles[role]), role))
            bad = mpk_exit.INPUT
            continue
        out.append(w.report(role, r, frames_of.get(role, nfr), t0, t1, int(one("--depth", 8)), int(one("--top", 25))))
    if one("--json"):
        with open(one("--json"), "w") as f:
            json.dump(out, f, indent=1)
    return bad


# ---- wakes: who wakes whom ----------------------------------------------------------------------------------------

WAKES_USAGE = """runkit-critpath wakes DIR --frames N | --fps F [--config FILE] [--pid P] [--window T0,T1] [--min 0.05] [--json OUT]

Every end of a block in the window, counted once and given to the group of the thread that ended it (DIR and config as for `waste`).
A group is the role of the config, else the thread's name without its last number (`worker-3` -> `worker`).
Per row, per frame: wakes; short = the woken thread ran less than 20 us before it blocked again (the wake cost about as much as the work);
run us = median time on a core after the wake; latency us = median from runnable to on a core.
`timer` = the wait timed out, `interrupt` = a device or timer, `external` = the kernel or another process."""
SHORT = 20000


def group(name):
    return re.sub(r"[\s\-_#]*\d+$", "", name) or name


def wakes(w, t0, t1):
    """{(waker group, woken group): [(run ns after the wake, latency ns)]} over the wakes in [t0, t1)."""
    out, tr = collections.defaultdict(list), w.tr
    for t, v in tr.segs.items():
        for i in range(1, len(v)):
            if v[i][2] != "Runnable" or v[i - 1][2] not in BLK or not t0 <= v[i][0] < t1:
                continue
            by = v[i][3]
            who = ("timer" if by in (None, TIMEOUT) or tr.site(t, *v[i - 1][:2])[3] else "external" if by.startswith("ext:") or by not in tr.segs
                   else "interrupt" if tr.in_irq(by, v[i][0]) else group(w.R(by)))
            j, run, first = i, 0, None
            while j < len(v) and v[j][2] not in BLK:
                if v[j][2] == "Running":
                    run += v[j][1] - v[j][0]
                    first = v[j][0] if first is None else first
                j += 1
            out[who, group(w.R(t))].append((run, (first or v[i][1]) - v[i][0]))
    return out


def cmd_wakes(argv):
    pos, o = options(argv, ("--frames", "--fps", "--config", "--pid", "--window", "--min", "--json"))
    w, t0, t1, nfr = opened(pos, o, 0, False)
    d, med = wakes(w, t0, t1), lambda x: sorted(x)[len(x) // 2] / 1000
    n = sum(map(len, d.values()))
    print("# %s: window %.1f ms, %.1f frames, %d wakes = %.1f per frame" % (pos[0], (t1 - t0) / 1e6, nfr, n, n / nfr))
    print("%-28s %-28s %9s %9s %9s %10s" % ("woken by", "thread", "wakes/f", "short/f", "run us", "latency us"))
    js = []
    for (a, b), v in sorted(d.items(), key=lambda x: (-len(x[1]), x[0])):
        r = dict(waker=a, woken=b, wakes=len(v) / nfr, short=sum(x[0] < SHORT for x in v) / nfr, run_us=med([x[0] for x in v]), latency_us=med([x[1] for x in v]))
        js.append(r)
        if r["wakes"] >= float(o["--min"][-1] if o["--min"] else .05):
            print("%-28s %-28s %9.2f %9.2f %9.1f %10.1f" % (a[:28], b[:28], r["wakes"], r["short"], r["run_us"], r["latency_us"]))
    if o["--json"]:
        with open(o["--json"][-1], "w") as f:
            json.dump(js, f, indent=1)
    return mpk_exit.OK


# ---- stretches: when few threads of a pool run ---------------------------------------------------------------------

STRETCHES_USAGE = """runkit-critpath stretches INPUT --workers SPEC [--group NAME=SPEC]... [--low 2] [--wake-us 100]
                  [--mark THREAD [--mark-gap-ms 2] | --marks FILE] [--bin-ms 1] [--span-ms N] [--window T0,T1] [--pid P] [--format table|tsv]
                  [--config FILE]

When do at most --low threads of a pool run, and why not more? INPUT is a thread-state export (.xml or .tsv) or the directory of one.
SPEC is a comma list of tids (0x..) and regular expressions on the thread name; --group adds other threads to the table.
role:NAME is every thread of that role of --config FILE (the config of `waste`: entry functions on the stacks; INPUT must then be a
directory that `export` wrote). --mark takes role:NAME too: its busiest thread.
The time with at most --low workers running is split into rows that add up. Each instant goes to the first that is true:
  no core     a worker is ready to run for longer than --wake-us in one piece, or was preempted: there is work and no core for it
  waking      a worker is ready since less than --wake-us: the price of a wake
  asleep      every other worker is blocked: no work was given to it
A sampling profiler sees running threads only, so it shows all three as an idle worker.
With a mark (each time THREAD starts to run after --mark-gap-ms or more without running, or the ns timestamps in FILE, one a line)
a second table gives the mean for each --bin-ms after the mark: workers running / ready / blocked, low share, the groups, all threads
of the trace that run, by cluster. ms per frame are per mark; without marks they are per second of trace.
Limits: only threads that are in the trace count (attach to one process and the cores others use are not seen). A thread is one
state from one row to its next; time that no row covers counts as blocked and is printed as `uncovered`.
Exit: 0 done, 2 usage, 3 unusable input or no worker thread."""


def match_threads(tr, spec, role={}):
    out = set()
    for part in filter(None, spec.split(",")):
        if part.startswith("role:"):
            hit = [t for t, r in role.items() if r == part[5:]]
        elif part.startswith("0x"):
            hit = [k for k in tr.segs if k == part]
        else:
            try:
                rx = re.compile(part)
            except re.error as e:
                raise ValueError("bad pattern %r: %s" % (part, e))
            hit = [k for k in tr.segs if rx.search(tr.names[k])]
        if not hit:
            raise BadInput("no thread matches %r" % part)
        out.update(hit)
    return out


def marks_of(tr, thread, gap_ns, t0, t1, role={}):
    out, end = [], None
    run = lambda t: sum(s[1] - s[0] for s in tr.segs[t] if s[2] == "Running")
    t = max(match_threads(tr, thread, role), key=run) if thread.startswith("role:") else tr.find(thread)
    for a, b, st, *_ in tr.segs[t]:
        if st == "Running":
            if end is not None and a - end >= gap_ns and t0 <= a < t1:
                out.append(a)
            end = b
    return out


def stretches(tr, workers, groups, low, wake_ns, marks, bin_ns, span_ns, t0, t1):
    """Exact sweep over the state changes. (why {row: ns}, bins [{column: ns}], ns with low workers by number of workers, uncovered ns)."""
    ev = []
    for t, segs in tr.segs.items():
        w = t in workers
        cols = [g for g, ts in groups.items() if t in ts]
        for a, b, st, _, core in segs:
            a, b = max(a, t0), min(b, t1)
            if b <= a:
                continue
            if st == "Running":
                keys = ["all", "on " + (core[1] if core else "core unknown")] + cols + (["running"] if w else [])
            elif w and st in CORE:
                full = segs[bisect.bisect_right(tr.idx[t], a) - 1]
                keys = ["ready", "long" if st == "Preempted" or full[1] - full[0] >= wake_ns else "short"]
            else:
                keys = []
            if w:
                keys.append("covered")
            for k in keys:
                ev.append((a, 1, k))
                ev.append((b, -1, k))
    cuts = {t0, t1} | {m + i * bin_ns for m in marks for i in range(span_ns // bin_ns + 1)}
    ev += [(c, 0, "") for c in cuts if t0 <= c <= t1]
    ev.sort(key=lambda e: e[0])
    now, why, byn = collections.Counter(), collections.Counter(), collections.Counter()
    bins, last, uncovered = [collections.Counter() for _ in range(span_ns // bin_ns)], t0, 0
    for at, d, k in ev:
        dt = at - last
        if dt:
            uncovered += dt * (len(workers) - now["covered"])
            is_low = now["running"] <= low
            if is_low:
                why["no core" if now["long"] else "waking" if now["short"] else "asleep"] += dt
                byn[now["running"]] += dt
            j = bisect.bisect_right(marks, last) - 1
            if j >= 0 and last - marks[j] < span_ns:
                b = bins[(last - marks[j]) // bin_ns]
                b["ns"] += dt
                b["low"] += dt * is_low
                b["low no core"] += dt * (is_low and now["long"] > 0)
                for c, v in now.items():
                    b[c] += dt * v
        now[k] += d
        last = at
    return why, bins, byn, uncovered


def cmd_stretches(argv):
    pos, o = options(argv, ("--workers", "--group", "--low", "--wake-us", "--mark", "--mark-gap-ms", "--marks", "--bin-ms", "--span-ms",
                            "--window", "--pid", "--format", "--config"))
    one = lambda k, d=None: o[k][-1] if o[k] else d
    by_role = "role:" in " ".join(o["--workers"] + o["--group"] + o["--mark"])
    if by_role and not one("--config"):
        raise ValueError("role:NAME needs --config FILE")
    if len(pos) != 1 or not o["--workers"] or (o["--mark"] and o["--marks"]) or any("=" not in g for g in o["--group"]):
        raise ValueError("needs one INPUT, --workers SPEC, and at most one of --mark and --marks (stretches -h)")
    path = pos[0]
    if os.path.isdir(path):
        path = next((p for p in (os.path.join(path, "thread-state" + e) for e in (".xml", ".tsv")) if os.path.isfile(p)), None)
    if not path or not os.path.isfile(path):
        raise BadInput("no thread-state export at %s" % pos[0])
    role = {}
    if by_role:
        w = Waste(os.path.dirname(os.path.abspath(path)), config(one("--config")), one("--pid"), 0, False)
        tr, role = w.tr, w.role
    else:
        tr = Trace(load_states(path), one("--pid"))
    t0, t1 = (int(x) for x in one("--window").split(",")) if one("--window") else (tr.t0_common(), tr.t1)
    low, wake, binw = int(one("--low", 2)), int(float(one("--wake-us", 100)) * 1000), int(float(one("--bin-ms", 1)) * 1e6)
    if t1 <= t0 or binw <= 0 or low < 0:
        raise ValueError("empty window, or a bin or a limit that is not positive")
    workers = match_threads(tr, one("--workers"), role)
    groups = {k: match_threads(tr, v, role) for k, v in (g.split("=", 1) for g in o["--group"])}
    if o["--marks"]:
        try:
            with open(one("--marks")) as f:
                marks = sorted(int(x) for x in f.read().split())
        except (OSError, ValueError) as e:
            raise BadInput("--marks %s: %s" % (one("--marks"), e))
        marks = [m for m in marks if t0 <= m < t1]
    else:
        marks = marks_of(tr, one("--mark"), int(float(one("--mark-gap-ms", 2)) * 1e6), t0, t1, role) if o["--mark"] else []
    if (o["--mark"] or o["--marks"]) and len(marks) < 2:
        raise BadInput("%d marks in the window: no frame to fold on" % len(marks))
    gaps = sorted(b - a for a, b in zip(marks, marks[1:]))
    span = int(float(one("--span-ms")) * 1e6) if o["--span-ms"] else gaps[len(gaps) // 2] if gaps else 0
    span = max(binw, span // binw * binw) if marks else 0
    why, bins, byn, unc = stretches(tr, workers, groups, low, wake, marks, binw, span, t0, t1)
    n, unit = (len(marks), "ms/mark") if marks else ((t1 - t0) / 1e9, "ms/s")
    ms = lambda ns: ns / 1e6 / n
    tsv = one("--format", "table") == "tsv"
    print("# window %.1f ms, %d workers, %s; low = at most %d running" % ((t1 - t0) / 1e6, len(workers),
          "%d marks, median distance %.2f ms" % (len(marks), gaps[len(gaps) // 2] / 1e6) if marks else "no marks", low))
    print("# uncovered %.2f %% of the workers' time" % (100 * unc / ((t1 - t0) * len(workers))))
    for k in ("no core", "waking", "asleep"):
        print("why\t%s\t%.3f" % (k, ms(why[k])) if tsv else "low, %-8s %8.3f %s" % (k, ms(why[k]), unit))
    print("why\ttotal\t%.3f" % ms(sum(why.values())) if tsv else "low, %-8s %8.3f %s (%s)" % ("total", ms(sum(why.values())), unit,
          ", ".join("%d running %.3f" % (k, ms(v)) for k, v in sorted(byn.items()))))
    if marks:
        clusters = sorted({k for b in bins for k in b if k.startswith("on ")})
        cols = ["running", "ready"] + list(groups) + ["all"] + clusters
        print("\t".join(["ms after mark", "marks", "low share", "low no core"] + cols + ["blocked"]))
        for i, b in enumerate(bins):
            t = b["ns"] or 1
            print("\t".join(["%.3g" % (i * binw / 1e6), "%.0f" % (b["ns"] / binw), "%.3f" % (b["low"] / t), "%.3f" % (b["low no core"] / t)] +
                            ["%.2f" % (b[c] / t) for c in cols] + ["%.2f" % (len(workers) - (b["running"] + b["ready"]) / t)]))
    return mpk_exit.OK


# ---- export, recording options, per-thread counts -----------------------------------------------------------------

TABLES = ("thread-state", "syscall", "time-profile", "MetricTableForThread")
RECOUNT = "/System/Library/PrivateFrameworks/Recount.framework/Versions/A/Resources/Analysis"


def cmd_export(argv):
    pos, o = options(argv, ("--tables",))
    if len(pos) != 2:
        raise ValueError("needs X.trace and DIR")
    trace, d = pos
    if not os.path.exists(trace):
        raise BadInput("no trace %s" % trace)
    os.makedirs(d, exist_ok=True)
    cmd = os.environ.get("MPK_RUNKIT_XCTRACE_CMD", "xcrun xctrace").split()
    jobs = []
    for s in o["--tables"][-1].split(",") if o["--tables"] else TABLES:
        p = os.path.join(d, s + ".xml")
        with open(p, "wb") as f:
            jobs.append((s, p, subprocess.Popen(cmd + ["export", "--input", trace, "--xpath",
                                                       '/trace-toc/run[@number="1"]/data/table[@schema="%s"]' % s], stdout=f)))
    bad = 0
    for s, p, j in jobs:
        rc, n = j.wait(), 0
        if rc == 0:
            try:
                n = sum(1 for _ in zip(range(1), rows(p)))
            except BadInput:
                pass
        state = "ok" if n else "FAILED rc=%d" % rc if rc else "EMPTY"
        bad += not n and s != "MetricTableForThread"      # a recording without the counters instrument has no such table
        print("%-22s %s" % (s, state))
    return mpk_exit.INPUT if bad else mpk_exit.OK


def counting_modes():
    """{mode: (analysis mode, display name)} of the installed counter definitions."""
    d, modes = os.environ.get("MPK_RUNKIT_RECOUNT_DIR", RECOUNT), {}
    for n in ("bottleneck", "characteristics", "metrics"):
        try:
            with open(os.path.join(d, n + ".json")) as f:
                t = json.load(f)
            modes.update({m["name"]: (t["name"], m["display_name"]) for m in t["modes"]})
        except (OSError, ValueError, KeyError):
            pass
    return modes


def counter_options(modes, mode):
    """The recording options of one guided CPU Counters mode, as `xctrace record --recording-options` takes them."""
    return {"CPU Counters": {"allEventsAndFormulas": [], "configurationType": {"guided": {}}, "countingLevel": "EL0", "pmiEventAliasOrMnemonic": "",
                             "pmiThreshold": 1000000, "processBucketSize": 10, "sampleByTime": True,
                             "selectedCountingMode": {"analysisMode": modes[mode][0], "countingMode": mode},
                             "selectedCountingModeDisplayName": modes[mode][1], "useDebuggingInformation": False,
                             "useHighFrequencyForGuidedMode": False, "useHighFrequencyForManualMode": False}}


def cmd_options(argv):
    """One counter mode per recording is a limit of the instrument; the names come from the installed definitions."""
    pos, _ = options(argv, ())
    modes = counting_modes()
    if not modes:
        sys.stderr.write("runkit-critpath: no counting modes under %s\n" % os.environ.get("MPK_RUNKIT_RECOUNT_DIR", RECOUNT))
        return mpk_exit.ENVIRONMENT
    if len(pos) != 2 or pos[0] not in modes:
        raise ValueError("needs MODE and FILE.json; modes: %s" % " ".join(sorted(modes)))
    with open(pos[1], "w") as f:
        json.dump(counter_options(modes, pos[0]), f, indent=1)
    return mpk_exit.OK


def thread_counts(pid, lib):
    """{tid: (name, [(instructions, cycles, cpu time in ticks, energy in nJ) per performance level])} from the kernel's own counts:
    proc_pidinfo flavors 28 (thread ids), 15 (thread info) and 34 (counts). 28 and 34 are not in the public header."""
    import ctypes
    ids = (ctypes.c_uint64 * 8192)()
    n = lib.proc_pidinfo(pid, 28, ctypes.c_uint64(0), ids, ctypes.sizeof(ids)) // 8
    out = {}
    for t in ids[:max(0, n)]:
        b = (ctypes.c_uint64 * 41)()        # {u16 levels, u16, u32}, then per level {instructions, cycles, user, system, nJ}
        got = lib.proc_pidinfo(pid, 34, ctypes.c_uint64(t), b, ctypes.sizeof(b))
        levels = b[0] & 0xFFFF
        if got < 48 or not 1 <= levels <= 8:
            continue
        i = ctypes.create_string_buffer(112)
        ok = lib.proc_pidinfo(pid, 15, ctypes.c_uint64(t), i, 112) > 0
        c = [b[1 + 5 * l:6 + 5 * l] for l in range(levels)]
        out[t] = (i.raw[48:].split(b"\0")[0].decode(errors="replace") if ok else "", [(x[0], x[1], x[2] + x[3], x[4]) for x in c])
    return out


def process_cpu_ticks(pid, lib):
    """CPU time of the whole process by proc_pid_rusage (public, and it works where the per-thread counts do not), or None."""
    import ctypes
    b = (ctypes.c_uint64 * 12)()            # struct rusage_info_v0: uuid (2 words), user time, system time, ...
    return b[2] + b[3] if lib.proc_pid_rusage(pid, 0, b) == 0 else None


def timebase(lib):
    """Nanoseconds per tick of the machine's time counter."""
    import ctypes
    tb = (ctypes.c_uint32 * 2)()
    lib.mach_timebase_info(tb)
    return tb[0] / tb[1]


def cmd_profwin(argv):
    pos, _ = options(argv, ())
    if len(pos) != 3:
        raise ValueError("needs START.profraw END.profraw OUT.profraw")
    return counts.profwin(*pos)


def cmd_threads(argv):
    pos, o = options(argv, ("--config", "--every", "--split", "--out", "--frame-log", "--frame-re"))
    if len(pos) != 2:
        raise ValueError("needs PID and SECONDS")
    pid, secs = int(pos[0]), float(pos[1])
    if sys.platform != "darwin":
        sys.stderr.write("runkit-critpath: threads needs macOS\n")
        return mpk_exit.ENVIRONMENT
    import ctypes
    lib = ctypes.CDLL(None)
    if o:       # any option: the table per role
        one = lambda k, d=None: o[k][-1] if o[k] else d
        split, out = int(one("--split", 0)), one("--out")
        every = float(one("--every", 0)) or None
        if split < 0 or secs <= 0 or (every is not None and every <= 0):
            raise ValueError("SECONDS, --every and --split must be positive")
        if split and not out:
            raise ValueError("--split needs --out DIR (the recording goes there)")
        return counts.where(pid, secs, lib, config(one("--config")), sys.modules[__name__], every, split, out,
                            one("--frame-log"), one("--frame-re", r"\bframe=(\d+)"))
    tb = (ctypes.c_uint32 * 2)()
    lib.mach_timebase_info(tb)
    c0 = process_cpu_ticks(pid, lib)
    a, t0 = thread_counts(pid, lib), time.monotonic()
    time.sleep(secs)
    b, w = thread_counts(pid, lib), time.monotonic() - t0
    c1 = process_cpu_ticks(pid, lib)
    names, out = {}, []
    for t in b:
        for l, (x, y) in enumerate(zip(a.get(t, ("", []))[1], b[t][1])):
            ins, cyc, cpu, nj = (q - p for p, q in zip(x, y))
            ns = cpu * tb[0] / tb[1]
            if ns < 1e5 or not cyc:
                continue
            if l not in names:
                s = ctypes.create_string_buffer(40)
                lib.sysctlbyname(b"hw.perflevel%d.name" % l, s, ctypes.byref(ctypes.c_size_t(40)), None, 0)
                names[l] = s.value.decode() or "?"
            out.append("0x%x\t%s\t%s\t%.1f\t%.3f\t%.3f\t%.2f\t%.2f\t%.2f" % (t, b[t][0], names[l], ns / 1e6 / w, ins / 1e9 / w, cyc / 1e9 / w,
                                                                          ins / cyc, cyc / ns, nj / 1e9 / w))
    if not out and c0 is not None and c1 is not None and (c1 - c0) * tb[0] / tb[1] >= 1e6:
        sys.stderr.write("runkit-critpath: pid %d ran but the kernel counted nothing for its threads: this machine has no "
                         "performance counters (a virtual machine?)\n" % pid)
        return mpk_exit.ENVIRONMENT
    if not out:
        raise BadInput("no counts of a running thread for pid %d (gone, idle or not yours)" % pid)
    print("tid\tname\tlevel\tcpu_ms_per_s\tGinstr_per_s\tGcycles_per_s\tIPC\tGHz\tW\n" + "\n".join(out))
    return mpk_exit.OK


# ---- selftest -----------------------------------------------------------------------------------------------------

def synth():
    """main waits on render (wake), render waits on recorder, recorder runs: 10 frames of 10 ms."""
    rows = []
    for k in range(10):
        t = k * 10_000_000
        rows += [(t, 1_000_000, "main (0x1)", "Running", ""), (t + 1_000_000, 8_000_000, "main (0x1)", "Blocked", ""),
                 (t + 9_000_000, 100_000, "main (0x1)", "Runnable", "render (0x2)"), (t + 9_100_000, 900_000, "main (0x1)", "Running", ""),
                 (t, 1_000_000, "render (0x2)", "Running", ""), (t + 1_000_000, 6_000_000, "render (0x2)", "Blocked", ""),
                 (t + 7_000_000, 100_000, "render (0x2)", "Runnable", "rec (0x3)"), (t + 7_100_000, 1_900_000, "render (0x2)", "Running", ""),
                 (t + 9_000_000, 1_000_000, "render (0x2)", "Blocked", ""),
                 (t + 1_000_000, 6_000_000, "rec (0x3)", "Running", ""), (t + 7_000_000, 3_000_000, "rec (0x3)", "Blocked", "")]
    return rows


def write_case(d, states, calls):
    """A thread-state.tsv without header (waker last) and a syscall.tsv beside it."""
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "thread-state.tsv"), "w") as f:
        f.writelines("%d\t%s\t%s\t%d\t%s\n" % (s0, t, st, s1 - s0, wk) for t, s0, s1, st, wk in states)
    with open(os.path.join(d, "syscall.tsv"), "w") as f:
        f.write("start\tthread\tcall\tduration\targ1\terrno\tbacktrace\n")
        f.writelines("%d\t%s\t%s\t%d\t0x10\t%s\t%s\n" % (s0, t, c, s1 - s0, e, bt) for t, s0, s1, c, e, bt in calls)
    return os.path.join(d, "thread-state.tsv")


MAIN, OTHER = "main (0x1)", "other (0x9)"


def case_timeout(d):
    """main runs 1 ms, sleeps 4 ms until its timeout; the trace names `other`, which was on the core and ran all the time."""
    st, calls = [], []
    for k in range(10):
        t = k * 5_000_000
        st += [(MAIN, t, t + 1_000_000, "Running", ""), (MAIN, t + 1_000_000, t + 4_999_000, "Blocked", ""),
               (MAIN, t + 4_999_000, t + 5_000_000, "Runnable", OTHER), (OTHER, t, t + 5_000_000, "Running", "")]
        calls.append((MAIN, t + 1_000_000, t + 5_000_000, "semwait_signal", "0x3c", "__semwait_signal < nap < main"))
    return write_case(d, st, calls)


def case_loop(d, gap=5_000):
    """main waits until three workers are done: they finish 2, 5 and 10 ms after the kick, and main is woken by each of them."""
    st, calls = [], []
    for k in range(10):
        t0 = t = k * 12_000_000
        st.append((MAIN, t, t + 1_000_000, "Running", ""))
        t += 1_000_000
        for w, done in enumerate((2, 5, 10)):
            end = t0 + 1_000_000 + done * 1_000_000
            name = "worker%d (0x%d)" % (w + 1, w + 2)
            st += [(MAIN, t, end, "Blocked", ""), (MAIN, end, end + 1000, "Runnable", name), (name, t0, end + 1000, "Running", ""),
                   (name, end + 1000, t0 + 12_000_000, "Blocked", "")]
            calls.append((MAIN, t, end + 1000, "psynch_cvwait", "0x0", "__psynch_cvwait < wait_all < main"))
            t = end + 1000 + (gap if w < 2 else 0)
            st.append((MAIN, end + 1000, t if w < 2 else t0 + 12_000_000, "Running", ""))
    return write_case(d, st, calls)


def chain_of(path, thread="main", frames=10, **kw):
    """{waker: ms/frame} of the first level, as the command line computes it."""
    tr = open_trace(path, **kw)
    out = []
    walk(tr, tr.find(thread), [(tr.t0, tr.t1)], frames, 3, 0.05, out)
    return {r[1]: round(r[4], 2) for r in out if r[0] == 1}


def xml_table(path, cols, data):
    """An export file; cells: int = raw number, str = text, tuple = backtrace of (name, binary, path)."""
    x, n = ["<trace-query-result><node><schema>" + "".join("<col><mnemonic>%s</mnemonic></col>" % c for c in cols) + "</schema>"], 0
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;")
    for r in data:
        cells = []
        for c, v in zip(cols, r):
            n += 1
            if v is None or v == "":
                cells.append("<sentinel/>")
            elif isinstance(v, tuple):
                cells.append("<tagged-backtrace id='%d'>" % n + "".join("<frame id='%d.%d' name='%s'><binary id='%d.%db' name='%s' path='%s'/></frame>"
                             % (n, i, esc(f[0]), n, i, f[1], f[2]) for i, f in enumerate(v)) + "</tagged-backtrace>")
            else:
                cells.append("<%s id='%d' fmt='%s'>%s</%s>" % (("duration", n, "?", v, "duration") if isinstance(v, (int, float)) else ("string", n, esc(v), esc(v), "string")))
        x.append("<row>" + "".join(cells) + "</row>")
    with open(path, "w") as f:
        f.write("\n".join(x) + "</node></trace-query-result>")


CONFIG = """[waste]
classes = ["program", "runtime", "renderer"]
other = "system"
functions = '^fn_[0-9a-f]+'
wait_host = '^host_'
roots = ["update", "render"]
[waste.roles]
update = ["fn_100"]
render = ["fn_200"]
worker = ["fn_300"]
[waste.rule.1]
class = "program"
symbol = '^fn_'
[waste.rule.2]
class = "runtime"
symbol = '^rt_'
[waste.rule.3]
class = "renderer"
symbol = '^host_draw'
[waste.rename.body]
match = '^body_([0-9a-f]+)$'
to = 'fn_\\1'
[waste.driver]
binary = '^Driver'
from = ["renderer"]
class = "renderer"
"""


def waste_case(d, n=20):
    """n frames of 20 ms with a known answer for two roots; returns the config path."""
    os.makedirs(d, exist_ok=True)
    U, D, W, L = "update (0x1) (app, pid: 9)", "render (0x2) (app, pid: 9)", "worker (0x3) (app, pid: 9)", "holder (0x4) (app, pid: 9)"
    st, sy, tp, mt = [], [], [], []
    app, sysb = lambda f: (f, "app", "/opt/app"), lambda f: (f, "libsystem_kernel.dylib", "/usr/lib/system/libsystem_kernel.dylib")
    for t in (U, D, W, L):
        st.append((0, t, "Blocked", 1000, "", "", ""))
    for k in range(n):
        u = lambda x: 1000 + k * 20_000_000 + int(x * 1e6)

        def seg(t, a, b, s, wk="", core="S"):
            on = "Running on CPU %d (%s Core)" % ((12, "S") if core == "S" else (1, "P")) if s == "Running" else ""
            st.append((u(a), t, s, u(b) - u(a), "", on, wk))

        def call(t, a, b, c, err, *fr):
            sy.append((u(a), t, c, u(b) - u(a), "0xabc", err, tuple(fr)))
        # update: run 2 | blocked 10 on worker | wake 1 | run 1 | preempted 1.5 | run .5 | sleep 3.999 (the trace names `holder`) | wake .001
        for a, b, s, wk in ((0, 2, "Running", ""), (2, 12, "Blocked", ""), (12, 13, "Runnable", W), (13, 14, "Running", ""), (14, 15.5, "Preempted", ""),
                            (15.5, 16, "Running", ""), (16, 19.999, "Blocked", ""), (19.999, 20, "Runnable", L)):
            seg(U, a, b, s, wk)
        call(U, 2, 13, "psynch_cvwait", "0x0", sysb("__psynch_cvwait"), app("body_100"))
        call(U, 16, 20, "semwait_signal", "0x3c", sysb("__semwait_signal"), app("body_100"))
        # worker: runs 6 of those 10 on a P core (4 program, 2 runtime), waits 3 for the holder's lock and 1 for a core
        for a, b, s, wk in ((0, 2, "Blocked", ""), (2, 4, "Running", ""), (4, 7, "Blocked", ""), (7, 8, "Runnable", L), (8, 12, "Running", ""), (12, 20, "Blocked", "")):
            seg(W, a, b, s, wk, "P")
        call(W, 4, 8, "psynch_mutexwait", "0x0", sysb("__psynch_mutexwait"), app("fn_300"))
        for a, b, s in ((0, 3, "Blocked"), (3, 9, "Running"), (9, 20, "Blocked")):
            seg(L, a, b, s)
        # render: one wait loop, woken by the holder at 5 and by the worker at 11.5: all 11.5 belong to the worker
        for a, b, s, wk in ((0, 5, "Blocked", ""), (5, 5.001, "Runnable", L), (5.001, 5.006, "Running", ""), (5.006, 11.5, "Blocked", ""),
                            (11.5, 11.501, "Runnable", W), (11.501, 20, "Running", "")):
            seg(D, a, b, s, wk)
        for a, b in ((0, 5.001), (5.006, 11.501)):
            call(D, a, b, "psynch_cvwait", "0x0", sysb("__psynch_cvwait"), app("fn_200"))
        smp = lambda t, x, *fr: tp.append((u(x), t, tuple(fr)))
        for x in (.5, 1.5):
            smp(U, x, app("body_100"))
        for x, f in ((2.5, "rt_call"), (3.5, "fn_aaa"), (8.5, "rt_call"), (9.5, "fn_aaa"), (10.5, "fn_aaa"), (11.4, "fn_aaa")):
            smp(W, x, sysb("memmove"), app(f), app("fn_300"))
        for x in (4.5, 5.5, 6.5):
            smp(L, x, ("submit", "DriverX", "/System/DriverX"), app("host_draw"), app("fn_400"))
        smp(D, 15, app("fn_200"))
        # counters: worker at 2 GHz, half of its bandwidth useful
        for a, b in ((2, 4), (8, 12)):
            mt.append((u(a), int((b - a) * 1e6), W, int((b - a) * 2e6), "", "cycle"))
            mt.append((u(a), int((b - a) * 1e6), W, "", .5, "useful"))
    p = lambda n: os.path.join(d, n)
    xml_table(p("thread-state.xml"), ("start", "thread", "state", "duration", "note", "summary", "made-runnable-by-thread"), sorted(st))
    xml_table(p("syscall.xml"), ("start", "thread", "call", "duration", "arg1", "errno", "backtrace"), sorted(sy))
    xml_table(p("time-profile.xml"), ("time", "thread", "stack"), sorted(tp))
    xml_table(p("MetricTableForThread.xml"), ("timestamp", "duration", "thread", "sum", "average", "metric-name"), mt)
    with open(p("config.toml"), "w") as f:
        f.write(CONFIG)
    return p("config.toml")


def stretch_case(d, ready):
    """10 frames of 10 ms, 4 workers. All run in 0-2 ms; then w1 alone to 6 ms. The other three sleep in that time, or (ready) they
    have work from 3 ms on and no core until 6 ms: the same picture for a profiler. A wake costs 20 us."""
    st = []
    for k in range(10):
        t = k * 10_000_000
        at = lambda ms: t + int(ms * 1e6)
        st += [("kick (0x9)", at(0), at(.5), "Running", ""), ("kick (0x9)", at(.5), at(10), "Blocked", "")]
        for i in range(1, 5):
            n = "job %d (0x%d)" % (i, i)
            st += [(n, at(0), at(6 if i == 1 else 2), "Running", "")]
            if i == 1:
                st += [(n, at(6), at(9.98), "Blocked", "")]
            else:
                a = 3 if ready else 5.98
                st += [(n, at(2), at(a), "Blocked", ""), (n, at(a), at(6), "Runnable", "kick (0x9)"), (n, at(6), at(8), "Running", ""), (n, at(8), at(9.98), "Blocked", "")]
            st += [(n, at(9.98), at(10), "Runnable", "kick (0x9)")]
    return write_case(d, st, [])


def selftest_stretches(t):
    near = lambda got, want, what: check(abs(got - want) < .011, "%s: %s, wanted %s" % (what, got, want))

    def check(ok, what):
        if not ok:
            raise AssertionError(what)
    got = {}
    for ready in (False, True):
        d = os.path.join(t, "ready" if ready else "asleep")
        stretch_case(d, ready)
        rc, out = quiet(["stretches", d, "--workers", "^job", "--group", "kick=0x9", "--mark", "kick", "--window", "0,100000000", "--format", "tsv"])
        check(rc == 0, out)
        why = {l.split("\t")[1]: float(l.split("\t")[2]) for l in out.splitlines() if l.startswith("why")}
        lines = [l.split("\t") for l in out.splitlines()]
        h = next(i for i, l in enumerate(lines) if l[0] == "ms after mark")
        got[ready] = why, {l[0]: dict(zip(lines[h], l)) for l in lines[h + 1:]}, out
    # 10 frames but 9 marks: the first start has nothing before it. Low: 2-6 and 8-10 ms of each frame.
    near(got[False][0]["no core"], 0, "nobody was ready")
    near(got[False][0]["waking"], .04 * 10 / 9, "wakes")
    near(got[False][0]["asleep"], 5.96 * 10 / 9, "asleep")
    # the injected fault: ready and no core. The same threads run at every instant, and the row must change
    near(got[True][0]["no core"], 3 * 10 / 9, "ready but not running")
    near(got[True][0]["total"], got[False][0]["total"], "the total does not depend on why")
    a, b = got[False][1]["4"], got[True][1]["4"]
    check(a["running"] == b["running"] == "1.00" and a["all"] == b["all"] == "1.00", "a profiler sees one running thread in both")
    check((a["ready"], a["blocked"], a["low no core"]) == ("0.00", "3.00", "0.000") and (b["ready"], b["blocked"], b["low no core"]) == ("3.00", "0.00", "1.000"), (a, b))
    check("uncovered 0.00" in got[True][2], got[True][2][:300])
    # threads by role: the entry functions on their stacks, as in `waste`
    cfg = waste_case(os.path.join(t, "roles"))
    rc, out = quiet(["stretches", os.path.join(t, "roles"), "--config", cfg, "--workers", "role:worker", "--low", "0", "--mark", "role:update", "--mark-gap-ms", "3"])
    check(rc == 0 and ", 1 workers, " in out and "low, total" in out, out)
    check(quiet(["stretches", os.path.join(t, "roles"), "--workers", "role:worker"])[0] == mpk_exit.USAGE, "a role without a config")
    check(quiet(["stretches", os.path.join(t, "roles"), "--config", cfg, "--workers", "role:nobody"])[0] == mpk_exit.INPUT, "no such role")
    d = os.path.join(t, "ready")
    check(quiet(["stretches", d, "--workers", "nobody"])[0] == mpk_exit.INPUT, "no such worker")
    check(quiet(["stretches", d])[0] == mpk_exit.USAGE, "no workers given")
    check(quiet(["stretches", os.path.join(t, "nowhere"), "--workers", "job"])[0] == mpk_exit.INPUT, "no input")
    check(quiet(["stretches", d, "--workers", "job", "--mark", "job 1", "--mark-gap-ms", "99"])[0] == mpk_exit.INPUT, "no marks")
    check(quiet(["stretches", d, "--workers", "job("])[0] == mpk_exit.USAGE, "a bad pattern")
    check(quiet(["stretches", d, "--workers", "job", "--marks", os.path.join(t, "no-marks-file")])[0] == mpk_exit.INPUT, "no marks file")


def quiet(argv):
    """(exit code, stdout + stderr) of main."""
    import contextlib, io
    o = io.StringIO()
    with contextlib.redirect_stdout(o), contextlib.redirect_stderr(o):
        rc = main(argv)
    return rc, o.getvalue()


def selftest_waste(t):
    d = os.path.join(t, "waste")
    cfg, n = waste_case(d), 20
    win = "1000,%d" % (1000 + n * 20_000_000)
    base = ["waste", d, "--frames", str(n), "--window", win]
    rc, txt = quiet(base + ["--config", cfg, "--json", os.path.join(d, "out.json")])
    assert rc == 0, txt
    with open(os.path.join(d, "out.json")) as f:
        U, D = json.load(f)

    def near(got, want, what, tol=.01):
        assert abs(got - want) <= tol, "%s: got %.4f, want %.4f\n%s" % (what, got, want, txt)
    c = U["classes"]
    for k, want in (("program", 7.5), ("runtime", 2), ("renderer", 3), ("wake latency", 2.001), ("preempted", 1.5), ("timer/sleep", 3.999),
                    ("external wake", 0), ("unassigned", 0), ("system", 0)):
        near(c[k], want, "update " + k)
    near(sum(c.values()), 20, "update rows add up", 1e-6)
    near(U["lock_overlay"], 3, "lock overlay")
    near(U["cores"]["update <- worker"]["Performance"]["ms"], 6, "worker on the P cluster")
    near(U["cores"]["update <- worker"]["Performance"]["GHz"], 2, "worker clock")
    near(U["cores"]["update"]["Super"]["ms"], 3.5, "update on the S cluster")
    # render is charged to the worker over [0, 11.5]: its run, its lock wait (the holder) and its own idle time
    near(sum(D["classes"].values()), 20, "render rows add up", 1e-6)
    assert not any(k == "render <- holder" for k in D["links"]), "a wait loop must be charged to its last waker\n" + txt
    near(sum(sum(v.values()) for k, v in D["links"].items() if k.startswith("render <- worker")), 11.494, "render's loop", .02)
    assert "useful=50.0%" in txt and "LOCK 0xabc" in txt and "driver" in txt, txt
    # fail closed
    for argv, code in ((base + ["--root", "main=nobody"], 3), (base + ["--config", cfg, "--root", "update=nobody"], 3), (base, 2),
                       (base + ["--config", d + "/none.toml"], 2), (base + ["--config", cfg, "--typo", "1"], 2), (["waste", d, "--config", cfg], 2),
                       (base + ["--config", cfg, "--pid", "12"], 3), (["waste", t, "--frames", "1", "--config", cfg], 3)):
        rc, out = quiet(argv)
        assert rc == code, "%s: exit %s, want %d\n%s" % (argv, rc, code, out)
    for bad in (CONFIG.replace("other =", "othr ="), CONFIG.replace("'^rt_'", "'^rt_('"), CONFIG.replace('class = "runtime"', 'class = "x"')):
        with open(os.path.join(t, "bad.toml"), "w") as f:
            f.write(bad)
        rc, out = quiet(base + ["--config", os.path.join(t, "bad.toml")])
        assert rc == 2, "a bad config was accepted\n" + out
    e = os.path.join(t, "no-calls")
    waste_case(e)
    xml_table(os.path.join(e, "syscall.xml"), ("start", "thread"), [])
    rc, out = quiet(["waste", e, "--frames", "20", "--config", cfg])
    assert rc == 3 and "system calls" in out, "an empty syscall table must stop it: %s %s" % (rc, out)


def selftest_wakes(t):
    d, n = os.path.join(t, "wakes"), 20
    cfg = waste_case(d)
    argv = ["wakes", d, "--frames", str(n), "--window", "1000,%d" % (1000 + n * 20_000_000), "--config", cfg]
    rc, txt = quiet(argv + ["--json", d + "/out.json"])
    assert rc == 0 and "100 wakes = 5.0 per frame" in txt, txt
    with open(d + "/out.json") as f:
        got = {(r["waker"], r["woken"]): (r["wakes"], r["short"], r["run_us"], r["latency_us"]) for r in json.load(f)}
    want = {("worker", "update"): (1, 0, 1500, 1000), ("holder", "render"): (1, 1, 5, 1), ("worker", "render"): (1, 0, 8499, 1),
            ("holder", "worker"): (1, 0, 4000, 1000)}
    for k, x in want.items():
        assert k in got and all(abs(a - b) < .01 for a, b in zip(got[k], x)), (k, got.get(k), x, txt)
    assert got["timer", "update"][0] == 1 and len(got) == 5, "the wait that timed out names a thread, but nobody woke it\n" + txt
    # fault: a program that blocks once more per frame must raise the count
    w = Waste(d, config(cfg), None, 0, False)
    a = sum(map(len, wakes(w, 1000, 1000 + n * 20_000_000).values()))
    k = next(k for k in w.tr.segs if w.tr.names[k] == "holder")
    w.tr.segs[k] = [x for s0, s1, st, by, core in w.tr.segs[k] for x in (
        [(s0, s0 + 1000, st, by, core), (s0 + 1000, s0 + 2000, "Blocked", None, None), (s0 + 2000, s0 + 3000, "Runnable", "0x3", None), (s0 + 3000, s1, st, by, core)]
        if st == "Running" else [(s0, s1, st, by, core)])]
    assert sum(map(len, wakes(w, 1000, 1000 + n * 20_000_000).values())) == a + n
    assert group("host rayon 12") == "host rayon" and group("decode-3") == "decode" and group("7") == "7"
    assert quiet(["wakes", d])[0] == 2 and quiet(["wakes", d + "/none", "--frames", "1"])[0] == 3


def selftest_tools(t):
    counts.selftest(t, sys.modules[__name__])
    # the documented example config is valid, and reads the same without tomllib (Python < 3.11)
    ex = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "..", "docs", "runkit", "critpath-waste.example.toml")
    tree = mpk_config.parse_file(ex)
    c = Config(tree)
    with open(ex) as f:
        assert mpk_config.parse_toml_subset(f.read()) == tree
    fr = lambda *n: tuple((c.rename(x, b), b, "") for x, b in n)
    for bt, want in ((fr(("memmove", "libsystem"), ("app_a.cold.1", "app")), ("program", "app_a", None)),
                     (fr(("submit", "MetalX"), ("engine_draw", "app")), ("renderer", "engine_draw", "driver")),
                     (fr(("submit", "MetalX")), ("system", "submit", "driver")), (fr(("x", "libengine")), ("runtime", "x", None)),
                     (fr(("sched_yield", "libsystem"), ("rt_wait", "app")), ("runtime", "rt_wait", "spin")), ((), ("unassigned", "(no stack)", None))):
        assert c.classify(bt) == want, (bt, c.classify(bt), want)
    # export and options against stand-ins, threads against this process
    stub, tr = os.path.join(t, "xctrace"), os.path.join(t, "x.trace")
    os.makedirs(tr, exist_ok=True)
    with open(stub, "w") as f:
        f.write("#!/bin/sh\ncase \"$*\" in *broken*) exit 5;; *empty*) echo '<r/>';; *) echo '<r><node><mnemonic>a</mnemonic><row><x>1</x></row></node></r>';; esac\n")
    os.chmod(stub, 0o755)
    os.environ.update(MPK_RUNKIT_XCTRACE_CMD=stub, MPK_RUNKIT_RECOUNT_DIR=t)
    try:
        for tables, code in (("thread-state,syscall", 0), ("thread-state,empty", 3), ("broken", 3)):
            rc, out = quiet(["export", tr, os.path.join(t, "exp"), "--tables", tables])
            assert rc == code, "export %s: %s %s" % (tables, rc, out)
        assert quiet(["export", t + "/none.trace", t])[0] == 3 and quiet(["options", "a", t + "/o.json"])[0] == 4
        with open(os.path.join(t, "bottleneck.json"), "w") as f:
            json.dump({"name": "bottleneck", "modes": [{"name": "m1", "display_name": "Mode 1"}]}, f)
        assert quiet(["options", "m2", t + "/o.json"])[0] == 2 and quiet(["options", "m1", t + "/o.json"])[0] == 0
        with open(t + "/o.json") as f:
            c = json.load(f)["CPU Counters"]
        assert c["selectedCountingMode"] == {"analysisMode": "bottleneck", "countingMode": "m1"} and c["selectedCountingModeDisplayName"] == "Mode 1"
    finally:
        del os.environ["MPK_RUNKIT_XCTRACE_CMD"], os.environ["MPK_RUNKIT_RECOUNT_DIR"]
    if sys.platform == "darwin":
        p = subprocess.Popen([sys.executable, "-c", "while True: pass"])
        try:
            time.sleep(.3)
            rc, out = quiet(["threads", str(p.pid), "0.5"])
        finally:
            p.kill()
            p.wait()
        if rc == mpk_exit.ENVIRONMENT and "no performance counters" in out:
            # the kernel's counts stay at 0 in a virtual machine: the refusal is the right answer there and only there
            vm = subprocess.run(["sysctl", "-n", "kern.hv_vmm_present"], capture_output=True, text=True).stdout.strip()
            assert vm == "1", "no cycle counts on real hardware: " + out
            print("threads: no performance counters in this virtual machine, the refusal is checked instead of the counts")
        else:
            v = out.splitlines()[-1].split("\t")
            assert rc == 0 and float(v[4]) > 0 and .3 < float(v[7]) < 10, "threads: rc=%s\n%s" % (rc, out)
        assert quiet(["threads", str(p.pid), "0.1"])[0] == 3, "a dead pid must fail"


def selftest():
    import tempfile, os
    tr = Trace(synth())
    root = tr.find("main")
    rows = []
    walk(tr, root, [(tr.t0, tr.t1)], 10, 3, 0.3, rows)
    print(render(rows, "table"))
    byname = {r[1]: r for r in rows}
    assert abs(byname["render"][4] - 8.0) < 0.01, byname["render"]       # main blocked 8.0 ms/f woken by render
    assert byname["rec"][3] == "0x2" and abs(byname["rec"][4] - 6.0) < 0.01, byname["rec"]  # render blocked 6.0 on rec
    assert abs(byname["rec"][6] - 6.0) < 0.01                             # rec runs 6.0 inside render's block
    # XML path with id/ref sharing
    t = tempfile.mkdtemp(prefix="critpath-selftest-", dir=os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "scratch"))
    x = ["<trace-query-result><node><schema name='thread-state'>"]
    x += ["<col><mnemonic>%s</mnemonic></col>" % m for m in ("start", "duration", "thread", "thread-state", "made-runnable-by")]
    x.append("</schema>")
    seen = set()
    def th(n, i):
        if n in seen:
            return "<thread ref='%d'/>" % i
        seen.add(n)
        return "<thread id='%d' fmt='%s'/>" % (i, n)
    ids = {"main (0x1)": 1, "render (0x2)": 2, "rec (0x3)": 3}
    for st0, du, thr, state, wk in synth():
        w = ("<thread id='%d' fmt='%s'/>" % (90 + int(wk[-2]), wk) if wk else "<sentinel/>")
        x.append("<row><start-time>%d</start-time><duration>%d</duration>%s<thread-state fmt='%s'/>%s</row>" % (st0, du, th(thr, ids[thr]), state, w))
    x.append("</node></trace-query-result>")
    p = os.path.join(t, "ts.xml")
    open(p, "w").write("".join(x))
    tr2 = Trace(load_states(p))
    rows2 = []
    walk(tr2, tr2.find("main"), [(tr2.t0, tr2.t1)], 10, 3, 0.3, rows2)
    assert [r[1] for r in rows2] == [r[1] for r in rows] and abs(rows2[1][4] - 8.0) < 0.01, rows2
    # a wait that times out is not charged to the thread the trace names (it only happened to be on the core)
    assert chain_of(case_timeout(os.path.join(t, "timeout"))) == {TIMEOUT: 4.0}
    # the same without the syscall table: the waker's core was in an interrupt when the sleeper woke
    irq = [(MAIN, 0, 1000, "Running", ""), (MAIN, 1000, 9_001_000, "Blocked", ""), (MAIN, 9_001_000, 9_002_000, "Runnable", OTHER),
           (OTHER, 0, 9_000_500, "Running", ""), (OTHER, 9_000_500, 9_001_500, "Interrupted", "")]
    tri = Trace([(s0, s1 - s0, n, s, w) for n, s0, s1, s, w in irq])
    assert tri.split("0x1", 0, tri.t1)[2] == [(9_000_000, INTERRUPT, 1000, 9_001_000)]
    # the trace says so itself: `made runnable by a timer expiration`
    trn = Trace([(0, 1000, MAIN, "Blocked", "", None, ""), (1000, 10, MAIN, "Runnable", OTHER, None, "made runnable by a timer expiration (...)")])
    assert trn.split("0x1", 0, 1000)[2] == [(1000, TIMEOUT, 0, 1000)]
    # a loop that waits for all workers belongs to the last one, unless the wakes are further apart than --merge-us
    loop = case_loop(os.path.join(t, "loop"))
    got = chain_of(loop)
    assert set(got) == {"worker3"} and abs(got["worker3"] - 10) < .02, got
    assert set(chain_of(loop, merge_us=0)) == set(chain_of(case_loop(os.path.join(t, "far"), 100_000))) == {"worker1", "worker2", "worker3"}
    selftest_waste(t)
    selftest_wakes(t)
    selftest_tools(t)
    selftest_stretches(t)
    print("selftest ok")


def open_trace(path, wcol=None, syscalls=None, merge_us=30):
    tr = Trace(load_states(path, wcol))
    syscalls = syscalls or beside(path)
    if syscalls:
        tr.add_syscalls(syscalls, int(merge_us * 1000))
    else:
        sys.stderr.write("runkit-critpath: no syscall table (--syscalls FILE): wait loops are not joined, and a timeout is "
                         "recognised only by the note column or an interrupt\n")
    return tr


def main(argv):
    if "--selftest" in argv:
        selftest()
        return 0
    if not argv or (argv[0] in ("-h", "--help")):
        print(__doc__)
        return 0
    cmd = {"waste": (cmd_waste, WASTE_USAGE), "stretches": (cmd_stretches, STRETCHES_USAGE), "wakes": (cmd_wakes, WAKES_USAGE), "export": (cmd_export, __doc__), "options": (cmd_options, __doc__),
           "threads": (cmd_threads, __doc__), "profwin": (cmd_profwin, __doc__)}.get(argv[0])
    if argv[0] == "bottlenecks":
        import runkit_bottlenecks
        cmd = (runkit_bottlenecks.main, runkit_bottlenecks.USAGE)
    if argv[0] in ("record", "game"):
        import runkit_dumps
        return (runkit_dumps.record if argv[0] == "record" else runkit_dumps.game)(argv[1:])
    if cmd and ("-h" in argv or "--help" in argv):
        print(cmd[1])
        return 0
    try:
        return cmd[0](argv[1:]) if cmd else cmd_chain(argv)
    except BadInput as e:
        sys.stderr.write("runkit-critpath: %s\n" % e)
        return mpk_exit.INPUT
    except (BadConfig, ValueError) as e:
        sys.stderr.write("runkit-critpath: %s\n" % e)
        return mpk_exit.USAGE


def cmd_chain(argv):
    if "-h" in argv or "--help" in argv:
        print(__doc__)
        return 0
    o = lambda n, d=None: argv[argv.index(n) + 1] if n in argv else d
    p, thr = o("--input"), o("--thread")
    if not p or not thr:
        sys.stderr.write("need --input and --thread\n")
        return 2
    tr = open_trace(p, int(o("--waker-col")) if o("--waker-col") else None, o("--syscalls"), float(o("--merge-us", 30)))
    a, b = (tr.t0, tr.t1)
    if o("--window"):
        a, b = (int(x) for x in o("--window").split(","))
    nfr = int(o("--frames")) if o("--frames") else max(1, round((b - a) / 1e6 / float(o("--frame-ms", 0) or 0))) if o("--frame-ms") else 1
    out = []
    walk(tr, tr.find(thr), [(a, b)], nfr, int(o("--depth", 3)), float(o("--min-ms", 0.3)), out)
    print("# frames %d, window %.1f ms" % (nfr, (b - a) / 1e6))
    print(render(out, o("--format", "table")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
