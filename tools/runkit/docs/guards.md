# Guards: what a run must not hide

Each of these cost somebody hours once, because the sign was there and nobody read it. Now a command reads it.
`test/test_guards.py` puts every one of these failures in, sees it red, and runs the clean case beside it.

## A run says by itself that it is not healthy

```sh
runkit run --health app.health.tsv --log RUN/app.log --run-dir RUN --scene harbour --cond cap=60 -- ./app      # it starts the program
runkit health watch --pid N --dir RUN --config app.health.tsv --log RUN/app.log --scene harbour --cond cap=60   # the program runs already
runkit health check --log RUN/app.log --config app.health.tsv                                                    # an old log
runkit health show RUN                                                                                          # the verdict again
```

The config is a TSV (columns are separated by tabs; `runkit health -h` has the grammar):

```
# runkit.health 1
rule	misaligned	red	max	100	emulated ([\d,]+) accesses a second	each one is a trap into the kernel
rule	plugin	red	must	60	plugin ABI \d+ loaded	the feature is on	PLUGIN=1
limit	sys_share_pct	20	30	5	kernel time does no work of ours
cond	people	matters	people in view: (\d+)
cond	*_DIR	note	-
metric	gpu_ms	ms	gpu_ms=([\d.]+)
```

- A broken `red` rule is printed the moment its line appears, sent as a notification (`[health] notify_cmd`, empty = none), repeated in the
  end line, and becomes exit code 80 when the program itself returned 0. A program that failed keeps its own code.
- `must` is a line that has to come: a feature that did not load says nothing by itself.
- The numbers come from the kernel's counts of the process tree (macOS, no root): user and system cores, system share, thread switches, faults,
  BSD and Mach calls, messages, footprint. Clocks and watts come from a `powermetrics` text (`--power FILE`). Every job of `runkit run` and
  `start` has them in its record (`numbers`), also without `--health`.
- With `--scene` they are compared with the last good run of the scene on the same machine, and with the median of the last ten, so
  that small steps up do not move the measure. Runs whose `matters` conditions differ are not compared, and the end line says so.
- `VOID` (exit 81): it could not judge (no log, no value for a number that has a limit). It never reads as good.

Limits: `--from-mark RE` keeps the start-up out of the numbers. The kernel stops a count at 2^31-1; such a number is left out with a warning.

## The files of a build are those of its source

```sh
runkit-fresh-gate --artefacts build.artefacts.tsv --tree SRC --set out=BUILD              # after the build
runkit-fresh-gate --artefacts build.artefacts.tsv --tree SRC --set out=BUILD --commit C   # again before a launch
```
```
plugin	{out}/plugin.dylib	cmd:{out}/print-abi {path}	src:plugin/abi.h:^#define PLUGIN_ABI (\d+)	the host refuses another ABI
host	{out}/app	text:commit=([0-9a-f]{7})	{commit7}	a binary of another commit
```

Each row: name, file, how its version is read, what the source says it must be, what goes wrong otherwise. A difference, a missing file,
an empty list and a source with changed files are refused (exit 78).

## The output is the one this run made, and a copy stands on its own

```sh
touch run.start; ./run.sh
runkit-fresh-gate --made out/result.tsv --since run.start                 # before anyone reads or hashes the result
runkit-fresh-gate --inside new-copy --not-from old-copy --inside-skip '*.log'   # before the copy is used
```

An installation folder was copied to make a new one. A one-line pointer file in the copy still held the absolute path of the old one, so the
run wrote its outputs there and ended with exit code 0. A stale file of the expected name lay in the new folder, was judged, and gave a wrong
verdict. `--artefacts` does not see this: it reads what a file says.

- `--made` wants the file there, not empty and not older than `--since` (epoch seconds, or a stamp file written at the start). Without
  `--since` it refuses. It reads the modification time, not who wrote the file.
- `--inside` wants no symbolic link into the old folder and no small text file that holds its absolute path as written (`~`, `$HOME` and
  URL escapes are not expanded). Links are not followed. Files over `--inside-max` (65536 bytes) and binary files are not read.

## Reservations that are not used

A reservation is what other jobs wait behind. A complete run records its memory curve, and a job books what the highest recorded run still took
from this age on, plus the margin: after its peak the rest is free. Without a curve a measured kind keeps its peak; a declared, forced or guessed
figure is given back after `[sched] give_back_s` (180) with a flat peak, down to 25 % above it. `runkit jobs` says `gave back n MB of the m MB`.

Two jobs whose peaks come at different times run together. A job starts only when an order exists in which all can end at their known peaks, the
others standing still. When peaks meet all the same the youngest get SIGSTOP and go on when an older one has ended (`held still while the peaks
of older jobs pass`); a stop of all but one that does nothing for `hold_idle_s` ends, for it may wait for a lock of the stopped one. When standing still does
not help, because a job takes more than any run before it, one job is ended, after five looks in a row that say so.

**Ended to make room.** The job ends with 77 (`no-room`) and its reason. It is not started again: a command can push, send, delete or migrate, and
runkit does not know. Who does know says `--again` for the job, or `[jobs] again = ["KIND", "class:CLASS"]` (`KIND` may have `*`) for all of a kind or
class. Such a job is ended before one without it, is queued once more under its own id and starts from its beginning; the second time it ends with 77.
One job ends at a time: each supervisor decides under a lock, and waits until the memory of the last one has come back.

**Never held still.** `--no-hold` is for a program that must not be stopped in the middle: a window, a watchdog, a peer on the network, a lease.
`timing` and `measured` jobs, `runkit-experiment`, a script that runs it, and the jobs an experiment starts are never held still either. None of them is
ended to make room unless it said `--again`. `runkit jobs` says `never held still (why)` and `may run again`. `--no-yield` is another question: it does
not stand aside for a program of the person at the machine, and it may be held still. When the supervisor of a held job dies the job goes on.

The memory guard watches all the time and goes before all this: under its floors it ends any job, also one with `--no-hold`.

A kind that never ran and has no `--need-mb` gets a guess, a quarter of the memory. The first line of `runkit start` says so (`reserves n MB, a guess:
name it with --need-mb N`), nothing large starts beside it in its first minute, and when another job waits the guess goes back after `[sched] give_back_guess_s` (45) and not after 180 s.

## Two runs that cannot be compared

`runkit-compare runs A B --under-test SWITCH` prints every condition that differs. When one that matters is not under test, or was not recorded,
it prints the numbers without a percentage and exits 78. A condition nobody described matters; `cond NAME note` takes it out.

## Milliseconds without their clock

26 ms at 1593 MHz is more work than 30 ms at 950 MHz. `runkit-compare runs` prints ms only with the clock, adds the cycles, and gives no
verdict without a clock. `runkit doctor --report FILE...` finds lines of a report that give ms of GPU, CPU or frame work with no clock on
the line or in the head of the table; `--mark` prints the text with these lines marked. `runkit-report: ok` on a line leaves it out.

## A disk that goes away

`runkit-fresh-gate --media PATH` and `runkit health media PATH` warn about a program or cache on an external or network disk
(`--media-refuse` refuses; a volume that is not mounted always is). When a job from such a disk dies, the kernel log of its run is
read, and the reason says `media lost, no crash` with the line. The wording of these lines is not documented by Apple: when nothing matches, the
job counts as dead by itself.

## Files that tools leave behind

`runkit-critpath record OUT.trace --template T --attach PID --time-limit 10s` is `xctrace record` in a temp folder of its own, which goes at the
end; raw files that appeared in the user's temp folder meanwhile go only when no other recording runs and nobody has them open.
`runkit doctor --dumps` lists the known places with sizes (`[dumps] places = ["name=glob"]`, `limit_gb`) and deletes nothing.

## The exit code of a pipe

`check | tail; echo $?` prints the code of `tail`. `runkit run --tail N -- check` prints the last lines and `RUN rc=N`, and returns the check's
own code. `runkit doctor --scripts` finds the pipe (RK009).

## Agents that stand still

`agent/bin/agents-stale.py DIR` reads transcripts of sub-agents and names those with a call open for too long, or with nothing written.
