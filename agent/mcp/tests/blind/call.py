#!/usr/bin/env python3
"""Client of the blind test: an agent without the MCP server attached uses the server through this script.

  call.py ROUND list                       the server's instructions and tools, as a client shows them
  call.py ROUND TASK TOOL ['{"json": "arguments"}']    one call; every call is logged in ROUND/log/<TASK>.jsonl
ROUND is a world made by make_world.py that also holds server.txt (the path of the server to test)."""
import json, os, subprocess, sys, time


def session(server, env, msgs):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("MPK_", "RUNKIT_"))}
    p = subprocess.Popen([sys.executable, server], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=dict(e, **env))
    out = []
    for i, (m, a) in enumerate(msgs):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": a}) + "\n")
        p.stdin.flush()
        out.append(json.loads(p.stdout.readline()))
    p.stdin.close()
    p.wait(20)
    return out


def main(a):
    if len(a) < 2:
        sys.exit(__doc__)
    w = os.path.abspath(a[0])
    server = open(os.path.join(w, "server.txt")).read().strip()
    tasks = {t["id"]: t for t in json.load(open(os.path.join(w, "tasks.json")))}
    init = ("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "blind", "version": "1"}})
    if a[1] == "list":
        i, t = session(server, tasks["T03"]["env"], [init, ("tools/list", {})])
        print("INSTRUCTIONS OF THE SERVER\n%s\n\nTOOLS" % i["result"].get("instructions", "(none)"))
        for x in t["result"]["tools"]:
            print("\n%s\n  %s\n  arguments: %s" % (x["name"], x["description"], json.dumps(x["inputSchema"])))
        return 0
    task, tool = a[1], a[2]
    try:
        args = json.loads(a[3]) if len(a) > 3 else {}
    except ValueError as ex:
        print("the arguments are not JSON: %s" % ex)
        return 2
    t0 = time.time()
    r = session(server, tasks[task]["env"], [init, ("tools/call", {"name": tool, "arguments": args})])[1]
    res = r.get("result") or {"isError": True, "content": [{"type": "text", "text": json.dumps(r.get("error"))}]}
    txt = "\n".join(c.get("text", "") for c in res["content"])
    with open(os.path.join(w, "log", task + ".jsonl"), "a") as f:
        f.write(json.dumps({"tool": tool, "args": args, "error": bool(res.get("isError")), "chars": len(txt), "s": round(time.time() - t0, 2)}) + "\n")
    print(("ERROR\n" if res.get("isError") else "") + txt)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
