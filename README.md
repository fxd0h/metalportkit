![metalportkit: four small tools, for events, pictures, timing and pass graphs, plugged into one chip](https://raw.githubusercontent.com/fxd0h/metalportkit/main/docs/assets/banner.webp)

# metalportkit

[![ci](https://github.com/fxd0h/metalportkit/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/fxd0h/metalportkit/actions/workflows/ci.yml)
[![licence](https://img.shields.io/badge/licence-MIT-blue)](LICENSE)
[![rust](https://img.shields.io/badge/rust-%E2%89%A5%201.85-orange)](Cargo.toml)
![macOS](https://img.shields.io/badge/macOS-Apple%20Silicon-black?logo=apple)
![Linux](https://img.shields.io/badge/Linux-x86__64%2C%20no%20Metal-informational)

Tools for people who port games and graphics programs to Apple Silicon and Metal, and who want to know whether a change really helped.
It is a set of small separate pieces: Rust libraries that go into your program, and commands that run, watch and compare it. Take one or take all.
Nothing in it is tied to a particular program.

## Try it in five minutes

Is a change slower, or is that just noise? This needs `git`, bash and Python 3.9, no build and no install:

```bash
git clone https://github.com/fxd0h/metalportkit
export PATH="$PWD/metalportkit/tools/runkit/bin:$PATH"

one() { python3 -c 'import random, sys, time
d = [random.random() for _ in range(int(sys.argv[1]))]; t = time.perf_counter(); sorted(d)
print("sort\t%.2f" % ((time.perf_counter() - t) * 1000))' "$1"; }

mkdir -p before same after
for i in 1 2 3 4 5; do one 300000 > before/$i.tsv; one 300000 > same/$i.tsv; one 450000 > after/$i.tsv; done

runkit-speed-gate compare --ref before --cand same     # the same program again
runkit-speed-gate compare --ref before --cand after    # half as much work again
```

On an M5 Max with some other work running (load average 8) it printed this:

```
worst     sort ref=27.860 spread=0.820 cand=27.850 -0.010 ms
SPEED-GATE PASS total_ms ref=27.860 (spread 0.820) cand=27.850 ratio=1.000 repeats=5/5 regressed=0 new=0 gone=0

REGRESSED sort ref=27.860 spread=0.820 cand=44.750 +16.890 ms
SPEED-GATE FAIL total_ms ref=27.860 (spread 0.820) cand=44.750 ratio=1.606 repeats=5/5 regressed=1 new=0 gone=0 why=passes+total
```

Now put your own numbers into the files, one `name<TAB>milliseconds` line for each stage of your program. Let the variants take turns, as the loop
does. When I ran all of one variant and then all of the other on a busy Mac, the gate called an unchanged program slower.

## What it is good for

### Did it get slower, and can I believe the number?

Most bad numbers come from the run, not from the code: an old binary, a build in the background, a cache that was not ready.
runkit checks before, during and after.

<img src="docs/assets/run.svg" alt="One measured run in five steps: gate, lock, run, noise, compare, and where each can end without a verdict" width="100%">

Here a build left an old file behind. The gate reads the version in the built file and the one in the source, and the run does not start:

```console
$ runkit-fresh-gate --artefacts build.artefacts.tsv --tree tree --set out=out
... check=ARTEFACTS REFUSE STALE ARTEFACT plugin: it is `6`, the source at 68c92c089 wants `7`: the host refuses another ABI (out/plugin.bin)
FRESH-GATE verdict=REFUSED refusals=1 overrides=0 job=gate
$ echo $?
78
```

[tools/runkit](tools/runkit/README.md) has the rest: a queue that starts jobs when their memory fits, A/B experiments, health rules for a run, GPU
hazards, frame time split by cause. [Guards](tools/runkit/docs/guards.md) shows what each check once missed.

### What does this function do while the program runs?

Put one line into it, run the program, ask afterwards. No log lines.

<img src="docs/assets/trace.svg" alt="An event goes from one line in the program through a ring in shared memory and a collector into a file, and a query answers from it" width="100%">

The picture shows this example, which needs Rust, `zstd` and numpy:

```bash
cd metalportkit && cargo build --release -p ringtrace-tools
target/release/ringtrace-collect --shm demo --out demo.rtr.zst &
target/release/ringtrace-bench demo-typed --shm demo --events 1000; wait
python3 tools/ringtrace/ringtrace-query.py demo.rtr.zst -e demo_call -w 'ret==0' --box 0,0,0:4,4,4 --group caller
```

```
caller  count
0x1020  73
0x1000  70
0x1030  48
0x1010  47
```

An event costs about 3 ns for each 16 bytes of fields (2.77 ns on an M5 Max with one thread and nobody reading), and one load when tracing is off.
[Add a probe in 5 minutes](docs/add-a-probe.md) does it in your own program, in Rust or C.

### Did the picture change?

A GPU rarely gives the same bytes twice, so two different pictures prove nothing. Run the unchanged program at least twice. What moves there is noise.
In these three small files, written by hand, `particles` differs in every run and `light` only after the change (`on`):

```console
$ paste off1.tsv off2.tsv on.tsv | expand -t 12
shadow      aa11        shadow      aa11        shadow      aa11
light       bb22        light       bb22        light       bb99
particles   c001        particles   c002        particles   c003
$ runkit-compare digest off1.tsv off2.tsv on.tsv
keys 3 stable 2 noisy 1; ON differs on 1 stable keys ['light']; ON missing 0 (not compared)
```

[framediff](crates/framediff/README.md) records the pictures, buffers and pass times of a run, makes such files from them, and draws where two runs differ.

### Is my shell script lying to me?

`check | tail` returns the code of `tail`, and `pgrep -f` finds the shell that runs it. runkit finds both, and offers a way without them:

```console
$ cat ci.sh
check | tail -3; echo $?
while pgrep -f my-app; do sleep 1; done
$ runkit doctor --scripts ci.sh
ci.sh:1: ERROR RK009 the exit code of a pipe is that of its last command, not of the check in front of it. Use `runkit run --tail N -- CHECK`, ...
ci.sh:2: ERROR RK001 pgrep -f in a loop: if this script runs from a command line that contains the pattern (bash -c, ssh, ...) the loop never ends. Use `runkit wait`.
DOCTOR scripts verdict=FAIL files=1 errors=2 warnings=0
```

(Long lines are cut here with `...`.)

## The parts

<img src="docs/assets/layers.svg" alt="Six layers: three are linked into your program, three stay outside and read the files it writes" width="100%">

A new project starts with [probejack](crates/probejack/README.md): link it, place its calls, and the commands can read what it writes.
Everything is off until an environment variable says otherwise.

| in your program | what it does |
|---|---|
| [probejack](crates/probejack/README.md) | one API, Rust and C, for events, frames, passes, GPU times, digests and counters |
| [ringtrace](crates/ringtrace/README.md) | the event rings in shared memory below it; also usable alone |
| [ringctl](crates/ringctl/README.md) | the way in: commands to a running program through shared memory, answered with the frame they act from |
| [framediff](crates/framediff/README.md), [framediff-metal](crates/framediff-metal/README.md) | writes what a run drew; reads textures back from Metal |
| [metalbits](crates/metalbits/README.md) | which passes must wait for which, when a resource may be freed, which encoder calls change nothing |
| [inputtape](crates/inputtape/README.md), [inputtape-macos](crates/inputtape-macos/README.md) | records and replays input; controllers, their glyphs, keyboard as a pad |
| [siltune](crates/siltune/README.md) | what cores a Mac has, thread priorities, a pool for the fast cores |
| [cachekey](crates/cachekey/README.md) | names a cache by the settings that change it, and records whether it is complete |
| [mpk-base](crates/mpk-base/README.md) | digest, settings, file headers and exit codes that the others share |

| outside your program | what it does |
|---|---|
| [runkit](tools/runkit/README.md) | runs, queue, locks, gates, A/B experiments, the only judge of noise and speed |
| [framediff](crates/framediff/README.md#compare) | compares two runs: pictures, buffers, times |
| [ringtrace-tools](crates/ringtrace-tools/README.md), [ringtrace readers](tools/ringtrace) | the collector; queries by field name; objects that never completed |
| [runkit-machine](crates/runkit-tools/README.md) | a light recorder of the machine during a run: power, clocks, fans, disks, and which program used the GPU |
| [cachekey-gate](crates/cachekey-tools/README.md) | refuses a launch when the cache is not proven complete |
| [dcap](tools/dcap/README.md) | captures one compute dispatch, replays it, checks and times a rewritten kernel |
| [rdna2-decode](crates/rdna2-decode/README.md), [rdna2-oracle](crates/rdna2-oracle/README.md) | decode and run RDNA 2 compute shaders on the CPU, to check a translator against |
| [revfacts](tools/revfacts/README.md) | a store of findings about a binary, with their source |
| [labfarm](tools/labfarm/README.md) | several machines: who is free, who may run what, remote builds |
| [agent kit](agent/README.md) | skills, an MCP server and hooks for coding agents |

[ARCHITECTURE.md](ARCHITECTURE.md) has the rules between the layers, and `tools/arch-check/arch-check` checks them.
`metalportkit commands WORD` finds a command by what it does.

## What it needs

| for | you need |
|---|---|
| the Python and bash tools | macOS or Linux, Python 3.9, bash 3.2; numpy and `zstd` for traces and pictures |
| the Rust crates | Rust 1.85; on Linux the parts without Metal |
| the Metal parts (`metalbits::metal`, `framediff-metal`, dcap) | macOS 26 and a GPU with Metal 4; there is no Metal 3 path. [Details](docs/install.md#which-macos) |
| `revfacts import-rea` | [REA](docs/revfacts/rea-workflow.md), a separate project; everything else in revfacts works without it |

What was tested where is in [docs/status.md](docs/status.md).

## Install

You can run most tools from the clone, as above. To have all of them on your `PATH` and in your coding agents:

```sh
curl -fsSL https://raw.githubusercontent.com/fxd0h/metalportkit/main/install.sh | sh
```

It needs nothing but `curl`: no Homebrew, no Rust, no git. What is missing (Python, `zstd`, Rust if no prebuilt commands fit) it fetches as private copies, after
asking you, at pinned versions with a checked SHA-256. It needs no sudo and writes to `~/.local`, `~/.metalportkit` and the settings of your agents. It ends with
`metalportkit doctor` and the selftests. `sh -s -- --yes` asks nothing, `--dry-run` shows the steps, `--uninstall` takes everything out again. From a clone:
`./install.sh`. More in [docs/install.md](docs/install.md).

## With coding agents

An agent makes the same mistakes as a tired person: it measures an old binary, or calls noise a result. The [agent kit](agent/README.md) has eleven skills with the
method, an MCP server with one tool for each question (`is_machine_quiet`, `did_speed_change`, `read_trace`), and hooks: a short notice when a session starts, and
guards you can turn on that block deletes and unchecked runs. The installer connects them to Claude Code, Codex, Antigravity and OpenCode. By itself:

```sh
metalportkit setup                        # every agent it finds, asking before each change
metalportkit setup --client codex --yes   # this one, without asking
metalportkit doctor --client codex        # is it ready
metalportkit setup --remove               # exactly what it put in, out again
```

The server starts no job until you allow it: `metalportkit setup --allow-jobs`.

## Build and test

```sh
cargo build --workspace --release
cargo test --workspace --release
bash tools/runkit/test/selftest.sh
bash tools/labfarm/test/selftest.sh
bash tools/selftest.sh
```

The tests of the trace and picture tools need `zstd` and numpy.

## More to read

- [LESSONS.md](LESSONS.md): what went wrong in porting work, and the tool or rule each mistake left.
- [docs/mtl4-archive](docs/mtl4-archive/README.md): how to save a Metal 4 pipeline archive, and the ways it fails without a word.
- [docs/agent-ops](docs/agent-ops/README.md): how to brief and supervise many coding agents.
- [CHANGELOG.md](CHANGELOG.md), [CONTRIBUTING.md](CONTRIBUTING.md), [examples](examples/README.md).

## Licence

MIT. See [LICENSE](LICENSE).
