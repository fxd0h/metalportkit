# Hooks for metalportkit work

Six guards for shell commands, one for the briefs of sub-agents, and a notice at the start of a session, for Claude Code, Codex, Antigravity and OpenCode. A hook is a script the harness runs before a tool call; it can allow
the call, block it (exit 2, message back to the model) or ask the user. They enforce, in the harness, rules that
prompts only suggest. Python 3 standard library only.

| script | does | on a hit |
|---|---|---|
| `block-rm.py` | stops `rm`, `rmdir`, `unlink`, `shred`, `find -delete`, `find -exec rm`, `git clean -f`, also behind `sudo`, `nice`, `env`, `xargs`, `sh -c` | block; suggests moving files to a discard folder |
| `fresh-gate-before-run.py` | for a command matching `run_pattern`, runs `runkit-fresh-gate --wrap -- COMMAND` first | block when the gate refuses, fails, or is missing |
| `refuse-heavy-while-timing.py` | a build, test or big copy while the timing lock or batch hold is held | block; suggests `runkit-heavy --` (commands that already use it pass) |
| `refuse-waiting-loops.py` | a loop with `sleep` that waits by looking for a process name (`pgrep`, `ps` with `grep`) | block; names `runkit start --after-ok ID` and `runkit wait` |
| `refuse-wide-search.py` | `find` over `/`, a home, `/Users` or `/Volumes` as a whole (`-maxdepth 2` or less passes) | block; names your `search_roots` and `find_fact` |
| `refuse-untried-brief.py` | (Agent, Task) a brief of `brief_min_chars` (1500) or more without a line `Tried before:` | block; names `revfacts tried` |
| `warn-machine-role.py` | a job of a class the target machine's role forbids (build or analysis on a timing machine, a timing job on a build machine) | ask the user, or block with `role_mode: "block"` |

## Install

`metalportkit setup` puts one entry per event into each client; it calls `dispatch.py CLIENT EVENT`, which knows the client's format. **No guard is on until you configure it** in
`~/.metalportkit-agent/hooks.json` (or the file in `MPK_HOOKS_CONFIG`), so your other projects do not notice it:

| guard | on when hooks.json has |
|---|---|
| `block-rm.py` | `"block_deletes": true` (it refuses every delete, in every project) |
| `fresh-gate-before-run.py` | `run_pattern` |
| `refuse-heavy-while-timing.py` | `heavy_pattern` or `timing_check_cmd` |
| `warn-machine-role.py` | `local_roles` or `hosts` |
| `refuse-wide-search.py` | `"refuse_wide_search": true` (`search_roots`: the folders its refusal names) |

`hooks.example.json` has every key: take the ones you want, not the whole file. `dispatch.py --guards` says which are on; so does `metalportkit doctor`. A change of the file counts from the next command.

When a session starts, the notice says that metalportkit is here and which tools answer which question, or that its server is not connected in this directory, why, and how to mend it.

Codex and OpenCode cannot ask you from a hook. There the machine-role warning refuses the command and tells the agent to ask; `MPK_ASKED=1` in front of the command lets it pass.
Codex runs a new hook only after you trusted it: type `/hooks`.

By hand, for Claude Code: merge `settings.example.json` into `~/.claude/settings.json` or a project's `.claude/settings.json`, with your paths. A guard wired this way is on, with the defaults in its docstring.
Check one: `echo '{"tool_name":"Bash","tool_input":{"command":"rm -rf build"}}' | python3 block-rm.py; echo "exit $?"` prints exit 2.

## Configuration keys

| key | used by | meaning |
|---|---|---|
| `block_deletes` | dispatch | `true` turns `block-rm` on |
| `search_roots` | refuse-wide-search | folders the refusal names instead |
| `discard_dir` | block-rm | folder named in the advice (default `~/discard`) |
| `run_pattern` | fresh-gate | regex for a measured run (default: `bench`, `run-bench`, `measured-run`) |
| `gate_cmd`, `gate_bins` | fresh-gate | gate command (default `runkit-fresh-gate --wrap --`) and `--bin` values to pass |
| `heavy_pattern` | timing | regex for heavy jobs, matched on the command word and its arguments |
| `timing_check_cmd` | timing | exit 0 = free, default `runkit-timing status`. The batch hold of runkit's state directory is read too. Until 0.3.0 the default and the example named `labfarm timing status`, which labfarm no longer has: change it in a copied `hooks.json`, or every heavy command is blocked |
| `local_roles`, `hosts`, `classes`, `forbid`, `role_mode` | role | see the script's docstring; `hosts` maps a name used with `ssh`, `scp`, `rsync`, `labfarm run` to roles |

A settings file that is there and cannot be read refuses every shell command and names the file: which guards you wanted is then not known. `MPK_ASKED=1` in front of a command lets that one pass, to mend it.

Environment `MPK_<KEY>` overrides a string key. A hook never breaks the session on input it does not understand
(non-Bash tool, bad JSON): it allows. These hooks catch mistakes; they are not a security boundary, because a shell
has many ways to delete or to run a job. Keep your permission rules as the real boundary.

## Test

```sh
python3 tests/test_hooks.py                                   # the guards
python3 ../../tools/metalportkit/tests/test_setup.py          # the dispatcher and the four clients
```
