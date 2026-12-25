# Changelog

## Unreleased

### Fixed: one home for all runkit commands

- `runkit-heavy-wait` looked for the heavy lock in `~/.runkit` when `MPK_RUNKIT_HOME` was not set, while `runkit-heavy` and the rest use
  `~/.metalportkit/runkit`. It said "free" beside a running heavy job. The shell tools now ask `runkit_config.py`, the one place that decides.
  Until 1.0 `runkit-heavy`, `runkit start`, `runkit quiet` and `runkit-heavy-wait` also respect a lock that an older runkit holds in `~/.runkit`.
- `runkit-heavy-wait` no longer removes the lock file on macOS, and exits 4 when it cannot tell.
- Hook `refuse-heavy-while-timing.py`: looks for `batch-hold` in the same place, and in the old one.

### Changed: a waiting measured job has a limit

- runkit: a `measured` or `timing` job that waits closes the queue for at most `[jobs] drain_max_s` (120 s), then stands aside, as with
  `--drain-max 120`; before, it kept the queue closed until it had run. It still runs alone, and `drain_patience_s` still makes its turn
  sure, but it may start later. `--drain-max 0` or `drain_max_s = 0` is the old behaviour. Class `heavy` is as before.
- runkit queue report: a job that stands aside no longer counts as closing the queue, and as waiting only after `drain_patience_s`. A job that runs
  longer than its last runs is named (`LONGER THAN USUAL`).
- runkit `--drain-max`: a job no longer stands aside for one that was killed together with its supervisor.

### Added

- `runkit wait --report --host NAME` and `runkit jobs --report --host NAME` (repeatable): the queue report of several machines, this one
  included, through `runkit-ssh`. The wait also ends at a newly lost job and at a machine that did not answer 3 looks in a row (`--misses`).
- `runkit health` and `runkit run|start --health FILE`: log rules applied while a program runs (a number over its limit, a line that must come), its kernel counts against the last good run of the scene, lost disks; a red goes to the end line, a notification and exit 80. Every job's record has its numbers.
- `runkit-fresh-gate --artefacts`: every built file must be the version its source names; `--media`: a file on a disk that can go away.
- runkit: a declared reservation that is not used is given back after three minutes, `runkit jobs` says so before; `--force-need`.
- `runkit-compare runs A B --under-test NAME`: the conditions that differ, ms only with their clock, no verdict when they do not match.
- `runkit doctor --report` (ms without a clock), `--dumps` (large leftovers), RK009 (`check | tail; echo $?`); `runkit run --tail N` keeps the check's code.
- `runkit-critpath record`: xctrace record that takes its raw files away.
- `agent/bin/agents-stale.py`: sub-agents that stand still. MCP tools `is_run_healthy`, `can_runs_be_compared`, `find_traps`; `is_build_fresh` takes `artefacts` and `media`.
- runkit: two or more red runs that stayed within a declared need make the job known (`declared, N red runs measured`), so a kind that never passed is not a first run for ever. Killed, timed out, guard-stopped and very short runs do not count.
- `ringtrace-query.py --per EVENT`: with `--group`, counts and sums are divided by the records of EVENT in the window (per frame, say); `--hex F,F` prints integer fields in hex.
- dcap: static samplers are captured and replayed, and a bundle that cannot be faithful is refused; textures and samplers no longer share one id map; `--steady`, `--dump` per candidate, a thread depth for `--synthetic`; the captured program's id is recorded and a library of another one is refused.
- runkit: job files no longer hold secret values (environment, command lines, lock sidecars, build log, MCP answers); `jobs relaunch` takes them from the caller; new `runkit jobs scrub [--apply]` for the files already written.
- runkit: a `timing` or `measured` job records every process of the project's folders that is no child of a job (`beside: PID command`), so that it cannot pass as a run alone.
- runkit doctor --scripts: RK008, a wrapper (nice, env, nohup, timeout, lockf, runkit run) in front of `$*`/`$@` in an ssh command, where the remote shell lets everything after the first `;` run outside it.
- ringtrace: producers that start at the same moment on one stale object no longer both take it over: the claim is a compare-and-swap of the header state, the others wait and then share the winner's object. Two that create a fresh object together no longer fail on its size.
- `ringtrace-collect`: `--stale-secs` (an object left by a process that produced nothing is waited out and taken over),
  `--flush-ms` (a live reader sees data), and SIGTERM/SIGINT finish the file.
- `runkit-critpath stretches`: when few threads of a pool run, how much of that time is no core, a wake on its way, or no
  work given.
- dcap-replay: an end mark behind every commit and the kernel's GPU restarts over the run; a run that the GPU did not finish exits 4 with no
  report. Heap entries and root pointers that name nothing in the capture are refused, or read as zeros with `--zero-unmapped`.
- runkit: GPU restarts while a job ran, from the macOS kernel log: `gpu_restarts=N by=NAME` in the record, the end line and
  `runkit jobs`; a `measured`/`timing` job with any is VOID (exit 79), others get a warning.
- runkit: `--after-mark FILE:PREFIX` (run, start, heavy): the job waits, within `--wait-max`, until a line of FILE starts
  with PREFIX. `runkit jobs` says what it waits for, and it holds no other job back meanwhile.
- `runkit-critpath threads` with `--config`, `--split`, `--out`, `--frame-log`: per thread role and per frame, instructions,
  cycles, CPU ms, IPC and GHz from the kernel's counts, the cycles split into classes by Time Profiler (not `sample`, which
  stops the program and gave one class 9 to 43 points too much).
- `runkit-critpath profwin START END OUT`: the counts of a window of a run, from two copies of its live LLVM profile.

### Fixed

- runkit `--drain-max`: standing aside is not endless. After `[jobs] drain_patience_s` (1200 s) the job holds the queue until
  the running jobs end, says so in `runkit jobs`, and lets through only slot jobs that end before them.
- dcap: `unmapped.root_pointers` counted the root pointers that WERE found; it is gone from the manifest.
- runkit `--drain-max`: a job that stands aside now gets its turn for sure (every drain given up makes the next twice as
  long), and several jobs that run alone share one drain and run one after the other. It no longer closes the queue for a
  running job whose cap is longer than the limit when nothing shorter is known about it.
- `runkit-lock watchdog`: `lsof` has a time limit (`MPK_RUNKIT_LOCK_LSOF_S`, 10 s); on a timeout it says it could not
  tell who has the lock open and leaves it.
- `runkit doctor --scripts`: RK006 (`find /`) and RK007 (`lsof` with neither `-p` nor a time limit).

### Changed: Metal 4 only (macOS 26)

All GPU work that metalportkit submits goes through Metal 4. There is no Metal 3 path any more.

- `metalbits::metal` (breaking): `track` takes `&MTL4CommitOptions`, `gpu_time` and `gpu_ms` take the commit feedback,
  `RenderDedup` and `ComputeDedup` wrap MTL4 encoders. Buffer and bytes calls are gone from them (Metal 4 binds through
  argument tables); `ArgumentDedup` filters `setAddress` on a table.
- `framediff-metal` (breaking): `read_texture` and `record_texture` take an `MTL4CommandQueue`.
- `dcap.h`: captures Metal 4 submissions only (`dcap_before4` / `dcap_after4`). `dcap_before` / `dcap_after` still
  compile, capture nothing, print one line that says the dispatch is not captured and leave `failed.txt`. A capture that
  fails for any other reason prints the same kind of line.
- The `metalbits` tests, the `framediff-metal` sample, the `runkit-gpucap` test program and the dcap test program run on
  Metal 4. `runkit-gpucap` itself is unchanged.
- `tools/selftest.sh` fails when a source file creates a Metal 3 command queue.

### Which macOS

- macOS 26 and a GPU of the Metal 4 family: everything above.
- Older macOS, or a GPU without Metal 4: the pure crates and the other tools work as before. `metalbits::metal`,
  `framediff-metal` and dcap are not supported; the tests of the first two print `SKIPPED`.
