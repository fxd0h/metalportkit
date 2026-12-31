"""runkit_machine: what the other runkit commands ask of the recorder `runkit-machine`. It names programs; the commands that ask do
the judging.

users(window_s)      the programs on GPU, CPU and disks over window_s seconds, or None with the reason
said(rows, key)      "Browser (gpu-process) 31 %, ..." for a message
Without the recorder's binary, or where it gives nothing, the answer is a reason and the caller goes on as before."""
import json, os, plistlib, subprocess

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


KEEP = ("run.energy_w", "run.instructions_g_s", "run.cycles_g_s", "run.ipc", "gpu.active_cycles_g_s", "gpu.active_pct", "gpu.mhz", "power.gpu_w", "cpu.busy_pct", "power.cpu_w", "power.system_w")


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


def energy_rows(path):
    """[(start, end, joules, instructions)] of the watched program from a recording, times in seconds since 1970. A row is one interval of the whole run,
    all its processes together (its third field is their number); a row without energy is left out."""
    out, shift = [], None
    try:
        with open(path, errors="replace") as f:
            for line in f:
                w = line.rstrip("\n").split("\t")
                try:
                    if w[0] == "s":
                        shift = float(w[2]) - float(w[1])      # UTC less the clock of time awake, at this sample
                    elif w[0] == "r" and len(w) == 11 and w[9] and shift is not None:
                        end = float(w[1]) + shift
                        out.append(((end - float(w[2])) / 1e3, end / 1e3, float(w[9]) / 1e9, float(w[5] or 0)))
                except (ValueError, IndexError):
                    continue                                  # a row that was cut
    except OSError:
        pass
    return out


def power_between(rows, start, end, what=2):
    """(watts, seconds) of the program over the rows that lie whole between two times, None without one. A row that reaches over an edge holds
    work of the other side, so it is left out and not divided."""
    # what=3: instructions a second instead of watts
    got = [(r[1] - r[0], r[what]) for r in rows if r[0] >= start - 0.01 and r[1] <= end + 0.01]
    s = sum(x for x, _ in got)
    return (sum(j for _, j in got) / s, s) if s > 0 else None


def machine_cores():
    """The logical cores of the machine that was recorded. MPK_RUNKIT_CORES: that number instead (a report made elsewhere, a test)."""
    given = os.environ.get("MPK_RUNKIT_CORES", "")
    return int(given) if given.isdigit() and int(given) else os.cpu_count() or 1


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
    n = cores or machine_cores()
    cpu = others_cpu(r, n)
    return {"file": os.path.basename(path), "seconds": r["window"]["seconds"], "others_gpu_pct": round(sum(u["gpu_pct_of_window"] for u in others), 1),
            "others_cpu_pct": cpu, "gpu_others": others,
            **({} if cpu is not None else {"cpu_unknown": "the rows name more cores than the machine's %d, and its busy share was not recorded" % n}),
            "run": r.get("run"), "mean": {k: r["values"][k]["mean"] for k in KEEP if k in r["values"]}, "thermal_pressure": r["words"].get("thermal.pressure"),
            "power_mode": r["words"].get("power.mode"), "power_applied": r["words"].get("power.applied"),
            "lines": false_count(r, n) + [l for l in r["lines"] if not l.startswith("the run itself")]}


# ---------------------------------------------------------------------------------------------- held back
# Adapter key `held_back` (on with `machine`, false = off). A Mac can run at half its power with the fast mode set and no thermal pressure (the charger,
# another supply, the system's own budget): every time of such a run is wrong and nothing else says so.
HELD_BACK = {"gpu_busy_pct": 60.0, "power_under_pct": 70.0, "clock_under_pct": 95.0, "usual": None, "min_earlier": 3}


def supplies():
    """The watts of each power supply the Mac says it has, [] on battery, None where it cannot be asked. MPK_RUNKIT_SUPPLIES: a file with that answer."""
    try:
        given = os.environ.get("MPK_RUNKIT_SUPPLIES")
        raw = open(given, "rb").read() if given else subprocess.run(["ioreg", "-a", "-r", "-n", "AppleSmartBattery"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                                  stderr=subprocess.DEVNULL, timeout=10).stdout
        d = plistlib.loads(raw)[0]
        return [a["Watts"] for a in d.get("AppleRawAdapterDetails") or [] if a.get("Watts")]
    except (OSError, ValueError, IndexError, KeyError, subprocess.TimeoutExpired, plistlib.InvalidFileException):
        return None


def power_of(m):
    """The power state of a recording's summary, as a report gives it."""
    v, mode = m.get("mean") or {}, m.get("power_mode")
    return {"mode": max(mode, key=mode.get) if isinstance(mode, dict) and mode else mode, "system_w": v.get("power.system_w"), "gpu_w": v.get("power.gpu_w"),
            "gpu_mhz": v.get("gpu.mhz"), "gpu_busy_pct": v.get("gpu.active_pct"), "pressure": m.get("thermal_pressure")}


def _calm(p):
    """No thermal pressure: nine readings in ten say nominal. None recorded = not known, and nothing is claimed."""
    if isinstance(p, str):
        return p == "nominal"
    return bool(p) and p.get("nominal", 0) >= 0.9 * sum(p.values())


def busy_and_calm(pw, spec):
    s = dict(HELD_BACK, **(spec or {}))
    return "high" in str(pw.get("mode") or "") and (pw.get("gpu_busy_pct") or 0) >= s["gpu_busy_pct"] and _calm(pw.get("pressure"))


def held_back(pw, spec, earlier):
    """Why the machine was held back in this run, or "". pw: power_of(); earlier: power_of() of earlier runs of the same experiment that were not.
    The usual is the adapter's (`usual`: {"system_w" or "gpu_w", "gpu_mhz"}), else the median of at least `min_earlier` earlier runs."""
    s = dict(HELD_BACK, **(spec or {}))
    if not busy_and_calm(pw, spec):
        return ""
    watts = "system_w" if pw.get("system_w") else "gpu_w"
    usual = {}
    for k in (watts, "gpu_mhz"):
        vals = sorted(e[k] for e in earlier if e.get(k))
        usual[k] = (s["usual"] or {}).get(k) or (vals[len(vals) // 2] if len(vals) >= s["min_earlier"] else None)
    w, c = pw.get(watts), pw.get("gpu_mhz")
    if not (w and c and usual[watts] and usual["gpu_mhz"]):
        return ""
    if w < usual[watts] * s["power_under_pct"] / 100.0 and c < usual["gpu_mhz"] * s["clock_under_pct"] / 100.0:
        return ("the machine was held back: GPU busy %.0f %% in the fast power mode without thermal pressure, yet %.0f W (%s, usual %.0f) and %.0f MHz (usual %.0f); "
                "supplies %s W. Look at the chargers and what else feeds or draws power, then run again"
                % (pw["gpu_busy_pct"], w, "system" if watts == "system_w" else "GPU", usual[watts], c, usual["gpu_mhz"],
                   "+".join("%g" % x for x in pw["supplies_w"]) if pw.get("supplies_w") else "not known"))
    return ""


def usual_rows(path, key):
    """The earlier power states kept for one experiment."""
    try:
        with open(path) as f:
            return [r["power"] for r in map(json.loads, f) if r.get("key") == key][-20:]
    except (OSError, ValueError, KeyError):
        return []


def usual_add(path, key, pw):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps({"key": key, "power": pw}) + "\n")
    except OSError:
        pass
