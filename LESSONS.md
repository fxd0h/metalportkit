# Lessons index

What porting work taught us, as tools and rules (generic; details in [docs/runkit/lessons.md](docs/runkit/lessons.md)).

| # | Lesson | Tool / doc | Test |
|---|--------|------------|------|
| 1 | Two builds must run with the same effective config; differences need a reason | `runkit-parity` ([section](docs/runkit/lessons.md#1-config-parity-between-two-builds-or-hosts-runkit-parity)) | `test_parity` |
| 2 | Runaway GPU buffers: trip before they never end; validate indirect arguments | `runkit-gpusane` (section 2) | `test_gpusane` |
| 3 | Host-to-guest calls must start below live guest frames | `runkit-stackcheck` (section 3) | `test_stack` |
| 4 | Record unresolved indirect targets for the next lift instead of dying | `runkit-liftgaps` (section 4) | `test_liftgaps` |
| 5 | Paired +/- deviations at window edges are not dropouts | `runkit-windows` (section 5) | `test_windows` |
| 6 | Capture on a scene event + N frames; live dump is truth over replay | `runkit-trigger` (section 6) | `test_trigger` |
| 7 | Black means every plane black; label what limits the frame rate | `runkit-verdict` (section 7) | `test_verdict` |
| 8 | Cache key = only cache-affecting inputs, each with evidence | `runkit-fingerprint` (section 8) | `test_fingerprint` |
| 9 | In-run A/B arms are read per segment, dropping flip-straddling windows, ABBA-paired | `runkit-ab-read` | `--selftest` |
| 10 | An A/B is void when the arms ran at different thermal pressure or clocks | `runkit-thermal` | `--selftest` |
| 11 | The frame is bound by a wait-for chain, not by the busiest thread | `runkit-critpath` | `--selftest` |
| 12 | A cleanup must never delete through a network mount | `runkit-remote-guard` | `--selftest` |
| 13 | Wait for a run on a pid or a done-file, never `while pgrep -f PATTERN` (it matches the waiting shell itself) | `runkit-waitfor` (section 13) | `--selftest` |
| 14 | A per-unit cost that grows while the work is flat is a drift; check the scheduling class of helpers | `runkit-cost-drift` (section 14) | `--selftest` |
| 15 | A translation-cache key over a workspace lockfile drops the workspace's own entries | `runkit-fingerprint lockkey` (section 15) | `test_lockkey` |
| 16 | Page-protection write tracking: unwatch order; kernel writes fail with EFAULT instead of faulting | doc (section 16) | n/a |
| 17 | An A/B switch read once (OnceLock) cannot be flipped in-run | doc (section 17) | n/a |
| 18 | Parallel agents share build state per base commit (same source path, sync INSIDE the lock) | `runkit-sharedbuild` (section 18) | `--selftest` |
| 24 | A wait that ended by a timeout has no waker; the trace names the thread that was on the core | `runkit-critpath` (section 24) | `--selftest` |
| 25 | A loop that waits for all N workers belongs to the last one, not to each in turn | `runkit-critpath` (section 25) | `--selftest` |
| 26 | A synthetic compute bench whose threads all write the same texels measures contention, not the shader | doc (section 26) | n/a |
| 27 | A gain too small to time is judged by counted work, kind by kind, never by the total | `runkit-verdict work` (section 27) | `test_work.py` |
| 28 | Time a small dispatch both overlapped and in series; the two can differ several times over | doc (section 28) | n/a |
| 29 | Threads against processes are compared behind one start gate that both sides see; an in-process barrier aligns threads only | doc (section 29) | n/a |
| 30 | A mutant control proves the mutant is what ran: best one binary, fault switched by an environment variable | doc (section 30) | n/a |
| 31 | A corpus test on one thread holds its slot and the queue: split it into parts inside one slot | doc (section 31) | n/a |
| 32 | A guard around one command does not protect the machine; one watcher does, however a job was started | `runkit memwatch` (section 32) | `selftest.sh` |
| 33 | An idle worker can be a worker without a core | `runkit-critpath stretches` (section 33) | `--selftest` |
| 34 | A start that dies now and then is explained by a value that goes with the bad runs, not by reading one log | `runkit-compare logs` (section 34) | `test_logs_*` |
| 35 | A comment must not void a cache built from sources, a changed string must | `runkit-fingerprint source` (section 35) | `test_source_key*` |
| 36 | A watcher without a core takes its own wait for a stall of the program: only watched time counts | `runkit health`, `runkit-lock`, `runkit-stall-watch`, the idle rule of jobs (section 36) | `test_guards.py` WatcherStoodStill |
| 37 | A fork's commits hide what it switched on; compare the defaults of the two trees | `runkit-switches forks` (section 37) | `test_forks` |
| 38 | A fast checker replaces a slow one when it finds the same planted faults and the same findings on a whole tree | doc (section 38) | n/a |
| 39 | A test on a counter must also show that the real program feeds it | doc (section 39) | n/a |
| 40 | A scene that does not show the fault proves nothing for the mend: measure the fault without it first | doc (section 40) | n/a |
| 41 | A file cache the system gives back at once is not memory in use: admission that counts it as taken makes jobs wait on a free machine | `runkit start` (section 41) | `test_sched.py plan` |
| 42 | A series whose every run fails for one fault of the adapter costs all its runs: rehearse one, and end the series at the second void | `runkit-experiment rehearse`, `stop_after_void` (section 42) | `test_experiment.py` Rehearse, Series |
| 43 | A second measurement can be the first one read again: equal to the last digit means one measurement | `runkit-gpucap profile --repeat` (section 43) | `test_repeats_are_sessions_and_equal_ones_are_one` |
| 44 | A comparison that compared nothing must not pass | `framediff sanity --base` (section 44) | `test_the_command_compares_by_name_and_says_when_it_did_not` |
| 45 | A guard that was never seen to refuse, or to let through, is not a guard | `runkit-experiment prove`, adapter key `proofs` (section 45) | `test_experiment.py` Proofs |

Run all tests: `python3 tools/runkit/test/test_lessons.py`. New lessons: append to the table and to the doc, with a test.
Sections 19 to 23 are below.

## 19. Nondeterministic scenes void A/B runs (18 Dec)
Scripted runs from the same save and the same key presses can land in different game states (here: two scene states ~10 ms GPU apart, plus a menu-like "no world" state that still shows 30+ fps). Timing the key press to an internal milestone did not fix it. Classify every run by a scene signature read from the log (e.g. acceleration-structure instance counts and bounds), keep only runs in the expected state, retry the arm otherwise. fps and GPU ms alone cannot tell world from menu.

## 20. One prebake stamp per cache (18 Dec)
A shader cache keyed by a single stamp is valid for one cache-affecting configuration at a time: a second prebake with another switch set overwrites the first, and the next run of the first set is refused. Prebake immediately before each cache-affecting arm, or key the cache directory by the stamp.

## 21. Compare GPU cost by trace union, not by per-command-buffer sums (18 Dec)
A logged "gpu_ms" that sums only the command buffers whose completion handlers report times differs between submission paths (Metal 3 vs Metal 4 feedback) and produced a false +10 ms regression. Compare paths with the GPU-busy union from a Metal System Trace, plus fps in the same scene state.

## 22. Builds and measured runs on one machine (18 Dec)
A build that starts seconds before a measured run is not refused by a start-time check and contaminates the whole measurement. Measured-run launchers wait until no compiler process has run for N seconds, and build tools refuse while a game process exists.

## 23. Clean-install gate before publishing (18 Dec)
Every path a launcher reads outside the repository must be created by the setup, shipped, or reported by a doctor check. Before a public release, install from the export alone in a fresh account and reach gameplay with the doctor all green. (A mod's data folder existed only on the developer's main machine.)
