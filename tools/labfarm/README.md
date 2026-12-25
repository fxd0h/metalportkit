# labfarm

Coordination for a small farm of machines and the agents (people, scripts, AI agents) that share it. One CLI, one config
file, plain TSV files for shared state. It came out of running measurements on one fast machine while builds, translation
and CI ran on others, and learning the same lessons repeatedly: a build starting in the middle of a timing run, two agents
claiming the same machine, a CI box filling its disk, a pipeline restarting from scratch after a failure in stage 3.

Python 3.9+ and POSIX `sh`, `rsync` and `perl` on the machines; no other dependencies. The config is TOML: Python 3.11+ reads it
with `tomllib`, older versions with a small built-in parser for the subset the example uses (inline tables such as
`runkit_env = { ... }`, and so the selftest, need 3.11). Tested on macOS.
Needs `git` for `ci`.

![Roles of the machines, a three-stage pipeline across them, and the shared TSV files](../../docs/labfarm/overview.svg)

*A timing machine, a build machine and a cpu machine; a pipeline hands work from one to the next; agents coordinate through four TSV files.*

## What is here and what it reuses

| need | command | notes |
|---|---|---|
| inventory with roles, capabilities, floors | `labfarm hosts`, `status`, `can HOST KIND`, `pick KIND` | `[labfarm.machines.NAME]` tables |
| remote build/test from a worktree | `labfarm run HOST --src DIR -- CMD` | rsync, slot lock per machine, job count from free memory, `nice` |
| route a build to the first host with a short build queue, bring its artefacts back verified | `labfarm build --hosts a,b --max-queue N [--cwd DIR --artefact REL --dest DIR] -- CMD`, `labfarm verify MANIFEST` | `runkit start/wait --class build` on the host, sha256 manifest, re-hash on the destination |
| staged pipeline across machines | `labfarm pipeline run|status|reset FILE` | done-markers with a fingerprint, resume |
| compile only what a cache lacks | `labfarm incremental --state D --list-needed C --list-present C --compile C [--covered C] [--check C]` | adapter commands, no program knowledge; covered = SKIP, 0 missing = no compile, STAGE timings |
| timing lock and pause/resume | `labfarm pause|resume`, with **`runkit-timing`** on each machine | the lock, SIGSTOP/SIGCONT by process group and the events log are runkit's; labfarm drives them across machines |
| branch-head CI, key rotation, disk floor | `labfarm ci once|watch|rotate|status` | runs on the CI box |
| claims | `labfarm claims take|release|list|who|gc` | exclusive or shared, with an expiry |
| batch queue | `labfarm batch add|seal|list|done|drop|switches` | one sealed batch per train |
| the job queue of another machine | `labfarm runkit HOST [--kind K] [--cwd DIR] -- quiet\|plan\|queue\|job\|start ...` | runs only `runkit` there, with `[labfarm.machines.HOST] runkit_env`; `start` needs the kind to be allowed |
| pending jobs | `labfarm pending ...` | **delegated to `runkit-pending`**, not reimplemented |
| idle machines and a next-task hook | `labfarm idle [--watch]`, `labfarm tasks add|list` | |

Already in [runkit](../runkit/README.md), so not repeated here: the global heavy-job queue on one machine (`runkit-heavy`),
the freshness gate, the cache registry, the hang guard, the stall watcher, contention verdicts for one run, the
speed gate. labfarm adds the multi-machine layer around them. `labfarm run` can wrap `runkit-heavy` as the command
if you want its hard timeout: `labfarm run box -- runkit-heavy --timeout 3600 -- cargo test`.

## Setup

```sh
export PATH="$PWD/bin:$PATH"
cat labfarm.example.toml >> metalportkit.toml   # then edit: machines, roles, floors
labfarm status
test/selftest.sh                          # simulates machines with localhost and directories
```

Settings are tables of `metalportkit.toml` (`$MPK_CONFIG`, `./metalportkit.toml` or `$MPK_HOME/metalportkit.toml`):
`[labfarm.machines.NAME]`, `[labfarm.sync]`, `[labfarm.ci]`, `[labfarm.coord]`, `[labfarm.idle]`. `MPK_LABFARM_<SECTION>_<KEY>` overrides a
key. `labfarm.example.toml` has every key. State (claims, batch queue, idle state, pipeline markers, CI log) lives in
`$MPK_HOME/labfarm/`; each machine keeps its slot locks in `<root>/.labfarm`. Share claims between agents by pointing
`MPK_HOME` (or the `[labfarm.coord]` paths) at one directory they can all write. TSV files start with a `# labfarm.<kind> 1` line.
Exit codes follow ARCHITECTURE.md 3.4: 75 gave up waiting, 78 refused by policy (kind not allowed, below the disk floor),
4 machine unreachable or transfer failed, 2 usage or configuration.

## Machines

```toml
[labfarm.machines.build1]
host = "build1"            # ssh alias; no host (or transport = "local") means this machine
roles = ["build"]
allow = ["build", "test"]  # which kinds of job may run here; deny = [...] wins
root = "/work"
disk_floor_gb = 15
slots = 1                  # jobs started through labfarm that may run at once
jobs_by_free_mem = [[60, 10], [40, 6], [0, 4]]   # [min free memory %, jobs]
jobs_env = ["CARGO_BUILD_JOBS"]
```

`labfarm status` probes every machine: reachability, free memory, load, free disk against the floor, busy slots, and whether
a timing run is active. `pick KIND` prints the first machine that allows the kind, is up, above its floor, free of
timing runs and has a free slot, so a script can say `labfarm run "$(labfarm pick build)" ...`.

## Remote run

`labfarm run HOST --src WORKTREE -- COMMAND` checks the kind against the machine's `allow` list, refuses below the disk
floor (exit 78), syncs the worktree with `rsync --checksum --delete` (excluded patterns from `[sync]`; changed files get a
fresh mtime, so build tools never reuse stale outputs), waits for a free slot and for any timing run on that machine (exit 75
after `--wait`), then runs the command in its own process group at the machine's `nice` level. The job count follows free
memory (`MPK_LABFARM_JOBS`, plus the variables in `jobs_env`): a machine that panicked under three parallel builds should not get
three parallel builds. `--pull REL[:DIR]` fetches results after success. Slot locks are directories with a pid; a lock whose
pid is dead is reclaimed.

## Build router and verified artefacts

`labfarm build --hosts a,b --max-queue N [--cwd DIR] [--priority P] [--no-wait] [--timeout S] [--artefact REL]... [--dest DIR]
[--build-id ID] -- CMD` (moved here from `runkit build`, which forwards). For each host in order it reads `runkit jobs --json`
there and counts class-`build` jobs queued or running; a listing that is not all JSON lines makes the host skipped (never an
empty queue). The first host with a shorter queue than N runs the build (`runkit start --class build`); none eligible: exit 75.
Hosts: an inventory machine (`[labfarm.machines.NAME]`), else `MPK_LABFARM_HOSTS_<NAME>`, else the name as an ssh target.

With `--artefact` (needs `--cwd` and `--dest`): after the build succeeds the build host hashes every artefact (sha256 and
size) into a `labfarm.manifest`; the files are copied to `DEST/.incoming-<job>/`, re-hashed here and compared; only a full
match moves them into DEST and writes `DEST/labfarm.manifest.json` (with `verified`: this host and time). A difference
exits 1, moves nothing and keeps the incoming copy. Before a launch, `labfarm verify DEST/labfarm.manifest.json` (or
`runkit-fresh-gate --manifest`, or `[runkit.gate] manifest_required = true`) re-hashes again and refuses (78) until the
local files match. `labfarm run --pull` copies without a manifest: use `build --artefact` for anything a run will launch.

## Pipeline

```toml
order = ["translate", "compile", "publish"]
[stage.translate]
host = "cpu"
cmd = "./translate.sh {sha}"
```

`labfarm pipeline run FILE --set sha=abc` runs the stages in order, each through `labfarm run` on its machine (`host = "local"`
runs here). A finished stage leaves a marker holding a fingerprint of machine, command and variables. Rerun the same
command after a failure and it resumes at the failed stage; change a variable and the affected stages run again. `--from`,
`--to` and `--force` select; `reset --stage S` forgets S and later markers (the markers are renamed, nothing is deleted).
A stage may have `check = "..."` (must succeed locally) and `pull = [...]`. See `../../docs/labfarm/pipeline.example.toml`.

## Timing runs and pausing

The timing lock belongs to runkit (ARCHITECTURE.md): on the timing machine, `runkit-timing hold --label run1 -- ./measured-run`
takes it for the life of the command. labfarm does not keep a lock for measured runs; it uses runkit on the target:

- `labfarm run` starts the job through `runkit-timing job` on that machine (config `runkit_bin`, and `timing_dir` if the machine keeps
  its runkit state somewhere else). The job waits while a timing run holds the machine (exit 75 after `--wait`) and its process
  group is registered, so it can be paused. Without `runkit-timing` on the machine the job still runs, with a warning, and
  cannot wait for or be paused by a timing run.
- `labfarm status` shows `TIMING-RUN` for a machine under a timing run; `pick` and `idle` skip it.
- `labfarm pause [MACHINE...]` / `resume` run `runkit-timing pause|resume` on the targets. To pause neighbours on other
  machines automatically, let the guard on the timing machine call them:
  `runkit-timing guard --hook-hold 'labfarm pause build1' --hook-free 'labfarm resume build1'`.
  `pausable = false` on a machine makes `pause` skip it and its jobs register as unpausable: a stopped job still holds its
  slot lock, and a stopped build on a shared build machine once blocked its whole queue.

`runkit-timing` stops a matching process as a group only when it leads its own group and the group does not contain the
timing run; any other process is stopped alone, so the terminal's or the launcher's group is never frozen. Everything it
stopped is recorded and continued by `resume` (and on Ctrl-C of the guard). STOP, CONT and GONE are logged to its events file with
the holder's label.

## CI on a remote box

Copy `bin`/`lib` to the CI box (or run `labfarm run cpu -- labfarm ci watch`). `[labfarm.ci]` names a clone owned by the CI, branch
patterns, the build command and the artefact directory. Each pass fetches, takes the newest not-yet-built branch heads by
commit date (`max_per_pass`), computes the artefact key (`key_cmd`, default the short sha), skips a key that already has its
`.ok`, builds, and logs a row to `ci.tsv` (ok, fail or skipped-disk). Rotation runs before and after: the newest `keep` keys
and every key listed in `protect_file` stay; the rest is moved (not deleted) to the discard directory with a fresh mtime;
discard entries older than `discard_days` are deleted, only direct children of the discard directory; under
`rotate_floor_gb` free, oldest discard entries go first; under `fail_floor_gb` a build is skipped. An unreadable protect
file means nothing is moved. `ci rotate --dry` prints what would happen.

## Claims, batch queue, pending jobs, idle

- `labfarm claims take --role R --resource gpu-box:lock --for 2h --note "why"` fails with exit 1 and names the holder if another
  role holds it; `--shared` allows several shared holders. `claims list`, `who`, `release`, `gc --archive`. Expiry makes a
  forgotten claim harmless.
- `labfarm batch add LABEL --ref R --switches 'A=1 B=1'` queues an arm for the next build; `batch seal --train T` takes every
  queued arm into train T and refuses a second seal for the same train unless `--force`; `batch switches LABEL` prints an arm's
  switches for the runner.
- `labfarm pending add|check|list|done` is `runkit-pending` with its registry under `[coord] pending`.
- `labfarm idle [--watch]` calls the hook once per idle episode of a machine: load per core under the limit for `min_seconds`,
  no busy slot, no timing run, no claim on `NAME` or `NAME:...`. The hook gets `MPK_LABFARM_IDLE_HOST`, `MPK_LABFARM_IDLE_ROLES` and
  `MPK_LABFARM_NEXT_TASK`, the first queued line of `next-tasks.tsv` (`labfarm tasks add TARGET CMD`; TARGET is a machine, `role:NAME` or `*`).
  The tool never runs the task itself; the hook decides (for example `labfarm run "$MPK_LABFARM_IDLE_HOST" -- sh -c "$MPK_LABFARM_NEXT_TASK"`).

## What it does not do

It does not judge runs (that is runkit) and keeps no lock for measured runs. It does not schedule across jobs (first free machine wins, no fairness or priorities beyond config order), it does not
restart failed jobs by itself, and pausing across machines is only what `pause`/`resume` and the guard hooks do. The memory probe uses `memory_pressure` on macOS and
`/proc/meminfo` on Linux; the Linux path is written but has not been run.

## Tests

`test/selftest.sh [filter]` simulates the farm: two machines on the local transport and one over a fake `ssh` that runs
commands locally (so the ssh, rsync-over-ssh and quoting paths run), `runkit-timing` for real process-group pausing, a local git
origin for CI. Filters: `inventory run timing pipeline ci coord config`. It waits for real sleeps and takes about a minute.
Set `MPK_TEST_DIR` to choose the work directory (default `scratch/` in this directory).

## Licence

MIT.
