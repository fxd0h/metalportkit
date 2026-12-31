# runkit-tools

`runkit-machine` records what a machine does while something is measured, and which program does it: GPU, CPU, power, clocks, fans,
temperatures, disks, memory. It exists because a browser with an animated page can take half of the GPU during a measurement, and
nobody sees it afterwards. It needs no `sudo`, starts no process of its own and costs about 0.04 to 0.1 % of one core.

```sh
cargo build --release -p runkit-tools            # from the checkout; tools/runkit/bin/runkit-machine finds the binary
runkit-machine sample                            # one line about now
runkit-machine record --out run1.tsv -- ./my-benchmark
runkit-machine report run1.tsv
```

The report has a table (mean, median, p95, worst) and plain lines such as `Browser (page-gpu) used 31 % of the GPU for 12 of 30 s`.

One of the pieces of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and
measuring the result. Component `runkit`, layer L4: a process, never linked into the program under test.

## What it owns

- `sample [--window S] [--json]`: two readings S seconds apart, as one line or one JSON object.
- `record --out FILE [--every S] [--period GROUP=S] [--for S | --pid PID | -- COMMAND...]`: samples into a file until the command or the
  process ends, the time is over, or SIGTERM or SIGINT comes. The exit code is the one of the command. A file that exists is refused.
- `report FILE [--from T] [--to T] [--own NAME] [--frames N] [--all] [--json]`: one stretch of a recording. `T` is `+12.5` (seconds from the start),
  a UTC time, seconds since 1970, or `up:SECONDS` on the clock of `mach_absolute_time`, so it can be laid beside a program's log.
- `fields`: every value of this machine, where it comes from, or why it is not available.
- `cost`: the CPU time of each group of readings on this machine.

## What it reads

| group | values | from | interval |
|---|---|---|---|
| cpu | busy % in all and by core kind, load, thermal pressure | `host_processor_info`, `notify` | each sample (5 s) |
| gpu | device, renderer, tiler %, memory | the driver's counters in the IOKit registry | each sample |
| gpu-procs | GPU time by process | `AppUsage` of the GPU's clients in the IOKit registry | each sample |
| gpu-power | power, clock, active % | IOReport, GPU driver | 10 s |
| power | CPU, neural engine and memory power; clock and active % of each cluster | IOReport, power manager | 30 s |
| procs | CPU time, instructions, cycles and disk bytes by process | `proc_pid_rusage`, resource coalitions | 30 s |
| run | instructions, cycles, IPC, CPU time, energy on the processor of the watched program and all it starts | `proc_pid_rusage` | each sample |
| threads | the same for each of its threads, with the thread's name | `proc_pidinfo` | 30 s |
| disk | MB/s, operations, time of operations, for each physical disk | IOKit registry | each sample |
| mem | free, file cache, compressed, swap and its traffic, pressure | `host_statistics64`, `sysctl` | each sample |
| fans | rpm, lowest, highest, mode; power of the whole machine | SMC | 10 s |
| temps | hottest of 8 keys `Tp..` and of 8 keys `Tg..` | SMC | 30 s |
| state, space | power source, the mode that is set (`power.mode`) and the one macOS applies (`power.applied`); free space | IOKit, `notify`, `statvfs` | 60 s |

All but the momentary values are differences of counters that never stop, so a longer interval loses no work, only when in the
interval it was done. The start and the end of a recording read everything: the mean over a run is right for short runs too.

On Linux it gives CPU, load, `scaling_cur_freq`, memory, disks (with real busy time), CPU and disk bytes by process, and fans, thermal
zones and `gpu_busy_percent` where the kernel has them. Power and GPU time by process are not available there.

## What it does not do

- It does not judge. Whether a machine is quiet, or a run void, is the business of `runkit quiet`, `runkit-contention`, `runkit-thermal` and
  `runkit-experiment`; the first two ask this recorder for names.
- `power.applied` comes from the notify states `com.apple.system.highpowermode` and `lowpowermode`, which Apple documents for no program. A name that
  nobody publishes reads 0, so `automatic` from two zeros cannot be told from that.
- It sets nothing: there is no code that writes a fan, a clock or a power mode.
- A value that cannot be read is not available, with the reason. It is never 0.

## Energy

macOS keeps the energy of every process and thread on the processor (`ri_energy_nj`), in the same call that gives the instructions. `report` gives the
joules of the run, the mean watts, the share on the fastest kind of core, mJ a frame with a frame count, and joules in the table of threads.

- **Not in it:** the GPU, memory, the neural engine, and **work that another process does for the program**: it is billed to that process. A
  `say` writing a file was billed 2.5 J itself while the speech service `MauiAUSP` used 8 to 10 J for it: about a quarter of the work in the run. Look at the rows of the services.
- The GPU is not billed by program. `power.gpu_w` is the whole GPU: it stands for one program only while no other uses the GPU.
- A child whose whole life lies between two readings of the run is not counted, neither its instructions nor its energy.
- What one instruction costs depends on the clock and the kind of core. Under load on an M5 Max, twice the work of a fixed loop took 2.1 to 2.2 times the joules.
  Compare two sides by turns, not two runs.
- `power.cpu_w` (the power manager) stands still on some systems (M5 Max, macOS 27.3: every CPU counter). It is then not available, never 0.

## Instructions

The kernel counts the instructions and cycles of every process, so reading them costs the program nothing. For the command of a
recording, or `--pid`, `report` gives the sum, the rate, the instructions for each cycle (IPC) and the share on the fastest kind of core;
for other programs the sum and the IPC of each; and a table of the busiest threads of the run. A frame count makes it all per frame:

```sh
runkit-machine report run1.tsv --from +20 --to +80 --frames 3100
runkit-machine report run1.tsv --frames-log run1.log --frames-re '^frame ([0-9]+)'     # a whole recording of a command
```

- A child process or a thread that ends takes what it did since the last reading with it. The command itself does not: its counters are
  read once more after it has ended.
- **Instructions of the GPU are not available.** No counter of executed GPU instructions was found that another program can read: IOReport
  and the IOKit registry have none, and Xcode's profiler reads its own. The nearest figure is `gpu.active_cycles_g_s`: active time by
  clock, for the whole GPU as one and for all programs together. It says how long the GPU worked, not how much it executed.
- On a virtual machine the counters stand at 0; the values are then not available. On Linux they are not read.

What to know about single values:

- IOReport, the SMC and resource coalitions are not documented by Apple. They are looked up at run time and may be missing.
- **CPU power** is the counter `CPU Energy`. The power manager publishes it every 1 to 2 s, so no value covers less than 10 s. Beside
  `powermetrics` under the same loads for 40 s it was 4 % higher; clocks, active % and GPU power agreed within 0.5 % (M5 Pro, macOS 27.3).
- **Cluster clocks** are those the cluster ran at, not the state its cores asked for; under heat they differ (4236 and 4608 MHz seen).
- **GPU %** of a process is time on the GPU. Work of two programs can overlap, so the shares can add up to more than 100.
- **Temperatures** carry the raw SMC keys. Which part of the chip a key belongs to is not documented.
- **Processes of other users** cannot be read one by one without root. Their coalition can, and a service is usually alone in its own. What
  remains, with processes that ended between two readings, appears as `short or unreadable processes of the family of X`, and the
  kernel's share as `cpu.no_name_pct`.
- A disk that is attached during a recording is not in it. Network volumes are not disks here.

## What it costs

Measured with `runkit-machine cost --n 30` (the run and its threads with `--pid`) on an M5 Pro (macOS 27.3) with other work on it. On an idle machine the same readings run at a low clock and take up to twice as long.

| group | CPU time of a reading | interval | % of one core |
|---|---|---|---|
| cpu | 46 us | 5 s | 0.0009 |
| gpu | 68 us | 5 s | 0.0014 |
| gpu-power | 517 us | 10 s | 0.0052 |
| gpu-procs | 186 us | 5 s | 0.0037 |
| power | 4675 us | 30 s | 0.0156 |
| run (one process with 200 threads) | 117 us | 5 s | 0.0023 |
| threads (200) | 215 us | 30 s | 0.0007 |
| procs | 2243 us | 30 s | 0.0075 |
| disk | 50 us | 5 s | 0.0010 |
| mem | 19 us | 5 s | 0.0004 |
| fans | 176 us | 10 s | 0.0018 |
| temps | 273 us | 30 s | 0.0009 |
| state, space | 343 us | 60 s | 0.0006 |
| all | | | 0.042 |

The power manager measures all its channels again whichever one is asked for, which is why CPU power has the longest interval. Text is
held in memory and written every 30 s without `fsync`; a `kill -9` loses at most that. The last line of a file says what the recording cost.
`tools/runkit/test/machine_effect.py` runs a GPU and a CPU load with and without the recorder and compares them.

## Settings

Flags only. `MPK_RUNKIT_MACHINE_BIN` names the binary that `runkit-machine` starts. `MPK_RUNKIT_TEST_ABSENT` is for tests: it takes interfaces away.

## Formats

`runkit.machine 1`: text, one row a line, fields separated by tabs. First line `# runkit.machine 1`, second line the meaning of the rows. Then,
by the first field:

| row | fields |
|---|---|
| `m` | a name and a value about the recording (chip, system, interval, start on both clocks) |
| `f` | a column: number, key, unit, group, interval in s, which end is bad (`high`, `low`), note, why it is not available |
| `s` | a sample: ms awake, UTC ms, ms slept since the last one, then the columns in order; an empty cell was not read |
| `g` | a program on the GPU: ms awake, length of the interval, pid, %, role, process, application |
| `c` | a program on CPU and disks: ms awake, length, pid, % of a core, MB/s read, MB/s written, kind (`process`, `family`, `rest`), role, process, application, counts |
| `r` | the run: ms awake, length, processes, CPU ms, counts |
| `t` | a thread of the run: ms awake, length, pid, thread id, CPU ms, name, counts |
| `e` | the end: ms awake, UTC ms, reason, and what the recorder cost |

Counts are six fields: instructions, cycles, the part of both on the fastest kind of core, then nJ and the nJ of that part (empty where
not billed; recordings made before have four). The role is `run` for the recorded command (or `--pid`) and what it started, `recorder`, or `other`. A file without `e` was cut short, and the report
says so. JSON: `runkit.machine-sample 1`, `runkit.machine-report 1`, `runkit.machine-field 1`, `runkit.machine-cost 1`.

## Exit codes

0 done; 1 no sample in the asked stretch; 2 usage; 3 not a recording; 4 the file cannot be written, or exists; 125 the command cannot be
started; else the code of the command.

## Thanks

The names of the IOReport calls and the layout of the SMC call are known from open tools such as `macmon`, `socpowerbud` and `smcFanControl`. No code of
theirs is here.
