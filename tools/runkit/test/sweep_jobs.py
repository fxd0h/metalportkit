#!/usr/bin/env python3
"""After a selftest: conclude every job record under DIR that still says queued or running, and fail if one stays so.
A test that kills a supervisor on purpose leaves its record as it was until somebody looks; `runkit jobs` is that look.
usage: sweep_jobs.py RUNKIT DIR -> prints the records that are still open; exit 1 when there is one."""
import glob, json, os, subprocess, sys


def open_records(jobs):
    out = []
    for f in glob.glob(os.path.join(glob.escape(jobs), "*.json")):
        try:
            with open(f) as fd:
                r = json.load(fd)
        except (OSError, ValueError):
            continue
        if isinstance(r, dict) and r.get("state") in ("queued", "running"):
            out.append(r)
    return out


def main(runkit, top):
    env = dict((k, v) for k, v in os.environ.items() if not k.startswith(("MPK_", "RUNKIT_")))
    left = 0
    for dp, dirs, _ in os.walk(top):
        if os.path.basename(dp) != "jobs" or not open_records(dp):
            continue
        subprocess.run([runkit, "jobs"], env=dict(env, MPK_RUNKIT_HOME=os.path.dirname(dp)), stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        for r in open_records(dp):
            left += 1
            print("  | still %s: %s pid=%s waiter=%s cmd=%s in %s" % (r["state"], r.get("id"), r.get("pid"), r.get("waiter"),
                                                                     " ".join(r.get("cmd", []))[:60], dp))
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
