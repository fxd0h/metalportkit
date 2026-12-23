# metalportkit

![licence](https://img.shields.io/badge/licence-MIT-blue)
![rust](https://img.shields.io/badge/rust-%E2%89%A5%201.85-orange)
![macOS arm64](https://img.shields.io/badge/macOS%20arm64-tested-brightgreen)
![linux x86_64](https://img.shields.io/badge/linux%20x86__64-tools%20and%20neutral%20crates-yellow)

A toolkit for porting games and graphics applications to Apple Silicon and Metal, and for measuring the result
honestly. It is a collection of small, separate pieces: each Rust library is its own crate with its own README and
can be used alone, and the bash and Python tools are installed with one script.

![How the metalportkit pieces fit: a thin connection layer feeds ringtrace, framediff and runkit; the other libraries stand alone](docs/overview.svg)

## Use it with coding agents (Claude Code and other MCP clients)

metalportkit ships three parts for AI coding agents in [`agent/`](agent/README.md):

- **Skills** (plain Markdown with frontmatter): the method — measure honestly, find the biggest term, oracle-check a shader translator, batch runs on one timing machine, brief sub-agents. Link them with `agent/install.sh skills` (into `~/.claude/skills`, or `agent/install.sh skills PROJECT/.claude/skills` for one project).
- **MCP server** (`agent/mcp/metalportkit_mcp.py`, standard MCP over stdio): one tool per question, for jobs, machine state, comparisons, traces and stored facts; starting a job is guarded. Add it with `claude mcp add metalportkit -- python3 "$PWD/agent/mcp/metalportkit_mcp.py"`; other clients use `agent/mcp/mcp.example.json`.
- **Hooks** (`PreToolUse` scripts for Bash): block deletes, require the freshness gate before a measured run, refuse heavy jobs while a timing run holds the lock, warn on the wrong machine role. Copy `agent/hooks/hooks.example.json` to `~/.metalportkit-agent/hooks.json` and merge `agent/hooks/settings.example.json` into your agent settings.

Check the install with `python3 agent/mcp/tests/test_server.py && python3 agent/hooks/tests/test_hooks.py`. Details and the rules behind all three parts: [agent/README.md](agent/README.md).

## What it needs

| for | you need | notes |
|---|---|---|
| everything | macOS on Apple Silicon (the target) or Linux | Linux gets the platform-neutral crates and tools, no Metal |
| install | `git`, `curl`, `zstd`, Python 3.9+ with `venv`, Rust (offered via rustup when missing) | `./install.sh` checks all of it; `metalportkit doctor` re-checks later |
| Metal tools (framediff-metal, metalbits, dcap, MTL4 archive repro) | macOS 26, a GPU with Metal 4, Xcode command line tools and the Metal compiler | see "Which macOS" below |
| reverse-engineering facts (`revfacts`) | nothing extra to store and query facts; **REA** to produce them from a binary | REA is a third-party reverse-engineering tool server (MCP), not included and installed from its own project; revfacts imports its evidence bundles. Ghidra or any disassembler works too through TSV import. Workflow: [docs/revfacts/rea-workflow.md](docs/revfacts/rea-workflow.md) |
| coding agents | Claude Code or any MCP client | see the section above |

Nothing in metalportkit is tied to a particular game or application: project specifics live in your own config.

### Which macOS

GPU work submitted by metalportkit is Metal 4 only; there is no Metal 3 path (`tools/selftest.sh` fails when a Metal 3 queue comes into the tree).

| piece | macOS 26 with Metal 4 | older macOS, or a GPU without Metal 4 (virtual machines, CI runners) |
|---|---|---|
| the pure crates (`metalbits` `deps`, `clock`, `retire`, `encdedup`; framediff), runkit, labfarm, the Python tools | works | works |
| `metalbits::metal`, `framediff-metal` | works | not supported: check `supportsFamily(MTLGPUFamily::Metal4)` first. Their tests and sample print `SKIPPED` |
| `dcap` capture and replay | works | not supported (the build needs the macOS 26 SDK) |
| `runkit-gpucap` | works; its test captures a Metal 4 program | the tool is as before; its test prints `SKIPPED` |

## Install

One command on a clean macOS (Apple Silicon) or Linux machine; no sudo, nothing system-wide:

```sh
git clone https://github.com/fxd0h/metalportkit.git && cd metalportkit && ./install.sh
# or, without a clone:
curl -fsSL https://raw.githubusercontent.com/fxd0h/metalportkit/main/install.sh | sh
```

It checks the platform, offers to install Rust (rustup) when missing or older than the workspace `rust-version`, creates
a private Python venv with the pinned requirements, builds the Rust commands with `cargo install`, installs the bash and
Python tools into `~/.local/bin`, writes a default `~/.metalportkit/metalportkit.toml` if none exists, then runs
`metalportkit doctor` and the selftests. Re-running is safe. Useful flags: `--prefix DIR`, `--dry-run`, `--yes`,
`--uninstall`. Details, requirements and troubleshooting: [docs/install.md](docs/install.md).

## Add a probe in 5 minutes

To see what a function does at run time (every call: arguments, result, caller, frame), place one line,
`ringtrace::event!(ID, "name", x: f32 = x, ret: u32 = r, caller: Addr = ra, ...)` (C: `PJ_RECORD`), run with
`ringtrace-collect`, then ask offline: `ringtrace-query.py run.rtr.zst -e name -w 'ret==0' --box 0,0,0:10,10,10 --group caller`.
No log lines, no hand packing. Page: [docs/add-a-probe.md](docs/add-a-probe.md); agents: skill `add-a-probe`, MCP tool `read_trace`.

## Start here: probejack

**probejack is the one entry point.** Link it, place `pj_*` call sites, and every tool here reads what it writes: ringtrace
records, run identity for runkit's gates, captured images for framediff. Everything is off (one relaxed load per call
site) until `MPK_PROBEJACK_*` says otherwise. See [crates/probejack](crates/probejack/README.md) and
[ARCHITECTURE.md](ARCHITECTURE.md) for the layers and the rules.

## Components

| layer | component | what it is | where |
|---|---|---|---|
| L0 | mpk-base | the 128-bit digest, prefixed settings lookup and env files, file headers, exit codes | [crates/mpk-base](crates/mpk-base/README.md) |
| L0 | ringtrace | lock-free per-thread event rings in shared memory, about 3 ns per event | [crates/ringtrace](crates/ringtrace/README.md) |
| L1 | probejack | the connection layer (Rust, C header): events, frames, passes, GPU times, digests, counters, identity, capture sinks | [crates/probejack](crates/probejack/README.md) |
| L2 | framediff, framediff-metal | run directory format and writer, capture sink for probejack, Metal readback | [crates/framediff](crates/framediff/README.md) |
| L2 | metalbits | pass dependency graph, epoch clock and retire queue, encoder-state filter, GPU timestamps | [crates/metalbits](crates/metalbits/README.md) |
| L2 | inputtape, inputtape-macos | record and replay input state; macOS controllers, glyphs, keyboard-as-pad | [crates/inputtape](crates/inputtape/README.md), [crates/inputtape-macos](crates/inputtape-macos/README.md) |
| L2 | siltune | Apple Silicon machine profile, QoS, workgroups, fan-out pool | [crates/siltune](crates/siltune/README.md) |
| L3 | rdna2-decode, rdna2-oracle | RDNA2 shader decoder and reference interpreter | [crates/rdna2-oracle](crates/rdna2-oracle/README.md) |
| L3 | revfacts | findings store with provenance (Python, REA optional) | [tools/revfacts](tools/revfacts/README.md) |
| L4 | ringtrace-tools, ringtrace-read, ringtrace-query, ringtrace-lifecycle | collector and bench; Python reader; typed-event query (filter, box, group); per-object stage tracking ("never completed" requests) | [crates/ringtrace-tools](crates/ringtrace-tools/README.md), [tools/ringtrace](tools/ringtrace) |
| L4 | runkit | measured runs, noise-aware compare, the speed and freshness gates, heavy-job queue and parallel slots, a job registry (`start`/`wait`/`jobs`), A/B experiments (`runkit-experiment`), stuck-proof locks (`runkit-lock`), Metal 4 hazard report (`runkit-hazards`) | [tools/runkit](tools/runkit/README.md) |
| L4 | framediff tools | compare runs, `times` for the speed gate, sanity, match | [tools/framediff](tools/framediff) |
| L4 | labfarm | machine inventory, placement, remote runs | [tools/labfarm](tools/labfarm/README.md) |
| L5 | agent kit | skills, an MCP server and hooks for coding agents | [agent](agent/README.md) |
| | agent ops playbook | how to brief, supervise and measure coding agents | [docs/agent-ops](docs/agent-ops/README.md) |
| | MTL4 archive note | notes and a reproducer for Metal 4 binary archives | [docs/mtl4-archive](docs/mtl4-archive/README.md) |

## What runkit does today

- **Experiments.** `runkit-experiment check|env|run|judge` runs an A/B experiment from an arms table under one lock. `env`
  writes the exact environment file an arm launches with (no hand-built env files), `check` validates everything
  statically before any lock is taken, an adapter may declare a `prebake` hook that fills a cache under the lock, and
  `extends` lets one adapter build on another instead of being copied. A stop command that times out is escalated by pid,
  the run is marked VOID and the series continues.
- **Locks that cannot be held by a stuck job.** `runkit-lock run` takes a lock with a stall limit, a maximum hold time
  and a wait deadline; `runkit-lock watchdog` frees locks whose holder is stuck, from outside; `runkit-lock wait` and
  `runkit-ssh` always have a deadline.
- **Metal 4 hazard report.** `runkit-hazards` reads an event trace and reports, per resource, writes while in flight,
  reads before an ordered write, stale reads, non-resident use and table updates in flight. What the trace does not
  contain is reported as not checkable, never as zero.
- **Gates and queue.** speed gate, freshness gate (one-time override tokens), heavy-job queue with parallel slots, job
  registry, memory pre-flight, stall watch.
- **Overview of the rest.** ringtrace (lock-free event rings, about 3 ns per event) feeds runkit and framediff; framediff
  compares captured images and frame times between runs; probejack connects an application to all of them.

Details: [tools/runkit/README.md](tools/runkit/README.md).

## Layout

- `crates/`: one Rust crate per library, each with its own README and Cargo metadata, so each can be published alone.
- `tools/`: bash and Python tools, each with its own README, and `install.sh`.
- `docs/`: notes, design documents and SVG diagrams.
- `examples/`: small runnable recipes.

## Status: what is tested where

Last full check 12 Dec 2026. Counts are not repeated here: each suite prints its own count on its last line and CI
collects those lines in the run summary (one source). "ok" means run and passing on that machine; "-" means not run or not applicable.
The checks below are run locally (the GitHub workflow in `.github/workflows/ci.yml` is not active).

| what | macOS arm64 (Apple Silicon, Python 3.9 + numpy 1.26 / 2.0) | Linux x86_64 (Python 3.14, numpy 2.5) |
|---|---|---|
| `cargo test --workspace --release` | ok | ok (the macOS-only code is cfg-gated) |
| `tools/runkit/test/selftest.sh` | ok (on a loaded machine the idle-time guard checks can fail by timing and pass alone) | ok |
| `tools/selftest.sh` (framediff pictures, ringtrace reader, installer) | ok, with numpy 2.0.2 and in the private venv (1.26.4) | ok (inside the installer) |
| probejack C example (`crates/probejack/tests/c_example.sh`) | ok, system Python numpy 2.0.2 and the kit venv | - |
| `install.sh` with Rust already present | ok | - |
| `install.sh` with no Rust (rustup branch, clean HOME) | ok | ok |
| `install.sh --uninstall` | ok: removes only what it installed, keeps foreign files and `~/.metalportkit` | ok |
| Metal shaders, GPU timing (`metalbits`, `framediff-metal`) | ok | not applicable |

## Build and test

```sh
cargo build --workspace --release
cargo test --workspace --release
bash tools/runkit/test/selftest.sh
bash tools/selftest.sh
./install.sh                # full install (see Install); tools/install.sh is its tools step
```

`.github/workflows/ci.yml` describes the same steps for macOS but is currently disabled. The Python reader needs `zstd` and numpy for its tests.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

MIT. See [LICENSE](LICENSE).
