# Changelog

## Unreleased

- `runkit`: a job that needs many cores is no longer passed by later, narrower ones: the cores that come free are held for it, at once against
  jobs of lower priority and after `[sched] cores_wait_s` (120 s) against the others. Jobs that surely end before it can start still pass.
- `runkit cancel --from FOLDER | --name NAME`: your own job, started without an owner's name, can be withdrawn from any folder. A job that carries
  another owner's name stays protected.
- `runkit-experiment`: adapter `orders.check`, a command that reads the list of orders before any launch; a list it refuses starts nothing, and its words are
  in the refusal. Before, a wrong name was refused by the running program a minute after the start.
- `runkit`: memory that a job has not used for a minute (`[sched] unused_s`) is given back, also of a measured kind: a build that then runs a small test no
  longer holds every other job. A job that takes it back stands still when there is no room, and is the first to be stopped.
- `runkit-experiment` and `rehearse` follow the program, not only the launcher: a program that ended before it was asked to (a signal, or by itself) is the first
  reason of its run, with signal and time, and the run is VOID. Before, a shell that lived on was read in its place.

## 0.5.0 (1 January 2027)

Everything since 0.4.0 (25 Dec 2026), by what you get. First what may break or behaves differently, then what is new, then what was mended.

### May break, or behaves differently

- `runkit-experiment check` (and `run`, before it launches anything) refuses, naming arm and place: a setting given twice once the common env file and the arm
  are joined (before, the arm won), a name in the common env file that the registry does not know, orders whose declared waits are longer than one order may
  (`orders.order_s`) or than the window (before, they ran to their end), and a row of runs that the data disk will not last.
- `runkit-experiment`: a run whose program crashed is VOID with the system's crash report as its first reason, and the series ends.
- `runkit`: admission by memory books a kind for the 95th percentile of the peaks of its last 40 complete runs, not for the highest of 10, and counts the file
  cache that is in use, so more jobs start beside each other. A job that lacks at most a tenth of its need (`[sched] near_pct`) waits to its `--wait-max`
  instead of ending after `no_room_s`.
- `runkit-compare` and `framediff compare | ranges | judge`: a missing or empty input is exit 3; before, it could read as "same".
- `runkit-experiment run` starts nothing (exit 78) until every guard of the adapter is proven: each `require` entry, `gpu_errors`, and each effect counter
  of a switch that an arm sets needs a log it must let through and one it must refuse (adapter key `proofs`, `runkit-experiment prove RUN --good|--bad NAME`). A condition had
  read a line about the program's last start: it refused a good run, and would have let a wrong one pass.
- timing jobs have a wall cap of 1800 s (it was 3600): `--timeout S`, or `[caps] timing`.
- A verdict on speed says what the series can see: `CANNOT TELL (sees 3.00 %, measured 1.20 %; 9 more pairs would see it in 8 of 10 series)`. The new rule
  (Student's t and all exchanges of the runs must agree) calls two equal programs faster or slower in at most 5 % of 10,000 made-up series for each of ten forms of
  noise; the bootstrap before it did so in 9 % with 3 runs a side and 35 % with 2. Two runs a side are no verdict any more, one gives figures only.
  `INCONCLUSIVE` is now `CANNOT TELL`; `decision.resamples` and `seed` change nothing. The same rule in `runkit-compare fields` (`by_luck` is gone, `told` and
  `sees` are new), `runkit-ab-read` and `runkit-speed-gate` (new exit 3).
- `runkit`: a job that can never fit is refused (78) when it is handed in. One that other programs leave no room for, for `[jobs] no_room_s` (60), ends with 77 (`no-room`).
- `runkit`: every job that used the GPU while it restarted ends VOID (79), not only `timing` and `measured` ones.
- `runkit`: the runtime memory floor (`rt_avail_mb`: `runkit-guard --wired-guard`, the jobs' guard, `runkit-memwatch`) counted inactive pages as available, dirty anonymous ones too:
  22 GB of dirty memory on a 24 GB Mac did not fire a floor of 3 GB. It now counts what macOS gives back without writing or compressing: free, speculative, purgeable, and
  half of the file cache. Admission of jobs counts as before.
- `runkit quiet` and `is_machine_quiet` now also say no when other programs use over 10 % of the GPU (`[contention] gpu_max`), and name them. The quiet gate of
  `runkit-app` and `runkit-experiment` names the program behind a number that is too high. This needs `runkit-machine`.

### New

- `ringctl` (new crate): steer a running program through shared memory. The program publishes its keys and verbs, each command is answered with the frame it
  acts from, or refused with why ([README](crates/ringctl/README.md)). MCP tool `steer_program`, skill `steer-a-running-program`.
- `runkit orphans`: names the waiting loops that nothing will end (a shell asleep on a file that no longer changes). It ends nothing.
- `runkit-experiment`: a run cut by `max_run_s` or by its last block while orders were still being answered says so on its verdict line.
- `dcap-replay --dump DIR --dump-buffers`: also every buffer with an after state, whole, as the captured program's replay left it.
- `runkit`: `[jobs] yield_to` and `--yield-to NAME`: while a program that a person opened runs, no job starts and what runs is held.
- `runkit-experiment`, adapter key `screen`: every run records whether the screen was locked or the display off; with `"on"` such a run is not used.
- `runkit-experiment`, in-run A/B: finds for itself how long each arm took to settle, and is VOID when `inrun.settle_s` is below it.
- `ringtrace-frames.py`: which step of a frame is uneven when frames come in pairs. `ringtrace-collect --next-secs`: goes on with the next producer of the same
  name.
- `runkit` on Linux reads processes from `/proc`, and CI runs its suite there, without the parts that need a Mac.
- `runkit-machine`: the energy macOS bills to the watched program on the processor, as a whole and by thread, with the share on the fastest kind of
  core: columns `run.energy_w` and `run.fast_energy_pct`, joules (and mJ a frame) in the report. `runkit-experiment` with `machine` tells the watts of
  each side of turns inside a run, and the joules a frame with `machine.frames`. A CPU counter of the power manager that stands still is no longer told as 0 W.
- `runkit`: `[memguard] admit_clean_share`: how much of the file cache the queue counts when it lets a job in, apart from what the guards count (`clean_share`, still its default).
- `runkit`: `[memguard] clean_share` (0 to 1, default 0.5 as before): how much of the file cache counts as memory to be had, in one place for the queue, the guards and
  `memwatch`. A value that is no share is said and the default stands.
- `runkit-gpubusy counters PID|NAME`: what holds the GPU of a running program, from Apple's GPU counters: the busiest unit by share of time, how long the
  shader cores stand nearly empty, and both for each labelled step. A counter template is shipped (`tools/runkit/templates/`): `xctrace` has no option for the set.
- MCP `what_holds_it_back` (`side` cpu or gpu): the two live questions; it starts the recording as a job and reads its report.
- MCP `find_command`: a match of half the asked words or less is no answer; it says that nothing fits and lists the commands as near ones. Punctuation and
  words that say nothing (of, a, running, program) no longer count.
- `runkit-critpath bottlenecks PID|NAME`: why the cycles of a running program go (waits for data or for code, wrong branches, plain work), by thread, binary and
  function, from Apple's CPU Counters instrument in its guided modes, as text and JSON. All modes are recorded first and exported afterwards; it refuses
  without the process, ends when it goes away, and says which part of the asked time the rows cover.
- The power mode as macOS applies it, beside the one that is set: `applied=` on the `MACHINE` line (`WARN` when they differ), column `power.applied` of
  `runkit-machine`, and `runkit-experiment`, adapter key `power_mode`: another or an unknown mode starts no series (78), a change during a run drops it (VOID).
  The names are those powerd publishes; Apple documents them for no program.
- `runkit-thermal`: Super and Performance clusters are two means (`s_mhz`, last column; `p_mhz` holds P only). `compare` also judges S, and says CONFOUNDED or
  UNKNOWN where a cluster's clock is in one arm only, no cluster clock is there, or an older row (one mean of both) stands beside an S cluster.
- `runkit-critpath game PID SECONDS OUT.trace`: Apple's Game Performance template on a running program. `record` and `game` say the size of the trace.
- `runkit-experiment`: a run with an error of the GPU driver in its log is dropped (VOID) without a `gpu_errors` key, also when its command buffer was only the victim
  of a GPU restart.
- `runkit`: short timing jobs no longer close the queue while a long job runs. At most one quiet slot in `[jobs] slot_every_s` (1200); it closes the queue when all that
  runs ends within the length of the slot, or after `drain_patience_s`. While it is closed, a job that ends before the last running one still starts. `runkit jobs` says when the
  next slot opens and who is in it.
- `runkit-experiment`: adapter key `judges`. `picture` and `memory` are booked in the queue by their memory and close it no longer; they give no verdict on
  speed. `time` closes the queue without a `busy_pattern`.
- `runkit`: a job books what it may still ask for, not its highest peak ever for its whole run. Runs record a memory curve (`runkit_book.py`); the booking
  follows the highest recorded run from this age on, also for a measured or forced need. A job starts when an order exists in which all can end at their known
  peaks and the curves are not expected to meet; when peaks do meet the youngest stand still (SIGSTOP; never `timing`, `measured`, `runkit-experiment` or
  `--no-hold`), and when that does not help one is ended with 77. Only a job with `--again`, or a kind or class in `[jobs] again`, is queued once more. A job that stands still
  goes on when its supervisor dies. `[sched] hold = 0` turns that off. Cores are booked by their mean and at most `core_share_pct` (50) of them.
- `runkit`: a kind whose `--need-mb` is named goes beside others in its first run; small jobs pass a large one that waits for up to `[sched] starve_s` (600). A kind
  that looks like a known one with a tag or a number is told, and `runkit jobs --report` says why jobs wait while half the machine is free.
- A log with `disturbs=order,cost:4%` (a timer that changes what it measures) is not ranked by `runkit-passtimes` (exit 4), and `runkit-experiment`,
  `runkit-compare fields`, `runkit-speed-gate` and `runkit-passtimes compare` do not compare it with one that was measured in another way.
- `runkit-gpucap`: a capture that lost a texture file, or half of it, was drawn as if it were whole. `capture` writes the list of files, `inspect` and `profile`
  refuse (78) what does not fit it.
- The memory guard of `runkit-guard`, `runkit run` and `runkit memwatch` also looks at the kernel's pressure level (critical ends the command) and at how fast swap
  grows, and says with each verdict what was still to be had. The floors are as they were. A high floor of available memory (`rt_avail_mb`) ends healthy
  programs: 23 GB of calm pages lived on a 24 GB Mac at 1.3 GB available, noise at the same figure was half a second from critical.
- `runkit-experiment`, adapter key `turns`: no series starts, or goes on, while a turn file of somebody else stands there.
- `tools/guard-check`: a list of every guard with what it promises and the test that has seen it stop the real fault; CI is red for a guard without a row, a proof that is gone
  or skipped, a test file that CI never starts (nine stood so, one was red), and one more guard that is proven on made-up figures only.
- `runkit-experiment`, adapter key `orders`: a list of orders for the ready program; the first one without an answer ends the run, VOID. `ringctl walk` counts orders sent and answered.
- runkit: a limit ends everything below the command, also what ignores SIGTERM or has its own session; a killed `runkit-guard` or `runkit-lock timeout`
  takes its command with it, and a job without its supervisor keeps its cap and memory floor (`lib/runkit_end.py`); limits run on the steady clock;
  `runkit-guard` refuses (78) a memory limit it cannot read; the memory watcher also stops many small processes. Each with a live attack (`test_attacks.py`).
- `runkit-kernel`: rewriting a GPU kernel is now a tool with gates, not a note. A program under the floor gets no contract, a goal page that tells the method is refused, no
  writer starts before a plain kernel agrees, every kernel comes as Fast / Normal / High with limits each, and the entry closes only after a live twin where the player's
  level switches the forms. Each refusal was made from work that had been thrown away. Skill `write-a-kernel-from-a-goal`; MCP tool `kernel_status`.
- Guards, each made from a mistake that cost a measurement or an evening, and each with a test that makes the mistake again:
  - `runkit start --after ID`, `--after-ok ID`: steps are chained by the id of the job before; with `--after-ok` the next one is refused when that one failed. A name that is no
    job is an error at once. Hook `refuse-waiting-loops.py` refuses a loop that waits by looking for a process name.
  - `runkit-experiment`, adapter key `alike`: numbers the log gives of the machine or the program (cores, clock, power). A run unlike the runs of the base is dropped.
  - `alike` takes `steady_pct` and `per`: a scene that changed inside the window (draws a frame from 1,170 to 6,900) drops the run. `machine` takes `max_others_cpu_pct` and
    `max_others_gpu_pct`: a run beside busy programs is dropped. Both runs of one comparison had counted as good without them.
  - `runkit-hush`: holds the busy processes of your own session (agents' shells, builds, searches) still while a run is measured, and lets them go on after it, also
    when it is killed itself. A run beside 10 busy cores had been thrown away.
  - A log that says `disturbs=WHAT` was made by a measuring that changes what it measures: `runkit-compare fields` refuses to compare it with a plain run (78).
  - `revfacts withdraw ID --why TEXT --by ID`: a claim that no longer holds is shown only with what holds now. `revfacts tried WORDS --notes DIR`: was this tried, from the store and from
    notes, the last line of each note first. `find_fact` does both. Hook `refuse-untried-brief.py` refuses the brief of an agent that has no line `Tried before:`.
  - `[loose] repo, into`: `runkit-loose` runs by itself once a day and at builds, and `runkit jobs` says what is in no build.
  - `runkit outside -- CMD`: a program of somebody else runs in an empty folder outside every repository, without secrets or private words.
- `runkit-experiment` in-run A/B takes several candidates, each against the base blocks beside it. `judge` with another metric field reads it from the log; before, it repeated the first
  field's numbers. A run whose log is gone is then void.
- `runkit-experiment`, `metric` with `"by": "cycles"`: GPU ms times the clock (`"clock": "machine"` or `{"log": REGEX}`). A verdict in ms is refused when the GPU's clock differed by more than
  `clock_max_diff_pct` (3) between the arms. Every run says its power state and what the Mac did in the ten minutes before.
- `machine`: the other programs' share of the CPU is never more than the machine was busy with besides the run (one core of slack). A row that named 936 % while
  18 cores were 34 % busy had dropped good runs; the lines of the run now say that the row is false.
- `require`: a run ends at the first line that breaks an `absent` condition, not at the end of its window (one had gone on for 130 s after it was lost).
- Hook `refuse-wide-search.py`: refuses `find` over `/`, a home or `/Volumes` as a whole and names your folders. A line in the rules had not been enough.
- `runkit-experiment`, adapter key `gpu_alone` (on with `machine`): nothing is launched while another program uses the GPU (75), and a run that had one between launch
  and end is dropped. GPU tools count at any share, other programs above 5 %. Our own tools had held the GPU at two starts of the measured program.
- `runkit doctor --scripts`: RK010 warns of a guard that asks for a program's name (`pgrep -x NAME`), not for what it does. Such a guard had put every compiler
  to sleep while shaders were being prepared.
- `runkit-switches acted --adapter A.json LOG...`: over finished logs, which switches were on and never acted. One had been on in 151 logs.
- `runkit-experiment --criteria FILE` (and the arms column `expect`): who asks says before the start what an arm is meant to change, what counts and how
  wide the limits are, each with a reason. Frozen into the plan; wider only as far as the adapter's `criteria_may`; other criteria afterwards give at most LEAD.
  An arm that was meant to draw more had voided a whole series. A base that changes and stays changed is now told as a finding.
- `runkit-hush` takes the window the engine writes into its log; a `--max` shorter than the window is refused before the launch.
- **Short timing jobs share one quiet slot.** Timing jobs known to run for at most `[jobs] short_s` (180) that ask before the slot begins run one after another, with nothing between. The slot
  begins when nothing else runs, or is due `[jobs] gather_s` (240, 0 = the old way) after the first one asked: until then another job starts only when its known duration ends in time, and
  afterwards only what ends before a job that already runs. Before, the first in line stood aside, and each one after it began its patience anew: nine jobs of 20 s waited up to 17 minutes.
- `runkit cancel ID...` withdraws your own queued or running jobs with their whole process tree; the record says who and why. `runkit start --owner`, `MPK_RUNKIT_OWNER`. MCP
  server: `cancel_job`, for jobs of its own session. `runkit jobs` and `list_jobs` say when jobs that run alone keep three or more others waiting.
- `runkit-gpucap profile` gives what the GPU really did, for each encoder: executed instructions, time, what limited it, and the mean of 92 hardware counters (M5
  Max) while it ran; for each pipeline the executed instructions of its calls. New: `--exec`, `--repeat` (each in a session of its own: a second `profile run` in one
  session repeats the first one's figures), `--live PICTURE` (the replay's picture is compared with the program's, refused with 78 when it differs), exit 79
  when the GPU restarted during the replay. `runkit-gpucap compare`: two profiles. `test/test_gpuprofile.sh` proves it on a program of known work.
- `runkit-gpubusy`: what ran at once on the GPU in an Instruments recording, how long nothing ran, what ran longest and what ran alone.
- `runkit-compare fields`: medians, spread and conditions of named numbers over many logs, by group.
- `runkit-loose`: work that is in no build, by patch identity, and uncommitted worktrees. `runkit-prs`: what the checks of the pull requests really say.
- `runkit-experiment`, adapter key `picture`: `framediff sanity` on the pictures of every run; a run with a broken picture, or none, is dropped.
- `framediff sanity --base` can be given several times: a place counts only when it differs more than the bases do among themselves.
- MCP server: `what_do_logs_say`, `is_picture_sound`, `where_gpu_time_goes`, `what_is_not_merged`, `are_pull_requests_ready`, `are_agents_stuck`. A stopped experiment is read by `read_experiment`: what it left behind.
- `runkit-experiment rehearse`: before a series, one short run through the whole adapter (or `--from` a finished log, nothing started), and a list of what is
  missing: preparation, launch, run folder, log, samples, fields, ready event, conditions, effects, stop, settings not put back. In the MCP server: `check_experiment`
  with `tried_on`, and `read_experiment` on a rehearsal.
- `runkit-experiment run` ends a series after two runs void for one same reason (adapter `stop_after_void`, 0 = never), and leaves out one arm that fails alone. Twice a
  series of up to eight runs had failed for one fault of its adapter, every run.
- `runkit-experiment run` prepares an arm again just before each of its runs (preflight, then the prebake hook when it fails): a cache that holds one setting at a
  time no longer refuses the arms prepared before the last one. An arm that cannot be made ready is void without a launch.
- `runkit-experiment`, adapter key `put_back`: files and command outputs a run must leave as they were; a difference ends the series. `runkit-experiment left DIR` says
  what a stopped or killed series left: processes, settings, lock. `run` ends its program and gives the lock back on TERM, INT and HUP; before, the program stayed.
- `runkit-passtimes compare --a LOG... --b LOG...`: two programs or two builds, ms a frame by program and by pass size, counts beside each other, the spread of
  several logs an arm. `runkit-passtimes table LOG`: the tables a timer writes beside its log: what each row costs and waits for, the pairs that run beside each
  other, the chains of small programs. Both REFUSE (exit 4) a log whose account does not close: lost rows, or more than 3 % of the GPU time in no row. A timer that
  loses the stamps of a third of its rows still prints a table that looks whole.
- The quiet gate of `runkit-experiment` and `runkit-app` says who held a measurement up: `HELD UP for 240 s by cargo in /work/engine: 3.1 cores for 200 s`, by program and
  the repository it works in. `run.json` keeps it (`quiet.held_up_by`), and the verdict sums it up. This needs `runkit-machine`.
- `runkit-experiment prove --made LINE --after REGEX`: a stand-in proof for an effect no real run has shown yet, marked MADE UP until a real log replaces it. An effect that comes after
  the deadline is told from one that is missing. An effect that only reads the setting back counts as "arrived only", in `check` and in the verdict.
- Every run of `runkit-experiment` says which switches that are on, also by default, acted, only arrived, never acted, or have nothing that could show it.
- `require`: `"where": "started"` or `"window"` says where in the log a condition must hold.
- `runkit-experiment judge --again DIR`: a series whose guards were wrong and whose data is sound is judged from its logs with the mended adapter. Both verdicts are kept.
- **One command installs everything on a clean Mac:** `curl ... install.sh | sh` needs no Homebrew, Rust or git. A release carries prebuilt commands (macOS arm64, Linux x86_64), taken only when
  they were built from exactly the sources being installed; a missing Python, `zstd` or Rust is fetched as a private copy, pinned and checked. A needed piece that is missing now stops the
  installer; it no longer goes on with a warning. `--build`, `--client`, `--no-setup` are new. A Rust of yours that is too old is no longer updated: a private one is used.
- **`metalportkit setup`** connects the skills, the MCP server and the hooks to Claude Code, Codex, Antigravity and OpenCode, and `--remove` takes them out again
  ([docs/install.md](docs/install.md#coding-agents)). The installer calls it, and `--uninstall` calls `--remove`.
- `metalportkit doctor` looks at each coding agent: links to nothing, a server that is off or does not answer, hooks that do not run. It names a project where Claude Code has the server in the
  enabled and in the disabled list. `--client X` makes that agent required. Rust and git are no longer failures when nothing needs them; an installed command that does not start is one.
- Hooks: one dispatcher for four clients, with a notice at the start of a session. Guards set up by `setup` are off until `hooks.json` configures them. Hooks you wired by hand work as before.
- `tools/requirements.txt` pins numpy exactly, with hashes.
- `runkit-experiment`, adapter key `require`: conditions that the log of every run must show (or must not). A run that does not is dropped. Two programs were once
  compared with generated frames and a frame limit on in one of them only; the settings looked right, the logs said otherwise.
- `runkit-experiment` reads clock times (`2026-01-31T12:00:05.25Z`) as the program time of a sample.
- `runkit-compare logs A B`: why did this start die and that one live. The first lines that only one log has and the values that differ, without times, addresses, ids
  and counts. `--runs --bad RE PATH...` sorts many runs into good and bad and names the values that go with bad, with the chance of such a split by luck.
- `runkit-fingerprint source PATH...`: a key over source files that a changed comment or blank line does not move (Rust, the C family, shell, Python).
- `runkit-switches forks --ours DIR --theirs DIR`: two source trees of one program, which switches are on there and off or absent here, with the place on each side.
- `runkit start` says when the memory it reserves is a guess (a kind that never ran, no `--need-mb`), and gives the unused part of a guess back after 45 s when another
  job waits (`[sched] give_back_guess_s`); it was 180 s.
- LESSONS.md: 34 to 45.
- `runkit-machine` (new crate `runkit-tools`): a very light recorder of what a machine does during a run, and which program does it. GPU, CPU, power, clocks,
  fans, temperatures, disks and memory, with GPU time by process, without `sudo` and without starting other processes. `sample`, `record`, `report`, `fields`, `cost`.
  It gives the instructions and cycles of the run, its threads and the other programs, as sum, rate and IPC, and per frame when told how many frames there were.
  Build it with `cargo build --release -p runkit-tools`; the commands below work without it, as before.
- `runkit-experiment`: with `"machine": {}` in the adapter each run is recorded, and `verdict.json` says for each run which other programs used the machine.
- MCP server: `what_used_the_machine` answers from a recording which other programs used the GPU, the CPU and the disks during a run.

### Mended

- `runkit-machine`: a program that ended within 200 ms of a sample lost everything it executed since that sample (instructions, cycles, energy): up to a quarter
  of a run of under a second.
- `runkit`: the file cache in use was counted as 0 by admission when most inactive pages were anonymous.
- Mended, each with an attack that was red before: `runkit-remote-guard` (a folder that holds a share, sshfs, `--opt=PATH`, other letters, `sh -c`), `runkit-timing` (two took a dead
  holder's lock at once; a killed holder set the run free of its lock), `runkit-stall-watch` (a job that ignores SIGTERM, a date in the future), the start of a held command, `runkit-budget-gate`
  (seconds for milliseconds), `runkit-speed-gate` (no time at all), `runkit-compare` and `framediff compare | ranges | judge` (missing or empty = exit 3, no longer "same"), `framediff verdict`,
  `labfarm ci` (a refused checkout), `labfarm build` (artefacts it cannot read, a remote tool that crashed), `labfarm ci rotate` (an empty protect file), hook `block-rm`.
- Mended: `judge --again` took an in-run `alike` reason out and did not ask the guard again.
- Mended: `runkit-machine` counted a family's whole life as new when it had no live member at one reading and got one again (173 cores on an 18-core Mac), and so for a missed process.
- Mended: `framediff sanity --base FOLDER` compared nothing and passed, because it looked for the full path of a picture in the base. It compares by name now, a
  picture without a base is named, and a comparison that compared nothing is exit 3.
- Mended: `^` in `app_run_dir_regex` matched only at the very start of the launcher's output, now at each line.
- Mended: watchers that took their own wait for a stall. After a sleep of the machine, or when they got no core themselves, `runkit-lock` (stall rule), `runkit-stall-watch`
  and `--kill-idle` could end a healthy job, and `runkit health` could call a run red for a line that came in time. Only watched time counts now, and a job that
  wants a core and gets none is not stuck.
- Mended: `runkit running --name X` said yes for another program in a folder like `X Launcher.app`, and a script that waited for the end of X waited for ever. The
  program's path and arguments come from the system now, not from the text of `ps`.
- Mended: jobs waited with "does not fit" on a Mac whose memory was mostly file cache. Admission counts half of the file-backed pages that are certainly active
  (the guards count as before), and on Linux it reads `MemAvailable`; there it saw no available memory at all.
- rdna2-oracle: `v_fma_mix*` reads an inline float constant as an f16 where `op_sel_hi` makes its source one; it read the f32, whose low half is 0.
- Hook `refuse-wide-search.py`: a home folder that does not lie below `/Users` or `/home` is refused too.
- Version numbers: crates and commands all say 0.5.0.

## 0.4.0 (25 December 2026)

Everything since 0.3.0 (18 Dec 2026). First what may break, then what is new, then what was mended.

### May break, or behaves differently

- **Metal 4 only.** All GPU work of the kit needs macOS 26 and a GPU of the Metal 4 family; there is no Metal 3 path any more. Elsewhere the pure
  crates and the other tools work as before, and Metal tests print `SKIPPED` ([table](docs/install.md#which-macos)). To keep Metal 3, stay on 0.3.0.
  - `metalbits::metal`: `track` takes `&MTL4CommitOptions`, `gpu_time` and `gpu_ms` take the commit feedback, `RenderDedup` and `ComputeDedup` wrap MTL4
    encoders and have no buffer and bytes calls. `ArgumentDedup` filters `setAddress` on an argument table.
  - `framediff-metal`: `read_texture` and `record_texture` take an `MTL4CommandQueue`.
  - `dcap.h`: capture with `dcap_before4` and `dcap_after4`. `dcap_before` and `dcap_after` still compile, but capture nothing and say so.
- **`runkit start` and `runkit run` reserve memory.** Without `--class` a job is now `auto`: it starts as soon as it fits beside the others, by the memory
  its kind needed before. It was `heavy`, alone. `--class heavy`, or `[jobs] default_class = "heavy"`, is the old way.
- **A waiting measurement no longer closes the queue without end.** A `measured` or `timing` job stands aside after `[jobs] drain_max_s` (120 s) and lets
  others start; after `drain_patience_s` (1200 s) its turn is sure. `--drain-max 0` or `drain_max_s = 0` is the old way.
- **A measurement during which the GPU restarted is void:** exit 79 for `measured` and `timing` jobs, a warning for others (macOS).
  `[jobs] gpu_void = false` keeps the result.
- **The MCP server's tools have new names,** one per question: `run_job` for `runkit.queue_heavy`, `did_output_change` for `framediff.summary`, and so
  on. A call by an old name answers with the new one. The list is in [agent/mcp/README.md](agent/mcp/README.md).
- **One state folder for all runkit commands,** `~/.metalportkit/runkit`; the shell commands used `~/.runkit`. A lock that an older runkit holds there still
  counts, until 1.0. `MPK_RUNKIT_HOME` names another folder.
- Job files hold no secret values. `runkit jobs relaunch` takes variables named like a token or password from the caller. Clean older files with
  `runkit jobs scrub --apply`.
- `MPK_RUNKIT_BUILD_PRIVATE` (`runkit-sharedbuild`) and the lock settings got their `MPK_` prefix. The first is no longer read without it, the others still are.
- `runkit-heavy-wait` exits 4 when it cannot tell whether the lock is held.
- `ringtrace-read.py` and `ringtrace-query.py` exit 3 on a file they cannot read (it was 1), `ringtrace-bench` exits 2 on an unknown mode (it was 0).
- Version numbers: crates and commands all say 0.4.0. In 0.2.0 and 0.3.0 they still said 0.1.0.

### New in runkit

The freshness gate:

- `runkit-fresh-gate --made FILE --since TIME|STAMPFILE`: an output that is missing, empty or older than the start of the run is refused.
- `runkit-fresh-gate --inside DIR --not-from OLDDIR`: a copied folder with a link into, or a text file naming, the folder it was copied from is refused.

Jobs and the queue:

- `runkit start` and `run`: `--need-mb` and `--cores` for a kind that never ran, `--force-need` to keep a declared number, `--tail N` for the last lines with the
  command's own exit code. `runkit jobs --profiles` shows what each kind needs.
- A reservation that is not used is given back after three minutes. Two red runs that stayed inside a declared need make a job known.
- `runkit quiet`, `queue`, `job ID` and `plan` answer one question each, all with `--json`. The output of a job without `--out` is kept for `runkit job`.
- `runkit jobs --report`, `--watch` and `runkit wait --report`: a job that holds its place while others wait, or runs longer than usual. `--host NAME`
  (repeatable) looks at other machines too, and also reports a job that was newly lost and a machine that does not answer.
- `--after-mark FILE:PREFIX` (run, start, heavy): the job waits for a line of a file and holds nobody back meanwhile.
- `runkit memwatch`: one watcher per machine that stops the biggest process of your folders before memory runs out. Shells, ssh, tmux and the
  programs of `[memwatch] never` are left alone.
- `runkit-lock run --shared`: many holders together, or one alone.
- Slots of a class go by priority, then arrival, and a job that waits for memory does not hold back those behind it.

Checks before and during a run:

- `runkit health` and `--health FILE`: rules for the log, the kernel's counts against the last good run of the scene, lost disks. Exit 80 when a rule breaks, 81
  when it could not judge.
- `runkit-fresh-gate --artefacts FILE`: every built file is the version its source names. `--media PATH`: is it on a disk that can go away.
- `runkit quiet` and the quiet wait name the power source, the power mode and processes that never finished exiting.
- A `timing` or `measured` job records which processes of your folders ran beside it, outside any job (`beside:`).
- `runkit doctor --scripts` finds five more traps, RK005 to RK009. `--report` finds milliseconds without a clock, `--dumps` large files that tools left.

Judging a change:

- `runkit-verdict work BEFORE AFTER`: what a change is worth from counted work, before any timing. A count alone never drops a change.
- `runkit-compare runs A B --under-test NAME`: every condition that differs, and no verdict when one is not under test.
- `runkit-experiment`: the adapter keys `work` and `gpu_errors` refuse arms that did different work and drop runs with GPU errors.
- `runkit-critpath`: `waste` (an exact partition of a thread's time), `threads` with `--config`, `--split` and `--out`, `stretches`, `wakes`, `profwin`, `export`, `options`
  and `record`.
- `runkit-passtimes`: render pass time by program. `runkit-gpucap profile`: cost, instructions, registers and spill of each shader of a capture.

### New in the other tools

- `ringtrace-query.py`: `--per EVENT` divides counts and sums by the records of an event (per frame, say); `--hex` prints fields in hex.
- `ringtrace-collect`: `--flush-ms` lets a reader follow a living run, `--stale-secs` waits out an object that a dead program left, SIGTERM and SIGINT finish the file.
- `dcap-replay`: candidates as compiled libraries (`--lib`), several at once with timings in turn, `--repeat`, `--steady`, `--dump` for each candidate, and
  `--synthetic` inputs without a capture (`--special` adds NaN and infinities).
- dcap captures from a Metal 4 backend. Static samplers are captured and replayed, and the captured program's id is recorded (`dcap_note_source`).
- `dcap-replay` refuses what would mislead: a bundle that cannot be faithful, a library of another program (`--sibling` allows it), addresses that name nothing
  (`--zero-unmapped` reads zeros), and any run that the GPU did not finish (exit 4). `DCAP_LOG_COMMITS` lists every commit with its times.
- `metalportkit commands [WORD]` lists the commands. `metalportkit doctor` runs the Metal compiler instead of looking for its file.
- `labfarm runkit HOST -- ...`: jobs and queue of another machine. `framediff judge --json`, `revfacts q --json --words`, and `--json` in more runkit commands.
- `agent/bin/agents-stale.py`: sub-agents that stand still.
- `rdna2-decode` has a README, [docs/status.md](docs/status.md) says what was tested where, and all pictures were drawn again.
- LESSONS.md: 24 to 33, on contended synthetic benches, counting work by kind, small dispatches, start gates of tests and queues.
- `tools/doc-check/doc-check` runs in CI: names in the documents that the code does not have, and versions that disagree.

### Mended

- `runkit-heavy-wait` said "free" beside a running heavy job when `MPK_RUNKIT_HOME` was not set. It also removed the lock file on macOS.
- Hook `refuse-heavy-while-timing.py`: the example settings blocked every `cargo build`, because they asked `labfarm timing status`, which is gone. It asks
  `runkit-timing status`. Change `timing_check_cmd` if you copied the example.
- Hook `block-rm.py` sees a command inside `sudo bash -lc '...'`.
- runkit: a queued job whose caller went away was recorded as lost and never ran. `runkit start` could say `queued` for a job that was already admitted.
- `runkit quiet` could pass without a single sample on a slow machine, and `runkit-experiment` cut short blocks there.
- `runkit-critpath`: a wait that ended by a timeout, and a loop that waits for all workers, were charged to the wrong thread. `threads` says when a machine gives no
  counts (exit 4), as virtual machines do.
- `runkit-lock watchdog` could hang in `lsof`; it has a limit now (`MPK_RUNKIT_LOCK_LSOF_S`, 10 s).
- `runkit-ssh`, `runkit-heavy-wait` and `runkit-sharedbuild` answer `--help`.
- ringtrace: several producers that start together on one stale or fresh object no longer disturb each other.
- dcap: textures and samplers shared one id map in the replay, and a texture was written before it was resident, which could restart the GPU. The manifest
  no longer has `unmapped.root_pointers`; it counted the pointers that were found.
- Settings: Python 3.9 and 3.10 read one-line inline tables, such as `runkit_env` of labfarm.
- `framediff judge` works with an installed `runkit-compare`, which is a shell wrapper.
- `ringtrace-bench` and `probejack-ctl` name all their modes and levels.

## 0.3.0 (18 Dec 2026)

- `ringtrace-query.py`: `--after EVENT[:K]` and `--window-s S` start the measured window at an event.
- `revfacts sync-rea` writes names, comments and bookmarks into a reverse-engineering project: only what is missing, `--dry-run`, prefix `mpk_` or your own.

## 0.2.0 (18 Dec 2026)

- Typed events with named fields: `ringtrace::event!` and `pj_record!` in Rust, `PJ_RECORD` in C. The schema is in the trace. `declare_event!` shows probes that never fired.
- `ringtrace-query.py`: filter, 3D box, group by caller, CSV; also an MCP tool.
- `ringtrace-read.py`: `--ids` and `--f32x2`.
- Skill `add-a-probe` and [docs/add-a-probe.md](docs/add-a-probe.md).

## 0.1.0 (18 Dec 2026)

First public release, MIT: runkit, probejack, ringtrace, framediff, inputtape, metalbits, the RDNA2 decoder and oracle, cachekey, siltune, revfacts, labfarm, the agent
kit (skills, MCP server, hooks), `install.sh`, `metalportkit doctor`, and 23 lessons.
