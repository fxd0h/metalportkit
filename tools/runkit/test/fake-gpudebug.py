#!/usr/bin/env python3
"""A stand-in for gpudebug(1) for the `runkit-gpucap profile` test: synthetic answers in the shape of the real tool's
--json output. MPK_FAKE_PROFILE: none (the trace has no profile: one is collected), embedded, unsupported."""
import json
import os
import sys

SHADERS = [("frag0", "fs_a", '@rps1 "lit pass"', 61.25, "3", {"Stage": "fragment", "Instructions": "210",
            "Temp registers": "18", "Uniform registers": "8", "Spilled bytes": "0", "Wait": "4"}),
           ("comp0", "cs_b", '@cps0 "resolve"', 30.5, "1", {"Stage": "compute", "Instructions": "900",
            "Temp registers": "96", "Uniform registers": "12", "Spilled bytes": "400"}),
           ("vert0", "vs", '@rps1 "lit pass"', None, "3", {"Stage": "vertex", "Instructions": "15"})]


# The nodes the hardware counters come from. MPK_FAKE_TIMES=N: how the times move from session to session
def ms(name):
    return {"value": name}


ENC = [("ce0", "resolve", 0, 40000, {"Instructions": "3.793.748", "F32 Limiter": "91,35\u00a0%", "Encoder type": "Compute", "Duration": "0.0400 ms"}),
       ("re0", "lit", 40000, 42000, {"Instructions": "1000", "Encoder type": "Render"})]
CMDS = [("disp0", '"cs_b"', '@cps0 "resolve"', 60.0, {"Instructions": "3793748"}), ("draw0", '"vs / fs_a"', '@rps1 "lit pass"', 39.0, {"Instructions": "600"}),
        ("draw1", '"vs / fs_a"', '@rps1 "lit pass"', 1.0, {"Instructions": "400"})]


def node(at, cmd):
    """The answers under /performance other than the shaders; None for a node this stand-in does not have."""
    if cmd == "list --all":
        if at == "/performance/timeline/encoders":
            d = os.path.join(os.environ["MPK_FAKE_STATE"], "sessions")
            k = int(open(d).read()) if os.environ.get("MPK_FAKE_TIMES") and os.path.exists(d) else 1
            return {"children": [{"name": n, "values": [ms('"%s"' % l), ms(b), ms(e + k * 100), ms(e - b)]} for n, l, b, e, _ in ENC]}
        if at == "/performance/encoders":
            return {"children": [{"name": n, "values": [ms('"%s"' % l), ms(50.0)]} for n, l, _, _, _ in ENC]}
        if at == "/performance/commands":
            return {"children": [{"name": n, "values": [ms(f), ms(p), ms(c)]} for n, f, p, c, _ in CMDS]}
        if at == "/performance/timeline/counters":
            return {"children": [{"name": "alu", "values": []}]}
        if at == "/performance/timeline/counters/alu":
            return {"children": [{"name": "alu_utilization", "values": [ms("33,3 %")]}]}
    if cmd.startswith("info --all "):
        n = cmd.split()[-1]
        return next((x[-1] for x in ENC + CMDS if x[0] == n), {"Description": "how busy the ALU is"})
    if cmd.startswith("fetch alu_utilization"):
        with open(cmd.split(" --out ")[1], "w") as f:
            json.dump({"average": 33.3, "name": "ALU Utilization", "samples": [{"t": t, "v": 80.0 if t < 40000 else 10.0} for t in range(2000, 60000, 4000)]}, f)
        return {"size": 1}
    if cmd.startswith("fetch /tex"):
        with open(os.environ["MPK_FAKE_PICTURE"], "rb") as f, open(cmd.split(" --out ")[1], "wb") as g:
            g.write(f.read())
        return {"size": 1}
    return None


def main(a):
    if "--terminate" in a:
        return 0
    if "-t" in a:
        d = os.path.join(os.environ["MPK_FAKE_STATE"], "sessions")
        n = int(open(d).read()) + 1 if os.path.exists(d) else 1
        with open(d, "w") as f:
            f.write(str(n))
        print("Session 7 created.\n" + json.dumps({"summary": "synthetic"}))
        return 0
    mode = os.environ.get("MPK_FAKE_PROFILE", "none")
    state = os.path.join(os.environ["MPK_FAKE_STATE"], "loaded")
    at = ""
    for cmd in sys.stdin.read().splitlines():
        loaded = os.path.exists(state)
        at = cmd[3:] if cmd.startswith("go ") else at
        own = node(at, cmd) if (loaded and at != "/performance/shaders") or cmd.startswith("fetch /tex") else None
        if own is not None:
            ans = own
        elif cmd == "profile":
            ans = {"sessions": 1 if mode == "embedded" else 0, "state": "loaded" if loaded else "not_loaded"}
        elif cmd in ("profile load", "profile run") or cmd.startswith("profile run "):
            open(os.path.join(os.environ["MPK_FAKE_STATE"], "cmds"), "a").write(cmd + "\n")
            if mode == "unsupported":
                ans = "error: profiling needs a newer GPU"
            else:
                open(state, "w").close()
                ans = "Profile data collected. (0.1s)"
        elif cmd == "list --all":
            ans = {"children": [{"name": n, "values": [{"value": f}, {"value": p}, None if c is None else {"value": c},
                                                      {"value": i}]} for n, f, p, c, i, _ in SHADERS]} if loaded \
                else "error: 'shaders' not found in performance"
        elif cmd.startswith("info "):
            ans = dict([s for s in SHADERS if s[0] == cmd[5:]][0][5])
        else:
            ans = {"children": []}
        sys.stdout.write("gpudebug> " + (ans if isinstance(ans, str) else json.dumps(ans)) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
