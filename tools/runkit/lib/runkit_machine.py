"""runkit_machine: what the other runkit commands ask of the recorder `runkit-machine`. It names programs; the commands that ask do
the judging.

users(window_s)      the programs on GPU, CPU and disks over window_s seconds, or None with the reason
said(rows, key)      "Browser (gpu-process) 31 %, ..." for a message
Without the recorder's binary, or where it gives nothing, the answer is a reason and the caller goes on as before."""
import json, os, subprocess

BIN = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "bin", "runkit-machine")


def users(window_s=1.0):
    """(the sample, "") or (None, why)."""
    try:
        p = subprocess.run([BIN, "sample", "--window", str(window_s), "--json"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, errors="replace", timeout=window_s + 20)
        d = json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return None, str(e)[:200]
    if not isinstance(d, dict) or d.get("format") != "runkit.machine-sample":
        return None, (p.stderr.strip() or "no answer from runkit-machine")[:200]
    return d, ""


def called(u):
    n, o = u.get("name") or "a process without a name", u.get("owner") or ""
    return "%s (%s)" % (o, n) if o and o != n else n


def together(rows, key):
    """[(share, program)], the shares of processes of one program added up, the largest first."""
    d = {}
    for u in rows:
        d[called(u)] = d.get(called(u), 0.0) + float(u.get(key) or 0)
    return sorted(((v, k) for k, v in d.items()), reverse=True)


def said(rows, key, n=3):
    return ", ".join("%s %.0f %%" % (k, v) for v, k in together(rows, key)[:n] if v >= 0.5)


# Adapter key `gpu_alone`. A program that holds the GPU beside the measured one changes its clock and its times: no launch beside one, and no run that
# had one between launch and end. `tools` count at any share, the others above `max_pct`; `ok` are part of showing any picture.
GPU_ALONE = {"max_pct": 5.0, "ok": ["WindowServer"], "tools": ["GPUToolsReplayService", "gpudebug", "gpucapture"]}
HELD_S = 10.0       # in a recording, a share above max_pct counts from two readings on: one blink of a browser is not a neighbour


def gpu_taken(rows, spec, sample=False):
    """[text] of the programs in `rows` (gpu_users of a sample, or of a recording's report) that make the GPU not alone."""
    s, by = dict(GPU_ALONE, **(spec or {})), {}
    for i, u in enumerate(rows):
        if u.get("role") in ("run", "recorder") or u.get("name") in s["ok"] or not u.get("gpu_pct"):
            continue
        # a sample has a row a process, whose shares add up; a report has a row a program already
        by.setdefault((called(u), u.get("name") or "", None if sample else i), []).append(u)
    out = []
    for (who, name, _), us in by.items():
        pct, secs = sum(float(u["gpu_pct"]) for u in us), max(float(u.get("seconds") or 0) for u in us)
        if name in s["tools"] or (pct > float(s["max_pct"]) and (sample or secs >= HELD_S)):
            out.append((pct, "%s %.0f %%%s" % (who, pct, "" if sample else " for %.0f s" % secs)))
    return [t for _, t in sorted(out, reverse=True)]


# ---------------------------------------------------------------------------------------------- beside a run
def record(out, pid, every_s=None):
    """Start a recording of the machine until `pid` ends. (process, "") or (None, why)."""
    argv = [BIN, "record", "--out", out, "--pid", str(pid)] + (["--every", str(every_s)] if every_s else [])
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, universal_newlines=True, errors="replace", start_new_session=True)
    except OSError as e:
        return None, str(e)[:200]
    return p, ""


def stop(p):
    """End a recording; "" or what went wrong. It has ended by itself when the process it watched has."""
    if p.poll() is None:
        p.terminate()
    try:
        err = p.communicate(timeout=20)[1]
    except subprocess.TimeoutExpired:
        p.kill()
        err = p.communicate()[1] or "the recorder did not stop and was killed"
    return "" if p.returncode == 0 else (err or "").strip()[:200] or "the recorder ended with code %d" % p.returncode


KEEP = ("run.instructions_g_s", "run.cycles_g_s", "run.ipc", "gpu.active_cycles_g_s", "gpu.active_pct", "gpu.mhz", "power.gpu_w", "cpu.busy_pct", "power.cpu_w", "power.system_w")


SLACK_PCT = 100.0   # one core: how far the programs' rows may pass what the busy share leaves before they are not believed


def room_cpu(r, cores):
    """What the machine's busy share leaves to other programs after the run's own, 100 = one core; None when the share was not recorded."""
    busy = (r.get("values", {}).get("cpu.busy_pct") or {}).get("mean")
    if busy is None:
        return None
    return round(max(0.0, busy * cores - sum(u["cpu_pct_of_window"] for u in r.get("cpu_users", []) if u["role"] == "run")), 1)


def others_cpu(r, cores):
    """Other programs' part of the CPU, 100 = one core: the sum of their rows. Others cannot have used more than the machine was busy with besides
    the run, so rows that add up to more are a fault of the accounting (what a group of processes did in all its life, counted in one interval),
    and the busy share less the run's own stands for the sum. Without that share, a row of more cores than the machine has makes it unknown."""
    users = r.get("cpu_users", [])
    named = round(sum(u["cpu_pct_of_window"] for u in users if u["role"] == "other"), 1)
    room = room_cpu(r, cores)
    if room is None:
        return None if any(u.get("cpu_pct", u["cpu_pct_of_window"]) > 100.0 * cores for u in users if u["role"] == "other") else named
    return room if named > room + SLACK_PCT else named


def false_count(r, cores):
    """The line that says the rows were not believed, or nothing."""
    named = round(sum(u["cpu_pct_of_window"] for u in r.get("cpu_users", []) if u["role"] == "other"), 1)
    got = others_cpu(r, cores)
    if got is None or got == named:
        return []
    return ["the rows of other programs add up to %.0f %% of a core but the machine was busy with only %.0f %% besides the run: a row below "
            "counts what was not done in this window" % (named, got)]


def summary(path, start=None, end=None, own=(), cores=None):
    """What a verdict keeps of a recording between two times (seconds since 1970): the lines, the main means, the share of others."""
    args = [BIN, "report", path, "--json"]
    for k, v in (("--from", start), ("--to", end)):
        args += [k, "%.3f" % v] if v else []
    for n in own:
        args += ["--own", n]
    try:
        p = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, errors="replace", timeout=60)
        r = json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return {"unknown": str(e)[:200]}
    if not r:
        return {"unknown": (p.stderr.strip() or "no report")[:200]}
    others = [u for u in r["gpu_users"] if u["role"] == "other"]
    n = cores or os.cpu_count() or 1
    return {"file": os.path.basename(path), "seconds": r["window"]["seconds"], "others_gpu_pct": round(sum(u["gpu_pct_of_window"] for u in others), 1),
            "others_cpu_pct": others_cpu(r, n), "gpu_others": others,
            "run": r.get("run"), "mean": {k: r["values"][k]["mean"] for k in KEEP if k in r["values"]}, "thermal_pressure": r["words"].get("thermal.pressure"),
            "lines": false_count(r, n) + [l for l in r["lines"] if not l.startswith("the run itself")]}
