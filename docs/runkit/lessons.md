# Lessons from porting work (Dec 2026)

Generic rules and the small tools that enforce them. No project data here: names, addresses and hashes belong in the
project's own config. Tests: `tools/runkit/test/test_lessons.py` (also run by `runkit/test/selftest.sh lessons`).

## 1. Config parity between two builds or hosts: `runkit-parity`
Every build logs one line at startup: `EFFECTIVE key=value ...` (build identity, profile, normalised argv, sorted
environment `env=K=V,K=V`). `runkit-parity A.log B.log --allow allow.tsv` compares the last such line of each log. Exit 0 equal or only
allowed differences, 1 other differences, 2 a line is missing (a missing line is a failure, not a pass), 3 allowlist invalid.
The allowlist is TSV `key<TAB>reason`; a row without a reason is rejected. A deliberate difference is accepted only with
`--waive REASON --waiver-log FILE`, which appends a row; run launchers must call it a few seconds after start and kill the run on exit 1.
Why: a config error between two builds wastes hours because nothing looks wrong.

## 2. Runaway GPU work: `runkit-gpusane`
- A command buffer that exceeds N seconds is a runaway. `runkit-gpusane cb LOG --max-s N` lists them from a log with `cb=<id> <ms> ms` lines
  (`--regex` for another format). In the program, time every command buffer (GPU end minus GPU start) and trip at N.
- Lesson: aborting the process does NOT free a GPU channel that never completes; the machine can need a reboot. A guard must trip before the
  buffer becomes unending, and the only reliable stop is not submitting it. Keep a per-submit note (programs in encode order, grid sizes)
  in the guard slot so a trip names its suspect; make sure the note is not truncated (a note that ends early hides the culprit).
- Indirect dispatch arguments come from a GPU buffer: validate them before use (clamp, or refuse). `runkit-gpusane indirect X Y Z`
  flags values over the device limit or a threadgroup total over a bound; uninitialised patterns (0xdeadbeef) are the typical case.
  A clamp that never fires in a hanging run refutes "garbage arguments" as the cause: keep the clamp, look elsewhere.
- A run must use the build you think it uses: refuse a binary missing a marker string of the safety feature (`runkit-fresh-gate`).

## 3. Guest-stack clobber class: `runkit-stackcheck`
In a recompiler or lift host, a host-to-guest call that starts at the thread's stack top (or at a stale saved top) overwrites live guest
frames: the callee's shadow space and stack arguments sit above its entry stack pointer. It bit three times in one project, in different places.
Rule: a new guest call must start strictly below the lowest live guest stack pointer of that thread: `new_rsp < live_rsp`, where
live = min over the thread's current import-call frame, the innermost running lifted code, and any callback frame. Nested hooks must restore the
enclosing hook's top, not the thread's original top. Add the assertion to the single funnel function all host-to-guest calls pass through;
log each violation as `thread<TAB>new<TAB>live` and run `runkit-stackcheck` on the log in tests. Audit by listing every host-to-guest path and its start pointer.
Symptom to recognise: a saved register in a caller frame changes between two calls with no write by the caller.

## 4. Lift coverage gaps: `runkit-liftgaps`
Do not die on an unresolved indirect target. Park the thread, log `unresolved guest target 0x..` and append `0xADDR<TAB>count<TAB>context`
to a recorder file (append-only, one process-wide file, dedupe on read). `runkit-liftgaps FILES... [--known lifted.txt] --out gaps.tsv` merges
logs and recorder files into a sorted list that feeds the next lift round as extra entry points. Distinguish "outside every image" (data
or a bad pointer) from "inside an image, not a function start" (a missing entry: add it to the lift).

## 5. Counter window-boundary artefacts: `runkit-windows`
Per-window counters (frames of audio per second, events per second) written from a callback show a +d / -d pair when one
quantum straddles the window edge (for example 47520 followed by 48480 around 48000). That is not a loss. The first window of a stream is
partial. Rule: never call a window a dropout unless the dip is unpaired or an independent counter (underrun count, ring-empty count) agrees.
`runkit-windows` labels each window OK, PAIRED, START or REAL and exits 1 only for REAL. Do not correlate paired deviations with other signals.

## 6. Scene-triggered capture across hosts: `runkit-trigger`
Hosts boot at different speeds, and a program can load a different place each time even from the same save. Do not capture at an absolute frame:
trigger on a scene or story event in the log plus N frames. `runkit-trigger LOG... --event RE --after N` prints the frame for each log. A capture-replay
tool may not reproduce every draw (some calls are not replayable): the live dump of the same frame, in the running process, is the truth;
treat the replay as a diagnostic only.

## 7. Black screen and frame limiter: `runkit-verdict`
- A picture is black only if EVERY display plane is black (final colour, UI/overlay, and any plane the platform composes). `black PLANE=FRAC ... --expect N`
  returns exit 3 (NA) when fewer planes were measured than expected: a check that did not look at everything proves nothing.
- Name what limits the frame rate before tuning: HOST-CAP (display or limiter of the host, interval = 1/cap with CPU and GPU under 90 percent of it),
  TITLE-CAP (the program's own cap), GPU, CPU, UNKNOWN. `limiter --cpu-ms --gpu-ms --interval-ms [--host-cap F] [--title-cap F]`.

## 8. Cache fingerprint: `runkit-fingerprint`
A cache key must contain only inputs that change the cached bytes, and each must carry evidence (the code line that reads it on the translation
path, or a measured A/B). A setting that is not cache-affecting must never change the key: otherwise a harmless flag costs a cold cache.
Manifest TSV `input<TAB>cache|noncache<TAB>evidence`. `check` fails on any row without evidence; `key MANIFEST VALUES [--strict]` hashes the cache
rows only and, with `--strict`, fails on values nobody classified.

## 13. Waiting for a run: `runkit-waitfor`
Never wait with `while pgrep -f PATTERN; do sleep 5; done`: the waiting shell's own command line contains PATTERN, so `pgrep -f` matches the
waiter and the loop never ends (7 hours lost this way). Wait on a pid or a done-file: `runkit-waitfor --pid N` or
`runkit-waitfor --file RUN.log [--done-regex DONE] [--fail-regex 'REFUSED|PARITY FAIL|BUILD-FAIL'] [--timeout S]`.
Exit 0 done, 3 failed (the matching line is printed: a run that refuses early ends the wait at once), 4 timeout. A zombie pid counts as gone.

## 14. Per-unit cost drift: `runkit-cost-drift`
A cost per unit (ms per MiB, ms per item) that grows 3x across a run while the work per row stays flat is a drift, not load. Input: a log plus two
regexes (time field, work field) or a TSV with column numbers. Output: ms/unit per window, the slope, and DRIFT / FLAT (WORK-VARIES when the work itself changed).
Cause found in practice: frame-critical parallel work ran on a thread pool of background QoS (utility class). It was fine while cores were free and
starved once the main workload filled the performance cores. Fix: run frame-critical helpers at the QoS class of the frame, not at utility.

## 15. Lockfile in a translation-cache key: `runkit-fingerprint lockkey`
If a translation or shader cache key hashes the workspace lockfile, drop the workspace's own crate entries entirely (name, version and dependency lists
are wiring, not translation input). Adding one internal dependency changed the lockfile and emptied a whole shader cache. `runkit-fingerprint lockkey Cargo.lock`
keeps only `[[package]]` blocks that have a `source` line (external crates) and hashes those; internal version bumps and new internal dependencies leave the key unchanged.

## 16. Native write tracking by page protection (doc only)
(a) Unwatch order: make the page writable BEFORE clearing the "watched" mark. A write in the gap between the two faults with no owner. Keep an
"ever armed" bit per page and resolve any fault on such a page, even when it is no longer marked watched.
(b) Kernel writes (`read()` / `pread()` into a protected page) do not fault: they fail with EFAULT. Open (unprotect) the destination pages before every
host-side read into tracked memory, on every platform and every I/O path, not only the one that was seen failing.

## 17. A/B switches read once cannot be flipped (doc only)
A switch cached at first use (`OnceLock`, a static initialised on first read) cannot be flipped in-run: both arms of an in-run A/B then run the same code and
the comparison means nothing. For in-run A/B, make the key hot (read on each use, or from an atomic that the flip updates) and record the flip as in `runkit-ab-read`;
prove it by a counter that differs between arms.

## 18. Shared build state per base commit for parallel agents
N agents each building their own worktree recompile the whole workspace: cargo fingerprints and compiler caches key on the absolute source path, so a per-worktree
path misses even when the code is identical. Mirror every agent's sources into ONE path per base commit (`base-<merge-base>`), with one target dir, so only the
crates that differ between agents rebuild. Rules: (a) rsync with `--checksum` and no `-t`: unchanged files keep their mtime, changed ones get a fresh one;
(b) the sync runs INSIDE the build lock: outside it, two agents rewrite the shared mirror under each other; (c) keep results per agent (copy the finished
binary to an agent-named folder, since the next build into the shared target replaces it); (d) a no-op build leaves the binary older than the build start,
so do not use "newer than start" as the proof of a fresh binary there; (e) print one line per build (mode, base, crates rebuilt) so a miss is visible.
Tool: `runkit-sharedbuild --src <wt> --root <dir> -- cargo build -p <crate>`; opt out with `MPK_RUNKIT_BUILD_PRIVATE=1`.

## 24. A timeout has no waker: `runkit-critpath`
A System Trace names a "made runnable by" thread for every wake, also when a timer ended the wait: it is the thread that happened to be on the core
that took the timer interrupt. A chain built on that column alone charges a sleep to a stranger, often a thread that has nothing to do with the
frame. Three signs say that nobody woke the sleeper: the row's note says "made runnable by a timer expiration"; its system call returned ETIMEDOUT
(the psynch calls return it inside a packed value); the named thread's core was in an interrupt at that instant.

## 25. A wait for all belongs to the last one: `runkit-critpath --merge-us`
A thread that waits on a condition variable until N workers are done is woken by each of them, checks the count and blocks again within a few
microseconds. Read wait by wait, the time is spread over all finishers in the order they end, and a fast worker looks guilty of the time in which the
slow one was still running. Blocks at one wait site (same functions in the backtrace) with less than --merge-us of running between them are one wait,
and the thread that ends the loop is its cause.

## 26. Synthetic inputs can make every thread write the same place (doc only)
Constant or random root data often sends the output coordinate of every thread to a few texels. In one case that contention was 80 to 94 % of the
measured time, and it hid how the shader scales with GPU cores. Before you trust such a bench, move the writes out of the texture (or give each
thread its own texel) and time it again. If the time falls a lot, the first number was about the writes. Check that the outputs are equal in a
separate run with the writes in place, and keep one changed shader that must fail that check.

## 27. Count work by kind when the gain is too small to time: `runkit-verdict work`
A change that saves a tenth of a millisecond does not show in a noisy frame time. Count it by kind instead: ALU, memory reads, texture reads, spill,
registers, atomics, barriers, copies, wakes, each times its calls per frame. If one kind falls, none rises and the output is equal, the change does
less work. If a costly kind rises, only a timing decides. The total misleads: a shader that rebuilt its resource handles where it used them had 16 %
more instructions and took 0.56 times the time, because the spill went away. Report "less work, counted", not "faster".

`runkit-verdict work BEFORE AFTER` does this from two count files of any producer and finds the kinds by itself (`--kinds` lists them). One-line verdict
first, then one page; `--json` holds the same. Two folders give the result over a set: how many programs change, and in how many some kind rises.

| verdict | when | exit |
|---|---|---|
| ACCEPT | some kind falls, none rises, output proven equal, AFTER comes from a build | 0 |
| POTENTIAL | the same, but AFTER was made by an experiment | 3 |
| REJECT | the output differs; the only verdict that drops a change | 1 |
| NO-LESS-WORK | work only rises: the count does not support it; only a timing can. It names the rises | 3 |
| TIME-DECIDES | kinds fall and others rise; it names the rises and a short timing | 3 |
| NOT-ENOUGH-DATA | an input is missing; it names the input and the command | 3 |

    # produced-by: build: b42, SWITCH=1
    instructions<TAB>980
    device loads<TAB>80
    loop body<TAB>device loads<TAB>4          (a region: needs --loops 'loop body=N')

What it guards against, each seen in practice:
- A hidden kind. Every listed kind fell and the total did not follow. What the total holds and no kind explains is the kind `not itemised`, UNKNOWN;
  a name that the tool does not know is shown as UNKNOWN too. Without a total nothing is accepted (`--complete WHY` says that the list is whole).
- Counts of a program that no build makes. An experiment that rewrote the program looked good; the real switch changed almost nothing.
- Spill bytes that fall while spill reloads rise. A program that spills needs both.
- A phase that the total leaves out (work moved to a function that runs once per dispatch). It is listed, and blocks the verdict until it is counted.
- A count in a loop. Give regions and `--loops REGION=N`; without them each instruction counts once and the page says so.

The place (`--frame FILE`, or `--waste waste.json --link NAME` from `runkit-critpath waste`) changes what the saving does, never the verdict: off the
critical path it does not show until the longer path is gone, beside other work it can be hidden, before a wait it moves the wait. Milliseconds appear only as
an upper bound, and only when a measured share of the frame is given.
Limits: a rise and a fall are never weighed against each other, so most compiler changes end in TIME-DECIDES. NO-LESS-WORK does not mean "slower":
a program that waits for memory can take the same time with a third more instructions. The factor of contention is not in a count.

## 28. Small dispatches: overlapped and in series are two different numbers (doc only)
A dispatch of a few threadgroups behind a barrier pays the full latency of one group while most cores wait. Two real shaders on a 40-core GPU, with
synthetic inputs (medians of 8), cost 8 to 22 us each in series and 1 to 11 us overlapped up to 240 threadgroups, and about the same both ways from
920. A bench with an empty kernel gives a much lower cost per barrier. Time the real shader both ways, at the sizes the application uses.

## 29. Threads against processes: the same start gate for both (doc only)
To compare N threads in one process with N processes, every worker of both sides must wait at the same gate, one that all of them can see: a
start file, a shared-memory flag or a semaphore with a name. A barrier inside one process aligns its threads and nothing else, so the processes
start one after another while the threads start together. Part of the process run then has fewer workers in it than the label says. In one
comparison this left a "20 % of the cost is still shared" that was only the uneven start. Record the first and last start time of the workers
and reject a run whose spread is large beside the measured time.

## 30. A mutant control must prove that the mutant ran (doc only)
A control that breaks the code on purpose and expects the check to fail proves nothing until the fault is in the binary that was checked. A
mutant built after the source had been restored "passed", and it was the unchanged program. Best is one binary with the fault switched on by an
environment variable: nothing is rebuilt between the two runs, and the program prints a line when it takes the faulty path, which the control
requires. When the fault has to be compiled in, verify the artefact itself (a marker string that only the mutant has, or a hash that differs
from the clean build) before the result counts.

## 31. Split a corpus test into parts inside one slot (doc only)
A test that walks a large corpus on one thread holds its queue slot for as long as one thread needs, while the other cores are free and every
job behind it waits. Split the cases into parts that run at the same time inside the job's one slot (by index modulo the part count, or by
file), and check that the parts together ran the same number of cases as before. One such test went from about 26 min to 3 min 24 s with the
same cases. A part that fails must fail the whole job.

## 32. Protect the machine, not the command (check: `runkit memwatch`)
`runkit-guard --wired-guard` stops the command it started. Five copies of a GPU test started by plain ssh wired almost
all the memory of a 24 GB machine and it panicked: no guard saw them. One watcher per machine reads the same floors and
looks at every process, but it may only stop what is yours (executable or working directory under a configured root, no
default root), because a watcher that can stop anything is a second hazard. Test it with fake memory figures, and let the
watcher under test see only the test's own processes: then a seeded ownership fault cannot reach a real program.

## 33. An idle worker can be a worker without a core: `runkit-critpath stretches`
A sampling profiler shows running threads. A pool with 2 of its threads running looks like a pool without work in three different cases: nobody gave it work, a
wake is on its way, or the threads are ready and the system gives them no core (other threads have a higher class, or the chip takes cores away when it is
hot). The cures are opposite, so do not redesign the job graph before the split. `stretches` reads the thread states of a System Trace and splits the time
with few running workers into `no core`, `waking` and `asleep`; the rows add up. Its selftest gives two traces with the same threads running at every
instant and asks for different answers.

## 34. One start dies, the next one lives: `runkit-compare logs` (25 Dec)
One start in three died. The logs of a good and a bad start differ in every line (times, addresses, ids), so nobody saw the one difference that counted: the
system had put the program's image at another address, and one check knew only the usual one.
- `runkit-compare logs GOOD.log BAD.log` leaves out times, addresses, ids, order and how often a line comes, and prints the first lines only one log has, and
  the values that differ.
- `runkit-compare logs --runs --bad 'RE of the fault' RUNS/*` sorts many runs into good and bad and names the values and lines that go with bad. It reads only what
  came before the fault. `luck` is the chance of such a split among equal runs, and `tried` how many were looked at: with one bad run nothing is beyond luck, so
  read the list as candidates and try the first ones. `beyond_luck` counts what is left after that correction.
- What goes with bad need not be its cause. Set the value yourself, both ways, before you say so.

## 35. A comment is no input: `runkit-fingerprint source` (25 Dec)
A cache key over source files changed with a comment, and ten minutes of made work were void. `runkit-fingerprint source PATH...` prints one key over the code of
files and folders without comments and blank lines (Rust, C, C++, Objective-C, Metal, shell, Python). Strings that look like comments stay in. A file it cannot be
sure about counts byte for byte and is counted as `whole`; `--list` says why, and shows which file moved the key. A `[cache] key_cmd` can call it.
Line numbers in messages (a panic, an assert) are not part of the key: they may be those of the older build.

## 36. A watch that mistakes its own wait for a stall (25 Dec)
A thread of low priority watched a program and reported "stalled for 2 s". The program was fine: the watcher had got no core for 2 s and read its own gap as the
program's. The same happens after a sleep of the machine. Rules for every watcher:
- Judge by the clock of the watched thing where it has one: the time it writes with each frame or step, not the time at which you looked.
- Where it has none, count only watched time: a gap between two looks adds as much as a normal look, never the whole gap. The first look after a gap never kills.
- A process that is ready to run and gets no core is waiting for the machine, it is not stuck.
- Test it with a watcher that is itself stopped (SIGSTOP on both, then SIGCONT on the watcher first), and keep the control: what really stands still is still found.

`runkit health` (`must ... within`), the stall rule of `runkit-lock`, `runkit-stall-watch` and the idle watchdog of `runkit run` follow this. When health could not
judge a rule because it stood still itself, the run is VOID. `runkit-stall-watch --once` has no look before it and cannot know. A wall cap (`--cap`, `--max-hold-min`)
is wall time on purpose.

## 37. The defaults of a fork: `runkit-switches forks` (25 Dec)
Two trees of one program had grown apart by hundreds of commits. The commits did not say which mends the other tree runs by default and ours only has, or has not at
all; the switches did. `runkit-switches forks --ours DIR --theirs DIR --prefix OUR_ --their-prefix THEIR_` lists them with the place on each side. Read each place before
you take one: the default is read from the text, and a switch that is off here may have been replaced by something else, or be off for a written reason.

## 38. A checker counts once it was seen to fail (doc only, 25 Dec)
A slow check was replaced by one that takes seconds. "It finds nothing" is what a broken checker says too. Before the old one goes:
1. Plant faults of every kind the old one finds, also at the edges (first and last byte, a file of another type, a match over a block border), and see each one found.
2. Run both on one whole real tree and compare the findings, not the counts.
3. Keep the planted faults as the new checker's test, and let it fail when it read no file.

## 39. The counter that nobody feeds (doc only, 25 Dec)
A test called the function that counts frames, read the counter and was green. The real program never called that function: every check that hung on the counter
stood still. A test of a counter needs a second half: in the real program, or in a test that goes in by its entry, the counter moves. A check that reads a counter which
never moved says "not measured", never "good".

## 40. First show the fault, then the mend (doc only, 25 Dec)
A mend was judged by a scene in which the fault did not appear without it either. Run the unchanged program in that scene first and measure the fault: a number or a
count, not a look. When it is not there, look for another scene. The same holds for a rare fault: a mend for one start in three needs enough starts that luck would
have shown it (8 of 8 good starts happen by luck in 4 of 100 tries). And write with each number which build it belongs to, read from the program that ran, not from the
folder it should have come from: a build made meanwhile gives a right number for the wrong program.

## 41. File cache is not memory in use (25 Dec)
On a 24 GB Mac jobs waited ten minutes for memory while the system called 81 % free; after `purge` they started at once. Free, inactive, speculative and purgeable
pages leave out the file cache on the active list. File-backed plus anonymous pages equals active plus inactive plus speculative, so file-backed minus inactive
minus speculative is certainly active. Admission counts half of it: the system does not say which of these pages are dirty or are the code of running programs.
The guards that stop jobs count as before.

## 42. Rehearse the experiment (25 Dec)
Two series in one evening gave nothing: every run failed for the same reason. The expression for the run folder began with `^` and the folder was not on the first line
of the output; and the cache kept the stamp of the last arm prepared, so the arms before it were refused at the start. The static check could not see either, because it
starts nothing. One short run through the whole adapter shows both in the time of one start: `runkit-experiment rehearse`. A run log you already have shows
most of it in a second: `rehearse --from LOG`. And a series whose second run is void for the same reason as the first has nothing more to say: it ends there.

## 43. Three repeats that were one (25 Dec)
A GPU profile was repeated three times and every time of every pass was the same to the nanosecond. The tool behind it had kept its first answer for the session. The spread
was zero, and every difference would have counted as "beyond the repeats". Real times of one unchanged pass differ in the fourth digit. Repeats that are equal to
the last digit count as one, and a repeat starts from a new session or process.

## 44. The comparison that compared nothing (25 Dec)
A picture check took a folder of base pictures and looked each picture up by its full path. No path was ever found there, so nothing was compared, and the answer was OK. A
check says how many things it compared, and zero is an error. The test for it: a planted difference has to be seen through the command, not only through the function.
## 45. Prove the guard first (25 Dec)
A condition on the drawn size matched a line in which the program told of its last start. It refused a good run, and a run at another size would have passed. The condition
looked right, and no reading of it showed the fault. Two logs did: one it must let through, one it must refuse, in each of which the last start had another size than this one. So the engine asks
for both before it starts anything, and judges them with the code that judges the run.
