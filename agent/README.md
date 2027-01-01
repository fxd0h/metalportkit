# agent: using metalportkit with coding agents

metalportkit measures and compares. This directory holds what an AI coding agent needs to use it well: the method as
skills, read access to the tools through an MCP server, and hooks that enforce the rules that matter. It works
with Claude Code, Codex, Antigravity (`agy`) and OpenCode; the skills are plain Markdown and the server speaks standard MCP, so other clients can use them by hand.

![Skills guide the agent, the MCP server lets it read state, hooks gate its shell commands; all three wrap the metalportkit tools](docs/agent-layers.svg)

| part | what it is | where |
|---|---|---|
| skills | eleven short method documents, each with the mistakes that produced its rules | [skills/](skills) |
| MCP server | one tool per question ("may I measure now", "did the output change", "run this and tell me if it passed"): the way in for an agent that does not know the commands; starting a job is guarded | [mcp/](mcp/README.md) |
| hooks | one dispatcher for all four clients: a notice when a session starts, and guards before a shell command that you turn on: no deleting, freshness gate before a measured run, no heavy job under the timing lock, machine-role warning | [hooks/](hooks/README.md) |
| stale agents | `agents-stale.py DIR`: sub-agents that hang on a call nobody answers, or that have written nothing for half an hour | [bin/](bin) |

## Skills

| skill | use it when |
|---|---|
| `add-a-probe` | you want to see what a function does at run time: one typed ringtrace event per call (`event!` / `pj_record!` / `PJ_RECORD`), then `ringtrace-query.py` (filter, box, group by caller); never log lines |
| `perf-investigation` | something is slow: find the biggest measured term, account for 85 percent of a slow frame, keep live and replay apart |
| `measure-honestly` | any benchmark or "no difference" claim: quiet machine, freshness gate, noise from N runs of the unchanged program |
| `before-you-write-a-script` | a throw-away script around logs, pictures, traces, jobs, branches or requests is about to be written: which tool answers it already |
| `one-batch-per-train` | several agents want runs on the timing machine: hand over arms, one build, one cache, one batch |
| `shader-translation-oracle` | checking a translator against a reference interpreter: use the live path, prove the switch changed the program |
| `write-a-kernel-from-a-goal` | rewriting a GPU kernel: price first, goal not method, a plain kernel before any writer, three forms, a live twin at the end |
| `reverse-engineering-with-revfacts` | asking what a closed binary does: query the store, batch questions, store negatives |
| `multi-machine-farm` | work spans machines: roles, claims, timing guard, no analysis on the timing machine |
| `steer-a-running-program` | a setting of a program that already runs is to be changed, or an A/B inside one run: `ringctl`, each command answered with the frame it acts from |
| `agent-briefs` | writing a prompt for a sub-agent: goal, done-when, numbers, caps, never rm, report format |

`metalportkit setup` links them for each client it finds. For one project only: `agent/install.sh skills PROJECT/.claude/skills`.
Each skill has frontmatter with `name` and `description`; the description is what makes an agent load it, so it says
when to use it.

## The shared rules behind all three parts

1. Evidence before claims: every number carries its source (live, bench, replay, estimate) and n.
2. A run that cannot verify what it measures is void: the switch was effective, the scene was the intended one,
   the machine was quiet, the binary was fresh.
3. Never delete: move to a discard folder; a human empties it.
4. One owner per machine and per lock; claims before work.
5. Hypotheses are labelled H and never carry a fix on their own.
6. Everything generic: no project names in tools, skills or hooks; project specifics live in your own config.

## Quick start

```sh
metalportkit setup            # skills, server and hooks for each client it finds; asks before each change
metalportkit doctor           # links, server answering, hooks running, for each client
```

What it writes, where, and how to take it out: [docs/install.md](../docs/install.md#coding-agents). The tests: `python3 agent/mcp/tests/test_server.py`,
`python3 agent/hooks/tests/test_hooks.py`, `python3 tools/metalportkit/tests/test_setup.py`.

## License

MIT, see the repository's LICENSE.
