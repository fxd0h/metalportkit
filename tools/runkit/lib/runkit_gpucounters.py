"""runkit-gpubusy counters: what holds the GPU while a running program uses it, from Apple's GPU counters (lib of the gpubusy command)."""
import collections, json, os, re, subprocess, sys, time

import runkit_bottlenecks as instr    # first: it puts the shared modules on the path
import mpk_exit
import runkit_dumps
import runkit_gpubusy as gb

USAGE = """runkit-gpubusy counters PID|NAME [--seconds 1] [--template FILE] [--out DIR] [--window-us 50] [--top 20] [--json FILE]
  What holds the GPU: records Apple's GPU counters over the running program (all of the GPU, no window, no setting changed) and says
  (the compute launch limiter is left out where the cores are over 70 % full, and with every limiter under 20 no unit is busy):
    the busiest unit: in which share of the program's active time each limiter counter stood highest, and how high;
    empty cores: how long the shader cores stood nearly empty (total occupancy under 10 and under 30 %);
    the steps by name, when the program labels its encoders: time, occupancy and highest limiter of each.
  A window of 50 us counts when the program's GPU work covers over half of it and every counter has a value there. The counters are of
  the whole GPU: other programs at work in the same window are in them. A limiter near 100 says busy, not how much time would go.
  The template (templates/gpu-counters.tracetemplate) is a Metal System Trace with the GPU counter set chosen in Instruments' window;
  `xctrace` offers no recording option for it. Keep --seconds short: a second is gigabytes of exported table and minutes to read.
  Refused (exit 2) without the process; when it goes away the recording is ended. Exit 3: no counter rows, or no work of the program.
  DIR (default ./gpu-counters-PID) keeps the trace, report.txt and report.json.
"""

TEMPLATE = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "templates", "gpu-counters.tracetemplate")
TABLES = ("metal-gpu-counter-intervals", "metal-gpu-intervals", "metal-application-encoders-list")

DEFINE = re.compile(r'<(?:start-time|fixed-decimal) id="(\d+)" fmt="[^"]*">([-0-9.eE+]+)<')
NAMED = re.compile(r'<gpu-counter-name id="(\d+)" fmt="([^"]*)"')
ROW = re.compile(r'<row><start-time (?:id|ref)="(\d+)".*?<gpu-counter-name (?:id|ref)="(\d+)".*?(?:</formatted-label>|<formatted-label ref="\d+"/>)<fixed-decimal (?:id|ref)="(\d+)"')


def read_counters(path, width):
    """{counter name: {window number: (sum, n)}} of the exported counter table; a value is written once and referred to by id afterwards."""
    values, names, out = {}, {}, collections.defaultdict(dict)
    with open(path, errors="replace") as f:
        for line in f:
            for i, v in DEFINE.findall(line):
                values[i] = float(v)
            for i, n in NAMED.findall(line):
                names[i] = n
            for m in ROW.finditer(line):
                t, n, v = values.get(m.group(1)), names.get(m.group(2)), values.get(m.group(3))
                if t is None or n is None or v is None:
                    continue
                w = int(t // width)
                s = out[n].get(w)
                out[n][w] = (s[0] + v, s[1] + 1) if s else (v, 1)
    return out


def read_work(intervals, encoders, pid, name):
    """[(start, end, step name)] of the program's GPU intervals."""
    labels = {}
    if os.path.isfile(encoders):
        for r in gb.rows(encoders, ("encoder-id", "encoder-label")):
            if "encoder-id" in r:
                labels[r["encoder-id"][0]] = (r.get("encoder-label") or ("", ""))[0] or ""
    out = []
    mine = re.compile(r"\(%d\)$" % pid)
    for r in gb.rows(intervals, ("start", "duration", "channel-name", "process", "encoder-id")):
        p = (r.get("process") or ("",))[0] or ""
        if not (mine.search(p) or p == name):
            continue
        try:
            a, d = int(r["start"][1]), int(r["duration"][1])
        except (KeyError, TypeError, ValueError):
            continue
        g = lambda k: (r.get(k) or ("",))[0] or ""
        out.append((a, a + d, "%s %s" % (g("channel-name"), labels.get(g("encoder-id")) or "(no label)")))
    return out


LAUNCH = "Compute Shader Launch Limiter"
FULL, QUIET = 70, 20                        # occupancy over FULL: the cores are full; no limiter over QUIET: no unit is busy
NONE = "no unit busy (cores wait: serial or tiny work)"


def analyse(counters, work, width, top):
    """-> the report dict, or None when no window has both work of the program and every counter."""
    limiters = sorted(n for n in counters if n.endswith("Limiter") and n != "Top Performance Limiter")
    occupancy = counters.get("Total Occupancy")
    if not limiters or occupancy is None:
        return None
    busy = collections.defaultdict(float)
    steps = collections.defaultdict(lambda: collections.defaultdict(float))        # step -> {window: ns in it}
    for a, b, step in work:
        for w in range(int(a // width), int((b - 1) // width) + 1):
            part = min(b, (w + 1) * width) - max(a, w * width)
            busy[w] += part
            steps[step][w] += part
    need = [counters[n] for n in limiters] + [occupancy]
    active = sorted(w for w, ns in busy.items() if ns > width / 2 and all(w in c for c in need))
    if not active:
        return None
    mean = lambda c, w: c[w][0] / c[w][1]
    occ = {w: mean(occupancy, w) for w in active}
    height = {}
    for w in active:
        # with the cores full the launcher waits for a place and its limiter reads high: it names nothing there
        seen = [(mean(counters[u], w), u) for u in limiters if not (u == LAUNCH and occ[w] >= FULL)]
        top_one = max(seen) if seen else (0, NONE)
        height[w] = top_one if top_one[0] >= QUIET else (top_one[0], NONE)
    n = len(active)
    first = collections.defaultdict(list)
    for w in active:
        first[height[w][1]].append(height[w][0])
    share = lambda test: sum(1 for w in active if test(occ[w])) / n
    rep = {"windows": n, "window_us": width / 1000, "active_s": n * width / 1e9,
           "busiest": [{"unit": u, "share": len(v) / n, "mean_height": sum(v) / len(v)} for u, v in sorted(first.items(), key=lambda x: -len(x[1]))],
           "limiter_mean": {u: sum(mean(counters[u], w) for w in active) / n for u in limiters},
           "cores": {"under_10": share(lambda o: o < 10), "under_30": share(lambda o: o < 30), "over_70": share(lambda o: o > 70),
                     "mean_occupancy": sum(occ.values()) / n}, "steps": []}
    inside = set(active)
    for step, per in steps.items():
        ws = {w: ns for w, ns in per.items() if w in inside}
        ns = sum(ws.values())
        if not ns:
            continue
        at = lambda c: sum(mean(c, w) * t for w, t in ws.items()) / ns
        worst = max((at(counters[u]), u) for u in limiters)
        rep["steps"].append({"step": step, "ms": sum(per.values()) / 1e6, "occupancy": at(occupancy), "limiter": worst[1], "limiter_mean": worst[0],
                             "empty_share": sum(t for w, t in ws.items() if occ[w] < 10) / ns})
    rep["steps"] = sorted(rep["steps"], key=lambda x: -x["ms"])[:top]
    return rep


def text(rep):
    L = ["pid %d (%s): asked %g s; %.2f s of the program's GPU work in %d windows of %g us" % (rep["pid"], rep["name"], rep["asked_s"], rep["active_s"], rep["windows"], rep["window_us"]),
         "\nbusiest unit, % of the active windows (mean height of that limiter there)"]
    L += ["  %5.1f  %s (%.0f)" % (100 * b["share"], b["unit"], b["mean_height"]) for b in rep["busiest"]]
    c = rep["cores"]
    L.append("\nshader cores: under 10 %% full in %.1f %% of the windows, under 30 %% in %.1f %%, over 70 %% in %.1f %%; mean %.1f %%" %
             (100 * c["under_10"], 100 * c["under_30"], 100 * c["over_70"], c["mean_occupancy"]))
    L.append("\n%9s %5s %6s  %-34s %s" % ("ms", "full", "empty", "highest limiter (mean)", "step"))
    L += ["%9.2f %5.0f %5.0f%%  %-34s %s" % (s["ms"], s["occupancy"], 100 * s["empty_share"], "%s (%.0f)" % (s["limiter"], s["limiter_mean"]), s["step"][:70]) for s in rep["steps"]]
    return "\n".join(L) + "\n"


def main(argv):
    if "-h" in argv or "--help" in argv or not argv:
        sys.stdout.write(USAGE)
        return 0 if argv else mpk_exit.USAGE
    import runkit_critpath as cp
    try:
        pos, o = cp.options(argv, ("--seconds", "--template", "--out", "--window-us", "--top", "--json"))
        one = lambda k, d: o[k][-1] if o[k] else d
        if len(pos) != 1:
            raise ValueError("needs one PID or NAME")
        seconds, width, top = int(one("--seconds", "1")), float(one("--window-us", "50")) * 1000, int(one("--top", "20"))
        if seconds < 1 or width <= 0:
            raise ValueError("--seconds is 1 or more, --window-us above 0")
        template = os.path.abspath(one("--template", TEMPLATE))
        if not os.path.isfile(template):
            raise ValueError("no template %s" % template)
        pid, name = instr.find(pos[0])
        if name.isdigit():
            name = os.path.basename(subprocess.run(["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True).stdout.strip())
        out = os.path.abspath(one("--out", "gpu-counters-%d" % pid))
        if os.path.isdir(out) and os.listdir(out):
            raise ValueError("%s exists and is not empty" % out)
    except ValueError as e:
        sys.stderr.write("runkit-gpubusy counters: %s\n" % e)
        return mpk_exit.USAGE
    os.makedirs(out, exist_ok=True)
    trace, gone = os.path.join(out, "gpu.trace"), []
    runkit_dumps.record([trace, "--template", template, "--all-processes", "--no-prompt", "--time-limit", "%ds" % seconds], run=instr.watching(pid, gone))
    if not os.path.exists(trace):
        sys.stderr.write("runkit-gpubusy counters: xctrace wrote no trace%s\n" % (", the process went away" if gone else ""))
        return mpk_exit.INPUT
    cmd = os.environ.get("MPK_RUNKIT_XCTRACE_CMD", "xcrun xctrace").split()
    files = []
    for table in TABLES:
        xml = os.path.join(out, table + ".xml")
        with open(xml, "wb") as f:
            subprocess.run(cmd + ["export", "--input", trace, "--xpath", '/trace-toc/run[@number="1"]/data/table[@schema="%s"]' % table],
                           stdout=f, env=dict(os.environ, TMPDIR=out + "/"))
        files.append(xml)
    try:
        work = read_work(files[1], files[2], pid, name)
        counters = read_counters(files[0], width) if work else {}
        rep = analyse(counters, work, width, top) if work else None
    except (gb.ET.ParseError, OSError, KeyError) as e:
        sys.stderr.write("runkit-gpubusy counters: tables not readable: %s\n" % e)
        return mpk_exit.INPUT
    finally:
        for x in files:
            if os.path.exists(x):
                os.unlink(x)
    if rep is None:
        sys.stderr.write("runkit-gpubusy counters: %s\n" % ("no GPU work of pid %d in the recording" % pid if not work else "no window with the program's work and counters: %d intervals, %d counters, %d limiters; is the template's counter set there?" %
                         (len(work), len(counters), sum(n.endswith("Limiter") for n in counters))))
        return mpk_exit.INPUT
    rep.update(pid=pid, name=name, asked_s=seconds, gone=bool(gone))
    words = text(rep)
    sys.stdout.write(words)
    for path, body in ((os.path.join(out, "report.txt"), words), (os.path.join(out, "report.json"), json.dumps(rep, indent=1)), (one("--json", None), json.dumps(rep, indent=1))):
        if path:
            with open(path, "w") as f:
                f.write(body)
    return mpk_exit.OK
