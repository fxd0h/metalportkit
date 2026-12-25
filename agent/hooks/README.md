# Claude Code hooks for metalportkit work

Four `PreToolUse` hooks for the Bash tool. A hook is a script the harness runs before a tool call; it can allow
the call, block it (exit 2, message back to the model) or ask the user. They enforce, in the harness, rules that
prompts only suggest. Python 3 standard library only.

| script | does | on a hit |
|---|---|---|
| `block-rm.py` | stops `rm`, `rmdir`, `unlink`, `shred`, `find -delete`, `find -exec rm`, `git clean -f`, also behind `sudo`, `nice`, `env`, `xargs`, `sh -c` | block; suggests moving files to a discard folder |
| `fresh-gate-before-run.py` | for a command matching `run_pattern`, runs `runkit-fresh-gate --wrap -- COMMAND` first | block when the gate refuses, fails, or is missing |
| `refuse-heavy-while-timing.py` | a build, test or big copy while the timing lock or batch hold is held | block; suggests `runkit-heavy --` (commands that already use it pass) |
| `warn-machine-role.py` | a job of a class the target machine's role forbids (build or analysis on a timing machine, a timing job on a build machine) | ask the user, or block with `role_mode: "block"` |

## Install

1. Copy `hooks.example.json` to `~/.metalportkit-agent/hooks.json` (or set `MPK_HOOKS_CONFIG`) and edit it. Every key is
   optional; the defaults are in each script's docstring.
2. Merge `settings.example.json` into `~/.claude/settings.json` (all projects) or a project's `.claude/settings.json`,
   replacing `/ABSOLUTE/PATH/TO/metalportkit` with your checkout. Restart the session; `/hooks` lists them.
3. Check one by hand:
   ```sh
   echo '{"tool_name":"Bash","tool_input":{"command":"rm -rf build"}}' | python3 block-rm.py; echo "exit $?"   # exit 2
   ```

## Configuration keys

| key | used by | meaning |
|---|---|---|
| `discard_dir` | block-rm | folder named in the advice (default `~/discard`) |
| `run_pattern` | fresh-gate | regex for a measured run (default: `bench`, `run-bench`, `measured-run`) |
| `gate_cmd`, `gate_bins` | fresh-gate | gate command (default `runkit-fresh-gate --wrap --`) and `--bin` values to pass |
| `heavy_pattern` | timing | regex for heavy jobs, matched on the command word and its arguments |
| `timing_check_cmd` | timing | exit 0 = free. Set it to `runkit-timing status`: the default and the example file name `labfarm timing status`, which labfarm no longer has. With the value of the example every heavy command is blocked, without the key only the batch hold is seen; `$MPK_RUNKIT_HOME/batch-hold` is read too |
| `local_roles`, `hosts`, `classes`, `forbid`, `role_mode` | role | see the script's docstring; `hosts` maps a name used with `ssh`, `scp`, `rsync`, `labfarm run` to roles |

Environment `MPK_<KEY>` overrides a string key. A hook never breaks the session on input it does not understand
(non-Bash tool, bad JSON): it allows. These hooks catch mistakes; they are not a security boundary, because a shell
has many ways to delete or to run a job. Keep your permission rules as the real boundary.

## Test

```sh
python3 tests/test_hooks.py
```
