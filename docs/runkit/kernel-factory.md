# runkit-kernel: rewriting a GPU kernel

Seven stages. Each one is refused (exit 78) until the one before stands, and a file that changes later undoes the stages decided on it.

| stage | command | refused when |
|---|---|---|
| 1 price | `price H --from price.json` | under the floor (default 1 ms), another scene, not as played, other programs in the timed span, no run without it, no log |
| 2 record | `record H --set N --scene S --dir D --replay R.json` | today's form does not give the recorded output and the difference is not told (`--told`). The stage needs a real recording of the deciding scene and one of another; `--made-up` ones never count |
| 3 goal | `goal H --init`, then `goal H --by WHO` | a page tells a method, holds a constant of the original, a section is empty, a limit is above the noise without a reason |
| 4 plain | `plain H --open`, then `plain H --kernel F --by WHO --session S --result R...` | by the author of the pages, the writer left the room, a recording missing, over the Normal limits |
| 5 write | `write H --budget today.json...`, `--room N --idea T`, `--room N --form F --kernel K --session S` | the budget is not today's form on the recordings, two rooms with one idea, a path opened outside the room, a form neither handed in nor explained (`--no-form F --why T`) |
| 6 judge, itself first | `judge H --self --result R...`: today's program against itself, frame to frame (`frames` 2 or more, `kernel_sha` `today`) | no writer's room opens until it passes every form's limits on every recording; new goal pages or recordings ask for it again |
| 6 judge | `judge H --room N --form F --result R...` | the kernel changed after the hand-in, a second letter for the same file |
| 7 play | `play H --kernel normal=F --kernel fast=F --kernel high=F --verdict verdict.json` | not the judged files, not an in-run verdict with PASS, arms that do not differ in the level key, pictures unchecked, Fast or Normal not faster |

`status [H] [--json]` shows each kernel, its stage and the three forms with cost and picture; `next` says the one thing to do.
The MCP tool `kernel_status` is the same, read only.

## A chain of dispatches
Programs that hand data to each other are one entry under its own short id (`light-chain`): `price.json` names them in `members`, and
`programs_in_timed_span` holds exactly those. Recordings, plain kernel, budget and results are of the chain, under the same id.

## A price still being proven
`"leave_out": {"owed": "arms.tsv"}` names the arms file of the run that is still to be done. Stages 2 to 4 and the budget go on; no writer's room
opens until `price` is run again with the figures. A row that holds other work counts when `others_ms` gives each other program its own time.
Config `rooms` puts the rooms in another folder (`<rooms>/<name>`, the plain one `<rooms>/<program>-plain`). A report of a replayer that
reads no clock has `"mhz": null`, `clock_not_measured` and `today_us` (today's form timed in the same run): cost is then `us / today_us`.

`room_files` lists files copied into every room (bindings, the submit command, the rules).

## Quality forms
- **Normal**: within the Normal limits and cheaper than today's form. The default. It cannot be left out.
- **Fast**: within the Fast limits and at most `fast_max` (0.8) of Normal's cost. A kernel that failed as Normal and meets both stands as Fast.
- **High**: handed in as High, within the High limits, and better than Normal in the measure that `limits.json` names by at least `min_gain`.

## Files
Config (`--config`, or `[kernel] config`): [kernel-factory.example.json](../../tools/runkit/kernel-factory.example.json). Keys: `root` (one folder a
program, with `state.json`), `scene` (the one that decides), `floor_ms`, `names` (TSV: program, stage, full name), `prices` (TSV: program, ms,
scene), `level_key` (the setting the player switches the forms with), `writers`, `letters`, `fast_max`, `method_words`, `room_allow`.

Reports, written by the project's own timer, replayer and judge; `H` is the program's hash:

```json
{"format": "runkit.kernel-price", "program": "H", "name": "full name", "scene": "S", "ms": 3.0, "timed": "as-played",
 "programs_in_timed_span": ["H"], "log": "timer.log",
 "leave_out": {"frame_ms_with": 33.0, "frame_ms_without": 30.1, "log": "skip.log"}}
{"format": "runkit.kernel-replay", "program": "H", "set": "dusk", "equal": true}
{"format": "runkit.kernel-result", "program": "H", "set": "dusk", "kernel_sha": "sha256 of the kernel file, or today",
 "us": 812, "n": 10, "mhz": 1400, "spread_us": 9, "limiter": "arithmetic", "throughput_pct": 44, "measures": {"mean": 0.004}}
```

A `dcap-replay --json` report is taken for `record` as well, when its bundle holds `source.txt`. `limiter` and `throughput_pct` may be left
out with `"not_measured": "why"`. A result at a clock more than `clock_pct` (5) from the budget's is compared by cycles. `goal/limits.json`
is written by `goal --init`: `noise_frames`, the tiers `normal`, `fast`, `high` (each measure with `noise`, `limit`, and `why` when the limit
is above the noise) and `better` (`measure`, `less_is_better`, `min_gain`).

## What it cannot see
- It runs no kernel: it believes the numbers of a report, and only checks that the report is of this program, recording and file.
- The room check reads the paths named in the tool calls of the session record. A path built inside a script is not seen.
- `adopt H --from history.json` records a kernel closed before the tool, so that its bench-to-play ratio counts. It opens no gate.

## Bench to play
A closed entry keeps the share of the bench's promise that the running program reached: saved ms / ((1 - cost on the bench) x price). The
judge tells the next one what to expect; until one has closed, `bench_to_play` (0.65, measured once on one kernel) is used.
