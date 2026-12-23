# metalportkit MCP server

A small Model Context Protocol server (Python 3, standard library only, stdio) that lets an agent read the state of
the measurement tools instead of guessing it. Eleven tools, ten read-only (revfacts.add writes one row to its own
SQLite file) and one action that is a dry run unless you enable it.

| tool | what it does |
|---|---|
| `revfacts.query` | search the facts store: positive (F), hypothesis (H) and negative (N, "searched, not found") findings |
| `revfacts.add` | store one finding; an F fact needs a source |
| `framediff.summary` | compare two framediff run directories: differing, missing and new buffer ranges; optionally changed targets |
| `runkit.pending` | queued jobs whose result nobody has read: DONE, QUEUED/RUNNING, LOST (`runkit-pending check`) |
| `runkit.status` | heavy-job lock and batch hold, plus `queue_report`: jobs that hold a slot too long while others wait |
| `runkit.is_quiet` | one answer to "may I start a measured run": no heavy job, no batch hold, no timing lock, with the reasons |
| `runkit.gate` | `runkit-fresh-gate --dry`: OK, REFUSE or ERROR for given binaries, cache, environment |
| `runkit.queue_heavy` | queue a job behind measured runs with `runkit-heavy`. Dry run by default. Starting needs `dry_run=false` and `MPK_ALLOW_QUEUE=1` in the server's environment. Refuses `rm` and similar |
| `farm.machines` | `labfarm status` |
| `farm.claims` | `labfarm claims list` |
| `ringtrace.summary` | per-ring and per-id counts of a ringtrace file |

## Install (Claude Code)

```sh
claude mcp add metalportkit -- python3 /ABSOLUTE/PATH/TO/metalportkit/agent/mcp/metalportkit_mcp.py
```

or put the block from `mcp.example.json` into your project's `.mcp.json`. To allow queueing, add
`"env": {"MPK_ALLOW_QUEUE": "1"}` to it; leave it out and `runkit.queue_heavy` can only show what it would run.

## Environment

| variable | meaning |
|---|---|
| `MPK_ROOT` | the metalportkit checkout (default: found from this file) |
| `MPK_TOOLS_DIR` | a directory searched first for `runkit-*`, `labfarm`, `ringtrace-read.py` (the tests use it) |
| `MPK_AGENT_HOME` | state of the server: `agent.revfacts.sqlite`, `queue-logs/` (default `~/.metalportkit-agent`) |
| `MPK_ALLOW_QUEUE` | `1` lets `runkit.queue_heavy` start a job |
| `MPK_RUNKIT_HOME`, `MPK_LABFARM_HOME` | read by the tools themselves |

## Facts store

A `revfacts` store (`$MPK_AGENT_HOME/agent.revfacts.sqlite`, created with `revfacts init` on first use). `revfacts.add` calls
`revfacts add fact` (status F or H, `source` becomes the provenance call) or `revfacts add negative` (status N);
`revfacts.query` calls `revfacts q --json` and matches the text as one substring of statements and scopes. The server
has no schema of its own. Keep the file in a private place: it holds what you learned about a program you are porting,
and the server never sends it anywhere.

## Run comparison

`framediff.summary` takes two framediff run directories and calls `framediff ranges --json` (buffer range digests) and,
with `pictures: true`, `framediff compare --json` (target signatures; needs numpy).

## Test

```sh
python3 tests/test_server.py      # a fake workspace of stub tools; writes under mcp/scratch (git-ignored)
```
