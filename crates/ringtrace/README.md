# ringtrace

Event tracing for code where a log call is too slow, in Rust, about 3 ns an event. The library depends only on `libc`; the collector adds zstd. Each thread writes 32-byte records into its own ring in shared
memory. The write is a counter read, four stores and a relaxed store of the head index: about 2.7 ns on the machine
below, with no lock, no syscall and no allocation. A second process drains the rings, compresses them with zstd and
writes the file, so the traced program never waits for a disk.

It is aimed at one situation: you want millions of events per second from a running program (lock acquisitions,
section enter/exit, counters, per-frame marks) and you cannot afford for the measurement to change what you measure.
It is not a general logging library. Records are fixed-size numbers; names for them live outside the hot path.

![ringtrace architecture: per-thread rings in shared memory, drained by a collector process into a zstd file](https://raw.githubusercontent.com/fxd0h/metalportkit/main/docs/ringtrace/architecture.svg)

*Threads write into rings in shared memory; a separate collector drains them, compresses and writes the file.*

One of the pieces of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and
measuring the result. It works without the rest.

Status: 0.1. Measured on macOS / Apple Silicon only. The tests also run on Linux x86_64 in CI; no times were taken there.

## Use

```rust
use ringtrace::{id, trace, trace_sampled};
const LOCK_TAKEN: u32 = id::USER + 1;

fn main() {
    // MPK_RINGTRACE_SHM=mytrace  (MPK_RINGTRACE_CAP_LOG2=18 by default: 8 MiB per thread)
    if ringtrace::init_from_env() {
        ringtrace::meta("names", "257:LOCK_TAKEN");   // the reader will print the name
    }
    trace!(LOCK_TAKEN, 3, 0);                 // one relaxed load when tracing is off
    trace_sampled!(LOCK_TAKEN, 4, 0, 64);     // a hot site: about 1 call in 64, weighted
    ringtrace::frame_mark(1);                 // end of a frame: records a mark and publishes this thread's ring
    ringtrace::shutdown();                    // tells the collector to finish
}
```

### Typed events (a probe on a function)

```rust
use ringtrace::{event, Addr};
let (obj, p, ret, ra, frame) = (7u32, [1.0f32, 2.0, 3.0], 0u32, 0x1000u64, 1u64);   // what your function knows
event!(0x1400, "lookup_call", obj: u32 = obj, x: f32 = p[0], y: f32 = p[1], z: f32 = p[2], ret: u32 = ret,
       caller: Addr = ra, frame: u64 = frame);
```

Named, typed fields (up to 128 bytes: a head record plus `id::CONT` records, written all or none); the schema goes
into the meta text once per call site. Query by field name: `tools/ringtrace/ringtrace-query.py FILE --describe`,
`-e lookup_call -w 'ret==0' --box X0,Y0,Z0:X1,Y1,Z1 --group caller`. Page: [docs/add-a-probe.md](https://github.com/fxd0h/metalportkit/blob/main/docs/add-a-probe.md).

```sh
cargo build --release -p ringtrace-tools   # from the metalportkit root
./target/release/ringtrace-collect --shm mytrace --out run.rtr.zst &     # waits until the producer starts
MPK_RINGTRACE_SHM=mytrace ./your-program
python3 tools/ringtrace/ringtrace-read.py run.rtr.zst --stats --frames
python3 tools/ringtrace/ringtrace-read.py run.rtr.zst --tsv --names tools/ringtrace/ids.example.tsv | head
```

The reader needs `zstd` on the PATH and numpy. The file is a plain series of zstd frames, so `zstd -d` works too;
the block format is in `docs/ringtrace/design.md`.

### Pieces

- `crates/ringtrace`: the library. Depends only on `libc`.
- `crates/ringtrace-tools`: `ringtrace-collect` and `ringtrace-bench`.
- `tools/ringtrace/ringtrace-read.py`: reader (`--stats`, `--tsv`, `--frames`, `--header`, `--footer`, `--meta`).
- `tools/ringtrace/ringtrace-query.py`: typed events by field name (`--describe`, `--where`, `--box`, `--group`, `--agg`, `--per`, `--hex`, `--csv`).
- `tools/ringtrace/ringtrace-lifecycle.py`: follows objects (requests, loads) through their stages, by a JSON spec, and names the ones that never
  completed and where each stopped.

## How it works

Each thread that records an event gets its own ring the first time it does. A ring has one producer (that thread)
and one consumer (the collector), so neither side needs a lock. The producer owns the head index and the collector
owns the tail index. Both are 64-bit counters that only grow; a record's slot is the counter masked with the ring size.

![A ring drawn with 8 slots in three states: normal, wrapped, and full](https://raw.githubusercontent.com/fxd0h/metalportkit/main/docs/ringtrace/ring.svg)

*Head and tail only grow and slots wrap; when the collector falls behind and the ring fills, new events are dropped and counted.*

When the collector is late the code drops the new event and increments the ring's drop counter. It never overwrites
records the collector has not read yet, and the producer never waits. A burst that outruns the collector therefore
loses its newest events, and the footer of the output file says how many.

![The 32-byte record: ts, id, ring, weight, a, b](https://raw.githubusercontent.com/fxd0h/metalportkit/main/docs/ringtrace/record.svg)

*One record is 32 bytes: a timestamp, an id with the ring number and a weight packed beside it, and two payload words.*

The write itself is short. The producer reads the tick counter, checks there is room (using a cached copy of the
tail, so it usually does not touch the consumer's cache line), stores four words, and updates the head. The
provisional head is a relaxed store on every event. The published head, which is what the collector normally trusts,
is a release store once per 64 events, because that store is the expensive instruction.

![Producer write path in seven steps, with the 2.77 ns figure and the sampling countdown](https://raw.githubusercontent.com/fxd0h/metalportkit/main/docs/ringtrace/write-path.svg)

*The producer path is a counter read, four stores and a relaxed head store, with one release store per 64 events; hot sites can be sampled.*

### What it does about the hard parts

- Full ring: the event is dropped and counted per ring. The collector reports drops in its footer. Nothing blocks.
- Last events of a burst: the head is published with a release store only every 64 events, because that store costs
  about 75 ns. The collector reads the provisional head once a ring has been still for 20 ms. `frame_mark` publishes
  at once, for code that has a natural boundary.
- Hot sites: `trace_sampled!` records one call in N on average (random gap, so a periodic caller cannot alias), and
  each record carries its gap as a weight. Summing weights gives an unbiased call count.
- Threads: a thread gets its ring on its first event; the ring of a thread that ended goes to the next new one. At most 128
  threads have one at the same time, and events of a thread without a ring are counted as drops.
- Disk: `--max-bytes` caps the output file. On macOS `--refuse-internal` refuses to write to the boot disk (exit 78, a policy refusal).

## Numbers

Machine: Apple M5 Max, macOS, Rust 1.99 release build (`opt-level 3`, thin LTO), machine otherwise lightly loaded
(load average about 2). Times are medians (p50) over bursts of 256 events, each burst timed with the tick counter
(1 GHz here, so one tick is 1 ns and a 256-event burst is measured to well under 0.1 ns per event). Reproduce with
`cargo build --release -p ringtrace-tools && ./target/release/ringtrace-bench all`. The rows below come from the commands shown.

| what | ns per event | command |
|---|---|---|
| store path alone: 1 thread, ring bigger than the run, no consumer | 2.77 (3 runs, all 2.77) | `lat --threads 1 --cap-log2 19 --max-events 400000` |
| 1 thread as fast as possible, drain thread discarding | 2.6 to 2.8 (4 runs; one run had 421k drops of 912M) | `lat --threads 1 --secs 3 --drain` |
| 1, 4, 8 threads at 2M events/s each, drain thread | 3.9 / 3.8 / 3.7 in the first run; 8 threads 3.3 to 3.7 over four runs | `lat --threads N --rate 2000000 --drain` |
| sampled site, 1 call in 16, per call | 1.14 | `lat --sample 16 --drain` |
| sampled site, 1 call in 64, per call | 0.81 | `lat --sample 64 --drain` |
| ring full, no consumer (the drop path) | 0.65 | `lat --threads 1 --secs 3` |
| tracing off, added to a 0.29 ns loop | below measurement noise (-0.02 ns); 0.2 to 0.4 ns if the call is not inlined | `off` |
| for comparison: the tick counter itself | 0.25 | `ticks` |
| for comparison: `mach_absolute_time` | 4.2 | `ticks` |
| for comparison: `Instant::now().elapsed()` | 30 | `ticks` |

Things to know when reading the table:

- The paced rows are slower than the unpaced drain row. A likely reason is that the drain thread has just read the
  lines the producer is about to write, so the first store of each pair of cache lines misses. I have not isolated it.
- p99 is 5 to 7 ns and p99.9 is 10 to 40 ns in the multi-thread rows; the maximum burst is in the microseconds
  (a 256-event burst that got descheduled, or a page fault). The 8-thread run shares cores with the drain thread.
- This is one machine and a handful of runs. An earlier version of this code, measured on a different Apple chip
  with a different harness, saw about 2.1 ns for the producer. I could not reproduce that figure here.
- Compression, on a regular synthetic stream (2 threads, 2M events), compressed bytes per record: `planes` 0.15, `cols` 0.72,
  `rows` 1.00. That stream is far more regular than a real trace, so only the order means anything; measure your own
  before choosing a layout.

## Tests

`cargo test --release -p ringtrace -p ringtrace-tools` runs the library tests (round trip, a full ring drops and counts, `frame_mark` publishes, four
producer threads against one drainer lose and reorder nothing, sampled weights recover the call count within one open
gap), the collector's unit tests, and an end-to-end test that runs the collector and a demo producer as separate
processes and checks the reader's counts against the producer's. The reader part of that test is skipped if
`zstd` or numpy is missing.

## Limits

- Fixed 32-byte records: two 64-bit payload words plus an id. Longer events: `event!` (up to 128 bytes of typed
  fields over several records); text goes through `emit_str` (8 bytes per record, cold path).
- The ring does not wrap over old events: when full, new events are lost, not old ones.
- Timestamps are raw counter ticks, not wall time. The header has the frequency and the collector records the wall
  clock at attach time in its header text.
- 128-byte alignment is chosen for Apple Silicon. It wastes a little memory elsewhere but is correct.

## Licence

MIT.
