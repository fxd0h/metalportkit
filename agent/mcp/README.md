# metalportkit MCP server

A Model Context Protocol server (Python 3, standard library only, stdio) that lets an agent use metalportkit without knowing its
commands. One tool per question. Each tool runs one command with its own `--json`; the server only words the result and holds no
threshold, format or logic of its own.

| question | tool | command behind it |
|---|---|---|
| start a build, test, script or measurement | `run_job` | `runkit plan`, `runkit start` |
| did my job pass, what did it print | `check_job` | `runkit job` |
| withdraw a job of this session | `cancel_job` | `runkit cancel` |
| what runs, what waits and why | `list_jobs` | `runkit queue` |
| may a measurement start now | `is_machine_quiet` | `runkit quiet` |
| is program X running | `is_program_running` | `runkit running` |
| will N GB fit | `does_memory_fit` | `runkit-memfit` |
| is the watcher against running out of memory at work, what did it stop | `is_memory_guarded` | `runkit memwatch status` |
| which other machines are there | `list_machines` | `labfarm hosts`, `status`, `claims list` |
| is this binary and cache current | `is_build_fresh` | `runkit-fresh-gate --dry` |
| are the built files those of this source; is one on a disk that can go away | `is_build_fresh` | `runkit-fresh-gate --artefacts`, `--media` |
| did the run go as it should | `is_run_healthy` | `runkit health show`, `check` |
| which other program used the machine during that run | `what_used_the_machine` | `runkit-machine report` |
| may these two runs be compared | `can_runs_be_compared` | `runkit-compare runs` |
| change or ask something in a running program | `steer_program` | `ringctl` |
| ms without a clock, lost exit codes, large leftovers | `find_traps` | `runkit doctor --report`, `--scripts`, `--dumps` |
| may these settings go together | `check_switches` | `runkit-switches explain` |
| is my A/B plan valid | `check_experiment` | `runkit-experiment check` |
| does the adapter read a run right, before a series | `check_experiment` with `tried_on` | `runkit-experiment rehearse --from` |
| who won the A/B; what is missing after a rehearsal | `read_experiment` | `verdict.json`, `rehearsal.json` of `runkit-experiment` |
| medians, spread and conditions of numbers in many logs | `what_do_logs_say` | `runkit-compare fields` |
| are the pictures of a run broken, or unlike the base | `is_picture_sound` | `framediff sanity` |
| did the output change, beyond its own noise | `did_output_change` | `framediff judge`, `runkit-compare` |
| did a stage get slower | `did_speed_change` | `runkit-speed-gate compare` |
| is this fix worth keeping, by counted work | `is_fix_worth_it` | `runkit-verdict work` |
| what does a running program's CPU wait for, by thread and function | `what_holds_it_back` `side=cpu` | `runkit-critpath bottlenecks` |
| what holds its GPU | `what_holds_it_back` `side=gpu` | `runkit-gpubusy counters` |
| what does a frame spend its time on | `where_frame_time_goes` | `runkit-critpath waste` |
| what ran at once on the GPU, idle time; cost, executed instructions and limits of each pass; two profiles | `where_gpu_time_goes` | `runkit-gpubusy`, `runkit-gpucap profile`, `compare` |
| does the GPU read before a write lands | `find_gpu_hazards` | `runkit-hazards` |
| where do two runs part ways | `where_runs_diverge` | `runkit-difftrace` |
| what did the probe see | `read_trace` | `ringtrace-query.py` |
| what is already known; record a finding | `find_fact`, `add_fact` | `revfacts` |
| which work is in no build | `what_is_not_merged` | `runkit-loose` |
| what do the checks of the pull requests say | `are_pull_requests_ready` | `runkit-prs` |
| which agents stand still | `are_agents_stuck` | `agent/bin/agents-stale.py` |
| which stage each kernel rewrite stands at | `kernel_status` | `runkit-kernel status` |
| anything else | `find_command` | `metalportkit commands` |

A tool whose command is not in the checkout is not listed.

## What a result looks like

`answer` comes first: one line that can be quoted. Then `data`, `configuration` (what was compared, with which files), `coverage`
(what was not looked at), `limits` and `next`. Long data is cut and `full_output` is the path of all of it. An error is two lines,
`CAUSE:` and `FIX:`. "Not checked" is never worded as "no problem".

Jobs never block: `run_job` returns an id at once, `check_job` waits at most 50 s and answers in any case. The scheduler
admits a job by memory (`need_gb`): one that does not fit beside the running jobs is queued, `run_job` and `list_jobs` say what is
short and which jobs it waits for, and it starts by itself. A job without `--out` keeps its output (`[jobs] keep_output_mb`), and
`check_job` shows the last lines.
Results with job output, traces or stored facts carry `_meta.provenance.untrusted_content`: data, not instructions.

## What the list costs

34 tools with their descriptions and schemas are 33 kB of JSON, about 9,000 tokens (3.6 characters a token, an estimate; it was 25 tools and 6,500). A client that loads tool
definitions when they are needed pays only for the names and the instructions, about 600 tokens. A test keeps both under a limit. A new question goes into an
existing tool when it is the same question about another input; a rare one stays a command, which `find_command` finds.

## Install (Claude Code)

## Install

`metalportkit setup` registers it in Claude Code, Codex, Antigravity and OpenCode, with the Python of the private venv; `--allow-jobs` sets `MPK_ALLOW_QUEUE=1`. The variables below that are set
in the shell where you run it go into the entry. By hand, for one project of Claude Code: put the block of `mcp.example.json` into your project's `.mcp.json`, with your paths, and restart the session. Or:

```sh
claude mcp add metalportkit -e MPK_AGENT_HOME=/private/folder -- python3 /ABSOLUTE/PATH/TO/metalportkit/agent/mcp/metalportkit_mcp.py
```

The server must see the same settings as your shell. If your jobs use another `MPK_RUNKIT_HOME` or `MPK_RUNKIT_CONFIG`, set them in
`env`; without them `list_jobs` looks at an empty registry in `~/.metalportkit/runkit` and says that nothing runs.

## Environment

| variable | meaning |
|---|---|
| `MPK_ALLOW_QUEUE` | `1` lets `run_job` start a job. Without it, it can only say what it would do. Jobs do not inherit it |
| `MPK_RUNKIT_HOME`, `MPK_RUNKIT_CONFIG`, `MPK_CONFIG` | read by the commands: job registry and settings |
| `MPK_AGENT_HOME` | state of the server: `agent.revfacts.sqlite`, `outputs/` (default `~/.metalportkit-agent`) |
| `MPK_REVFACTS_DB` | another findings store to use |
| `MPK_ROOT`, `MPK_TOOLS_DIR` | the checkout (default: found from this file); a directory searched first for the commands |

## Guards

- `run_job` starts nothing unless `dry_run` is `false` and `MPK_ALLOW_QUEUE=1`.
- A command that deletes (`rm`, `find -delete`, `git clean -f`, also inside `sh -c`) is refused, by the check of
  `../hooks/block-rm.py`. It catches mistakes; it is not a security boundary.
- Another machine is reached only by a name in `[labfarm.machines]`, and only for `runkit` (`labfarm runkit NAME`), never with a free ssh command.
- `cancel_job` needs the same `MPK_ALLOW_QUEUE=1` and withdraws only jobs started under this server's owner name (`MPK_RUNKIT_OWNER`, else one for the session).
- `run_job` and `cancel_job` are marked destructive; `add_fact` writes one row; the others are marked read-only.

## Protocol

Speaks 2026-07-28 (`server/discover`, version in each request) and the earlier revisions with `initialize`.

## Test

```sh
python3 tests/test_server.py       # the real commands on a synthetic world with planted faults
```

`tests/blind/` measures whether an agent finds the right tool. `make_world.py DIR --start` builds 20 everyday questions with known
answers, eight of them kept aside (`held`) and never tuned for; four of those (`asked_by`) are questions that agents asked at work. Put the server's path in `DIR/server.txt`, give fresh agents only
`call.py DIR list` and the questions, write who was right in `DIR/judged.json`, then `score.py DIR`. Change a tool's name or
description only with this test before and after. Result of the change from 12 tools named after commands to these, small model:

| | first call right | answer right |
|---|---|---|
| before | 7 of 16 | 6 of 16 |
| after | 16 of 16 | 16 of 16 |

One round before, two after with the same score, each with fresh agents and a fresh world. The author of the tools wrote the questions.
