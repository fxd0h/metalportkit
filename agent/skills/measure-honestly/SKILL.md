---
name: measure-honestly
description: Use before and after any benchmark, A/B comparison, speed claim or "no difference" claim. Covers a quiet machine, the freshness gate, noise measured from N runs of the unchanged program, and when one run per arm is enough. Built around the runkit tools.
---

# Measure honestly (runkit)

## Before any timing: is there less work?
`runkit-verdict work BEFORE AFTER` on two count files (or two folders, for a set of programs). The first line is the verdict; `--json` has the same
content. ACCEPT = less work, proven, and a run only checks that nothing broke. TIME-DECIDES names the kinds that rise and the timing to make. NOT-ENOUGH-DATA
prints the command for the missing input. POTENTIAL = the counts come from an experiment, not from a build.
NO-LESS-WORK = work only rises: the count does not support the change, only a timing can; never drop it for that. REJECT (exit 1) = the output differs. Write "less work, counted", never "faster".
Name what made AFTER (`--from 'build:...'` or `'experiment:...'`) and give the proof of equal output (`--compare` or `--equal`).

## Before a run
1. Quiet machine: no build, test or copy is running. Use `runkit-heavy-wait` before a measured run, and send builds
   through `runkit-heavy` so they wait for measured runs. `runkit-contention run -- CMD` says CLEAN or CONTENDED;
   a CONTENDED run is void, not "a bit noisy".
   A `--class timing` or `measured` job that waits lets others pass behind a long job, so it may start later; its turn is
   sure and it runs alone. `--drain-max 0` keeps the queue closed until it has run: only when the wait costs more than an idle machine.
2. Fresh gate: `runkit-fresh-gate --bin BINARY --cache DIR --env "..."` (exit 78 = refuse). The binary must contain
   every required fix, the cache must belong to the binary's key, and every environment variable must be a known,
   live switch. Never override the gate to "just see".
3. An A/B series: `runkit-experiment rehearse` first, every time the adapter, the program or the start script changed. One short run says what is missing in the
   whole chain (folder, log, samples, ready event, conditions, effects, what is not put back); `--from LOG` asks it of a run you already have.
   After a series that was stopped: `runkit-experiment left DIR`.
4. Write down the expected result and what each outcome decides, before running.

On a Mac that runs GPU jobs, keep the memory watcher running: `runkit memwatch start` (once per machine, with
`[memwatch] roots` set), and check it with `runkit memwatch status`. A guard around one command protects only that
command; the watcher also covers a job started by plain ssh. It stops only what is under its roots.

## Noise
- Run the unchanged program N times (N >= 3, more if it is cheap) and keep the spread. A difference smaller than
  that spread is not a result. `runkit-compare` and `runkit-speed-gate` apply this; use them, do not eyeball logs.
- A pass regresses only if it moves by more than an absolute floor in ms, a floor in percent, and the reference's
  own spread.
- One run per arm is enough when the gap is large against the spread. Repeat (n=3, interleaved) only when the gap is
  under about 3 percent. Interleave arms (A B A B) so slow drift hits both.

## After a run
- Validate the run: the switch was effective (a counter or log line shows the changed behaviour in the first
  seconds), the scene was the intended one, the process exited normally. A run that cannot show these proves
  nothing; do not report its numbers.
- Before you credit a mend, show the fault in the same scene without it. A fault that does not appear there proves nothing.
- A counter that never moved is "not measured". Show that the real program feeds it, not only the test.
- Report every number with: n, binary id, scene, machine, CONTENDED yes or no, and metric definition.
- Numbers come from tools, not from hand-read logs.

## Mistakes and the rule each left
- Mistake: a build started in the middle of a timing run. Rule: builds go through the heavy queue; the measured
  run waits on the lock first.
- Mistake: results taken with an old binary after a rebuild nobody noticed. Rule: the freshness gate runs before
  every measured run, not when someone remembers.
- Mistake: an environment variable that no longer did anything was "tested" for a day. Rule: the gate refuses
  unknown and dead variables; and the effect is checked in the run's first seconds.
- Mistake: a stale cache made the first minutes of a run slow and the arm look worse. Rule: the cache is keyed;
  a cache from another key is refused; a cold cache is warmed once, outside the timing.
- Mistake: "no difference" from one run each. Rule: noise first, then the claim; "within noise (spread X, n=N)"
  is the honest wording.
- Mistake: a hung job held a lock for hours. Rule: every heavy job has a wall-clock limit that kills the whole
  process group (`runkit-heavy --timeout`), and long jobs run under `runkit-guard`.
- Mistake: numbers quoted without where they came from. Rule: provenance with every number: live, bench,
  replay or estimate, and n.

- Mistake: a fast checker that found nothing replaced a slow one. Rule: first see it fail on planted faults, and find what the
  old one finds on a whole tree.

## With the MCP server
Record the machine beside each run (`runkit-machine record --out RUN/machine.tsv -- COMMAND`); when a result is odd, `runkit-machine report`
or the MCP tool `what_used_the_machine` says which other program used the GPU, the CPU or a disk meanwhile.

With the metalportkit MCP server attached, ask it first: `is_machine_quiet`, `is_build_fresh`, `check_switches`, then `run_job`
(`job_for: timing`) and `check_job`; judge with `did_output_change`, `did_speed_change` or `read_experiment`. The commands above are the same tools by hand.
