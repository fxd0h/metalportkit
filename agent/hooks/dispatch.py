#!/usr/bin/env python3
"""The one hook that `metalportkit setup` puts into a client: dispatch.py CLIENT EVENT, or dispatch.py --guards (which are on).
CLIENT: claude, codex, agy, opencode. EVENT:
  pre-tool        before a shell command: runs the guards of this directory that hooks.json turns on, and answers in the client's own form
  session-start   prints a short notice: metalportkit is here, what to use for measuring, or that its server is not connected
No guard is on until ~/.metalportkit-agent/hooks.json (or MPK_HOOKS_CONFIG) sets its key, so other projects do not notice it:
  block-rm                    block_deletes: true
  fresh-gate-before-run       run_pattern
  refuse-heavy-while-timing   heavy_pattern or timing_check_cmd
  warn-machine-role           local_roles or hosts
  refuse-waiting-loops        refuse_waiting_loops: true
  refuse-wide-search          refuse_wide_search: true
(refuse-untried-brief looks at the tool that starts sub-agents and is wired by hand: settings.example.json.)
A client that cannot ask the user (codex, opencode) gets a refusal instead, which MPK_ASKED=1 in front of the command lifts."""
import json, os, subprocess, sys
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
import hooklib as h

ROOT = os.path.join(HERE, "..", "..")
GUARDS = (("block-rm", ("block_deletes",)), ("fresh-gate-before-run", ("run_pattern",)),
          ("refuse-heavy-while-timing", ("heavy_pattern", "timing_check_cmd")), ("warn-machine-role", ("local_roles", "hosts")), ("refuse-waiting-loops", ("refuse_waiting_loops",)),
          ("refuse-wide-search", ("refuse_wide_search",)))
NOTICE = """metalportkit is installed on this machine: tools to run jobs, measure, and judge measurements. %s
- before a timing: is_machine_quiet, is_build_fresh; start work with run_job, follow it with check_job (no sleep loops)
- to judge a change: did_speed_change, did_output_change, read_experiment; anything else: find_command
Its skills (measure-honestly, perf-investigation, add-a-probe and others) hold the method. Ignore this when the work has nothing to do with measuring or porting."""
OFF = """metalportkit is installed on this machine, but its MCP server is NOT connected here: %s.
Tell the user when the work needs measuring. Fix: %s. Then restart the client.
Until then the same questions are answered by its commands (`metalportkit commands WORD` finds them, e.g. runkit quiet, runkit-speed-gate compare)."""


def on():
    return [g for g, keys in GUARDS if any(h.cfg(k) not in (None, "", False, [], {}, "0") for k in keys)]


def command_of(client, d):
    """The shell command in what the client sent, or None for another tool."""
    if client == "agy":
        t = d.get("toolCall") or {}
        return (t.get("args") or {}).get("CommandLine") if t.get("name") == "run_command" else None
    if client == "opencode":
        return d.get("command")
    return (d.get("tool_input") or {}).get("command") if d.get("tool_name") == "Bash" else None


def answer(client, what, why):
    """deny or ask, in the client's own form. To let a command pass, nothing is printed: that leaves the client's own permissions as they are."""
    if what == "ask" and client in ("codex", "opencode"):
        what, why = "deny", why + "\nAsk the user. When they agree, run the same command with MPK_ASKED=1 in front."
    if client == "agy":
        print(json.dumps({"decision": what, "reason": why}))
        sys.exit(0)
    (h.block if what == "deny" else h.ask)(why)


def pre_tool(client, d):
    cmd, why = command_of(client, d), h.load()[1]
    if why and isinstance(cmd, str) and cmd:
        if not cmd.startswith("MPK_ASKED=1 "):
            answer(client, "deny", h.BROKEN % why)
        return
    guards = on()
    if not guards or not isinstance(cmd, str) or not cmd:
        return
    sys.path.append(os.path.join(ROOT, "tools", "lib"))
    import mpk_installed
    mpk_installed.use_path()                                      # the guards call commands of metalportkit; the client has its own PATH
    cwd = d.get("cwd")
    for g in guards:
        p = subprocess.run([sys.executable, os.path.join(HERE, g + ".py")], input=json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}}),
                           capture_output=True, text=True, cwd=cwd if cwd and os.path.isdir(cwd) else None)
        if p.returncode == 2:
            answer(client, "deny", p.stderr.strip())
        if p.returncode:
            sys.stderr.write("metalportkit: the guard %s failed and did not look at this command: %s\n" % (g, p.stderr.strip()[-300:]))
        elif p.stdout.strip() and not (client in ("codex", "opencode") and cmd.startswith("MPK_ASKED=1 ")):
            answer(client, "ask", json.loads(p.stdout)["hookSpecificOutput"]["permissionDecisionReason"])


def session_start(client, d):
    cwd = d.get("cwd") or os.getcwd()
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "metalportkit", "bin", "metalportkit"), "client-state", "--client", client, "--cwd", cwd],
                       capture_output=True, text=True, timeout=15)
    try:
        s = json.loads(p.stdout)
    except ValueError:
        s = {"connected": False, "why": "its state cannot be read (%s)" % p.stderr.strip()[-200:], "fix": "metalportkit doctor --client " + client}
    broken = h.load()[1]
    text = NOTICE % "Its MCP server `metalportkit` has one tool for each question:" if s["connected"] else OFF % (s["why"], s["fix"])
    if broken:
        text = "metalportkit: %s: every shell command is refused until it is mended.\n%s" % (broken, text)
    print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text}}]}) if client == "agy" else text)


def main():
    if sys.argv[1:] == ["--guards"]:
        why = h.load()[1]
        if why:
            sys.stderr.write("%s: every shell command is refused until it is mended\n" % why)
            sys.exit(1)
        print(" ".join(on()) or "none (none is set in %s)" % h.config_path())
        return
    client, event = sys.argv[1:3]
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return                                                    # not our input: never break the session
    if isinstance(d, dict):
        (session_start if event == "session-start" else pre_tool)(client, d)


if __name__ == "__main__":
    main()
