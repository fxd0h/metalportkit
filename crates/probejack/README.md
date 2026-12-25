# probejack

One thin layer that makes a game, an engine, an emulator or a port observable: events, frames, passes, GPU times, digests, counters. Free when
off, in Rust and C.

It is the one entry point of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and
measuring the result. Link `probejack`, place `pj_*` call sites, and every tool in this repository
reads what it writes: ringtrace records, run identity for runkit's gates, and (with `framediff`'s `probejack` feature)
captured images. A program needs nothing else to be observable.

```c
#include "probejack.h"                    /* 1: include; link libprobejack once */
pj_init_from_env();                       /* 2: everything is off unless MPK_PROBEJACK_* says otherwise */
pj_frame_begin(f);                        /* 3: frame and pass boundaries */
PJ_PASS_BEGIN("shadow"); /* draw */ PJ_PASS_END("shadow");
PJ_GPU_TIME("shadow", ns);                /* 4: GPU times, digests, counters, events */
PJ_TARGET("shadow.depth", "r32f", w, h, row_bytes, ptr);   /* 5: an output a capture sink may store */
pj_frame_end(f); pj_shutdown();           /* 6 */
```

Rust: the same names as macros (`pj_pass_begin!`, `pj_gpu_time!`, `pj_target!`...). Call sites are macros; with a
category off, each one is one relaxed load of a global word and its arguments are not evaluated. With a category on,
the call writes a 32-byte record into a [ringtrace](https://github.com/fxd0h/metalportkit/blob/main/crates/ringtrace/README.md) ring in shared memory, and a separate
collector process writes the file.

![One program links probejack once; probejack feeds ringtrace, framediff and runkit](https://raw.githubusercontent.com/fxd0h/metalportkit/main/docs/probejack/connect.svg)

*The program places call sites once. Records go to ringtrace, which framediff reads; the run identity goes to the
files runkit's freshness gate and switch ledger check.*

Status: 0.1. Measured on macOS / Apple Silicon only. The tests also run on Linux x86_64 in CI; no times were taken there.

## What you can send

| call (Rust / C) | category | what it records |
|---|---|---|
| `pj_event!(id, a, b)` / `PJ_EVENT` | events | one application event, `id >= 0x1000` |
| `pj_record!(id, "name", f: u32 = v, ...)` / `PJ_RECORD(id, "name\|f:u32,...", packed_struct)` | events | one typed event (named fields, up to 128 bytes), queried with `ringtrace-query.py`: [docs/add-a-probe.md](https://github.com/fxd0h/metalportkit/blob/main/docs/add-a-probe.md) |
| `frame_begin(n)`, `frame_end(n)` / `pj_frame_begin`, `pj_frame_end` | frames | frame boundaries; `frame_end` also publishes the thread's ring |
| `pj_pass_begin!("name")`, `pj_pass_end!` | frames | a named pass, tagged with the current frame |
| `pj_gpu_time!("pass", ns)` | frames | GPU time of a pass, from your own timer |
| `pj_digest!("target", bytes)` | digests | 64-bit digest (lane `a` of the shared digest, `mpk-base`) of a buffer or read-back target; `bytes` is evaluated only when on |
| `pj_target!("name", "rgba8", w, h, row_bytes, bytes)` / `PJ_TARGET` | digests, capture | the digest as above, and the image to the registered capture sink (see below); nothing is evaluated when both are off |
| `pj_digest_value!("target", v)` | digests | a digest you computed yourself, for example on the GPU |
| `pj_counter!("name", n)` | counters | a named counter, written at every frame end and in the identity file |
| `set_switch`, `set_cache_key`, `set_kv` | always | run identity: switches, cache key, other facts |

Run identity is written at init and shutdown to `$MPK_PROBEJACK_OUT/identity-<pid>.json`: SHA-1 of the binary, size, pid,
times, switches (names starting with the prefixes in `MPK_PROBEJACK_SWITCH_PREFIX`, plus the ones you set), cache key,
counters and the ring's drop count (`"format":"probejack.identity","version":1`). The same facts go into the ringtrace
header. `runkit-fresh-gate --identity FILE` compares the file with runkit's binary registry, switch ledger and cache
directory and exits 78 on a mismatch.

Record layout: [docs/probejack/schema.md](https://github.com/fxd0h/metalportkit/blob/main/docs/probejack/schema.md). `probejack::schema` decodes it, for a reader written in Rust.

## Use

```rust
use probejack::{pj_counter, pj_digest, pj_gpu_time, pj_pass_begin, pj_pass_end};
let readback = [0u8; 64];                  // your render target, read back
probejack::init_from_env();
probejack::set_cache_key("abc123");
probejack::frame_begin(1);
pj_pass_begin!("shadow");
pj_counter!("draws", 12);
pj_pass_end!("shadow");
pj_gpu_time!("shadow", 812_000);
pj_digest!("shadow.depth", &readback[..]);
probejack::frame_end(1);
probejack::shutdown();
```

```c
#include "probejack.h"
pj_init_from_env();
pj_frame_begin(f);
PJ_PASS_BEGIN("shadow"); /* ... */ PJ_PASS_END("shadow");
PJ_GPU_TIME("shadow", ns);
PJ_DIGEST("gbuf", ptr, len);
pj_frame_end(f);
```

```sh
cargo build --release                   # libprobejack.dylib / .a and the tools in target/release
ringtrace-collect --shm run1 --out run1.rtr.zst &
MPK_PROBEJACK_SHM=run1 MPK_PROBEJACK_OUT=out ./your-program
```

Everything is off unless the environment (or the file named by `MPK_PROBEJACK_ENV_FILE`, `KEY=VALUE` lines) turns it on:

| variable | meaning |
|---|---|
| `MPK_PROBEJACK_LEVEL` | `off`, `all`, or a list of `events,frames,digests,counters,hazards` (`all` does not include `hazards`). Unset with `MPK_PROBEJACK_SHM` or `MPK_PROBEJACK_OUT` set means `all`. |
| `MPK_PROBEJACK_SHM` | ringtrace name (POSIX shm name, or a path starting with `/` or `./`) |
| `MPK_PROBEJACK_CAP_LOG2` | records per thread ring, default 18 (8 MiB) |
| `MPK_PROBEJACK_OUT` | directory for `identity-<pid>.json` |
| `MPK_PROBEJACK_CTL` | name of a control page, see below |
| `MPK_PROBEJACK_SWITCH_PREFIX` | comma list of environment-name prefixes recorded as switches |
| `MPK_PROBEJACK_HZ_SAMPLE` | hazard sampling, `read=8,cpu_write=2` |
| `MPK_PROBEJACK_IDENT_HASH` | `0` skips hashing the binary |

With nothing set, `init_from_env` does nothing: no file, no thread, no hashing. If a category has no ring to write to
(no `MPK_PROBEJACK_SHM`), only counters and identity work.

### Capture sinks

`probejack` stores no payload itself. `capture::set_sink(Box<dyn CaptureSink>)` (C: `pj_set_capture_sink(const pj_sink*)`)
registers whoever should receive frames, passes, GPU times and targets; while a sink is registered the `PJ_CAPTURE`
bit of the level word is set. `framediff` with its `probejack` feature is the sink that writes a run directory:
`framediff::probejack_sink::install()` (C: `fd_install_probejack_sink()`) reads `MPK_PROBEJACK_CAPTURE=<dir>` and
`MPK_PROBEJACK_CAPTURE_FRAMES` (`all` or `3,10-20`). Frame numbers and pass names come from the calls above, so the
ring trace and the run line up. Without a sink, `pj_target!` records only the digest.

### Attaching without relinking

Set `MPK_PROBEJACK_CTL=name` when the program starts (with level `off` if you like). The program creates a control page and a
background thread polls it every 50 ms; the call sites never read it. Then, from another process:

```sh
probejack-ctl name status
probejack-ctl name set frames,counters     # turn categories on in the running program
probejack-ctl name set off
```

The call sites must already be in the program: that is the one link. With `--features autoinit` the shared library starts
itself when it is loaded, so a C program needs no init call.

## GPU hazard events

For a port to Metal 4 (no automatic hazard tracking) or any explicit-sync API: the call sites below let
`runkit-hazards probejack <trace.rtr.zst>` say, per resource, where a GPU read can see wrong content. No adapter and no
project names: the reader knows the events. Off by default and not part of `all`: `MPK_PROBEJACK_LEVEL=hazards`
(or `all,hazards`). Rust: `probejack::hz::*`; C: `PJ_HZ_*` macros (one `PJ_ON(PJ_HAZARDS)` test) over `pj_hz_*`.

Handles are any stable 64-bit id (pointer, index, hash); `NONE` / `PJ_NONE` means unknown. Use a **submission id**
(`hz::submission_id()`, `pj_hz_submission_id()`) as `cb`, not a pooled command buffer's address: the object is reused, the submission is not.

| call site a port places | call (Rust) | class it feeds |
|---|---|---|
| command buffer starts encoding / is committed to a queue / the GPU starts it / completion handler | `cb_encode`, `cb_commit`, `cb_scheduled`, `cb_completed` `(cb, queue)` | all (ordering, in flight) |
| every GPU read of a resource, where it is bound or encoded | `read(res, cb, program, gen)` | all read classes; `gen` = content generation bound (or `NONE`) |
| every GPU write (blit, dispatch, render target) | `gpu_write(res, cb, Write::{Copy,Compute,Render}, gen)` | READ_BEFORE_WRITE_ORDERED, STALE_READ |
| every CPU write into GPU-visible memory (staging refill, `contents()` memcpy, `replaceRegion`) | `cpu_write(res, gen, off, size)`, `cpu_upload(...)` | WRITE_WHILE_IN_FLIGHT, STALE_READ, NO_UPLOAD_DECISION |
| barriers | `barrier(cb, scope::{BUFFERS,TEXTURES,RENDER_TARGETS})` | READ_BEFORE_WRITE_ORDERED |
| `signalEvent` / `waitForEvent` / fences, with the value and queue | `event_signal`, `event_wait`, `fence_signal`, `fence_wait` `(cb, obj, value, queue)` | READ_BEFORE_WRITE_ORDERED |
| residency set edits, `commit`, `addResidencySet` on a queue, `useResidencySet` on a command buffer | `residency_add/remove(set, res)`, `residency_commit(set, queue)`, `residency_attach(set, queue)`, `residency_use(set, cb)` | NOT_RESIDENT |
| argument table bound to a command buffer / entry rewritten by the CPU | `table_bind(table, cb)`, `table_update(table, slot, res)` | TABLE_UPDATED_IN_FLIGHT |
| resource created / released | `resource_create(res, kind, size, resident, replaces)`, `resource_destroy(res, Reason::{Destroyed,Kept})` | READ_UNWRITTEN, READ_AFTER_DESTROY. `Kept` (evicted, pooled, recycled: the id stays valid) is not a destroy. |
| a write notice was handled: at **every exit** of the code that decides whether the GPU copy of a noticed CPU write is refreshed | `upload_decided(res, gen, Decision::{Uploaded,SkippedUnchanged,KeptOldCopy,Deferred})`, C `PJ_HZ_UPLOAD_DECIDED` | STALE_READ (only for `KeptOldCopy` / `Deferred`), NO_UPLOAD_DECISION (notice with no decision) |
| a resource whose source memory is copied into a GPU object (a CPU write to the source is not a hazard for the GPU) | `resource_create_backed(res, kind, size, resident, replaces, Backing::{Shared,Copied})`, C `PJ_HZ_RESOURCE_CREATE_BACKED` | WRITE_WHILE_IN_FLIGHT only for shared backing |
| upload / copy on another queue | `gpu_write(.., Write::Copy, ..)` plus the CB queue ids and the event / fence calls above | GPU_OVERWRITE_IN_FLIGHT |
| names for the report | `label(obj, "name")` once per object | report text |

Use the same `queue`, `res` and `set` ids at every call site. A residency set with any `attach` / `use` event counts only for those
queues and command buffers; one with none counts for every queue (the old rule).

```c
uint64_t sub = pj_hz_submission_id();
PJ_HZ_CB_ENCODE(sub, QUEUE_A);
/* ... encode ... */ PJ_HZ_GPU_WRITE(res, sub, PJ_W_COMPUTE, gen);
PJ_HZ_CB_COMMIT(sub, QUEUE_A);                       /* in the completion handler: PJ_HZ_CB_COMPLETED(sub, QUEUE_A); */
PJ_HZ_EVENT_SIGNAL(sub, event_id, 5, QUEUE_A);       /* queue B: PJ_HZ_EVENT_WAIT(sub_b, event_id, 5, QUEUE_B); */
```

`crates/probejack/examples/metal4/hazards.m` does this with real MTL4 objects (queue A fills a buffer, queue B copies it, with and
without the event wait: `tests/mtl4_example.sh` expects READ_BEFORE_WRITE_ORDERED 1 and 0). `examples/hz_scenarios.rs` is a
synthetic producer with a positive and a negative scenario per class.

### Coverage: a count is never printed without what it was computed from

* Every class line says `checked with N inputs (read=.. write_cpu=..)`, or `NOT CHECKABLE (no cb_completed events)`, or
  `n/a (reads=21 ...)` when the trace holds too few reads (`--min-reads`). Never a bare 0.
* The producer counts, per event kind, records **written**, **dropped** (ring full), **lost** (the thread had no ring) and
  **skipped** (sampling). `shutdown()` (or `hz::publish_coverage()` earlier, for a program that may crash) writes them to the trace
  header (`pj.hz.<kind>=written,dropped,lost,skipped,rate`) and the identity file. The report turns a class that depends on a kind
  with drops into `checked ..., caveat: incomplete trace, read 120 dropped (ring full) ...`, and into `NOT CHECKABLE` when every read was lost.
* Two-word events are two records (head + continuation); a head whose continuation was dropped is counted as torn and skipped.

### Sampling and cost

Heavy per-read kinds can be sampled: `MPK_PROBEJACK_HZ_SAMPLE=read=8,gpu_write=8` (or `hz::set_sample("read", 8)`, C `pj_hz_set_sample`).
One call in N per thread is written; the others are counted exactly, and the report says `read sampled 1/8, total M (written W + skipped S)`
and puts `sampled: read 1/8, total M; a hazard on a skipped event is not seen` on every class that reads that kind. Sampling can hide a
hazard: use it to keep the cost down on a long run, not to certify a clean one. Do not sample the ordering kinds (`cb_*`, `event_*`, `barrier`).

Cost, Apple Silicon laptop, release build, best of 5 (`probejack-bench hazards` prints every kind with ns and M events/s; `tests/hazard_cost.rs` asserts loose limits):

| | off | on, 1 record (`cb_commit`) | on, 2 records (`read`) | `read` sampled 1/8 |
|---|---|---|---|---|
| ns per call, quiet machine (`cargo test --release`, n=1) | 0.27 | 5.0 | 8.4 | 1.8 |
| ns per call, loaded machine, ring drained by a thread (bench, n=3, taskpolicy -b) | 0.7-3 | 12-20 | 21-36 | 4.4 |

Writes go to the calling thread's own ring: no lock, no allocation, no formatting; the only shared state is a per-thread-sharded
counter set. Budget: at 30 ns per event, 20,000 hazard events per frame cost 0.6 ms (about 2 % of a 33 ms frame); with `read` sampled 1/8 the
same frame holds about 3x more reads for the same cost. Count your own events per frame (`read` + `gpu_write` + `cb_*`) and check; a run
whose probes cost more than 5 % of the frame proves nothing.

## Cost

Measured with `probejack-bench` on an Apple Silicon laptop (`taskpolicy -b`, `nice 19`, other jobs running, so
treat the numbers as upper bounds). Best of several runs, nanoseconds per call.
| call site | off | on (all categories, 0 ring drops) |
|---|---|---|
| `pj_event!` | 0.38 ns | 4.4 ns |
| `pj_counter!` | 0.38 ns | 2.7 ns |
| `pj_pass_begin!` | 0.38 ns | 4.4 ns |
| `pj_gpu_time!` | 0.38 ns | 5.8 ns |
| `frame_begin` + `frame_end` | 0.76 ns | 25 ns (includes the ring publish) |
| `pj_digest!` of 4 KiB | 0.38 ns | about 84 ns (49 GB/s): lane `a` of the shared digest; the old 4-lane hash took 140 ns in the same run (Pro, quiet, n=5) |

"On" is 1,000,000 calls per measurement into a ring of 4M records with a second thread draining it, so the numbers
include the cost of sharing the ring with a live consumer. With nobody draining and the ring full, the drop path is
cheaper (about 2 ns) but loses records; that is not what this table shows. "Off" is the loop itself plus one load.

## What it owns, what it does not do

Owns: the in-process instrumentation API (`pj_*`), record ids 0x0100-0x0FFF, run identity, the control block, the
capture sink registry. Does not: store payloads, depend on `framediff` or any L2 crate, compare or judge, keep its own
hash (digests are `mpk-base`), read another tool's registry.

## Tests

`cargo test` runs unit tests (SHA-1 vectors, the digest lane, the schema decoder) and integration tests: with
everything off the arguments are not evaluated and no name is interned; a frame with passes, GPU time, digests,
counters and an event goes through a ring and decodes back; the identity SHA-1 equals `shasum -a 1` of the test
binary; a second handle toggles the level of the running process; a capture sink sees the frames; the old `PROBEJACK_*`
names still work. `tests/c_example.sh` builds the C example, runs it under `ringtrace-collect` and checks the file.
Tests write under `$MPK_TEST_DIR` (default `target/mpk-test/`).

## Formats and exit codes

Formats: the record layout and `identity-<pid>.json` in [docs/probejack/schema.md](https://github.com/fxd0h/metalportkit/blob/main/docs/probejack/schema.md), the
control block `PJKD`. Exit codes: a library; `probejack-ctl` exits 0 ok, 1 not acknowledged, 2 usage, 3 control block
not found.

## Limits

- The call sites have to be in the program: it cannot observe one that does not link it.
- Records are numbers and short typed fields, up to 128 bytes. A full ring drops new events and counts them.
- One machine family was measured (see Cost). Take your own numbers with `probejack-bench` before you rely on one.

## Layout and dependencies

Dependencies: `ringtrace` and `mpk-base` (workspace crates) and `libc`. The old names of the settings are read in `src/compat.rs` only, with one warning, until the next minor release. Licence:
MIT (the repository root).
