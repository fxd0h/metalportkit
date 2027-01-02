# runkit

Benchmark hygiene for a shared machine: small shell and Python tools that keep measurement runs honest. They came out of repeated mistakes while benchmarking a large
program on one shared machine: a build started in the middle of a timing run, a hung job holding a lock, a result
taken with an old binary, an environment variable that no longer did anything, a "no difference" that was just noise.
Each tool is one script, driven by a config file or environment variables, with no paths of its own.

Bash 3.2 and Python >= 3.9 (TOML: `tomllib` on 3.11+, `tomli` if installed, else the shared subset parser, which names the file and the construct when it cannot read one). Tested on
macOS, and once on Linux x86_64 (12 Dec 2026). CI runs the suite on both; on Linux without the parts that need a Mac (`realmem`, `attacks`, `build`, `memwatch`).

| tool | what it does |
|---|---|
| `runkit` | Job handling that cannot silently fail: `start` (returns once the job runs or is queued behind a live waiter), `wait` (the only way to wait), `jobs` (queued / running / lost / finished), `doctor --scripts` (finds `pgrep -f` waits). See "Jobs: start, wait, status". |
| `runkit health` | Is a run healthy, said while it runs and at its end: log rules (a number over its limit, a line that must come), kernel share, thread switches and system calls against the last good run of the scene, disks that went away. Also `runkit run --health FILE`. See [guards](docs/guards.md). |
| `runkit-heavy` | Run a heavy job (build, test, big copy) after any measured run has finished: exclusive by default, or in `--slots N` parallel slots of a class; wall cap by class, idle watchdog, every run registered as a job; kills the whole process group. `--drain-max S` bounds how long a waiting job that runs alone may close the queue (measured and timing: 120 s unless you say otherwise). Its turn is sure (each drain given up doubles the next), and such jobs share one drain. `--after-mark FILE:PREFIX` starts a job only when a line of FILE starts with PREFIX; `runkit jobs` says what it waits for, and it holds nobody back. |
| `runkit-timing` | The timing lock of a machine: `hold` it for a measured run, `job` waits behind it and registers its process group, `pause`/`resume`/`guard` stop and continue registered jobs and compilers by process group while it is held, with an events log. |
| `runkit-guard` | Run a command and stop it when it hangs (no CPU for `--idle-s`), runs too long (`--max-s`) or the machine runs short of memory (`--min-free`, `--swap-grow-mb`, `--wired-guard`). |
| `runkit-lock`, `runkit-ssh` | Locks that a stuck job cannot hold, waits with a deadline, ssh that cannot hang. See [below](#locks-that-cannot-be-held-by-a-stuck-job-runkit-lock-runkit-ssh). |
| `runkit-hazards` | From a program's event trace, per GPU resource: writes while in flight, reads before an ordered write, stale reads, use while not resident. What the trace does not hold is NOT CHECKABLE, never zero. See [hazards](docs/hazards.md). |
| `runkit-budget-gate` | Is every scene inside a frame-time budget: PASS, FAIL or VOID per scene. |
| `runkit-sharedbuild` | Several agents build from one base commit with shared build state: the sources are synced inside the lock, so only what differs is rebuilt. macOS (`lockf`). `--selftest`. |
| `runkit-heavy-wait` | Block until no heavy job holds the lock. Call it before a measured run. |
| `runkit-fresh-gate` | Refuse to run when the binary lacks a required fix, a built file is not what its source says (`--artefacts`), an output is older than the run (`--made`), a copied folder points at its original (`--inside`), the cache belongs to another key, or an environment variable is unknown or dead. Exit 78. |
| `runkit-parity` | Compare the effective-config line of two builds; allowlist with reasons; logged waiver. See [lessons](../../docs/runkit/lessons.md). |
| `runkit-gpusane` | Runaway command-buffer list and indirect-dispatch argument sanity. See [lessons](../../docs/runkit/lessons.md). |
| `runkit-stackcheck` | Check that host-to-guest calls start below live guest frames. See [lessons](../../docs/runkit/lessons.md). |
| `runkit-liftgaps` | Merge unresolved indirect targets into a relift list. See [lessons](../../docs/runkit/lessons.md). |
| `runkit-windows` | Label per-window counter deviations OK/PAIRED/START/REAL. See [lessons](../../docs/runkit/lessons.md). |
| `runkit-trigger` | Capture frame = scene event + N, per log. See [lessons](../../docs/runkit/lessons.md). |
| `runkit-verdict` | `work BEFORE AFTER`: what a fix is worth from counted work, before any timing (two files, or two folders for a set). Black check over all planes; frame limiter label. See [lessons](../../docs/runkit/lessons.md). |
| `runkit-fingerprint` | Cache key over cache-affecting inputs only (also `lockkey LOCKFILE`: external crates only), each with evidence. `source PATH...`: a key over source files that a changed comment or blank line does not move. See [lessons](../../docs/runkit/lessons.md). |
| `runkit-passtimes` | Render pass time by program, from the rows a pass timer logs (whole-pass times and the pipelines drawn in each; patterns configurable): time of passes a program has to itself, and time it shares with others, never divided. `compare --a LOG... --b LOG...`: two builds or programs side by side with counts and spread. `table LOG`: a timer's own tables (rows, pairs, chains). Both refuse (exit 4) a log whose account does not close: lost rows, or a rest over 3 %. `--selftest`. |
| `runkit-ab-read` | Read an in-run A/B: a flips TSV (epoch, key, value) plus a log of periodic metric lines (configurable regex); per-segment and per-arm n/mean/median, windows that straddle a flip (plus settle seconds) dropped, ABBA pairing, and whether the two arms are told from noise. `--selftest`. |
| `runkit-thermal` | `wait` until macOS thermal pressure is Nominal (timeout), `snap` pressure + cluster frequencies + CPU/GPU power into a TSV per run, `compare` two arms and say THERMAL-CONFOUNDED when pressure, the P-cluster or the S-cluster (Super) frequency differ beyond a threshold (`p_mhz` and `s_mhz` are two columns). Needs passwordless `sudo powermetrics`. `--selftest`. |
| `runkit-critpath` | From an xctrace System Trace, why a thread's frame takes as long as it does. Default: the wait-for chain of a named thread per frame window, recursively (who wakes it, ms per frame each link waits or runs; timeouts, interrupts and wait-for-all loops are not charged to the wrong thread). `waste`: an exact partition of a root thread's wall time (code classes from a config file, wake latency, preemption, sleeps, unassigned), with wait sites, locks, clusters and cores, functions and CPU counters. `export`: the tables it reads. `options`: recording options for one CPU Counters mode. `bottlenecks PID|NAME`: why its cycles go, live: processing (data misses against chains of results), bottlenecks and delivery modes attached to the one process, all recorded before the first export, by core type, binary, thread and function (text and JSON; `bottlenecks -h`). `threads`: instructions, cycles, IPC, GHz and W per thread without a trace. Config: [example](../../docs/runkit/critpath-waste.example.toml). `--selftest`. `wakes DIR` counts who wakes whom per frame, and how many wakes ran under 20 us. `threads`: per thread from the kernel's counts, with `--config`, `--split` and `--out` per thread role and per frame, the cycles split into classes by Time Profiler. Never split with macOS `sample`: it stops the program at each look, and on a test program with a known answer it gave one class 9 to 43 points too much. `game PID SECONDS OUT.trace`: Apple's Game Performance template on a running program, and the size of the trace (121 MB for 5 s attached to a sleeping process, M5, Xcode's xctrace 27.3). `record` takes any template. A fixed GPU performance state (the Xcode device condition) from the command line: searched, not found in `xctrace` 27.3 (`help record`, `--show-recording-options` of Game Performance) and in `devicectl device`; set it by hand where it is needed. `profwin`: the counts of a window of a run, from two copies of its live LLVM profile (`%c` in `LLVM_PROFILE_FILE`, built with `-fprofile-update=atomic`; plain counters lose counts between threads). `stretches`: when few threads of a pool run, and why not more (no core, waking, no work). |
| `runkit-remote-guard` | Refuse to delete on a path that resolves (symlinks followed) onto an smbfs/nfs/afpfs/... mount unless `--allow-remote`; use as a prefix (`runkit-remote-guard -- rm -r DIR`) or a first line of a cleanup script. Exit 77. `--selftest`. |
| `runkit-waitfor` | Wait for a run on `--pid N` or `--file PATH [--done-regex RE] [--fail-regex RE ...]` with `--timeout`, never on a process-name pattern (exit 0 done, 3 failed with the line, 4 timeout). `--selftest`. |
| `runkit-cost-drift` | Per-window ms per unit from a log (two regexes) or TSV (columns): DRIFT when the cost grows while the work is flat, with slope. `--selftest`. |
| `runkit-cache` | One canonical cache directory per key, with a registry. Used by the gate. |
| `runkit-pending` | A registry of queued jobs whose results nobody has read yet, and a checker: DONE, QUEUED/RUNNING or LOST. |
| `runkit-stall-watch` | Terminate a job whose output directory has had no file change for N seconds. |
| `runkit-machine` | What the machine does during a run and which program does it: `record` GPU, CPU, power, clocks, fans, disks and memory beside a command or a pid, `report` a stretch of it (mean, median, p95, worst, and who else used GPU, CPU and disks), `sample` now. No `sudo`, under 0.1 % of one core. In Rust: `cargo build --release -p runkit-tools`; see the [crate](../../crates/runkit-tools/README.md). |
| `runkit-contention` | Sample the machine while a command runs and say CLEAN or CONTENDED, naming the neighbour. |
| `runkit-switches` | The switch registry (`runkit.switches 2`: off values, cache class, live flag, effect counters, depends, conflicts, overrides, consequences, forbidden combinations) and its checks (`lint`, `arm`, `gate`, `paths`); the version-1 ledger with conflict rules (`check`); a scan of the source for names used but not listed, or listed but never read (`inventory`). |
| `runkit-app` | Is the application running (`running`: by process name and pid file, never by command-line text, so a waiter whose command line holds the run command is not the application), and `lock -- COMMAND`: one application at a time, first come first served, never beside a copy started outside the lock, optional quiet-machine wait. The quiet wait (also the one of `runkit-experiment`, which keeps it in `run.json`) reports the power source, the mode that is set (`mode=`, `pmset`), the one macOS applies (`applied=`, the notify states `com.apple.system.highpowermode` and `lowpowermode` of powerd, which Apple documents for no program) and the processes stuck exiting (state `?E`) on a `MACHINE` line, with `WARN` when set and applied differ or the applied one cannot be read; it reports them and refuses nothing. A state that nobody publishes reads 0, so `automatic` from two zeros cannot be told from that. The same check is used by the experiment lock and runner, `runkit-heavy` (`busy_exe`) and `runkit-timing` (`busy_exe`). |
| `runkit-experiment` | An A/B experiment from an arms table: one lock, disk budget, quiet-machine gate, static switch check, in-run A/B through a live control channel (or ABAB across runs), world-ready anchor, effect counters, scene fingerprint and label, a decision inside one label only that names the least difference the series can see, an evidence bundle per run and `verdict.json` with provenance on every number. `rehearse`: one short run, or a finished log, through the whole adapter, and what is missing. `left DIR`: what a stopped series left behind. `stop DIR`: ends it by the launcher's own way and puts the `put_back` files back. |
| `runkit-compare` | Compare N >= 2 runs of the unchanged program and one of the changed one; only differences larger than the run-to-run noise count. `runs A B` compares two runs with their conditions and refuses a verdict when one that is not under test differs ([guards](docs/guards.md)). `logs A B`: the lines only one log has and the values that differ; `fields`: medians, spread and conditions of named numbers over many logs, by group. `logs --runs`: what goes with the bad runs ([lessons](../../docs/runkit/lessons.md), 34). |
| `runkit-difftrace` | Align two semantic event traces (two builds or hosts of one program, or the same build twice) per thread and category, ids matched by definition, and name the first divergence; per-frame and per-event count deltas. Rules add phases (anchor events: frames count from the anchor, so runs that load at different paces line up), per-frame alignment with a frame slack, counts compared as rates with a tolerance (per bucket or per phase, per key, and for objects made by counted events), and normalised values (fence values as steps). `--phase P` names only one phase's divergences. `--selftest`. |
| `runkit-kernel` | Rewriting a GPU kernel from a goal, in seven stages with gates: price, recordings, goal pages, a plain kernel by another hand, writers in closed rooms, judge (Fast / Normal / High), live twin. A stage is refused without the proof of the one before. [Docs](../../docs/runkit/kernel-factory.md). |
| `runkit-gpucap` | Metal GPU frame capture of a running program with no Xcode UI: waits for frame N in its log, captures the next presented frame (gpucapture), then lists every command buffer / encoder / draw / dispatch with pipeline names (passes.tsv, calls.tsv) and fetches depth, G-buffer and final targets to PNG (gpudebug). `profile TRACE --out DIR` writes the per-shader figures (cost %, instructions, registers, spilled bytes) to shaders.tsv, collecting a profile when the trace has none (that replays the capture on the GPU). Test: `test/test_gpucap.sh` (small Metal fixture). `profile`: executed instructions, time, limits and every hardware counter for each encoder, by replaying the capture with gpudebug, refused when the replay does not draw the program's picture (`--live`). `compare`: two profiles. |
| `runkit orphans` | Waiting loops nothing will end: shells asleep in a loop on a file (`-c` text or script), older than `--older-than` minutes (30), whose file has not changed for that long or is not there: pid, age, file, the first words of the command. It names them and never ends one; a loop whose file cannot be told is listed `NOT CHECKED`. Exit 0 none, 1 some, 2 could not check. |
| `runkit cancel` | Withdraw your own queued or running jobs: the supervisor ends the whole process tree, gives the reservation back and writes who and why into the record. A job is yours by its owner (`runkit start --owner`, `MPK_RUNKIT_OWNER`), else by the repository it was started from; from anywhere else, a job without an owner's name is yours when you name that folder (`--from`) or the name it was given (`--name`). Another's is refused (78). `runkit jobs` says when jobs that run alone keep three or more others waiting for two minutes: whose, how long, and the choice. |
| `runkit outside` | Runs a program of somebody else in a new empty folder outside every repository; refuses arguments that are paths in a repository or hold a private word (`[outside] words`), and leaves secrets out of its environment. No sandbox. |
| `runkit-hush` | Holds the busy processes of a session of your own while a run is measured, and lets them go on afterwards (`runkit-hush -h`). |
| `runkit-gpubusy` | From an Instruments recording (Metal System Trace): what ran at once on the GPU, how long nothing ran and between what, the longest intervals with their names, and what ran alone (a chain in which each waits for the one before). |
| `runkit-gpubusy counters` | Live, from Apple's GPU counters over a running program: which unit is busiest in which share of its active time, how long the shader cores stand nearly empty, and both for each labelled step (`counters -h`). Records with `templates/gpu-counters.tracetemplate` (a Metal System Trace with the counter set chosen in Instruments' window). |
| `runkit-loose` | Finished work that is in no build: branches whose changes no build branch has (by patch identity, so a cherry-picked commit counts as in), with age, and worktrees with changes nobody committed. With `[loose] repo = "...", into = "..."` it runs by itself once a day and at builds, and `runkit jobs` shows the result. |
| `runkit-prs` | Pull requests and what their checks really say: a job that failed apart from one that never got a machine, warnings behind a green check, merged branches that are still there. `again`: only the jobs without a machine. `merge --tested SHA`: only that commit, only green, and its branch goes. |
| `runkit-speed-gate` | Compare per-pass timings of a candidate against a reference; a pass regresses only if it moves past a floor in ms, a floor in percent and the reference's own spread, and is told from noise. Too few or too noisy repeats: `CANNOT TELL`, exit 3. |
| `runkit memwatch` | One watcher per machine (macOS), for jobs nobody started through a guard: wired and available memory every 250 ms against the `[memguard]` floors; at the floor it stops the biggest process that is yours (executable or working directory under `[memwatch] roots`; no roots: alerts only), SIGTERM then SIGKILL, and logs floor-to-stop time. Never any other process: it names it in an alert. Above the floor, a high mark publishes `level: high` in `$MPK_RUNKIT_HOME/memwatch/state.json`, and while it does new runkit jobs wait. `start`, `stop`, `status [--json]`; `runkit doctor` warns when wired-heavy work has no watcher. |
| `runkit-memfit` | Pre-flight for a job that will wire memory (GPU no-copy buffers, residency sets): does N MB more fit under the system's and the GPU's limits with a safety floor? Exit 75 when not. `runkit-guard --wired-guard` is the runtime half: samples wired/available memory every 250 ms and stops the job (exit 76) before the kernel watchdog panics the machine. Why: wired memory cannot be paged out, swap and compressor do not help (a 24 GB Mac panicked at 22.5 GB wired with 900 free pages). Settings `MPK_RUNKIT_MEMGUARD_*`, see `lib/runkit_mem.py`. |

GPU restarts (macOS): one GPU fault restarts the GPU for every process. When a job ends, `runkit` reads the kernel log over the job's time and records `gpu_restarts=N by=NAME` (`not known` where the log cannot be read, never 0). A job that used the GPU, and any `measured` or `timing` one, is VOID then (exit 79; `[jobs] gpu_void = false` turns that off), any other gets a warning; `runkit jobs` lists the jobs of the last 6 hours that saw one. About 1.5 s a job; `[jobs] gpu_log = false` or `MPK_RUNKIT_GPULOG=0` turns it off.

## How the tools fit around a measured run

![The runkit tools before, during and after a measured run, and the heavy-job queue that shares one lock](../../docs/runkit/overview.svg)

*Before a run: wait for the lock and check freshness. During: sample contention and watch for stalls. After: track the result and compare against noise.*

Heavy jobs go through `runkit-heavy`, which waits for any measured run to finish, takes one lock so jobs run one at
a time, and kills the whole process group on timeout. `runkit-heavy-wait` is the other half: the measured run calls it
first, so a build that was already queued cannot overlap the timing.

## Setup

```sh
export PATH="$PWD/bin:$PATH"
cp runkit.toml.example my-runkit.toml && export MPK_RUNKIT_CONFIG=$PWD/my-runkit.toml   # edit; or use MPK_RUNKIT_<SECTION>_<KEY> variables
test/selftest.sh                       # about a minute on a quiet machine; writes under scratch/ in this directory
```

State (locks, registries, logs) lives in `$MPK_RUNKIT_HOME`, default `~/.metalportkit/runkit` (`~/.runkit` when only that older one exists). Settings come
from the file named by `$MPK_RUNKIT_CONFIG` (tables `[heavy]`, `[jobs]`, ...), else from the `[runkit.*]` tables of `metalportkit.toml`: `$MPK_CONFIG`,
`./metalportkit.toml` or `~/.metalportkit/metalportkit.toml`. `runkit.toml` in the current folder or in the state folder is still read, with a warning. An
environment variable always wins over the file. Where this page says `runkit.toml`, it means the file of `$MPK_RUNKIT_CONFIG`. Every tool prints its own usage with `-h`.

## The pieces, with the reasoning

### runkit-heavy

```sh
runkit-heavy --timeout 1800 -- cargo test --release
```

Order of events: optional pre-hook; wait while `busy_pattern` matches a process or `hold_file` names a live pid;
take an exclusive `lockf`/`flock` lock; run the command in a new process group under a timeout. On expiry the group
gets TERM, and KILL five seconds later, the lock is released, and the exit code is 124. Killing only the wrapper
is not enough: the job's children keep running after the lock is free, and the next measured run starts on top of
them. The self-test starts a grandchild, times the job out and checks the grandchild is gone.
Exit codes: the command's own, 75 for "gave up waiting", 124 for timeout, 128+N when the job died of signal N.

To put the freshness gate in front of every heavy job, set `pre_hook = "/path/to/bin/runkit-fresh-gate --wrap --"`.

### runkit-fresh-gate

Fail closed: what the gate cannot prove is refused (exit 78), and every check is logged as one line. stdout ends with
`FRESH-GATE verdict=PASS|REFUSED|WOULD-REFUSE refusals=N overrides=N job=J`.

- Binary: every commit in the required-fixes file (`<commit> <summary>` per line) must be an ancestor of the commit the
  binary was built from. The commit comes from a registry row (`--register BIN COMMIT`, keyed by the file's hash) or
  from a commit hash in the binary's path. A binary of unknown origin, or a missing binary, is refused.
- Lists: a missing or empty required-fixes file, and a missing or empty switch ledger, are refused (a list with zero
  rows proves nothing).
- Cache: the keys come only from `[cache] key_cmd` (the one derivation, shared with `runkit-cache`). Refused: no
  key_cmd, a key_cmd that fails or prints no key, a missing or empty cache directory (cold), a directory with entries
  but none of the binary's keys (stale), a directory holding only some of the binary's keys.
- Variables: every name with your prefix found in `--env`, a config file, the command line or (with `--wrap`) the
  environment must be a row of the switch ledger and not DEAD or REJECTED. PROBE rows need `--probe`.
- Wrap: `--wrap` finds binaries in the command by `bin_regex`. A wrapped job with no binary is refused unless it
  declares `--kind tool` (or `MPK_RUNKIT_JOB_KIND=tool`) and no token matches `run_markers`.
- Manifest: `--manifest FILE` or `manifest_required = true`: the binary must be in a `labfarm.manifest` whose files all
  re-hash equal here (see `labfarm build --artefact`).
- Artefacts and media: `--artefacts FILE --tree DIR` checks that every built file is the version its source names, `--media PATH` warns of a
  disk that can go away. Both are in [guards](docs/guards.md).
- Outputs and copies: `--made FILE --since START` refuses a file that the run did not make, `--inside DIR --not-from OLDDIR` a copy that still
  points at the folder it came from ([guards](docs/guards.md)).
- Extra: `extra_check` refuses on a non-zero exit, and when it cannot start.

Overrides: only a one-time token file. `runkit-fresh-gate --grant CHECK --job GLOB --reason TEXT [--bin-glob G]
[--ttl S] [--uses N]` writes it to `$MPK_RUNKIT_HOME/overrides/`; the first gate run whose refusal matches spends it
(moved to `overrides/used/`, logged as OVERRIDE with the token id and reason). `--no-cache` and `--no-env` need such
a token. `MPK_RUNKIT_FRESH_GATE=off`, `MPK_RUNKIT_ALLOW_STALE=1` and `MPK_RUNKIT_CACHE_KEY` are retired: ignored and
logged. `--dry` is report only: it prints WOULD-REFUSE, spends no token and exits 0.

The command is driven by the `[gate]` and `[cache]` tables of `runkit.toml`, so a project keeps no gate code of its own, only
a config file and, if it wants one, a thin wrapper:

```toml
[gate]
repo = "/path/to/repo"            head_ref = "main"
required_fixes = "state/required-fixes.txt"   bin_registry = "state/bin-commits.tsv"   log = "state/fresh-gate.log"
switches = "tools/switches.tsv"   var_prefix = "APP_"      bin_regex = '(^|/)app$'
run_markers = "replay|--bench"                # a --kind tool job that matches these is refused
manifest_required = false                     # true: launch only from a labfarm-verified copy
off_values = "0,off,false,unset,"             # a REJECTED or PROBE name set to one of these is allowed
measure_ok = "APP_PROFILE,APP_STATS"          # names that `--measure-ok` allows like `--probe-ok`
queue_cols = "0,1,5,6"                        # --queue-file: columns of job, section, binary, env
extra_check = "python3 my-check.py"           # project-only checks (see below)
[cache]
subdir = "keys"   key_cmd = "my-keys {bin}"   registry = "state/cache-registry.tsv"
```

More options: `--section S` limits a `--config` file to its `[common]` and `[S]` parts; `--env` and `--config` can be repeated;
`--log F` also appends to F; `--queue-file F` runs the gate once per row of a TSV table (a header line, then one row per
job). A REJECTED or PROBE name set to an OFF value is a pin to the old path and passes; DEAD never does. `extra_check` runs
once per gate run with the binaries as arguments and the variables as `NAME=VALUE` lines in the file `$FRESH_VARS`; a
non-zero exit refuses and its first output line is the message.


### runkit-contention

```sh
runkit-contention run --own-re 'myapp|runkit' --tsv contention.tsv -- ./myapp --bench
# CONTENTION verdict=CONTENDED samples=14 foreign_max=412 why=builder 250% for 40s
```

Foreign CPU is the sum of `ps` CPU% over processes that do not match `own_re`. Load average is logged but not judged,
because the program being measured raises it itself. A run is CONTENDED when foreign CPU stays above `foreign_max`,
or one foreign process stays above `cpu_max`, for `sustain` seconds in a row. A short spike does not count. On macOS
the GPU utilisation from `ioreg` is logged too. Put the measured program and your own tools in `own_re`, or they are
counted as neighbours.

### runkit-compare

Give it N >= 2 unchanged runs and then the changed run (always the last argument); two runs under-sample noise, so use
more when you can (one program needed 24 unchanged runs before its noisy items all showed up).
`digest` takes `key<TAB>digest` files: a key is stable if every unchanged run agrees, and only stable keys that
differ in the changed run are reported (with more than two unchanged runs, noisy keys whose changed value is outside
the set of unchanged values are listed apart, not counted). `sig` takes `key<TAB>v1,v2,...` signatures (cells of an image, timings per
bucket): distance is the largest absolute difference, noise is the largest distance between any two unchanged runs, and a key
changed when the distance to the first unchanged run is above `max(floor, noise + floor)` and the changed run is outside the
range (per position min..max) of the unchanged runs. The default floor of 12 is an
example chosen for a 0 to 255 scale, from one set of runs. Measure your own before trusting it.

![runkit-compare noise model: noise from two unchanged runs, a change counts beyond noise plus the floor](../../docs/runkit/noise-model.svg)

*Repeated runs of the unchanged program set the noise for each item; the changed run counts only where it moves further than that noise plus the floor.*

The two-run command line still works unchanged. If your program varies more than the runs you have show, add unchanged
runs until the set of noisy items stops growing.

### runkit-speed-gate

`runkit-speed-gate compare --ref DIR --cand DIR` reads `name<TAB>ms` files (one per repeat, one row per pass). For each
pass it takes the median of the repeats on each side and the reference's spread (max minus min). A pass regressed when
it got slower by more than `max(--min-ms, 1.5 x spread)` and by more than `--min-pct` percent (defaults 0.3 ms, 5 %). New
passes above `--min-ms` fail; vanished passes are listed and never fail. The total is judged the same way. Exit 0 pass,
1 fail, 2 no data, 3 `CANNOT TELL` (fewer than 3 repeats a side, or a difference or a total inside what these repeats can tell from noise); the last line starts with `SPEED-GATE`. The defaults are starting points from our own timing runs,
not measured limits for your program. `runkit-speed-gate selftest` runs its synthetic checks.

### runkit-budget-gate

`runkit-budget-gate [--budget-ms 33.3] [--pct 90,99] [--min-n 300] [--contention FILE] [--contended] FILE...`: per scene
(TSV `scene<TAB>frame_ms`), PASS when every asked percentile is inside the budget, FAIL when one is over, VOID when n is
below `--min-n`, n = 0, an input is missing, a frame time is not a positive number, or the run was contended (a
`runkit-contention` summary that is not CLEAN). Exit 0 / 1 / 3. Verdict words and exits come from
`tools/lib/mpk_verdict.py`, the one PASS/FAIL/VOID helper (VOID is never a PASS; n is always printed).

### runkit-switches

`check APP_A=0 APP_B=1` fails on pairs the ledger lists as conflicting (`A=v|B=v;C>0|D=1`). `inventory --src DIR`
greps your source for names with the prefix and compares them with the ledger. See `switches.example.tsv`. The
"reader" test is textual (a line that mentions `getenv`, `environ`, `env::var` and so on), so check what it flags
before deleting anything.

`forks --ours DIR --theirs DIR [--prefix OUR_] [--their-prefix THEIR_]` compares two source trees of one program, a fork and yours: `TAKE?` is on
there and off or absent here, `VALUE` has another default, `MISSING` is absent here, `UNKNOWN` could not be read. It needs no ledger.

#### Switch registry (format `runkit.switches 2`)

One TSV per project: first line `# runkit.switches 2`, a header, one row per switch. The columns and the condition
language are documented in `lib/runkit_switchreg.py`; an example is `switches-v2.example.tsv`. In short:
`default`, `off` (values meaning off; `unset` in the list = unset is off), `cache_class` (yes/no; unknown is treated as
yes), `live` (flippable in a running program), `effects` (`stat:F>N`, `delta:F>N`, `log:REGEX`), `depends`,
`conflicts`, `overrides` (`TARGET [if COND]`), `consequences` (`COND => path`), `forbid` (`CONTEXT: COND # reason`).
List cells are separated by `;;`. The optional column `values` says what a value may be (`bool`, `int`, `num`, `size`, `list`, `path`,
`re:REGEX`, `a|b|c`): any other value is VOID before a run, and so is, without the column, a number with a path glued to it
(a program reads what it does not know as 0 without a word). A key given twice in one arm, or to `check`, is refused. `runkit-switches arm` gives VOID (exit 3) for UNKNOWN, CONFLICT, DEPENDS (inert),
OVERRIDDEN and FORBIDDEN; `runkit-switches gate --context play` refuses (exit 78) on CONFLICT and FORBIDDEN;
`runkit-fresh-gate` applies the same refusal when its ledger is a v2 registry (`[gate] context`, default `play`).
`runkit-switches sync` builds the registry from v2 parts, the ledger of each branch named in a queue file (through a
project converter) and hand rules; with `--binary` every name in the binary that no source has gets an `UNDOCUMENTED`
row. `runkit-experiment check/run` with adapter `binary_names.prefixes` refuses (VOID) a binary name missing from the
registry, a prefixed name in the launch environment missing from it, and an arm that sets an `UNDOCUMENTED` switch,
and prints `HINT <adapter registry_hint>` naming what to edit; a touched switch with no effect counter gives a WARN line
naming the code location that reads it (registry column `reader`, else `source`) and the registry file to update.

A job that ends well after its test summaries said that 0 cases ran is **red** (`--cases REGEX` names the count line of
your own runner; `cases=N` is in the result file). A job that has used under half of a booking of memory after 60 s
(`[jobs] name_unused_s`), while others wait, says so once in its output.

### runkit-experiment

Never hand-build an arm's env file and never copy an adapter: use `env`, `check`, the `prebake` hook and `extends`
(below). `runkit-experiment run --adapter A.json --arms ARMS.tsv --out DIR [--binary BIN] [--env-file F] [--mode auto|inrun|abab]`.
The adapter (JSON `runkit.experiment-adapter` 1, example `experiment-adapter.example.json`) holds everything about the
program: `launch` argv (templates `{label} {binary} {env_file} {run_dir} {adapter_dir}`, `{overrides...}`), `log`
(may use `{app_run_dir}` found by `app_run_dir_regex` in the launcher output), `samples.regex` (group 1 = program time:
seconds, or a clock time like `2026-01-31T12:00:05.25Z`; group 2 = `key=value` fields), `world_ready` (`stat:F>N [xK]` or `log:REGEX`), `metric.field`, `window`
(seconds after world-ready), `effect_deadline_s`, `fingerprint` (fields at world+`at_s`) and ordered `labels`
(`when` conditions on them), `control` (argv with `{assign...}`, `ok_regex` on the reply), `stop`, `preflight` (per arm,
for cache-affecting differences), `lock` (`path`, `wait_s`: the queue-ordered lock of `runkit-app`), `registry_source` (the hand-edited file the WARN lines point to when the registry is generated), `app` (`exe`
process names, `pid_files`: the experiment refuses to start a run beside a running copy; `lock.busy_regex` is retired
and refused; the same names say which process is **the program**: it is followed by itself, and when it ends before it was asked to, by a signal or by its own end, that is the first reason of the run with signal and time, and the run is VOID. Without `app` the program is the process of the launch that holds the log open for writing, else the launcher), `quiet` (`window_s`, `gpu_max`, `cpu_max`, or
`probe_argv` printing `gpu=N cpu=N`), `machine` (`every_s`, `own`, `frames`: the sample field that counts frames, see "Energy" under it; `runkit-machine` records beside each run into `machine.tsv` of the
run's directory, and what else used the machine between world-ready and the stop goes into `run.json` and `verdict.json`; it never changes a verdict), `turns` (`files`: a glob, `mine`: a name; a file that matches under another name says that
somebody else has the machine: no start, exit 75, and a series ends before its next run; `MPK_RUNKIT_TURN` names yours too), `disk` (`min_free_gb`, `max_total_gb`, `paths`), `decision` (`min_n`,
`equiv_pct`, `ci`), `inrun` (`warm_s`, `block_s`, `settle_s`, `pairs`). An in-run run finds for itself how long each arm took after a
change to stay inside the noise of its block's end (bins of 1 s, median over the arm's blocks; a block under 4 s is too short to tell), says it
(`SETTLING`, `settling`) and is VOID when `settle_s` is below it. The noise is at least `inrun.settle_tol_pct` (left out: `decision.equiv_pct`).

Verdict guards (off unless the adapter sets them):

- `"work": {"field": "draws", "max_diff_pct": 5, "action": "void"}`: a per-frame work counter from the samples. Its median
  over the metric window (ABAB) or block (in-run) is compared between the arms, inside one label. Medians further apart than
  `max_diff_pct` of the base mean the arms did different work: the comparison is VOID and `verdict.json` holds no number for
  it. `"action": "warn"` only reports it (for a switch that is meant to change the count). A unit without the counter is
  "not checkable", also VOID. A large spread between the units of one arm is a warning. The field must be a per-frame
  value: a running total grows with the length of the run.
- `"gpu_errors": {"log": "REGEX", "field": "NAME"}` (one or both): a run with a matching log line, or a sample where the
  counter is above 0, is dropped (VOID) with the count and the first one. The other runs are judged, if `min_n` still holds.
  Errors that Metal's queues or the GPU driver name themselves (`kIOGPUCommandBufferCallbackError...`, `MTL4CommandQueueErrorDomain`,
  `MTLCommandBufferErrorDomain`) drop a run without this key too, also a buffer that was only the victim of a GPU restart: its work is lost.

- `"require": [{"name": TEXT, "log": REGEX, "absent": false}, ...]`: conditions both sides must run under, read back from the
  log of every run (`"absent": true`: no line may match). A run that does not show one is dropped (VOID) and says which. Use
  it for what makes two programs comparable (output size, frame limit, a feature that must be off): being given a setting is no
  proof that the program followed it. A line that breaks an `absent` condition ends the run there.
  `"same": true` (the regex has a group): every run of the series must give the same captured value as the first good run, else it is VOID (a place, a
  seed, a level the program reports; two places are not one scene).

- **Before anything is launched** (`check`, and `run` the same): a setting given twice once `--env-file` and the arm are joined, a name that is
  not in the registry, the orders, and the disk. `"orders": {..., "order_s": 60, "waits": "^wait\\s+seconds\\s+([0-9.]+)$"}`: `waits` (that is
  the default, `ringctl walk`'s own wait) finds the seconds a line of the orders file waits, `order_s` is the time one order may take. A line over
  `order_s`, or waits that add up to more than the window or `max_run_s`, refuse the arms that get the orders. `"check": [... "{file}" ...]` (optional,
  `check_timeout_s` 60) is a command of the project's that reads the list before any launch, for what only the program knows, such as the names it takes:
  not 0 refuses the arms that get the orders, with its last words. The disk: with `disk.min_free_gb` or
  `max_total_gb`, and what the adapter's last run wrote (its run folder and the program's), a row of N runs that will not fit starts nothing (78).
- **A run that ended by a crash** is VOID and says so: the crash report that macOS wrote for the program in that time (by process id, or by
  the adapter's `app.exe` and the binary's name) with exception, thread and first frames, and the series ends there. When the program ended by
  itself, the report is waited for up to 20 s (`MPK_RUNKIT_CRASH_WAIT`).
- A run cut by `max_run_s` or by its last block while orders were still being answered says that on its `verdict=` line, with how many were answered.
- `--criteria FILE` and the arms column `expect`: the criteria of one experiment (`runkit-experiment -h`). An `alike` guard that an arm is meant to change is asked of
  the base only, which must come back to where it stood. `"criteria_may": {"equiv_pct": {"max": 3}, "settle_s": {"min": 2}}` says how much wider than the adapter a file may go.

- `"picture": {"shots": "{app_run_dir}/shots", "against_base": true, "differs": "warn", "set": [NAME=VALUE...]}`: `framediff sanity` on the
  pictures of every run: black, white, magenta, without textures. A run with a broken picture, or with none, is dropped: a speed without a sound
  picture is no result. With `against_base` a candidate is also compared with the good runs of the base before it (same file names; a place
  counts only when it differs more than those runs do among themselves); `"differs": "void"` drops it for that, else it is a warning.
- `"alike": [{"name": "cores", "log": "cores ([0-9]+) of", "max_diff_pct": 0}]` (or `"field": NAME` of the samples): the state of the machine or program in the
  metric window. A run in which it left the median of the base's runs by more than `max_diff_pct`, for any part of the window, or did not say it, is dropped.
  With `"steady_pct": N` a run also stands by itself: when the number moved more than that inside its own window (the scene changed on the way), it is
  dropped, a run of the base too. `"per": FIELD` reads a running count of the log (`draws=([0-9]+)` so far) as growth per unit of a sample's field (frames).
**Energy.** With `"machine"` the verdict has `ENERGY` lines beside the times: watts of the program, and with `machine.frames` millions of
instructions and mJ a frame, each judged by the rule of the times from the blocks of every side. Instructions a frame tell a change of work much
sooner than joules, which move with the clock and the kind of core; on a machine in use read both.

- `"gpu_alone": {"max_pct": 5, "ok": ["WindowServer"], "tools": ["GPUToolsReplayService", "gpudebug", "gpucapture"]}` (these are the defaults; on with `"machine"`,
  `false` = off): no launch while another program uses the GPU (waits `quiet.max_wait_s`, then 75), and a run that had one between launch and end is VOID. The `tools`
  count at any share, others above `max_pct` (in the recording: for 10 s or more). Turn it off, or list the tool in `ok`, when the tool is part of what you measure.
- `"machine": {"max_others_cpu_pct": 300, "max_others_gpu_pct": 15}` (100 = one core): a run beside which other programs took more than that in the
  metric window is dropped, with the busiest ones named. Without a recording the load is not known, and the run does not count either.
  The cores are those of this Mac (`MPK_RUNKIT_CORES`: another number, for a report made elsewhere). Others' CPU is at most what the machine was busy with besides the run (100 of slack): rows that add up to more are not believed, and the run says so.
- `"power_mode": "high"` (or `"low"`, `"automatic"`; left out = not asked): the mode macOS applies must be this one. Another or an unknown one starts nothing
  (exit 78). Each run asks before its launch, all the time it lasts and at its end, and reads powerd's record of the stretch (`log show`) for a change and back between two asks; a change
  drops the run (VOID). A record that cannot be read is a warning. `run.json` holds `power_applied`. The tool sets no mode.
- `"held_back": {"gpu_busy_pct": 60, "power_under_pct": 70, "clock_under_pct": 95, "usual": {"system_w": N, "gpu_mhz": N}, "min_earlier": 3}` (on with
  `"machine"`, `false` = off): a run with the GPU busy, in the fast power mode, without thermal pressure, whose watts and clock are both far under the usual
  is VOID, "the machine was held back". The usual is the adapter's, else the median of the earlier runs of the same adapter (`power-usual.jsonl` in the state
  directory; with fewer than `min_earlier` nothing is judged). `run.json` and `verdict.json` hold `power`: the watts of each supply, system and GPU watts, clock.
- `"screen": "on"` or `"any"` (left out = `any`): every run records at its start, its end and when it changes between (a look every 10 s; a shorter change can be
  missed) whether the session is locked, whether the displays are on, how many there are and their size and refresh rate: `run.json` `screen` and the `STATE run`
  line. `on`: no start with a locked session, a dark display or one of the two not read, and a run in which that happens or anything changes is VOID. `any`: the run
  counts, and the verdict warns that absolute speeds hold for a dark screen only. Runs with different screens get a loud line, in a series and in
  `runkit-compare runs`. Nothing wakes or unlocks the machine. `MPK_RUNKIT_SCREEN`: a JSON file with the two answers instead (the tests).
- `"put_back": {"paths": [PATH...], "argv": [[COMMAND, ...]...], "may_stay": [PROCESS NAME...]}`: what the launch changes and
  must leave as it was. The content of the paths and the output of the commands are written down before the first run
  (`DIR/state.json`) and compared after every run. A difference ends the series, because the next run would start from another state.
- Where a condition holds: `"where": "log"` (default: anywhere in the log), `"started"` (after the ready event) or `"window"` (in the metric window). A program
  may print what its last start did; only the place tells the two apart.

**GPU time and its clock.** `"metric": {"field": "gpu_ms", "unit": "ms", "by": "cycles", "clock": {"log": "gpu ([0-9]+) MHz"}}` judges in millions of cycles, with ms and MHz beside it.
`"clock": "machine"` (default) takes the clock from the recording (adapter key `machine`). Without `by`, arms whose GPU clock differed by more than `clock_max_diff_pct` (3, null = no check) are
refused. `judge` with such an adapter reads finished runs again.

**A guard must be proven before it judges.** Every entry of `require`, `gpu_errors`, and every effect counter of a switch that an arm sets needs logs of real
runs whose answer is known: at least one that it must let through and one that it must refuse. The adapter key `"proofs": "proofs/proofs.tsv"` names them
(`# runkit.proofs 1`, columns `guard kind log sha256 note`; the logs lie beside it). `run` judges them first, with the functions that judge a run. A guard
without both kinds, one that is wrong about a log, or a proof log that changed: nothing starts, exit 78, and it says which guard, which log and why. `check` says the same.
A new guard is proven in one step from a finished run: `runkit-experiment prove RUN_DIR|LOG --good|--bad NAME --adapter A` (`--good all`: for every guard of that run's arm).

**A good run refused by a wrong guard** is not lost: mend the guard, prove it, then `runkit-experiment judge --again --adapter A DIR` judges the series from its logs.
`verdict.json` then holds the new verdict and, for each run, what it was and what it is; the first one stays as `verdict-1.json`. A run that is void for another
reason than a guard (it ended early, no samples) stays void.

Each thing a guard does is a `GUARD` line on stdout and in the engine log, and a row of `guards` in `verdict.json`.
`judge` on a directory recorded without `work` cannot check it and says so.

**What may run beside it.** Adapter key `judges`. `"time"`: nothing starts while the experiment runs. `"picture"` and `"memory"`: other jobs start
beside it; it is booked in the queue by the memory it needs (`need_mb` until that is measured), also when it is started by hand, and excludes only a
second experiment with the same `lock.path`. It gives no verdict on speed: the decision reads `NOT JUDGED` when the metric is a time. Without the key
`busy_pattern` decides, as before.

**Rehearse before a series.** `runkit-experiment rehearse --adapter A --arms T --out DIR [--binary B] [--env-file E]` makes one
short run of the base (`--arm LABEL`: of that arm, `--all`: of each) with the engine's own code and says of every step whether it works:
preparation, launch, run folder, log, samples, each field the adapter names, world-ready, conditions, effects, stop, and what
was not put back. A step is `OK`, `MISSING` (with the nearest line of the log and what to correct), `WARN` or `NOT CHECKED`; the last is
never counted as good (a short run does not show that the program lives to the end of the window). Exit 0 when nothing is
missing, 1 when something is; `DIR/rehearsal.json`. `rehearse --adapter A --from LOG|RUN_DIR [VAR=VAL...]` asks the same of a finished run and starts nothing.

**A series ends early** when `stop_after_void` runs (default 2, 0 = never) are void for one same reason (numbers and paths in the
reason do not count). When only one arm fails so and another arm has passed, that arm is left out and the others go on. The verdict says so in `ended_early`.

**A cache that holds one setting at a time** needs nothing special: the preflight runs again just before each run, and when it fails the
`prebake` hook prepares that arm again. An arm that cannot be made ready is a void run without a launch.

**After a stop.** `run` and `rehearse` end their program, wait for its processes and give the lock back when they get TERM, INT or HUP.
`runkit-experiment left DIR` then says what stayed, also after a kill: processes of the runs that still live, watched settings that are
not as before, the lock, the power state. It changes nothing.

One source of truth for the env: `runkit-experiment env --adapter A --arms T [--env-file E] [--binary B] <arm>|--all
--out DIR` writes `DIR/<arm>.env`, byte for byte the file that arm launches with (the engine's own writer is used by
launch, preflight, prebake and this command; `{env_file}` in every adapter argv is that file). Any external tool reads it.

`check` (same code as the start of `run`) prints every problem before anything is queued: arms parse (TAB-split, empty
columns kept, a garbled row, unknown column or `NAME=VALUE`-less word is an error with its line number), registry, forbid
rules, unknown variables, binary registry gaps, and the cache stamp of every arm through `preflight` with that arm's exact env
file. `run` repeats it and refuses (STATIC VOID, no lock, no queue ticket) when it fails. `"prebake": {"argv": [...],
"env": {"NAME": "template"}, "timeout_s": N}` is run, under the experiment lock, for every arm whose preflight failed
(templates `{env_file} {label} {binary}`); the preflight then runs again and the arm is VOID only if it still fails
(`check` shows a NOTE instead of a failure for such an arm). `"extends": "<path>"` (relative to the file) makes an adapter an
overlay: dicts merge key by key, lists and scalars of the overlay replace; `{adapter_dir}` stays the folder of the adapter
that defines `launch`; chains work, loops are refused. A fix of the shared adapter reaches every overlay.

Order of work: static check of every arm (a finding = VOID, nothing runs); mode: in-run when every differing switch is
`live` and `cache_class=no` and the adapter has a control channel (several candidates in one start: base, a, base, b, ..., backwards every
other round; each is judged against the base blocks at its own two sides, `beside_base` in `verdict.json`; one that the program refuses or whose
switch does not act is VOID alone), else ABAB (order base,cand,cand,base,...); one lock
for the whole experiment; per run: disk budget (78), quiet gate (75), launch, world-ready (none = VOID), effect counters
of the arm's switches by `effect_deadline_s` (0 = VOID and the run is stopped for a switch the arms differ in; for one that is
the same in every arm it is a warning in `verdict.json`: the scene may give it nothing to do), a ready line with not one line that
`samples.regex` matches for `samples_grace_s` (60) ends the run and says so, window metric with coverage (below
`min_coverage` = VOID), fingerprint label; in-run: flips confirmed by `ok_regex`, one unit per block, the label at the
end must equal the label at the start (a scene fork during the A/B = VOID). Decision (`lib/runkit_decide.py`):
FASTER / SLOWER / SAME / CANNOT TELL, judged per label, and beside it what the series can see: `CANNOT TELL (sees 3.00 %, measured 1.20 %; 9 more pairs
would see it in 8 of 10 series)`. `sees` is the least difference that these runs tell from noise at the risk `1 - decision.ci` (5 %); a smaller one is
never faster or slower. Two runs a side tell nothing at 5 %, one run gives figures only. In `test/test_decide.py` 10,000 series of two equal programs for each
of ten forms of noise (outliers, heat, throttling, runs that resemble the one before, two levels, ...) and 2, 3, 4, 6 and 10 runs a side are called
faster or slower in at most 5 % (the rule before it: 9 % with 3 runs, 35 % with 2). With 3 runs a side that rests on these forms: for any noise at all
the bound is 10 %, from 4 on it is 5 %. A candidate
with no label holding `min_n` runs on both sides is VOID ("cross-label comparison refused"). Every number in
`verdict.json` carries binary sha, env hash, label, n, coverage and its source. Bundle per run in `DIR/runs/NN-label/`:
`compilers` in `run.json` and `verdict.json` names every compiler that ran beside a run and the processes that started it.
`run.json`, `samples.tsv`, `flips.tsv`, `launch.json`, `arm.env`, `reproduce.sh`, `launcher.out`. Also `check`
(no run), `env`, `judge DIR` (recompute the verdict from the bundles), `fingerprint LOG` and `effects LOG VAR=VAL`
(label or effect-check a finished log offline). `judge` with an adapter that names another metric field reads that field from the logs, in the same windows. Tests: `test/test_experiment.py` (fake program `test/fake-app.py`).

### runkit-pending, runkit-stall-watch, runkit-cache

`runkit-pending add job out-file 'MARKER'` records a queued job; `check` reads the output (and re-queue siblings
matching `requeue_glob`) for the marker. `runkit-stall-watch --match ERE --dir-regex=ERE --stall 600` is meant to run in
the background or from cron (`--once`). `runkit-cache for BIN` prints the one directory that holds the cache for that
binary's keys, with exit 3 when none is registered yet and 4 when the registered directory has gone.

### The quiet slot of short timing jobs

A `--class timing` job known to run for at most `[jobs] short_s` seconds (180; from its earlier runs, else from `--timeout`) goes into a slot with the others that ask before it begins. `runkit jobs`
shows the place and the time. The slot opens `[jobs] gather_s` (240) after the first one asked, and `slot_every_s` (1200) after the
end of the slot before it. Until then other jobs start as if it were not there. An open slot closes the queue when all that runs will end within what the slot is worth: the time of its jobs, at
least `slot_worth_s` (60). After `drain_patience_s` (1200) it closes the queue whatever runs. While the queue is closed a job still starts when it is known to end before the last of the running
ones; a job without earlier runs counts with its cap. When nothing runs and nothing else waits a timing job starts at once. `runkit jobs` has a line `SLOT` with the time and the jobs in it.
`gather_s = 0` is the old way (`--drain-max`), which longer timing jobs still use.

### Job classes: build slots and exclusive measured jobs

`runkit-heavy --class C [--slots N]` is how one host shares its CPU between builds and measurements.
- `measured` (no `--slots`, exclusive): takes the lock alone; everything else waits, and only this class counts as a measured run. Use it for benches, timing replays, anything whose numbers are reported. A micro bench started in a slot class has void timings (builds run beside it).
- `build` / `check` / `test` with `--slots N`: up to N jobs of the class run side by side (shared lock plus one of N tokens), never beside an exclusive job; an exclusive job waits for the slots to drain, and slot jobs wait for `--min-free-mb` of free RAM. Default caps: build none, check 1800 s, test 3600 s. The tokens of a class go in order of priority, then arrival, also between different `--slots` values; the wait line says the place (`place 2 of 3 in the queue, behind job ID`), a dead or stopped waiter does not count, and a job started from inside a running job of the class does not queue. A job that waits for its `--min-free-mb` does not hold back later ones; after `pass_s` (120 s) no new one starts while others of its class still run, so a large job is not starved by small ones.
- Jobs beside a person's own program: `[jobs] yield_to = ["NAME"]`, or `--yield-to NAME` for one job. While that program runs, opened by hand, no job starts, and what runs is held (SIGSTOP, with everything below it) until the program has ended. The time held counts neither for the cap nor for the idle watch. A timing job held in the middle is VOID (79). A NAME started by a job or by `runkit-experiment` holds nobody. A helper that is no child of the job (a compiler started by a cache server) is not held.
- How long a waiting `measured` or `timing` job may close the queue: `[jobs] drain_max_s` (120), or `--drain-max S` for one job. Behind a job that may run longer it stands aside: the others start, and `runkit jobs` says whom it waits for. Each drain it gives up makes the next one twice as long, and after `[jobs] drain_patience_s` (1200) it holds the queue until the running jobs end, so its turn is sure. It still never runs beside another job. `0` (either one) = no limit: the queue stays closed from the moment it waits until it has run. An exclusive job of class `heavy` has no limit unless you give one.
  **When you upgrade:** before this, no limit was the default. A measured job may now start later (up to `drain_patience_s` plus the rest of what runs then) and other jobs run meanwhile. If you give it a short `--wait-max`, or want the machine for it at once, use `--drain-max 0`. Jobs that already wait keep the rule they were started with.
- A command line containing `--bench` does not make a job measured: the class decides.
A project wrapper can pick the class from variables of its own and run `runkit-heavy --class $CLASS [--slots $SLOTS]` (no slots when the class is `measured`). Rule: reported timings come only from `measured` jobs.

## Start a job: everything that fits runs

```sh
runkit start -- ./gputest --all        # the normal case: no class, no slots, no memory number
# STARTED 20261223-021912-27e8 (gputest) at 02:19:12, expected end 02:19:22
runkit start --class timing -- ./bench # a measurement must say so: it runs alone
# WAITING 20261223-021912-09b8 (bench) since 02:19:12: timing runs alone: waits for 1 job(s), the last is ... (holder),
#   running since 02:19:12, expected end 02:19:40; start promised by 02:19:40; expected start 02:19:40
runkit jobs                            # reservation against real use of each job, who waits for whom and since when, ROOM left
runkit jobs --profiles                 # what each kind of job needs on this machine
```

The first line is the answer; `--json` has the same content (`answer`, `state`, `waiting_for`, `queued_at`, `expected_start`, `fix`,
and the whole record). When something can be corrected the line ends with `Fix: ...`. `runkit run -- CMD` is the same in the foreground.

A fixed number of slots is wrong both ways: it stops small jobs and it admits large ones (five 5 GB GPU tests started together on a
24 GB Mac wired 22.5 GB and panicked it). So each job **reserves** what its kind needed before, plus a margin, and starts when the machine
keeps the floors of `lib/runkit_mem.py` with every reservation counted. Free memory at the start says nothing: a job takes minutes to
reach its peak. Five such jobs on 24 GB now start two at a time (three with a raised GPU limit and little else open).

- **Profile.** Every job run through runkit (`start`, `run`, `runkit-heavy`, `runkit-guard`) records peak memory, wired memory, cores,
  seconds and whether it used the GPU, per kind (`--kind K`, else `--name`, else program and sub-command) and machine, in
  `$MPK_RUNKIT_HOME/profiles/`. The memory booked for a kind (`booked=` in `runkit profiles`) is the 95th percentile of the peaks
  of its last 40 complete runs, plus the margin: with 20 or more, one heavy run does not keep the machine booked for all that
  follow. It is the larger figure at once when the newest run went over it, and never under a kept run that failed or was stopped.
  A run that does need more than was booked raises its own reservation while it runs, and the memory floors are the same. Wired
  memory, cores and seconds are the highest of the last 10 complete runs. A run that failed or was stopped can raise the figures;
  it does not make the kind measured.
- **File cache and small lacks.** Admission counts free, inactive, speculative and purgeable pages, and of the file cache on the active
  list `[memguard] admit_clean_share` (half). macOS does not say how much of the cache is on that list: it is taken as spread over the
  active and inactive lists alike, and never less than what must be there. `ROOM` says that part apart; the memory guard's floor does not
  use it. A job that does not fit with
  nothing of ours in its way ends with 77 after `[jobs] no_room_s` (60 s), unless it lacks at most `[sched] near_pct` (10) percent of its
  need: then it waits to its `--wait-max`.
- **Red runs.** A run that ended by itself with a code of its own is a lower limit of the need. A declared job counts as known
  (the line says `declared, N red runs measured`) when at least two such runs stand in the profile and no run of the kind went
  over the declared need by more than 10 %. A killed, timed out or guard-stopped run is no such proof, nor is one shorter than
  60 s (`[sched] red_min_s`) or than half the longest run. The reservation stays the larger of the declared need and the
  largest peak seen. Runs recorded by an earlier version do not say how they ended and do not count.
- **Memory** is the physical footprint of the process tree; it includes the job's own GPU allocations. **Wired memory** cannot be read
  per process. It is the growth of the system's wired memory while the job ran, taken only when no other registered GPU job ran
  beside it and wired memory came back afterwards. Otherwise it is recorded as `not attributable` and the whole footprint is
  reserved as wired. A program outside runkit that wires and frees memory within the same run is not detected.
- **Unknown kind.** `--need-mb N` if you know it, else a careful share (25 % of RAM, at most 8 GB). A guess, or a declared need above
  12.5 % of RAM, does not run beside another large job until it has been measured once (for a declared need, red runs can stand in). `--cores C`: say it for a build with `-j C`; the
  job finds its share in `MPK_RUNKIT_CORES` and `MPK_RUNKIT_MEM_MB`.
- **Classes.** `auto` (default), `gpu` and `cpu` run side by side; `timing` runs alone. A correctness test that uses the GPU is not a
  timing job, however exclusive its old lock was.
- **Order.** Arrival, within a priority. A job may pass an older one that waits for memory for 120 s (`pass_s`); after that only if it does not
  delay it.
- **Cores for a wide job.** A job that lacks cores and nothing else gets the ones that come free: no job of lower priority may take them,
  and after 120 s (`[sched] cores_wait_s`) none of the same priority either. Passing are only jobs that surely end before it can start (by their
  known duration) and jobs on cores it will not need. While the end of a job it waits for is not known, none passes, and free cores
  stay idle until that job ends. Nothing is held for a job that waits for memory, a timing job, or a program it yields to.
- **The quiet window of a timing job.** Jobs that came before it run first. Of those that came after, only one whose expected time
  ends before the *promise* may start: the moment the last job it waits for is expected to end. Jobs that pass do not move the promise, so
  a steady stream of tests cannot starve it. An unknown duration never passes. If the job it waits for has no known duration, passing
  stops 120 s after the timing job came. The promise is as good as the profiles: a job that runs longer than ever before moves it, and
  `runkit jobs` says so.
- **Other programs** count as used memory and are never touched. Their use and `iogpu.wired_limit_mb` are read at every decision.
- **Safety net.** Every admitted job runs under the wired guard (exit 76). Under pressure one job stops at a time, the one furthest above
  its reservation first, else the last one started. A job above its reservation raises it, updates its profile and says so.
- **Give back.** A declared or guessed reservation far above the use is given back after 180 s (`[sched] give_back_s`), see [guards](docs/guards.md). Whatever it was booked by, what a job has not used for a minute
  (`[sched] unused_s`, 0 = never) is given back too, one step (`hold_step_mb`) left above the use. It is a loan: a job that grows past it books its old
  figure again, stands still before those who got the room, and is the first the guard stops. A job that may not stand still (`timing`, `measured`,
  `--no-hold`, an experiment) gives nothing back.
- **A dead job** frees its share: when its supervisor dies, the share stays only while the job's own process still runs.

They also hold the heavy lock (`timing` exclusively, the others shared), so they and the slot classes below respect each other; slot jobs
have no reservation and count as used memory. `[jobs] default_class = "heavy"` gives back the exclusive default. Settings: `[sched]`
(`margin_pct` 10, `margin_mb` 128, `unknown_mb`, `large_pct` 12.5, `cpu_over_pct` 15, `pass_s` 120, `cores_wait_s` 120, `poll` 1, `history` 10); the
algorithm is in the header of `lib/runkit_sched.py`.

## Jobs: start, wait, status

Four failures this section makes impossible (priority, classes, relaunch and the build router follow), each with tests in `test/selftest.sh`:

| failure | what prevents it |
|---|---|
| A wait that matches the wrong process: `while pgrep -f X` is true because of the loop's own shell, a launcher, or an unrelated job with X in its arguments. | `runkit wait` names a pid, a file or a job id: there is no pattern to match. `runkit doctor --scripts DIR` flags `pgrep/pkill -f` in loops (RK001), inside `sh -c`/`ssh`/`nohup` text (RK002) `ps \| grep` loops (RK003), `find /` (RK006) and `lsof` with neither `-p` nor a time limit (RK007); CI runs it on this repository. |
| A job that disappears: queued behind a lock whose waiter died, or running with no supervisor. | Every job gets an id and a record in `$MPK_RUNKIT_HOME/jobs/` (state, supervisor pid, job pid, heartbeat, the job's own rc, a reason). `runkit jobs` shows queued, running and **lost**, recomputed from the live processes: a queued job with no waiter, or a running job whose supervisor is gone without an exit status, is recorded as `lost` with the reason (and whether the orphan still runs). The pid is checked against its command line, so a reused pid is not taken for a waiter. |
| A remote command that half escapes its wrapper: `ssh host "... nice $*"` is split again by the remote shell, so everything after a `;` runs outside the wrapper and the lock around it. | `runkit doctor --scripts` flags it (RK008). |
| A measurement that was not alone: a program of the project started outside any job (a leftover, a remote shell, a part of a command that escaped its wrapper). | A job of class `timing` or `measured` looks for processes under `[jobs] beside_roots` (else the `[memwatch] roots`; `[]` = off) that are no child of a job, when it starts, every `beside_poll` s (30) and when it ends; each is printed, and kept in the record and the result file as `beside=PID command`. The exit code does not change. |
| A token on disk: the environment recorded for `jobs relaunch`, or `NAME=value` in a command line. | Variables named like a secret (TOKEN, SECRET, PASSWORD, PASSWD, API_KEY, ACCESS_KEY, PRIVATE_KEY, CREDENTIAL, plus `[jobs] private_names`) keep their name only; a relaunch takes the value from the caller and says which are missing. `runkit jobs scrub` cleans older files (dry run without `--apply`). A secret under another name, such as a password inside a URL, has to be listed. |
| A start that did not start. | `runkit start` returns only when the job is running (prints its pid) or queued behind a live waiter (prints why it waits). If the supervisor dies first the job is recorded as lost and `start` exits 6. |
| A hung job, or a kill nobody can explain. | The idle watchdog flags a job whose whole process tree uses about 0 % CPU and whose output has not grown for `--idle-min` minutes (default 20); `--kill-idle` kills it (exit 71). A wall cap kill (exit 124) and an idle kill are written into the record with their reason, and `jobs` prints it. |

```sh
runkit start -- cargo build --release                  # STARTED ... then JOB 20261211-071200-ab12 state=running pid=4242 ...
runkit start --class check --slots 3 -- ./run-checks   # JOB ... state=queued waiter=4311 waiting="all 3 slots of class check are in use"
runkit jobs                                             # one line each; last line: JOBS queued=1 running=1 lost=0 finished=3 idle=0
runkit wait --job 20261211-071200-ab12 --timeout 3600   # exit 0 / 1 / 70 / 71 / 124 / 75, see below
runkit wait --pid 4242                                  # any process
runkit wait --done out/finished.flag                    # a file a job writes at its end
runkit doctor --scripts ~/work/scripts                  # lint your scripts for waits that match command lines
```

`runkit wait` is the only way to wait: do not write `while pgrep -f ...; do sleep; done` (the lint says so).

**Questions with one answer** (read only, `--json` for programs; the MCP server uses these):

```sh
runkit quiet                    # may a measured run start now, else every reason. Exit 0 yes, 1 no
runkit queue                    # what runs, what waits and behind which job, what is lost, what ended in the last hour
runkit job ID --wait 20 --tail 30   # state, exit code and last output lines of one job; exit 3: no such job
runkit plan --for auto|timing|gpu|cpu -- CMD   # the class and slots for CMD, and why; starts nothing
```

**Queue report.** One job can stop a queue while looking healthy: a single thread at full CPU is never idle. So the queue reports
a job that has held the lock or a slot for `hold_min` while a job behind it has waited `wait_min`: minutes held (`LONGER THAN USUAL` when
its kind never took that long in its last runs), cores really used
(CPU time over 1 s), last output, class, who waits and for how long, and the queued exclusive job when one closes the queue to
everything after it.

```sh
runkit jobs                     # the lines appear above the JOBS summary
runkit jobs --report [--json]   # only them (for scripts); reads, changes nothing
runkit jobs --watch             # each report as it appears, again only after again_min
runkit wait --report            # ends at the first report: wakes up a script or an agent
runkit wait --report --host host-a --host host-b   # the same over several machines, this one included
runkit jobs --report --host host-a [--json]        # one look at them; exit 1 when one did not answer
```

A job that stands aside (`--drain-max`) blocks nobody: it closes no queue, does not end the wait, and counts as waiting behind
another only after `drain_patience_s`.

**Several machines.** `--host NAME` (repeatable) asks NAME through `runkit-ssh`; every line starts with the machine (`local:` is this
one). `wait` then ends at the first find of any of them: a queue that stands still, a job that is newly lost, or a machine that did not
answer `--misses N` looks in a row (`host_misses`, 3). Jobs lost before the first look at a machine are only counted on stderr; what has been
seen is kept in `$MPK_RUNKIT_HOME/report-lost-seen.json`, so a job lost between two waits is still reported, once. Where runkit is not on the
PATH of an ssh command, write `--host 'host-a=~/mpk/bin/runkit'` or set `remote_runkit`. The other machines may have an older runkit.
`hold_min` and `wait_min` are those of the machine that asks. The look there runs `runkit jobs`, which records a lost job as lost, as always.

`[jobs]` in `runkit.toml`, or `MPK_RUNKIT_JOBS_<KEY>`: `hold_min` 6 (0 = off), `wait_min` 2, `again_min` 15, `watch_every` 60 (s),
`host_misses` 3, `host_timeout_s` 25 (one look at another machine), `remote_runkit` `runkit`.
Waiting jobs print the line for their own holder, `runkit wait --job` passes it to stderr, and the MCP tool `list_jobs` has it
in `holders_too_long`. Last output is seen in the `--out` file, in stdout/stderr when they are files, and in the copy that runkit keeps
(`jobs/<id>.out`) when a job without `--out` writes to a pipe or a terminal: its reader gets everything as before, the copy holds the
end of it, at most `[jobs] keep_output_mb` (16, 0 = off). It is a report: nothing is stopped.

**Return codes.** A job's own status and the tool's are never mixed up: `wait --job` prints
`JOB id state=finished outcome=failed rc=75 exit=75`; `rc` is what the job returned, empty when it never ran or was killed.
Exit of `wait`: 0 the job finished with rc 0; 1 it finished with another rc; 70 lost; 71 killed as idle; 124 killed by its wall cap;
75 the wait's own `--timeout` expired (the job may still run); 78 refused by the pre-hook; 128+N died of signal N; 3 no such job; 2 usage.
`runkit jobs` exits 1 while an unacknowledged lost job exists (`runkit jobs --ack-lost`). `runkit start`: 0 started or queued, 6 could
not start, 7 refused. `runkit-heavy` keeps its codes (the job's own; 75 gave up waiting; 78; 124; 71; 128+N); when 75 or 124 could also be
the job's own, pass `--result FILE`: it holds `outcome`, `job_rc`, `exit` and `reason` as `key=value` lines.

**Parallel slots.** `runkit-heavy --slots N --class check -- CMD` (or `runkit start --slots N ...`) lets up to N jobs of a class run
together. They share the heavy lock in shared mode, so none starts beside an exclusive job; an exclusive job takes a gate first, so new
slot jobs wait for it and it waits for the running ones to drain (slot jobs cannot starve it). `runkit-heavy-wait` sees slot jobs as busy.
Slot jobs also wait until `--min-free-mb` (default 1024; `[heavy] min_free_mb`) of memory is available (macOS `vm_stat`, plus half of the
file cache that is certainly active; Linux `MemAvailable`). Use exclusive jobs for anything measured, slots for checks and tests that tolerate company.

**Wall caps.** Per class, counted from the start of the run (queue time does not count): `build` none, `check` 1800 s, `test` 3600 s,
any other class and plain `runkit-heavy` use `[heavy] timeout` (3600 s). `--timeout S` overrides (0 = none); `[caps]` in `runkit.toml`
or `MPK_RUNKIT_CAPS_<CLASS>` sets a class. A cap kill sends TERM to the whole group, KILL after the grace, and the record says
`wall cap of class C exceeded: N s (cap M s); job group killed`.

**Priority.** `--priority P` (integer, default 0; also on `runkit start` and `runkit-heavy`). When the machine frees up, the queued job with
the highest priority starts first. Before this, waiters raced for the lock and a low-priority job that happened to poll first took the slot
ahead of a correctness job queued later. Now a waiter that sees a strictly higher-priority job queued for the same pool (an exclusive job
contends with everything; a slot job with exclusive jobs and with slot jobs of its class) lets go of the gate and waits, and says so
(`job ID has a higher priority and is queued`). Among equal priorities the slot tokens and the jobs admitted by memory go by arrival. A running job is never preempted.

**Classes.** `--class measured|check|build|io` (other names still work). `measured` is exclusive (no `--slots`): everything else on the host,
slot jobs included, waits until it ends. Only a `measured` job counts as a measured run: a registered job of any other class is never matched
against `busy_pattern`, so a `check` whose command line contains `--bench` does not hold up the queue. An unregistered process whose command
line matches the pattern still counts.

**Relaunch.** `runkit jobs relaunch ID` starts a finished or lost job again from what was recorded when it started: command, working
directory, environment, class, slots, priority, caps. The environment is kept in `jobs/<id>.env.json` (mode 0600; it holds whatever the starting
shell had, so treat the state directory as private). A job with no recorded environment is refused (exit 3): a `ps` line truncates, loses quoting
and has no environment. `MPK_RUNKIT_HOME` and `MPK_RUNKIT_CONFIG` come from the relaunching shell. The new record has `relaunch_of`.

**Build router.** Moved to `labfarm build` (placing work on machines is labfarm's job); `runkit build` forwards to it
with a deprecation line. See tools/labfarm/README.md.

**Measured-run pattern.** `heavy.busy_pattern` is a regular expression matched against other processes' command lines; the job's own
process, its ancestors and other runkit supervisors are never counted, so a pattern found in the job's own arguments cannot block it.

Limits: the registry is per `$MPK_RUNKIT_HOME` on one machine. A job whose supervisor is killed with SIGKILL keeps running as an orphan:
it is reported as `lost` with its pid, and runkit does not adopt it. What stays with it is a leash (`lib/runkit_end.py`, a waiting
shell): it keeps the job's time cap and the memory floor until the job is over. At a cap, a cancel or the floor everything below the job
is ended, also what ignores SIGTERM or opened a session of its own; a daemon that had left the tree before is not found. The idle check reads CPU time from `ps` every `[jobs] idle_poll`
seconds and watches output growth only for jobs with an output file (`runkit start` always has one). CI runs the suite on macOS;
on Linux x86_64 it was last run on 12 Dec 2026.

## What is not here

The queue logic of a particular benchmark runner was left out: it only makes sense inside its project.
Only the pieces that stand alone are included, and the self-test is the evidence that they work as described.

## Tests

`test/selftest.sh [filter]` (a filter is the name of a block after `want` in the script, such as heavy, jobs or lint; `sched` is a group) checks every tool with synthetic data and a
throw-away git repository; every fail-closed path of the gate has a seeded failure that must refuse. The number of checks is the selftest's
last line (`runkit selftest: N passed, 0 failed`); CI prints it, no document repeats it.
It waits for real timeouts; a full run starts its blocks side by side (`MPK_RUNKIT_SELFTEST_JOBS` at a time) and takes about a minute on a
quiet machine. The `sched` blocks run each scenario twice: on the code, and on a copy with a seeded fault that must fail. `tools/test-install-dash.sh` runs the installer's prompt and a dry run under dash with no terminal. It leaves its work directory under `scratch/`.

## Licence

MIT.

## Locks that cannot be held by a stuck job (`runkit-lock`, `runkit-ssh`)

`runkit-lock run --lock PATH --kind K [--stall-min N] [--max-hold-min M] [--wait-max S] [--progress GLOB] [--on-kill CMD] -- COMMAND`
takes the lock (the wait has a deadline, exit 75), records the holder in `PATH.holder` and a heartbeat in `PATH.hb`, and
kills the holder's whole process tree (then runs `--on-kill`, e.g. a remote `pkill`) when it makes no progress for N
minutes (progress = CPU time of the tree, growth of a `--progress` file, or `runkit-lock beat`) or holds the lock longer
than M minutes (exit 124). `runkit-lock watchdog --dir D` does the same for every holder record in D from outside (run
it every 2 minutes, see `launchd/`), also reaps the orphans of a dead wrapper, and `AppLock` and the idle kill of
`runkit-heavy` use the same records and alert format (`LOCK-ALERT` lines to `--alert` files / `MPK_RUNKIT_LOCK_ALERTS`).
`runkit-lock run --shared` takes the lock shared: any number of holders run side by side, never beside an exclusive one. One use:
one GPU lock per machine, every GPU job shared, a test that faults the GPU on purpose exclusive. A waiting exclusive job holds new
shared ones back until it runs or its `--wait-max` passes. `runkit-lock status` names every shared holder. Exclusive users that
run an older copy do not take the gate, so a stream of shared holders can starve them; move them over together.

`runkit-lock wait` is a wait loop with a deadline that matches process NAMES, never command lines. `runkit-ssh` is ssh
with BatchMode, ConnectTimeout, ServerAliveInterval/CountMax and a hard deadline. Tests: `test/test_lock.sh`.
