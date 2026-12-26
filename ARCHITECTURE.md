# metalportkit architecture

This file is the rule book for the workspace. A change that breaks a rule here either changes this file first (with
the reason in the commit) or does not land. `tools/arch-check/arch-check` enforces the mechanical part in CI; the
review of each component against these rules is in [docs/arch-review.md](docs/arch-review.md).

![Six layers: three are linked into the program under test, three stay outside; dependencies point down only](docs/assets/layers.svg)

## 1. Layers

A component lives in exactly one layer. Dependencies point **down** only. Inside one layer an edge is allowed only
when it is listed in the table "same-layer edges" below. There are no cycles.

| layer | name | members | may depend on |
|---|---|---|---|
| L0 | base | `mpk-base` (digest, env lookup, file header, exit codes), `ringtrace` (shared-memory record transport) | std, `libc` |
| L1 | connection | `probejack`: the one in-process instrumentation API | L0 |
| L2 | host libraries (linked into the program under test) | `framediff` (output capture and run format), `framediff-metal`, `inputtape`, the macOS input layer, `siltune`, `metalbits`, `cachekey`, `ringctl` | L0; L1 only through an optional `probejack` feature |
| L3 | offline libraries (never linked into the program under test) | `rdna2-decode`, `rdna2-oracle`, `revfacts` (store), readers of the L0-L2 formats | L0, L2 format modules (read side) |
| L4 | tools (processes: Rust binaries, bash, Python) | `ringtrace-tools`, `cachekey-tools` (`cachekey-gate`), `runkit-tools` (`runkit-machine`), `probejack-ctl`, `framediff` tools, `runkit`, `labfarm` (the farm), `inputtape` CLI, `revfacts` CLI | any library (L0-L3); other tools **only as a subprocess** |
| L5 | agent kit | `agent/` (skills, MCP server, hook examples) | L4 through CLIs and documented files only |

Same-layer edges (the complete list): `ringtrace` -> `mpk-base` (allowed, not required); `framediff-metal` ->
`framediff`; input layer -> `inputtape` (for the state types); `rdna2-oracle` -> `rdna2-decode`; `ringtrace-tools` ->
`ringtrace` (L4 -> L0, normal).

Hard rules:

1. **Libraries never import tools.** No crate with a `[lib]` target depends on a tools crate (`*-tools`, `*-cli`),
   and no library reads a file under `tools/`. Python code under `tools/<comp>/` imports only its own `lib/` and the
   shared `tools/lib/` modules, never another tool's `lib/`. A tool that needs another tool runs it as a process.
2. **Tools talk through contracts, not internals.** Between processes the only contracts are: the CLI (flags, exit
   codes, the summary line), and the versioned on-disk formats of section 3.5. The agent kit has no other access.
   `metalportkit setup` and `doctor` name files of the agent kit and start them; they import nothing from it.
3. **The program under test links L0-L2 only.** Nothing from L3-L5 ends up in its address space.
4. **L0 and L1 are std + `libc`.** No other crate, no build script, no proc macro. They compile on macOS and Linux.
5. **Each library is usable alone.** Optional couplings (to `probejack`, Metal, zstd, REA) are cargo features, off
   by default unless the crate is meaningless without them. A crate builds and tests with `--no-default-features`.
6. **Upward couplings are registrations, not dependencies.** When a lower layer must reach a higher one at run time
   (probejack forwarding a captured target to framediff), the lower layer defines a small sink trait / C function
   table and the higher crate registers itself; the lower crate never names the higher one in its manifest.
7. **One owner per fact.** A fact (a timing, a digest, a frame boundary, a verdict, a lock, a registry) is produced by
   one component and read by the others. Section 2 lists the owners.

## 2. Ownership

| component | owns | must NOT |
|---|---|---|
| `mpk-base` | the 128-bit content digest (one algorithm, test vectors in `docs/formats.md`), env lookup with a prefix, env-file parsing, the binary file header (magic + version) helpers, the exit-code constants | know any component, do I/O policy, grow into a utility drawer (new items need a second user first) |
| `ringtrace` | the 32-byte record, the per-thread rings in shared memory, the producer API, the shared-memory header | give meaning to ids >= 0x100, read config files, judge anything |
| `ringctl` | the way into a running program: the command and answer rings in shared memory, taken at the program's frame border (`ringctl.h`), and its sender of the same name | carry a path or code in a command, open a socket, know a program's keys (the program publishes them) |
| `ringtrace-tools` | the collector (drain to the `.rtr.zst` file), the micro bench | interpret application records |
| `probejack` | **the one entry point for any project**: the only in-process instrumentation API (`pj_*`): events, frame and pass boundaries, GPU times, scalar digests (lane `a` of the `mpk-base` digest), counters, run identity (`identity-<pid>.json`), the control block, record ids 0x0100-0x0FFF, and the capture **sink registry** (`pj_target` forwards to a registered sink) | store payloads itself, depend on `framediff` or any L2 crate, compare, judge, read another tool's registry, keep its own hash |
| `framediff` | the run directory format and its writer (`Run/FrameWriter/PassWriter`, `fd_*`) for heavy capture frames; the capture sink for `probejack` (feature `probejack`); describing and comparing outputs between runs (pixel and digest differences, sanity, match) | judge timing or noise (GPU times in a run are description only), define its own digest (it uses `mpk-base`), schedule runs |
| `framediff-metal` | reading textures and buffers back from Metal for `framediff` | GPU timing (that is `metalbits`), anything not Metal |
| `metalbits` | Metal helpers: pass dependency graph, epoch clock and retire queue, encoder-state filter, GPU timestamps of command buffers | emit trace records itself (the host passes values to `probejack`), capture or compare |
| `cachekey` | classify an environment into per-entry switches, allow-listed and unknown behaviour (unknown is counted AND reported) and places/probes; the rules file format (`cachekey.rules 1`, the one derivation shared by the program and every checker); the fingerprint that names it; the completeness stamp format (`cachekey.stamp 2`: list digest, host, canonical cache path, build) | know a project's variable names (the host passes `Rules` or its rules file), decide a launch (that is `cachekey-gate`, L4), build or fill a cache, schedule prebakes (that is `labfarm`), be the entry key of anything (the fingerprint is an index) |
| `cachekey-gate` (crate `cachekey-tools`) | the 'complete or refuse' launch decision over stamps, fail closed (no stamp, need=0, old stamp, build/host/path/list mismatch = refused); the fingerprint for scripts; writing stamps with provenance | be linked into the program under test, have a report-only success path |
| `siltune` | machine profile (clusters, cores, GPU cores, memory), QoS, workgroups, real-time policy, the fan-out pool | measure or judge benchmarks |
| `inputtape` | input state types, the tape format, record, replay, cut/trim | talk to devices, keep time of its own (the host gives frame and wall time) |
| macOS input layer | devices -> `inputtape` state types, button glyphs | record or replay (it hands state to `inputtape`) |
| `rdna2-decode`, `rdna2-oracle` | decoding of the RDNA2 ISA, reference execution, compare against a translation | depend on any host project crate, translate shaders |
| `runkit` | measured runs and their hygiene: heavy-job queue and parallel slots, the job registry (`start`, `wait`, `jobs`: no job is silently lost, killed or waited on by command-line matching), the timing lock of a machine, guard, contention, stall watch; freshness and identity gates; the switch registry (`runkit.switches 2`) and its checks, pending registry; the experiment engine (`runkit-experiment`: arms, lock, quiet and disk gates, effect checks, scene labels, verdict); **the only judge of noise and speed** (compare, speed-gate, experiment decision); gates fail closed: overrides only by a one-time token file (`tools/lib/mpk_override.py`), never an environment variable | place work on other machines (the build router is `labfarm build`), compare pictures |
| `runkit-machine` (crate `runkit-tools`) | the recording of a machine during a run (`runkit.machine 1`): power, clocks, fans, disks, memory, and the share of each program; the one reader of IOReport, the SMC and the GPU's client list | judge (it feeds `runkit quiet`, `runkit-contention` and the experiment), set anything (read only), need root, start a process other than the command it is given, write 0 for a value it could not read |
| `labfarm` (farm) | machine inventory, placement and scheduling of jobs, the build router (`labfarm build`), verified artefact sync (sha256 manifest `labfarm.manifest` made on the build host, re-hashed on the destination; `labfarm verify` refuses a launch until it matches), syncing work trees, remote execution, idle detection, claims | measure, judge, keep its own lock for measured runs or its own pending registry (it runs `runkit` on the target machine) |
| `revfacts` | storing and querying findings with provenance; an optional importer from REA | run measurements, judge runs, require REA |
| MTL4 archive note | documentation and a reproducer | ship library code |
| agent kit | skills, the MCP server, hook examples: wrappers that call tools and summarise their output | re-implement a tool's logic (no own noise model, no own scheduling, no own config parsing) |

### 2.1 Ruling: probejack and framediff (11 Dec)

The user wants one light entry point for any project: that is `probejack`. A program includes `probejack.h` /
the `probejack` crate and nothing else to be observable; capture is switched on without new call sites.

1. Accepted: two producer APIs with distinct jobs. `pj_*` is the cheap per-frame stream in every program; `fd_*`
   stays for programs or tools that write capture runs directly (no `probejack`). A program instrumented with
   `probejack` uses only `pj_*`.
2. Accepted, inverted: one switch, two sinks. `probejack` gets `pj_target(name, fmt, w, h, row_bytes, data)` and a
   sink registry (`probejack::capture::set_sink(Box<dyn CaptureSink>)`, C: `pj_set_capture_sink(const pj_sink*)`).
   `framediff` with feature `probejack` provides the sink (`framediff::probejack_sink::install()`, C:
   `fd_install_probejack_sink()`), writing to `MPK_PROBEJACK_CAPTURE=<dir>` for the frames in
   `MPK_PROBEJACK_CAPTURE_FRAMES`; frame numbers and pass names come from `probejack`, so both outputs line up.
   `probejack` does **not** get a `framediff` feature (that would be an L1 -> L2 dependency). Without a sink,
   `pj_target` records only the digest.
3. Accepted: one digest. framediff's 128-bit algorithm moves to `mpk-base::digest` (test vectors in
   `docs/formats.md`); `framediff` and `probejack` both use it; a `DIGEST` record carries lane `a`, so it equals the
   first 16 hex digits of the framediff digest. `probejack::hash64` is removed (measure the cost on the bench first;
   if lane `a` alone is slower than 10 % over `hash64` at 4 KiB, report before landing).
4. Rejected: the framediff writer does not move into `probejack`.

### 2.2 Ruling: speed gate (11 Dec)

Judging whether a timing change beats noise is `runkit`'s job, so there is one speed gate: `runkit-speed-gate`.
`framediff` keeps only the parsing of its runs: `framediff times RUN... --out DIR` writes one `name<TAB>ms` TSV per
repeat (each pass's median over its frames), which is exactly `runkit-speed-gate`'s input. `framediff gate`, if it
stays as a convenience, only exports and then runs `runkit-speed-gate compare` as a process, passing its exit code
and summary line through; it holds no thresholds, spreads or medians-of-repeats of its own.

## 3. Conventions

### 3.1 Naming

- Crates: `^[a-z0-9]+(-[a-z0-9]+)*$`, the component name or `<component>-<part>` (`framediff-metal`,
  `rdna2-oracle`). Shared base: `mpk-base`. Crates with extra dependencies for binaries: `<component>-tools`.
- Binaries and scripts on `PATH`: `<component>` or `<component>-<verb>` (`ringtrace-collect`, `runkit-heavy`,
  `probejack-ctl`). No short generic names (`tape`, `check`, `run`).
- Python modules: `tools/<comp>/lib/<comp>_<part>.py`; shared: `tools/lib/mpk_<part>.py`.
- C symbols: a short prefix per component (`pj_`, `fd_`, `rt_`), header `include/<component>.h`.
- No project, product, game, person or host names anywhere: code, docs, examples, test data. The single exception
  is the repository author identity (the repo-local `git config user.name`/`user.email`), which appears only in
  commit metadata, the workspace `authors` and the copyright line. Examples use `APP_`, `my-engine`, `host-a`.

### 3.2 Configuration (one format, one discovery order)

- In-process libraries (L0-L2) read **no config files**. They take settings from a lookup with a prefix chosen by
  the host: `Config::from_env_prefix(prefix)` / `from_lookup(prefix, |k| ...)`, key `<PREFIX>_<KEY>`. The default
  prefix is `MPK_<COMP>` (for example `MPK_RINGTRACE_SHM`). A host that keeps its own namespace passes its own prefix.
  The one file form allowed in-process is an **env file** (`KEY=VALUE` lines, `#` comments, same names as the
  environment), parsed by `mpk-base`, named by `<PREFIX>_ENV_FILE`.
- Tools (L4) use **TOML**, through one shared module (`tools/lib/mpk_config.py` for Python, `mpk-base` lookup for
  Rust tools). One file, `metalportkit.toml`, one table per component (`[runkit.heavy]`, `[labfarm.machines.host-a]`).
  Lookup of `comp.section.key`, first hit wins:
  1. the command-line flag;
  2. environment `MPK_<COMP>_<SECTION>_<KEY>` (upper case);
  3. the file in `$MPK_CONFIG`, else `./metalportkit.toml`, else `$MPK_HOME/metalportkit.toml`;
  4. the built-in default (documented in the tool's `--help`).
- State (locks, registries, ledgers, logs): `$MPK_HOME/<comp>/`, `MPK_HOME` defaults to `~/.metalportkit`. Results
  go where the user points (`--out`), never by default to a temporary directory (lost on reboot).
- Legacy names (`RUNKIT_*`, `LABFARM_*`, `PROBEJACK_*`, `RINGTRACE_*`, `runkit.toml`, `~/.runkit`) are read **only**
  by the shared config module, as a fallback with one warning on stderr, until 1.0. Nowhere else.

### 3.3 Environment variables

`MPK_<COMP>_<KEY>`, `COMP` = component name in upper case without dashes (`MPK_PROBEJACK_LEVEL`,
`MPK_RUNKIT_HEAVY_LOCK`, `MPK_LABFARM_MACHINE`). Cross-component: `MPK_HOME`, `MPK_CONFIG`, `MPK_TEST_DIR`.
Test-only fakes: `MPK_<COMP>_TEST_<KEY>`. A variable is read in one place per component.

### 3.4 Command lines

- `tool [global flags] [subcommand] [flags] [-- COMMAND...]`. Long flags `--kebab-case`; `-h/--help` prints usage
  and exits 0; `--version` prints `<tool> <semver>`. Everything after `--` is passed through untouched.
- stdout: results. stderr: diagnostics, each line prefixed `<tool>: `. `--json`: one JSON object per line on stdout,
  each with `"format"` and `"version"`.
- A judging tool ends stdout with one summary line: `<TOOL> verdict=<WORD> key=value ...` (for example
  `CONTENTION verdict=CLEAN samples=120`).
- Exit codes (constants in `mpk-base::exit` and `tools/lib/mpk_exit.py`):

| code | meaning |
|---|---|
| 0 | success; positive verdict (pass, same, clean) |
| 1 | the tool worked and the answer is negative (fail, different, contended, lost, stale) |
| 2 | usage or configuration error |
| 3 | input error: missing file, bad magic, unsupported format version |
| 4 | environment error: missing optional dependency (REA, zstd, numpy, Metal device), host unreachable, permission |
| 70 | `runkit`: the job is lost (its supervisor is gone and it left no exit status) |
| 71 | `runkit`: the job was killed by the idle watchdog (`--kill-idle`) |
| 75 | busy, gave up waiting: retry later |
| 76 | `runkit`: stopped by the wired-memory guard |
| 77 | `runkit-remote-guard`: the path is on a network mount; `runkit-thermal`: no right to read `powermetrics` |
| 78 | refused by a gate or policy (freshness gate, refusal to write to the boot disk) |
| 79 | `runkit`: the GPU restarted during a `measured` or `timing` job, so the run is void |
| 80, 81 | `runkit health`: red; could not judge |
| 124 | the wrapped command hit its time limit |
| 125 | the wrapper itself failed |
| 128+N | the wrapped command died of signal N |

  Wrappers (`runkit-heavy`, `runkit-guard`, `labfarm run`) otherwise return the wrapped command's own code.

### 3.5 On-disk formats

Every file another component may read is a format with an **owner**, a **magic** and a **version**, documented in
the owner's `docs/formats.md` (or `docs/<comp>/formats.md`) with test vectors.

| kind | how magic and version are carried |
|---|---|
| binary | first 8 bytes: 4-byte ASCII magic + `u32` version, little endian (shared-memory headers: `u64` magic + `u32` version field) |
| JSON | top-level `"format": "<comp>.<kind>"`, `"version": N` |
| text / TSV | first line `# <comp>.<kind> <N>`, then (TSV) one column header line |
| block stream | first block is a header block that names format and version |

Readers refuse an unknown major version with exit 3. Additive changes keep the version; a change in meaning or
layout bumps it. Known formats: ringtrace shared memory (`RINGTRC1`), `.rtr.zst` (`RTBK` blocks), probejack control
block (`PJKD`) and `probejack.identity` JSON, framediff run (`framediff.json`), inputtape (`# inputtape 2`), runkit
registries and ledgers (TSV; switch registry `runkit.switches 2`, arms `runkit.arms 1`), runkit experiment adapter,
run and verdict (JSON `runkit.experiment-*`), a recording of the machine (`runkit.machine 1`, text; its rows are in the README of `runkit-tools`), labfarm state (TSV), `labfarm.manifest` (JSON), `mpk.override` tokens (JSON),
`cachekey.rules` (TSV), `cachekey.stamp` (text, version 2), revfacts store.

### 3.6 Logging and errors

- Libraries do not print. Diagnostics only behind `<PREFIX>_LOG=1`, to stderr, prefixed with the crate name. No
  logging framework in L0/L1; L2 may offer an optional `log` feature.
- Rust: libraries return `std::io::Result` or their own `Error` enum (`Display` + `std::error::Error`); no `anyhow`,
  `thiserror` or panics on bad input in L0-L2. No panic crosses a C boundary.
- C ABI: functions return 0 or a negative code (pointers: NULL); `<pfx>_last_error()` gives a per-thread message.
- Python tools: a tool that gives up prints `<tool>: msg` to stderr and exits with a code from section 3.4 (`tools/lib/mpk_exit.py`).

### 3.7 Feature flags and optional dependencies

| feature | meaning |
|---|---|
| `probejack` | an L2 crate reports through the connection layer (digests, phase markers) |
| `metal` | Metal code paths; the dependency is also target-gated (`[target.'cfg(target_os = "macos")'.dependencies]`) |
| `zstd` | compressed formats (tools crates only; L0/L1 never) |
| `rea` | the REA importer in `revfacts` (REA is an external program, found at run time; missing = exit 4, never a build error) |
| `ffi` | build the C ABI (`cdylib`/`staticlib`) |

Python optional modules (numpy, zstandard) are imported lazily; missing = exit 4 with the install hint.

### 3.8 Platforms and toolchain

- Primary: macOS on Apple Silicon. Platform-neutral crates must build and pass tests on Linux (x86_64 and aarch64).
  macOS-only code: `#[cfg(target_os = "macos")]` plus target-gated dependencies; on Linux the crate still builds
  (stub or `compile_error!` only in a macOS-only crate that is excluded from Linux CI by name in arch-check).
- MSRV: the `rust-version` of the workspace (one value for all crates), checked by a CI job with that toolchain.
- Edition 2021. Python >= 3.9, stdlib only for the core of every tool. bash >= 3.2 (macOS default), no GNU-only flags.

### 3.9 Layout, tests, manifests

- `crates/<crate>/` (README, `src/`, `tests/`, `examples/`), `tools/<comp>/` (README, `bin/`, `lib/`, `test/`),
  `tools/lib/` (shared Python), `docs/<comp>/` (design, formats, SVG), `examples/` (cross-component recipes),
  `agent/` (agent kit).
- Manifests inherit `version`, `edition`, `rust-version`, `license`, `authors`, `repository`, `publish` from the
  workspace. No crate-local `Cargo.lock`, `LICENSE` or `.gitignore`.
- Tests: unit tests in `src/`, integration in `tests/`; tests that need a Metal device are named `*metal*` and skip
  (pass with a message) when no device exists; tool tests in `tools/<comp>/test/selftest.sh`, run by
  `tools/selftest.sh`. Tests write only under `$MPK_TEST_DIR` (default `target/mpk-test/`).
- Every component README has the sections: what it owns, what it does not do, settings (env/config keys), formats,
  exit codes.
- Licence: MIT, the root `LICENSE`; SPDX line `MIT` in manifests. Copyright notices name
  the repository author identity, written once in the root README/LICENSE header, not per file.

## 4. Data flow

![Your program holds probejack, ringtrace and framediff. probejack writes records into the rings of ringtrace; ringtrace-collect drains them into a .rtr.zst file, which ringtrace-query.py and runkit read. probejack hands captured frames to framediff, which writes a run directory; the framediff command compares runs and gives digests and times to runkit. probejack also writes an identity file, which runkit's gate checks, and shares a control block with probejack-ctl. labfarm runs runkit on other machines, and the agent kit runs the commands.](docs/assets/data-flow.svg)

## 5. Changing the rules

Edit this file and `tools/arch-check/layers.tsv` in the same commit, with the reason. A temporary exception goes in
`baseline.tsv` beside it (there is none now, so make the file) with the review item it belongs to (see `docs/arch-review.md`); the baseline only
shrinks.
