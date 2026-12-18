# Architecture review, 11 Dec

Every component checked against [ARCHITECTURE.md](../ARCHITECTURE.md). Each item: the violation, the exact fix, the
owner. `[fixed]` = done in the monorepo by the architect (see git log); `[open]` = an instruction for the owner.
Mechanical rules run in CI as `tools/arch-check/arch-check` (exit 0 now; the baseline is empty).

Items common to every import (not repeated below): drop the crate-local `Cargo.lock`, `LICENSE`, `.gitignore`;
inherit `version`, `edition`, `rust-version`, `license`, `authors`, `repository`, `publish` from the workspace; add a
row to `tools/arch-check/layers.tsv`; README sections "owns / does not do / settings / formats / exit codes"; per-file
or per-crate copyright lines go (the owner identity is written once, root README and LICENSE).

## mpk-base (new, L0)

1. [open, MONOREPO] Create `crates/mpk-base` (std only): `digest` (framediff's 128-bit algorithm, moved, test
   vectors from framediff `docs/FORMAT.md` into `docs/formats.md`), `env` (`lookup(prefix, key)`, `from_env_prefix`,
   env-file parser), `filehdr` (4-byte magic + u32 version write/check), `exit` (the constants of ARCHITECTURE 3.4).
   Nothing else until a second user exists.
2. [open, MONOREPO] `tools/lib/`: `mpk_config.py` (TOML via `tomllib`, else labfarm's subset parser moved here;
   lookup order of ARCHITECTURE 3.2), `mpk_core.py` (`die`, `parse_dur`, TSV read/write/append with the
   `# <comp>.<kind> <N>` header, the mkdir lock), `mpk_exit.py`. runkit and labfarm switch to them.
   `tools/lib/mpk_compat.py` / `.sh` exist already [fixed].

## ringtrace + ringtrace-tools (imported)

1. [fixed] Settings `RINGTRACE_*` -> `MPK_RINGTRACE_*`; the old names work for one release through
   `src/compat.rs` (one warning); test `tests/compat_env.rs`.
2. [fixed] `tests/e2e.rs` pointed at `tools/ringtrace-read.py` (pre-import path): the e2e test failed; now
   `tools/ringtrace/ringtrace-read.py`, passes.
3. [fixed] MSRV: code uses `Option::is_none_or` (Rust 1.82) while the workspace said 1.80. Workspace
   `rust-version = "1.82"`; CI job `msrv` builds with 1.82; arch-check fails if no CI job pins the workspace MSRV.
4. [fixed] `ringtrace-collect --refuse-internal` exited 3 on refusal: now 78 (policy refusal), README updated.
5. [open, MONOREPO] `tools/ringtrace/ringtrace-read.py` is on PATH with a `.py` name: move to
   `tools/ringtrace/bin/ringtrace-read`, keep a `ringtrace-read.py` symlink for one release.
6. OK: shared-memory header has magic `RINGTRC1` + `version`; `.rtr.zst` first block is a header text with
   `ringtrace=1`; L0 deps = libc only.

## probejack, the connection layer (not imported yet)

Ruling on its proposal: ARCHITECTURE 2.1 (1, 3 accepted; 2 accepted inverted: a sink registry in probejack,
framediff registers; 4 rejected). probejack is the one entry point; the root README must say so.

1. [open, PROBEJACK] Manifest: `ringtrace = { path = "../ringtrace", version = "0.1.0" }` (was the sibling
   `../ringtrace/crates/ringtrace`); workspace inheritance; no own `[profile]`.
2. [open, PROBEJACK] Settings `PROBEJACK_*` -> `MPK_PROBEJACK_*` with the old names in `src/compat.rs` only (copy
   ringtrace's pattern and its `tests/compat_env.rs`).
3. [open, PROBEJACK] `PROBEJACK_CONFIG` (`KEY=VALUE` file) -> `MPK_PROBEJACK_ENV_FILE`, parsed by `mpk-base::env`
   once it exists (same names as the environment; no other file format in-process).
4. [open, PROBEJACK] `identity-<pid>.json`: `"schema":1` -> `"format":"probejack.identity","version":1`.
5. [open, PROBEJACK + RUNKIT] `tools/probejack-identity-check` re-implements runkit's gate on runkit's registries:
   move it into runkit as `runkit-fresh-gate --identity FILE` (same 78 refusal), delete it from probejack.
6. [open, PROBEJACK] `hash64` -> `mpk-base::digest` lane `a` in `DIGEST` records (bench first: report if > 10 %
   slower at 4 KiB than `hash64`).
7. [open, PROBEJACK] Add `pj_target(...)` and the capture sink registry (`probejack::capture`, C `pj_set_capture_sink`).
   No `framediff` feature in probejack.
8. [open, PROBEJACK] `tools/ids.tsv`: first line `# probejack.ids 1`.
9. [open, PROBEJACK] No README.md: write one that opens with "the one entry point" and the 6-line quick start.
10. [open, PROBEJACK] `scratch/on-*` test leftovers in the tree: tests write under `$MPK_TEST_DIR`
    (default `target/mpk-test/`).

## framediff (+ framediff-metal, Python tools; not imported)

1. [open, FRAMEDIFF] Speed gate: `python/framediff/gate.py` repeats `runkit-speed-gate`'s algorithm word for word.
   Per ARCHITECTURE 2.2: replace with `framediff times RUN... --out DIR` (one `name<TAB>ms` TSV per repeat); a
   `framediff gate` convenience may only export and exec `runkit-speed-gate compare`, passing exit code and summary
   line through. No thresholds or spreads in framediff.
2. [open, FRAMEDIFF] Digest: move `crates/framediff/src/digest.rs` to `mpk-base::digest`; framediff re-exports it.
3. [open, FRAMEDIFF] Feature `probejack`: `framediff::probejack_sink::install()` / `fd_install_probejack_sink()`
   registering the capture sink (ARCHITECTURE 2.1 item 2); frame numbers and pass names from probejack.
4. [open, FRAMEDIFF] `framediff-metal` "per-pass GPU times from command buffers": GPU timestamps belong to
   `metalbits` (`metalbits::metal::gpu_time(&cmdbuf) -> (start_ns, end_ns)`); framediff-metal keeps texture and
   buffer readback only. GPU times stored in a run are description; framediff never judges them.
5. [open, FRAMEDIFF] Manifests: `authors = ["<name>"]` differs from the workspace identity: inherit
   `authors.workspace = true`; `pyproject.toml` authors -> the same identity as `[arch-check] allowed_identities`.
6. [open, FRAMEDIFF] `cli.py` reads `FRAMEDIFF_RUNKIT_COMPARE`: -> `MPK_FRAMEDIFF_RUNKIT_COMPARE` (no new legacy
   names: nothing was released).
7. [open, MONOREPO at import] Layout: `include/framediff.h` -> `crates/framediff/include/`; `python/` ->
   `tools/framediff/` (package `framediff`, bins `framediff`), `framediff-metal` gets its own README (it points at
   the workspace one); delete `scratch_note` (empty) and keep `scratch/` out of git.
8. [open, FRAMEDIFF] Exit codes: compare 0 same / within tolerance, 1 different, 3 unreadable run or unknown
   `framediff.json` version, 4 numpy missing (numpy is imported lazily; `--help` and `times` work without it).
9. OK: `framediff.json` carries `"format":"framediff","version":1`; the writer has no dependencies.

## metalbits (ready locally, not imported)

1. [open, METALBITS] `objc2*`/`block2` are optional but not target-gated: move them under
   `[target.'cfg(target_os = "macos")'.dependencies]` so `--features metal` cannot break a Linux build.
2. [open, METALBITS] Add `metal::gpu_time` (the owner of GPU timestamps, see framediff 4).
3. [open, METALBITS] `authors`: inherit the workspace; README "Copyright ..." line -> remove (root only).
4. OK: pure-Rust modules build everywhere; `tests/metal_live.rs` is gated and skips without a device.

## siltune (ready locally)

1. [open, SILTUNE] Document the default prefix `MPK_SILTUNE` for `Profile::with_overrides` (the API already takes a
   host prefix: correct pattern). Nothing else: macOS code is `cfg`-gated, deps = libc.

## inputtape (ready locally)

1. [open, INPUTTAPE] Binary `tape` -> `inputtape` (generic names are not allowed on PATH).
2. [open, INPUTTAPE] Document `MPK_INPUTTAPE` as the default prefix of `Config::from_env`.
3. OK: `# inputtape 2` header = text magic + version; no dependencies.

## macOS input layer (not landed)

1. [open, INPUT] Name it `inputtape-macos` (component inputtape, part macos), L2, macOS-only crate, uses
   `inputtape::types` for state (it must not define its own pad/key/mouse state); add to layers.tsv.

## rdna2-decode + rdna2-oracle (not imported)

1. [open, RDNA2, blocker] `rdna2-oracle` imported a host-project shader crate (an older copy; the extracted crate has no such dependency) in lib.rs, wave.rs,
   mem.rs, valu.rs: switch to `rdna2-decode` types only; no host crate in any manifest.
2. [open, RDNA2] Library read host-prefixed interpreter variables, `JUDGE_BIAS_ULPS`, `JUDGE_INTERVAL` from the
   environment: replace with an `OracleOptions` struct; the oracle CLI maps `MPK_RDNA2_*` to it.
3. [open, RDNA2] Docs name a project crate and an outside path (`lib.rs:16`, `float.rs:6`, `mem.rs:57`): remove.
4. [open, RDNA2] A host-specific test script: delete or make generic; `gen_*.py` -> `crates/rdna2-decode/gen/`.
5. [open, RDNA2] Manifests: no `authors`/README: inherit and write the README.

## MTL4 archive note (ready locally)

1. [open, MONOREPO at import] README "Copyright ..." line -> remove; `repro/build/` stays ignored (root
   `.gitignore`: `examples/mtl4-archive-repro/build/`). Docs and reproducer only, no library code: OK.

## runkit (imported)

1. [fixed] Settings `RUNKIT_*` -> `MPK_RUNKIT_*` in all bins, lib, README, tests; old names are copied to the new
   ones by `tools/lib/mpk_compat.{py,sh}` (one warning). Selftest 93/93.
2. [open, RUNKIT] Config: `runkit_config.py` + `runkit.toml` + `~/.runkit` -> `tools/lib/mpk_config.py`,
   `metalportkit.toml` tables `[runkit.<section>]`, state `$MPK_HOME/runkit` (old file and dir read as fallback by
   the shared module only).
3. [open, RUNKIT] Take over the timing lock from labfarm: `runkit-timing hold|release|guard|status [--json]`
   (the SIGSTOP guard of builds included); `runkit-heavy`'s hold file and the timing lock become one lock.
4. [open, RUNKIT] Take over `probejack-identity-check` as `runkit-fresh-gate --identity FILE`.
5. [open, RUNKIT] `runkit-status --json` (heavy lock, timing lock, hold, pending) for the agent kit.
6. [open, RUNKIT] Exit codes: `runkit-cache` 3 "none registered" -> 1, 4 "directory gone" -> 3;
   `runkit-speed-gate` 2 "no data" -> 3. `--version` on every tool.
7. [open, MONOREPO] `tools/runkit/LICENSE` -> delete (root applies); `tools/runkit/docs/` -> `docs/runkit/`.

## labfarm, the farm (in the tree, not committed by its owner yet)

1. [fixed, working tree] Settings `LABFARM_*` -> `MPK_LABFARM_*`; user commands (pipeline stages, idle hook,
   key/build commands) still get the old names too, via `mpk_compat.with_legacy_aliases`, for one release.
   Selftest: the same 9 failures before and after the rename (guard x2, pipeline resume x4, ci, idle x2):
   pre-existing, owner fixes before committing.
2. [open, LABFARM] `labfarm_cfg.py` is a second config parser: move the TOML subset parser to
   `tools/lib/mpk_config.py`, read `[labfarm.*]` from `metalportkit.toml`, state `$MPK_HOME/labfarm`.
3. [open, LABFARM] `labfarm timing hold|guard|status` duplicates runkit's measured-run lock: call
   `runkit-timing` on the machine (local or over its transport); labfarm keeps inventory, placement, sync, claims.
4. [open, LABFARM] `die`, `parse_dur`, TSV helpers, the mkdir lock duplicate runkit's: use `tools/lib/mpk_core.py`.
5. [open, LABFARM] State TSVs (`contention.tsv`, `idle.tsv`, claims, tasks) get the `# labfarm.<kind> 1` first line.
6. [open, LABFARM] `--json` for `status`, `hosts`, `claims` (the agent kit parses human text today).
7. [open, MONOREPO] `tools/labfarm/LICENSE` -> delete; `tools/labfarm/docs/` -> `docs/labfarm/`.

## revfacts (only a test fixture so far)

1. [open, REVFACTS] The store is a format owned by revfacts: if SQLite, a `meta(format, version)` table with
   `revfacts.store`, 1; schema in `docs/revfacts/formats.md`. CLI `revfacts` with `--json`.
2. [open, REVFACTS] REA: feature `rea` (Rust) / lazy import (Python), found at run time; missing = exit 4 for the
   importer command only.

## agent kit (committed, agent/)

1. [open, AGENT, until revfacts lands] The MCP server creates its own `revfacts.sqlite` schema
   (`metalportkit_mcp.py` `db()`): a parallel format. Call `revfacts query|add --json`; no SQL in the agent kit.
2. [open, AGENT, until framediff lands] `framediff.summary` reads an ad-hoc TSV (frame, pass, digest) and compares it
   itself: call `framediff compare --json` on runs; no comparison logic in the agent kit.
3. [open, AGENT] It reads runkit's state files (hold file under the runkit home) and parses labfarm's human output
   ("free", "held by"): use `runkit-status --json` / `runkit-timing status --json` / `labfarm status --json`.
4. [open, AGENT] `warn-machine-role.py` keeps its own host -> roles table: read `labfarm hosts --json`.
5. [open, AGENT] Settings: `MPK_ROOT`, `MPK_TOOLS_DIR`, `MPK_ALLOW_QUEUE`, `MPK_LOCAL_ROLES`, hooklib's
   `MPK_<KEY>` -> `MPK_AGENT_*`; state `~/.metalportkit-agent` -> `$MPK_HOME/agent`; `hooks.json` ->
   `[agent.hooks]` in `metalportkit.toml` (JSON stays only for the Claude settings examples).
6. [fixed] References to `RUNKIT_*` renamed with runkit; hook and MCP tests pass.

## root / monorepo

1. [open, MONOREPO] Root README: lead with probejack as the one entry point ("link probejack, place `pj_*` call
   sites, every tool reads what it writes"), link ARCHITECTURE.md, table rows follow the layers.
2. [open, MONOREPO] `docs/IMPORTING.md`: add "row in tools/arch-check/layers.tsv" and "tools/arch-check/arch-check
   exits 0" to the after-merge steps.
3. [fixed] `metalportkit.toml` with `[arch-check] allowed_identities` (the owner identity, user decision); CI runs
   arch-check, an MSRV job, and a Linux job (non-blocking until it has passed once).

## Fail-closed review, 11 Dec (second review, every gate)

Findings: a gate that cannot prove something passed it. Fixed in this change; each path has a seeded-failure test
that must refuse (`tools/runkit/test/selftest.sh gate|build|config`, `cargo test -p cachekey -p cachekey-tools`).

1. [fixed] `cachekey::Stamp::percent` returned 100 % for `need == 0`: now 0 %; `cachekey-gate check` refuses need=0.
2. [fixed] `cachekey::judge` returned true on INCOMPLETE when `require = None`, and lived in an L2 crate (a launch
   gate linked into the program under test). The decision moved to the L4 tool `cachekey-gate` (crate
   `cachekey-tools`), which has no report-only success: `--dry` exits 0 and says it decided nothing.
3. [fixed] `classify` hashed unclassified per-run variables silently: they are now `Report::unknown`, counted and
   printed; allow lists `affecting` / `not-affecting` (per-run knobs) classify them without moving any fingerprint.
4. [fixed] Stamps carried no provenance: format `cachekey.stamp 2` records the list digest, host, canonical cache path
   and build; the gate refuses a mismatch and version-1 stamps.
5. [fixed] One key derivation: the program, prebakes and checkers read one rules file (`cachekey.rules 1`,
   `OwnedRules::parse`, `include_str!` in the program); scripts ask `cachekey-gate fingerprint`. In runkit,
   `runkit-cache` and `runkit-fresh-gate` both use `[cache] key_cmd` only (`MPK_RUNKIT_CACHE_KEY` retired).
6. [fixed] `runkit-fresh-gate` passed on: key_cmd exception, missing or empty cache dir, 1-of-many key match, missing
   required-fixes file (0 fixes), missing switch ledger (warning), `--wrap` with no binary, extra_check that cannot
   start, a gate run that checked nothing. All refuse now. `MPK_RUNKIT_FRESH_GATE=off` / `MPK_RUNKIT_ALLOW_STALE=1`
   are retired (ignored, logged); `--no-cache` / `--no-env` need a one-time token (`--grant`, `tools/lib/mpk_override.py`).
7. [fixed] The build router (`runkit build`) placed work on machines: moved to `labfarm build` (runkit forwards).
   `queue_len` counted a host with a non-JSON listing as an empty queue: now skipped. Artefacts were never copied or
   hashed: `--artefact` writes a sha256 manifest on the build host, copies, re-hashes on the destination and moves the
   files in only on a full match; `labfarm verify` and `runkit-fresh-gate --manifest` refuse a launch until the local
   files match (`tools/lib/mpk_manifest.py`).
8. [fixed] Install: runkit read only `runkit.toml` / `~/.runkit` while the installer wrote `metalportkit.toml`: runkit
   now reads `[runkit.*]` of the installed `metalportkit.toml` (MPK_RUNKIT_CONFIG still names one file, as before).
   Python 3.9: `tomllib` -> `tomli` -> the subset parser, which names the file and construct it cannot read; doctor
   reads the config with the running Python. Doctor FAIL fails the install. The rebuild stamp includes a hash of
   uncommitted changes under `crates/`. `cachekey-gate` is installed with the Rust commands.
9. [fixed] CI: `pip install || true` hid failures (now a venv, failures fail); Linux is blocking; labfarm selftest
   runs; selftest counts come from each suite's last line (collected in the run summary); the READMEs no longer
   repeat counts (they disagreed: 138 vs 225).
10. [open, placement] `mtl4kit` -> L2 beside `metalbits`; GFX10 tiling -> L3 beside `rdna2-*`; a texture converter ->
    an L3 library plus an L4 tool. None of these is in the tree yet: they land in those layers when imported.
11. [open, release] No release job yet (tag -> build -> attach the installer and checksums).
