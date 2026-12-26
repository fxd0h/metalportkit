#!/usr/bin/env python3
"""machine_effect.py: does runkit-machine disturb what it watches? A fixed load with and without the recorder, A B B A.

  machine_effect.py [--n N] [--seconds S] [--out DIR] [--loads gpu,cpu]

Needs a quiet machine and `cargo build --release -p runkit-tools --bins --examples`. Each load runs N times (default 12) in each arm, S
seconds each (default 10): `gpu` is a Metal 4 compute load, judged by the time the GPU itself reports, `cpu` keeps every core busy.
The recorder runs as it does by default and starts and ends with each run, so every run holds two readings of everything: more than
in a long recording. Writes one TSV for each run into DIR/off and DIR/on, prints the medians and spreads, the 95 % interval of the
difference, what the recorder says of itself, and runkit-speed-gate's verdict. Exit: that of the gate."""
import argparse, os, random, re, statistics as st, subprocess, sys, time

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".."))
REL = os.path.join(ROOT, "target", "release")
BIN, LOAD = os.path.join(REL, "runkit-machine-bin"), os.path.join(REL, "examples", "load")


def one(load, batches):
    args = [LOAD, load, "--batches", str(batches)] + (["--threads", str(os.cpu_count())] if load == "cpu" else [])
    out = subprocess.run(args, stdout=subprocess.PIPE, check=True, universal_newlines=True).stdout
    return dict((k, float(v)) for k, v in (l.split("\t") for l in out.splitlines()))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n", type=int, default=12); ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--out", default=os.path.join(ROOT, "target", "machine-effect-%d" % time.time())); ap.add_argument("--loads", default="gpu,cpu")
    a = ap.parse_args()
    if not (os.access(BIN, os.X_OK) and os.access(LOAD, os.X_OK)):
        sys.exit("machine_effect: build first: cargo build --release -p runkit-tools --bins --examples")
    code = 0
    for load in a.loads.split(","):
        warm = max(50, int(50 * 3000 / one(load, 50)[load]))            # about 3 s: the clock must be up
        batches = max(1, int(warm * a.seconds * 1000 / one(load, warm)[load]))
        got, own = {"off": [], "on": []}, []
        for d in got:
            os.makedirs(os.path.join(a.out, load, d))
        order = [x for i in range((a.n + 1) // 2) for x in ("off", "on", "on", "off")]
        for i, arm in enumerate(order):
            rec = None
            tsv = os.path.join(a.out, load, "recording-%02d.tsv" % i)
            if arm == "on":
                rec = subprocess.Popen([BIN, "record", "--out", tsv])
                time.sleep(0.3)
            else:
                time.sleep(0.3)
            r = one(load, batches)
            if rec:
                rec.terminate(); rec.wait()
                m = re.search(r"cpu_ms=([\d.]+).*of_one_core_pct=([\d.]+)\twakes=(\d+)", open(tsv).read())
                own.append(tuple(float(x) for x in m.groups()))
            got[arm].append(r[load])
            with open(os.path.join(a.out, load, arm, "%02d.tsv" % i), "w") as f:
                f.write("%s\t%.4f\n" % (load, r[load]))
            time.sleep(1)
        A, B = got["off"], got["on"]
        rnd = random.Random(1)
        boot = sorted(100 * (st.median(rnd.choices(B, k=len(B))) / st.median(rnd.choices(A, k=len(A))) - 1) for _ in range(4000))
        sd = lambda v: 100 * st.pstdev(v) / st.mean(v)
        print("%s: n=%d+%d  without %.1f ms (sd %.2f %%)  with %.1f ms (sd %.2f %%)  difference %+.3f %%, 95 %% interval %+.3f to %+.3f %%" % (
            load, len(A), len(B), st.median(A), sd(A), st.median(B), sd(B), 100 * (st.median(B) / st.median(A) - 1), boot[100], boot[3899]))
        print("%s: the recorder itself, median of %d runs: %.2f ms of CPU a run, %.3f %% of one core, %d wake-ups" % ((load, len(own)) + tuple(st.median(x) for x in zip(*own))))
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "runkit", "bin", "runkit-speed-gate"), "compare", "--min-pct", "1", "--ref", os.path.join(a.out, load, "off"), "--cand", os.path.join(a.out, load, "on")])
        code = max(code, p.returncode)
    print("runs in %s" % a.out)
    return code


if __name__ == "__main__":
    sys.exit(main())
