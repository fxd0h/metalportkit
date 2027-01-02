#!/usr/bin/env python3
"""A fake program for the runkit-experiment tests: prints one stats line per tick, has a world-ready moment, a scene
that can be fast, slow or fork from fast to slow, switches with effect counters, and a control channel.

  fake-app.py run                    the program (settings from the environment, FAKE_*, switches APP_*)
  fake-app.py ctl RUN_DIR VAR=VAL..  the control client: hands the assignment to the running program, prints its reply

Environment: FAKE_SCENE fast|slow|fork, FAKE_FORK_S (fork: seconds after world), FAKE_WORLD_S, FAKE_DT, FAKE_RUN_S,
FAKE_SEED, FAKE_NOISE (ms sd, 0), FAKE_DIE_S (seconds after the start: it kills itself with SIGSEGV). Switches: APP_FAST (x0.85 frame time), APP_SLOW (x1.15), APP_TURBO (counter turbo_hits;
does nothing when APP_LEGACY=1), APP_INERT (counter inert_hits never moves), APP_LANES (log 'pool: lanes=N'),
APP_ONCE (log
'took: APP_ONCE=N' only as the change is made), APP_MORE (10 % more draws per frame: the arm does different work). FAKE_GPU_ERR=PATH: the first run that finds no file
PATH creates it and prints one GPU error line.
"""
import os
import random
import signal
import sys
import time


def ctl(run_dir, assigns):
    req, ack = os.path.join(run_dir, "ctl.in"), os.path.join(run_dir, "ctl.ack")
    if os.path.exists(ack):
        os.rename(ack, ack + ".old")
    with open(req + ".tmp", "w") as f:
        f.write(" ".join(assigns) + "\n")
    os.rename(req + ".tmp", req)
    for _ in range(200):
        if os.path.exists(ack):
            print(open(ack).read().strip())
            return 0
        time.sleep(0.01)
    print("no reply")
    return 1


def run():
    e = os.environ
    sw = {k: v for k, v in e.items() if k.startswith("APP_")}
    scene = e.get("FAKE_SCENE", "fast")
    world_s, dt = float(e.get("FAKE_WORLD_S", "0.3")), float(e.get("FAKE_DT", "0.05"))
    run_s, fork_s = float(e.get("FAKE_RUN_S", "600")), float(e.get("FAKE_FORK_S", "1.0"))
    rng = random.Random(int(e.get("FAKE_SEED", "1")))
    # none unless asked: three blocks a side of a noisy A/A are SLOWER or FASTER by chance, the more often the less a busy machine prints
    noise = float(e.get("FAKE_NOISE", "0"))
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    t0 = time.time()
    turbo = inert = 0
    k, broke = 0, False
    while True:
        t = time.time() - t0
        if t > run_s:
            return 0
        if "FAKE_DIE_S" in e and t >= float(e["FAKE_DIE_S"]):
            signal.signal(signal.SIGSEGV, signal.SIG_DFL)
            os.kill(os.getpid(), signal.SIGSEGV)
        if os.path.exists("ctl.in"):
            line = open("ctl.in").read().split()
            os.remove("ctl.in")
            for x in line:
                n, v = x.split("=", 1)
                # APP_ONCE: a switch that says it was taken once, as the change is made, before the answer to the flip
                if n == "APP_ONCE" and v != "0" and sw.get(n, "0") != v:
                    print("took: APP_ONCE=%s" % v, flush=True)
                    time.sleep(dt)
                sw[n] = v
            with open("ctl.ack.tmp", "w") as f:
                f.write("ok " + " ".join(line) + "\n")
            os.rename("ctl.ack.tmp", "ctl.ack")
        world = t >= world_s
        slow_scene = scene == "slow" or (scene == "fork" and t >= world_s + fork_s)
        tris = 0 if not world else (12000000 if slow_scene else 4000000)
        ms = 33.3 if not world else (60.0 if slow_scene else 40.0)
        if sw.get("APP_FAST", "0") not in ("0", ""):
            ms *= 0.85
        if sw.get("APP_SLOW", "0") not in ("0", ""):
            ms *= 1.15
        if sw.get("APP_TURBO", "0") not in ("0", "") and sw.get("APP_LEGACY", "0") in ("0", ""):
            turbo += 1
        ms += rng.gauss(0, noise)
        draws = 1100 if sw.get("APP_MORE", "0") not in ("0", "") else 1000
        print("stats t=%.3f frame_ms=%.3f tris=%d world=%d turbo_hits=%d inert_hits=%d draws=%d"
              % (t, ms, tris, int(world), turbo, inert, draws), flush=True)
        once = e.get("FAKE_GPU_ERR")
        if world and once and not os.path.exists(once):
            open(once, "w").close()
            print("gpu error: command buffer failed", flush=True)
        if "FAKE_BREAK_AT" in e and sw.get("APP_FAST") and t >= float(e["FAKE_BREAK_AT"]) and not broke:     # a line that must not appear, in the arm APP_FAST
            broke = True
            print("pool: lanes=0", flush=True)
        if k % 3 == 0 and sw.get("APP_LANES", "0") not in ("0", ""):
            print("pool: lanes=%d" % (0 if sw.get("APP_LEGACY", "0") not in ("0", "") else 4), flush=True)
        k += 1
        time.sleep(dt)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "ctl":
        sys.exit(ctl(sys.argv[2], sys.argv[3:]))
    sys.exit(run())
