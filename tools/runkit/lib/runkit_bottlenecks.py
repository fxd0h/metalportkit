"""runkit-critpath bottlenecks: why the cycles of a running program go, from Apple's CPU Counters instrument (lib of the critpath command)."""
import bisect, collections, json, os, re, signal, subprocess, sys, time

import runkit_critpath as cp    # first: it puts the shared modules (tools/lib) on the path
import mpk_exit
import runkit_dumps

USAGE = """runkit-critpath bottlenecks PID|NAME [--seconds 1] [--modes processing,bottlenecks,delivery] [--out DIR] [--top 40] [--json FILE]
  Why the cycles of a running program go: by core type, binary, thread and function. Apple's CPU Counters instrument in its guided modes,
  attached to the one process; no window, no password, no setting changed. All modes are recorded first, one after the other, in the order
  given (the program should do the same thing in all), and exported afterwards: the program is needed only while it is recorded.
    bottlenecks  useful / processing (waits for data or results) / delivery (waits for instructions) / discarded (wrong branches)
    processing   waits for data (cache misses) against chains of results
    delivery     instruction cache, address translation, taken branches
  User mode only: cycles in the kernel are not in it. Saving a recording takes many times its length on a busy program: keep --seconds short.
  Refused (exit 2) when the process does not run or the name is of several. When the program goes away the recording is ended and no later
  one is started. Exit 3: a mode is missing or has no counter rows (the others are reported, and it is said which). 4: no counting modes here.
  DIR (default ./bottlenecks-PID) keeps the traces, report.txt and report.json. By-thread rows are exact; a by-function row is statistical: a
  counter slice takes the nearest Time Profiler sample (one a millisecond) of its own thread. "covered" is the time that has counter rows:
  an idle program covers little, and a hole in a busy one is a loss of the recording.
"""

CODE, DATA, BRANCH, WORK = ("code not there (instruction cache, address translation)", "data not there (cache misses)", "wrong branches",
                            "plain work and its own chains of results")


def alive(pid):
    import runkit_jobs
    return runkit_jobs.pid_alive(pid)


def number(x):
    try:
        return float(str(x or 0).replace(",", "."))
    except ValueError:
        return 0.0


def covered(intervals, gap=50_000_000):
    """(seconds with rows, seconds from first to last, largest hole in seconds) of (start, duration) pairs in ns; holes under `gap` are no holes."""
    total, hole, a, b = 0, 0, None, None
    for s, d in sorted(intervals):
        if a is None:
            first, a, b = s, s, s + d
        elif s - b <= gap:
            b = max(b, s + d)
        else:
            total, hole, a, b = total + b - a, max(hole, s - b), s, s + d
    if a is None:
        return 0.0, 0.0, 0.0
    return (total + b - a) / 1e9, (b - first) / 1e9, hole / 1e9


def role(thread):
    """The thread's name without its ids and its number: the threads of one pool are one row."""
    t = thread.split(" (")[0]
    return re.sub(r"[-_ #]*\d+$", "", re.sub(r"\s+0x[0-9a-fA-F]+.*$", "", t)) or t


def read_mode(table, samples, pid, top):
    """The exported MetricTable and time-profile of one mode -> the dict of the report, or None when there is no row of the pid."""
    mine = re.compile(r"\(%d\)$" % pid)
    slices = {}
    for r in cp.rows(table):
        if not mine.search(r.get("process", "")):
            continue
        s = slices.setdefault((r["thread"], int(r["timestamp"])), {"dur": int(r["duration"])})
        s[r["pmi-event"]] = number(r["metric-value"])
    metrics = sorted({m for s in slices.values() for m in s} - {"dur", "cycle"})
    cyc = sum(s.get("cycle", 0) for s in slices.values())
    if not slices or not metrics or cyc <= 0:
        return None
    taken = collections.defaultdict(list)
    for r in cp.rows(samples):
        if not mine.search(r.get("process", "")):
            continue
        bt = r.get("stack") or r.get("backtrace") or ()
        name, lib = (bt[0][0], bt[0][1]) if bt else ("?", "?")
        if name.startswith("0x"):
            name = "(unnamed)"
        core = re.search(r"\((\S+) Core\)", r.get("core", ""))
        taken[r["thread"]].append((int(r["time"]), name, lib, core.group(1) if core else "?"))
    for q in taken.values():
        q.sort()

    rows = {k: {} for k in ("by_core", "by_binary", "by_thread", "by_function")}
    whole = [0.0, collections.defaultdict(float)]
    sampled = 0.0

    def add(x, c, s):
        x[0] += c
        for m in metrics:
            x[1][m] += c * s.get(m, 0.0)

    for (thread, start), s in slices.items():
        c = s.get("cycle", 0.0)
        if c <= 0:
            continue
        q, hit = taken.get(thread), ("(no sample)", "(no sample)", "?")
        if q:
            mid = start + s["dur"] // 2
            i = bisect.bisect_left(q, (mid,))
            best = min(q[max(0, i - 1):i + 1], key=lambda x: abs(x[0] - mid))
            if abs(best[0] - mid) <= 2_000_000:
                hit, sampled = best[1:], sampled + c
        add(whole, c, s)
        for tab, key in (("by_core", hit[2]), ("by_binary", hit[1]), ("by_thread", role(thread)), ("by_function", (hit[0], hit[1]))):
            add(rows[tab].setdefault(key, [0.0, collections.defaultdict(float)]), c, s)

    def line(key, x):
        d = {"name": key[0], "binary": key[1]} if isinstance(key, tuple) else {"name": key}
        d.update(share=x[0] / cyc, metrics={m: x[1][m] / x[0] for m in metrics})
        return d

    got, span, hole = covered((start, s["dur"]) for (_, start), s in slices.items())
    busy = sum(s["dur"] for s in slices.values()) / 1e9
    out = {"covered_s": got, "span_s": span, "largest_hole_s": hole, "busy_s": busy, "cores": busy / span if span else 0, "cycles": cyc,
           "sampled_share": sampled / cyc, "slices": len(slices), "metrics": metrics, "all": line("all", whole)}
    for tab, most in (("by_core", 4), ("by_binary", 12), ("by_thread", 16), ("by_function", top)):
        out[tab] = [line(k, x) for k, x in sorted(rows[tab].items(), key=lambda i: -i[1][0])[:most]]
    return out


def brake(modes):
    """The three modes together, as shares of the user cycles; None where the mode that says it is missing."""
    b, d, p = (modes.get(m, {}).get("all", {}).get("metrics", {}) for m in ("bottlenecks", "delivery", "processing"))
    out = {CODE: None, DATA: None, BRANCH: None, WORK: None, "fetch, not cache": None}
    if not b:
        return out
    out[BRANCH] = b.get("discarded")
    if "delivery_latency_icache" in d:
        out[CODE] = d["delivery_latency_icache"] + d.get("delivery_latency_itlb", 0)
        out["fetch, not cache"] = max(0.0, b.get("delivery", 0) - out[CODE])
    if "memory_miss" in p:
        out[DATA] = b.get("processing", 0) * (p["memory_miss"] + p.get("memory_miss_executing", 0))
        out[WORK] = b.get("useful", 0) + b.get("processing", 0) - out[DATA]
    return out


def text(rep):
    L = ["pid %d (%s): asked %g s a mode; the program was needed for %.0f s" % (rep["pid"], rep["name"], rep["asked_s"], rep["program_needed_s"])]
    for m, why in rep["missing"].items():
        L.append("MISSING %s: %s" % (m, why))
    for mode, r in rep["modes"].items():
        L.append("\n==== %s: covered %.2f s of %g s asked (rows over %.2f s, largest hole %.2f s); %.2f cores; %.2f G user cycles/s covered; "
                 "%.0f %% of the cycles have a sample" % (mode, r["covered_s"], rep["asked_s"], r["span_s"], r["largest_hole_s"], r["busy_s"] / max(r["covered_s"], 1e-9),
                                                          r["cycles"] / max(r["covered_s"], 1e-9) / 1e9, 100 * r["sampled_share"]))
        head = [n.replace("delivery_", "d:").replace("latency_", "lat_").replace("execution_", "x:")[:14] for n in r["metrics"]]
        for title, tab in (("all", [r["all"]]), ("by core type", r["by_core"]), ("by binary", r["by_binary"]), ("by thread name", r["by_thread"]), ("by function", r["by_function"])):
            L.append("\n%-58s%7s" % (title, "% cyc") + "".join("%15s" % h for h in head))
            for x in tab:
                label = x["name"] + ("  [%s]" % x["binary"] if "binary" in x else "")
                L.append("%-58s%7.1f" % (label[:58], 100 * x["share"]) + "".join("%15.1f" % (100 * x["metrics"][n]) for n in r["metrics"]))
    L.append("\n==== BRAKE, % of the program's user cycles")
    for k, v in rep["brake"].items():
        L.append("  %-62s%7s" % (k, "-" if v is None else "%.1f" % (100 * v)))
    seen = {k: v for k, v in rep["brake"].items() if v is not None and k != "fetch, not cache"}
    if all(rep["brake"][k] is not None for k in (CODE, DATA, BRANCH, WORK)):
        L.append("  largest: " + max(seen, key=seen.get))
    else:
        L.append("  largest: not said, a mode is missing")
    return "\n".join(L) + "\n"


def find(who):
    """PID or name -> (pid, name); ValueError when it does not run or the name is of several."""
    import runkit_jobs
    if who.isdigit():
        if int(who) <= 1 or not alive(int(who)):
            raise ValueError("no process %s" % who)
        return int(who), who
    pids = [p for p in runkit_jobs.running_pids(who) if alive(p)]
    if len(pids) != 1:
        raise ValueError("no process named %s" % who if not pids else "%d processes named %s (%s): give the pid" % (len(pids), who, " ".join(map(str, pids))))
    return pids[0], who


def watching(pid, gone):
    """A `subprocess.call` that interrupts the recorder when the watched process is gone for 3 s and the recorder has not ended."""
    def run(cmd, **kw):
        p = subprocess.Popen(cmd, **kw)
        since = None
        try:
            while p.poll() is None:
                if since is None and not alive(pid):
                    since = time.monotonic()
                    gone.append(True)
                elif since is not None and time.monotonic() - since > 3:
                    p.send_signal(signal.SIGINT)        # it saves what it has
                    since = float("inf")
                time.sleep(0.2)
        finally:
            if p.poll() is None:
                p.kill()
        return p.returncode
    return run


def main(argv):
    if "-h" in argv or "--help" in argv or not argv:
        sys.stdout.write(USAGE)
        return 0 if argv else mpk_exit.USAGE
    pos, o = cp.options(argv, ("--seconds", "--modes", "--out", "--top", "--json"))
    one = lambda k, d: o[k][-1] if o[k] else d
    if len(pos) != 1:
        raise ValueError("needs one PID or NAME")
    seconds, top = int(one("--seconds", "1")), int(one("--top", "40"))
    modes = [m for m in one("--modes", "processing,bottlenecks,delivery").split(",") if m]
    if seconds < 1 or not modes or len(set(modes)) != len(modes):
        raise ValueError("--seconds is 1 or more, --modes is a list without repeats")
    known = cp.counting_modes()
    if not known:
        sys.stderr.write("runkit-critpath: no counting modes on this machine\n")
        return mpk_exit.ENVIRONMENT
    bad = [m for m in modes if m not in known or m.endswith("sampling")]
    if bad:
        raise ValueError("unknown or sampling mode %s; modes with a table: %s" % (" ".join(bad), " ".join(sorted(m for m in known if not m.endswith("sampling")))))
    pid, name = find(pos[0])
    out = os.path.abspath(one("--out", "bottlenecks-%d" % pid))
    if os.path.isdir(out) and os.listdir(out):
        raise ValueError("%s exists and is not empty" % out)
    os.makedirs(out, exist_ok=True)

    cmd = os.environ.get("MPK_RUNKIT_XCTRACE_CMD", "xcrun xctrace").split()
    recorded, missing, gone = [], {}, []
    t0 = time.monotonic()
    for m in modes:                                          # every recording first: the program may not live long
        if not alive(pid):
            missing[m] = "not recorded: the process is gone"
            continue
        trace, opts = os.path.join(out, m + ".trace"), os.path.join(out, m + ".options.json")
        with open(opts, "w") as f:
            json.dump(cp.counter_options(known, m), f)
        before = len(gone)
        rc = runkit_dumps.record([trace, "--instrument", "CPU Counters", "--instrument", "Time Profiler", "--recording-options", opts,
                                  "--attach", str(pid), "--no-prompt", "--time-limit", "%ds" % seconds], run=watching(pid, gone))
        if os.path.exists(trace):
            recorded.append(m)
            if len(gone) > before:
                print("the process went away during %s" % m)
        else:
            missing[m] = "xctrace wrote no trace (rc=%d)%s" % (rc, ", the process went away" if len(gone) > before else "")
    needed = time.monotonic() - t0

    rep = {"pid": pid, "name": name, "asked_s": seconds, "program_needed_s": needed, "modes": {}, "missing": missing}
    for m in recorded:
        files = []
        for table in ("MetricTable", "time-profile"):
            xml = os.path.join(out, "%s.%s.xml" % (m, table))
            with open(xml, "wb") as f:
                rc = subprocess.run(cmd + ["export", "--input", os.path.join(out, m + ".trace"), "--xpath",
                                           '/trace-toc/run[@number="1"]/data/table[@schema="%s"]' % table], stdout=f, env=dict(os.environ, TMPDIR=out + "/")).returncode
            files.append(xml)
            if rc:
                missing[m] = "export of %s failed (rc=%d)" % (table, rc)
                break
        if m not in missing:
            try:
                r = read_mode(files[0], files[1], pid, top)
                if r:
                    rep["modes"][m] = r
                else:
                    missing[m] = "no counter rows of the process"
            except (cp.BadInput, KeyError, ValueError) as e:
                missing[m] = "tables not readable: %s" % e
        for x in files:
            if os.path.exists(x):
                os.unlink(x)
    rep["brake"] = brake(rep["modes"])
    words = text(rep)
    sys.stdout.write(words)
    for path, body in ((os.path.join(out, "report.txt"), words), (os.path.join(out, "report.json"), json.dumps(rep, indent=1))):
        with open(path, "w") as f:
            f.write(body)
    if one("--json", None):
        with open(one("--json", None), "w") as f:
            json.dump(rep, f, indent=1)
    return mpk_exit.INPUT if missing else mpk_exit.OK
