#!/usr/bin/env python3
"""runkit-thermal: thermal hygiene for A/B runs on macOS (Apple Silicon).

  runkit-thermal wait [--timeout S] [--poll S] [--want Nominal]     block until thermal pressure is Nominal (exit 75 on timeout)
  runkit-thermal snap --out FILE.tsv --label L [--samples N] [--interval-ms MS]   append one row: pressure, cluster
                                                                    frequencies (MHz), CPU/GPU power (mW), host, epoch
  runkit-thermal compare A.tsv B.tsv [--max-freq-delta-pct 5] [--max-power-delta-pct 15]   THERMAL-CONFOUNDED (exit 4) when the
                                                                    arms' worst pressure differs, or the P-cluster or the
                                                                    S-cluster (Super) frequency differs by more than the
                                                                    threshold or is in one arm only; else THERMAL-OK
  runkit-thermal --selftest

Reads `sudo -n powermetrics --samplers cpu_power,gpu_power,thermal -n N -i MS` (needs passwordless sudo for powermetrics;
without it the tool says so and exits 77 rather than guessing). Override the command for tests or other hosts with
MPK_RUNKIT_THERMAL_CMD (a shell command that prints powermetrics-format text; args are appended by the tool only for the real one).
TSV columns: epoch label host pressure p_mhz e_mhz cpu_mw gpu_mw n s_mhz (frequencies are means over the samples, nan = no
cluster of that kind; pressure is the worst seen: Nominal < Light < Moderate < Heavy < Trapping < Sleeping). A row without
s_mhz was written by an earlier version, whose p_mhz was one mean of S and P: beside rows with an S cluster it is UNKNOWN."""
import os, re, socket, subprocess, sys, time, statistics as st

ORDER = ["Nominal", "Light", "Moderate", "Heavy", "Trapping", "Sleeping"]
PM = ["/usr/bin/sudo", "-n", "/usr/bin/powermetrics"]
COLS = "epoch label host pressure p_mhz e_mhz cpu_mw gpu_mw n s_mhz".split()     # s_mhz last: rows without it are older, their p_mhz holds S and P in one mean


def run_pm(n, interval_ms, samplers):
    cmd = os.environ.get("MPK_RUNKIT_THERMAL_CMD")
    if cmd:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    else:
        r = subprocess.run(PM + ["-n", str(n), "-i", str(interval_ms), "--samplers", samplers], capture_output=True, text=True)
        if r.returncode != 0 and ("password" in r.stderr or "sudo" in r.stderr):
            sys.stderr.write("runkit-thermal: needs passwordless `sudo powermetrics` (sudo -n failed): %s\n" % r.stderr.strip()[:200])
            sys.exit(77)
    return r.stdout


def parse(text):
    """-> dict(pressures=[...], s=[MHz...], p=[MHz...], e=[MHz...], cpu=[mW...], gpu=[mW...]) over all samples in the text."""
    d = {"pressures": [], "s": [], "p": [], "e": [], "cpu": [], "gpu": []}
    for ln in text.splitlines():
        m = re.search(r"pressure level:\s*(\w+)", ln, re.I)
        if m:
            d["pressures"].append(m.group(1).capitalize())
        m = re.match(r"\s*(P\d*|E\d*|S)-Cluster HW active frequency:\s*([\d.]+)\s*MHz", ln)
        if m:
            d[m.group(1)[0].lower()].append(float(m.group(2)))
        m = re.match(r"\s*CPU Power:\s*([\d.]+)\s*mW", ln)
        if m:
            d["cpu"].append(float(m.group(1)))
        m = re.match(r"\s*GPU Power:\s*([\d.]+)\s*mW", ln)
        if m:
            d["gpu"].append(float(m.group(1)))
    return d


def worst(ps):
    return max(ps, key=lambda p: ORDER.index(p) if p in ORDER else 0) if ps else "unknown"


def mean(x):
    return st.mean(x) if x else float("nan")


def cmd_wait(a):
    timeout, poll, want = float(a.get("--timeout", 600)), float(a.get("--poll", 10)), a.get("--want", "Nominal")
    t0 = time.time()
    while True:
        p = worst(parse(run_pm(1, 500, "thermal"))["pressures"])
        if p == want:
            print("thermal %s after %.0f s" % (p, time.time() - t0))
            return 0
        if time.time() - t0 >= timeout:
            print("thermal still %s after %.0f s (wanted %s)" % (p, time.time() - t0, want))
            return 75
        time.sleep(poll)


def cmd_snap(a):
    n, ms = int(a.get("--samples", 3)), int(a.get("--interval-ms", 1000))
    d = parse(run_pm(n, ms, "cpu_power,gpu_power,thermal"))
    row = [int(time.time()), a.get("--label", "-"), socket.gethostname().split(".")[0], worst(d["pressures"]),
           "%.0f" % mean(d["p"]), "%.0f" % mean(d["e"]), "%.0f" % mean(d["cpu"]), "%.0f" % mean(d["gpu"]), len(d["pressures"]), "%.0f" % mean(d["s"])]
    out = a["--out"]
    new = not os.path.exists(out) or os.path.getsize(out) == 0
    with open(out, "a") as f:
        if new:
            f.write("\t".join(COLS) + "\n")
        f.write("\t".join(str(x) for x in row) + "\n")
    print("\t".join(str(x) for x in row))
    return 0


def load(path):
    rows = [dict(zip(COLS, l.rstrip("\n").split("\t"))) for l in open(path) if l.strip() and not l.startswith("epoch")]
    return rows


def finite(cells):
    """The numbers of a column; an absent or nan cell is left out."""
    return [float(x) for x in cells if x not in (None, "", "nan")]


def cmd_compare(pos, a):
    fd, pd = float(a.get("--max-freq-delta-pct", 5)), float(a.get("--max-power-delta-pct", 15))
    A, B = load(pos[0]), load(pos[1])
    if not A or not B:
        print("THERMAL-UNKNOWN: an arm has no snapshot")
        return 4
    why = []
    pa, pb = worst([r["pressure"] for r in A]), worst([r["pressure"] for r in B])
    if pa != pb:
        why.append("pressure %s vs %s" % (pa, pb))
    old = [r for r in A + B if "s_mhz" not in r]
    if old and any(mean(finite(r.get("s_mhz") for r in X)) > 0 for X in (A, B)):
        print("THERMAL-UNKNOWN: a row without s_mhz holds S and P in one mean and cannot be set beside rows with an S cluster; take the snapshots again")
        return 4
    said = []
    for name, col in (("P", "p_mhz"), ("S", "s_mhz")):
        fa, fb = mean(finite(r.get(col) for r in A)), mean(finite(r.get(col) for r in B))
        if fa != fa and fb != fb:
            continue
        said.append("%s-cluster %.0f vs %.0f MHz" % (name, fa, fb))
        if fa != fa or fb != fb:
            why.append("%s-cluster clock in one arm only (%.0f vs %.0f MHz)" % (name, fa, fb))
        elif fa > 0 and abs(fb - fa) / fa * 100 > fd:
            why.append("%s-cluster %.0f vs %.0f MHz (%+.1f %%, limit %.1f)" % (name, fa, fb, (fb - fa) / fa * 100, fd))
    if not said:
        print("THERMAL-UNKNOWN: no P-cluster and no S-cluster clock in either arm")
        return 4
    ca, cb = mean([float(r["cpu_mw"]) + float(r["gpu_mw"]) for r in A]), mean([float(r["cpu_mw"]) + float(r["gpu_mw"]) for r in B])
    note = " (power %.0f vs %.0f mW)" % (ca, cb)
    if ca > 0 and abs(cb - ca) / ca * 100 > pd:
        note += " power differs more than %.0f %% (informational: the arms may legitimately draw different power)" % pd
    if why:
        print("THERMAL-CONFOUNDED: " + "; ".join(why) + note)
        return 4
    print("THERMAL-OK: pressure %s, %s%s" % (pa, ", ".join(said), note))
    return 0


SAMPLE = """*** Sampled system activity ***
**** Thermal pressure ****
Current pressure level: %s
**** Processor usage ****
P0-Cluster HW active frequency: %d MHz
P1-Cluster HW active frequency: %d MHz
E0-Cluster HW active frequency: 1000 MHz
CPU Power: %d mW
GPU Power: %d mW
"""


def selftest():
    import tempfile
    d = parse(SAMPLE % ("Nominal", 3800, 3700, 9000, 3000) + SAMPLE % ("Light", 3600, 3600, 9500, 3100))
    assert worst(d["pressures"]) == "Light" and mean(d["p"]) == 3675 and mean(d["cpu"]) == 9250, d
    t = tempfile.mkdtemp(prefix="thermal-selftest-", dir=os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "scratch"))
    fake = os.path.join(t, "pm.txt")
    def snap(name, level, mhz):
        open(fake, "w").write(SAMPLE % (level, mhz, mhz, 9000, 3000))
        os.environ["MPK_RUNKIT_THERMAL_CMD"] = "cat " + fake
        cmd_snap({"--out": os.path.join(t, name), "--label": name})
    snap("a.tsv", "Nominal", 3800); snap("b.tsv", "Nominal", 3780); snap("c.tsv", "Nominal", 3000); snap("d.tsv", "Moderate", 3790)
    j = lambda n: os.path.join(t, n)
    assert cmd_compare([j("a.tsv"), j("b.tsv")], {}) == 0
    assert cmd_compare([j("a.tsv"), j("c.tsv")], {}) == 4   # frequency fell 21 %
    assert cmd_compare([j("a.tsv"), j("d.tsv")], {}) == 4   # pressure differs
    assert cmd_compare([j("a.tsv"), j("c.tsv")], {"--max-freq-delta-pct": "30"}) == 0
    # Super and Performance clusters are two means: the Super one falls alone, and one mean of both would be within the limit
    def both(name, s_mhz):
        open(fake, "w").write(SAMPLE % ("Nominal", 3800, 3800, 9000, 3000) + "S-Cluster HW active frequency: %d MHz\n" % s_mhz)
        cmd_snap({"--out": j(name), "--label": name})
    both("s1.tsv", 4400); both("s2.tsv", 4380); both("s3.tsv", 4000)
    row = load(j("s1.tsv"))[0]
    assert row["s_mhz"] == "4400" and row["p_mhz"] == "3800", row
    assert cmd_compare([j("s1.tsv"), j("s2.tsv")], {}) == 0
    assert cmd_compare([j("s1.tsv"), j("s3.tsv")], {}) == 4   # S fell 9 %, P did not move
    assert cmd_compare([j("s1.tsv"), j("a.tsv")], {}) == 4    # an S clock in one arm only
    with open(j("old.tsv"), "w") as f:
        f.write("\t".join(COLS[:-1]) + "\n1\tx\th\tNominal\t3800\t1000\t9000\t3000\t1\n")
    assert cmd_compare([j("old.tsv"), j("a.tsv")], {}) == 0   # an old row is still read
    assert cmd_compare([j("old.tsv"), j("s1.tsv")], {}) == 4  # but not beside an S cluster: its p_mhz is a mix
    open(fake, "w").write(SAMPLE % ("Moderate", 3000, 3000, 1, 1))
    assert cmd_wait({"--timeout": "0.2", "--poll": "0.1"}) == 75
    open(fake, "w").write(SAMPLE % ("Nominal", 3000, 3000, 1, 1))
    assert cmd_wait({"--timeout": "1"}) == 0
    print("selftest ok")


def main(argv):
    if "--selftest" in argv:
        selftest()
        return 0
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    a, pos, i = {}, [], 0
    while i < len(rest):
        if rest[i].startswith("--") and i + 1 < len(rest):
            a[rest[i]] = rest[i + 1]; i += 2
        else:
            pos.append(rest[i]); i += 1
    if cmd == "wait":
        return cmd_wait(a)
    if cmd == "snap" and "--out" in a:
        return cmd_snap(a)
    if cmd == "compare" and len(pos) == 2:
        return cmd_compare(pos, a)
    sys.stderr.write(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
