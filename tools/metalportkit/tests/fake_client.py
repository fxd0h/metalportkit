#!/usr/bin/env python3
"""Stand-in for claude, codex, agy and opencode in test_setup.py: the few commands setup and doctor call, on the files under HOME.
The name it is started with says which one it is."""
import json, os, re, sys
me, a, home = os.path.basename(sys.argv[0]), sys.argv[1:], os.environ["HOME"]


def flags(a, take):
    """(positional, {flag: [values]}); all after `--` is positional."""
    pos, got, i = [], {}, 0
    while i < len(a):
        if a[i] == "--":
            pos += a[i + 1:]
            break
        if a[i] in take:
            got.setdefault(a[i], []).append(a[i + 1])
            i += 1
        else:
            pos.append(a[i])
        i += 1
    return pos, got


def env(got, k):
    return dict(x.split("=", 1) for x in got.get(k, []))


if a == ["--version"]:
    print({"opencode": os.environ.get("MPK_FAKE_OPENCODE", "opencode v2.4.1")}.get(me, me + " 1.0"))
elif me == "claude" and a[0] == "mcp":
    p = os.path.join(home, ".claude.json")
    d = json.load(open(p)) if os.path.exists(p) else {}
    s = d.setdefault("mcpServers", {})
    pos, got = flags(a[2:], ("--scope", "-e"))
    assert got["--scope"] == ["user"]
    if a[1] == "remove":
        if pos[0] not in s:
            sys.exit("No user-scoped MCP server found with name: " + pos[0])
        del s[pos[0]]
    else:
        if pos[0] in s:
            sys.exit("MCP server %s already exists in user config" % pos[0])
        s[pos[0]] = json.loads(pos[1]) if a[1] == "add-json" else {"type": "stdio", "command": pos[1], "args": pos[2:], "env": env(got, "-e")}
    json.dump(d, open(p, "w"), indent=2)
elif me == "codex" and a[0] == "mcp":
    p = os.path.join(home, ".codex", "config.toml")
    t = open(p).read() if os.path.exists(p) else ""
    if "BROKEN" in t:
        sys.exit("error loading config: invalid TOML")
    block = re.compile(r"\n?^# fake (\S+) (.*)\n", re.M)
    if a[1] == "list":
        print(json.dumps([{"name": m.group(1), "enabled": True, "transport": dict(json.loads(m.group(2)), type="stdio")} for m in block.finditer(t)]))
    else:
        pos, got = flags(a[2:], ("--env",))
        t = block.sub(lambda m: "" if m.group(1) == pos[0] else m.group(0), t)
        if a[1] == "add":
            t += "\n# fake %s %s\n" % (pos[0], json.dumps({"command": pos[1], "args": pos[2:], "env": env(got, "--env")}))
        open(p, "w").write(t)
elif me == "codex" and a == ["app-server"]:
    hooks = json.load(open(os.path.join(home, ".codex", "hooks.json")))["hooks"]
    for line in sys.stdin:
        if json.loads(line).get("id") == 2:
            st = "trusted" if os.path.exists(os.path.join(home, "trusted")) else "untrusted"
            print(json.dumps({"id": 2, "result": {"data": [{"hooks": [{"command": h["command"], "enabled": True, "trustStatus": st} for g in hooks.values() for x in g for h in x["hooks"]]}]}}), flush=True)
else:
    sys.exit("fake %s: unexpected %s" % (me, a))
