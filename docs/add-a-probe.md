# Add a probe in 5 minutes

You want to know what a function does at run time: every call, with its arguments, its result and its caller, and
then ask questions like "calls inside this box where it returned 0, grouped by caller". Do not print log lines for
this. One typed event per call goes into a [ringtrace](../crates/ringtrace/README.md) ring (about 3 ns per 16 bytes,
no lock, no syscall), and `ringtrace-query.py` answers the question from the file afterwards.

Why not a log line: a log line per call is too slow for a hot function, so people print a summary every few seconds
and lose the calls they needed; the summary only answers the questions you thought of before the run; and grepping
floats out of text is error-prone. A ring record keeps every call and costs nothing when the probe is off.

## 1. Place the call (one line per call site)

Rust, with only `ringtrace`:

```rust
use ringtrace::{event, Addr};
const LOOKUP_CALL: u32 = 0x1400;              // >= 0x100 (ringtrace::id::USER); >= 0x1000 if you also use probejack

// at init, after ringtrace::init_from_env(): optional, makes a probe that never fired show up as events=0
ringtrace::declare_event!(LOOKUP_CALL, "lookup_call", obj: u32, x: f32, y: f32, z: f32, out: f32, ret: u32, caller: Addr, frame: u64);

// in the hooked function (or your post-hook):
event!(LOOKUP_CALL, "lookup_call", obj: u32 = obj, x: f32 = p[0], y: f32 = p[1], z: f32 = p[2], out: f32 = out,
       ret: u32 = ret, caller: Addr = return_address, frame: u64 = frame_no);
```

Rust, with probejack (gated by its `events` category): the same fields with `probejack::pj_record!(...)`.

C or C++, with probejack: a packed struct and its schema string.

```c
struct __attribute__((packed)) { uint32_t obj; float x, y, z, out; uint32_t ret; uint64_t caller, frame; } r =
    { obj, p[0], p[1], p[2], out, ret, (uint64_t)ra, frame };
PJ_RECORD(0x1400, "lookup_call|obj:u32,x:f32,y:f32,z:f32,out:f32,ret:u32,caller:addr,frame:u64", r);
```

Field types: `u8 u16 u32 u64 i8 i16 i32 i64 f32 f64 bool addr` (`addr` is a u64 shown in hex; `usize` is written as
u64). Up to 128 bytes per event. The values are converted with `Into`, so a `u32` fits a `u64` field and a pointer or
`u64` fits an `Addr`. When tracing is off the call is one relaxed load and the values are not evaluated.

What the macro does: packs the fields in order (little-endian, no padding) into a head record and `ceil(bytes/16) - 1`
continuation records, written all or none; the first call of each call site writes the schema
`schema.<id>=lookup_call|obj:u32,...` into the trace's meta text. The reader needs nothing else: no id table, no
bit layout to remember.

## 2. Run with a collector

```sh
ringtrace-collect --shm myprobe --out run.rtr.zst &      # waits for the producer; writes zstd blocks
MPK_RINGTRACE_SHM=myprobe ./your-program                 # probejack: MPK_PROBEJACK_SHM=myprobe
```

If your program opens the ring under another variable (`ringtrace::init_from_env_prefix("MYAPP_TRACE")` reads
`MYAPP_TRACE_SHM`), use that one. The ring must be large enough for the burst between collector drains
(`MPK_RINGTRACE_CAP_LOG2`, default 18 = 262144 records per thread); drops are counted, never silent.

## 3. Ask the question

```sh
Q="python3 tools/ringtrace/ringtrace-query.py run.rtr.zst"     # installed as ringtrace-query.py
$Q --describe                                   # events, fields, counts, incomplete events, ring drops
$Q -e lookup_call --limit 20                    # rows, in time order (TSV; --csv for CSV)
$Q -e lookup_call -w 'ret==0' --box 1980,1550,0:2060,1640,30 --group caller
$Q -e lookup_call -w 'out==nan' --group caller --agg min:z,max:z,nan:out
$Q -e lookup_call -w 'ret==0' --fields x,y,z,out,caller,_frame --sort -_t_ns --limit 50
```

- `-w 'F OP V'` (repeatable, all must hold): `== != < <= > >=`, numbers, `0x` hex, `nan` (`F==nan` is "is NaN").
- `--box X0,Y0,Z0:X1,Y1,Z1` over `--box-fields` (default `x,y,z`), inclusive, any number of dimensions.
- `--group F[,F]` gives a count per value (weighted by sampling) and `--agg op:F` with `min max mean sum nan`.
- `--per EVENT`, with `--group`: count and sums divided by the records of EVENT in the window (`--per 0x2`, the frame marks,
  gives calls and time a frame); `mean`, `min`, `max` are not divided. No such record: exit 4.
- `--hex F,F` prints integer fields in hex (a code address kept in a `u32`).
- `--after EVENT[:K]` starts a measurement window at the K-th record of EVENT (a typed event name or any record id;
  e.g. a "scene ready" event your program emits once it has put the test in a known state), `--window-s S` ends it
  S seconds later. If EVENT is not in the file the query exits 4: the window never started, which is a void run,
  not "zero events".
- Implicit columns: `_frame` (the first frame mark at or after the event, on any thread), `_t_ns`, `_ring` (thread).

Coding agents: the MCP tool `read_trace` takes the same arguments (`file`, `event`, `where`, `box`, `group`,
`agg`, ...); with only `file` it describes the events.

## 4. Before you trust the numbers

- A probe that reads 0 proves nothing until it has seen a known case: run once where the function must be called
  (a positive control) and check `--describe` shows events > 0, and that `declare_event!` shows `events=0` when it
  is silent.
- `ring_drops` in `--describe` must be 0, or say how many events are missing.
- Cost: `ringtrace-bench typed` prints ns per `event!` call (7 fields, 3 records); a sampled site uses
  `trace_sampled!` with two plain words instead.

## Files

- `crates/ringtrace/src/event.rs`: `event!`, `declare_event!`, `Addr`, the wire format.
- `crates/probejack`: `pj_record!` (Rust), `PJ_RECORD` / `pj_schema` / `pj_record_bytes` (C).
- `tools/ringtrace/ringtrace-query.py`: the query tool; `tools/ringtrace/tests/test_query.sh` is its test.
