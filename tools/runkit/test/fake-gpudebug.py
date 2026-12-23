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


def main(a):
    if "--terminate" in a:
        return 0
    if "-t" in a:
        print("Session 7 created.\n" + json.dumps({"summary": "synthetic"}))
        return 0
    mode = os.environ.get("MPK_FAKE_PROFILE", "none")
    state = os.path.join(os.environ["MPK_FAKE_STATE"], "loaded")
    for cmd in sys.stdin.read().splitlines():
        loaded = os.path.exists(state)
        if cmd == "profile":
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
