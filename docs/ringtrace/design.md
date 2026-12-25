# Design and wire format

## Goals

1. The producer path must cost a few nanoseconds and never block, allocate, take a lock or enter the kernel.
2. Tracing off must cost one relaxed load.
3. Nothing the traced program does should depend on the disk. A second process drains, compresses and writes.

## Memory layout

One shared mapping per trace, created by the producer. The name is a POSIX shm name, or a file path when it starts
with `/` or `./` (a file on a RAM disk keeps the SSD out of it; a regular disk file works too).

```
offset 0                  Header, 128 bytes, 128-byte aligned
offset 128 .. 8192        meta text: "key=value\n" lines, appended by the producer (ringtrace::meta)
offset 8192 + i * stride  ring i, i < 128
                            RingCtl, 384 bytes = 3 lines of 128 B:
                              line 0: head (published), prov (provisional head)
                              line 1: tail (consumer)
                              line 2: drops, os_tid, state
                            2^cap_log2 records of 32 bytes
```

Apple Silicon cache lines are 128 bytes, so the producer's lines (head, prov) and the consumer's line (tail)
are separate. The default ring is 2^18 records, 8 MiB, per thread. Pages are touched once when the thread
registers, because a first touch inside the hot path costs about 25 microseconds per 16 KB page.

A ring is handed to a thread the first time it records an event. When the thread exits, the ring is marked retired; the next
new thread takes a retired ring first and goes on with its counters, so nothing that the collector has not read is lost
(`os_tid` then names the new thread). At most 128 threads have a ring at the same time. An event of a thread that got none
is counted in `lost_no_ring`.

## Header

| field | type | meaning |
|---|---|---|
| magic | u64 | `0x52494e4754524331` ("RINGTRC1") |
| version | u32 | 1 |
| max_rings, cap_log2, rec_size | u32 | 128, ring size exponent, 32 |
| ring_stride | u64 | bytes from one ring to the next |
| freq | u64 | tick counter frequency in Hz |
| start_ticks | u64 | counter value when the mapping was created |
| pid | u32 | producer process id; the collector stops when it is gone |
| state | u32 | 1 ready, 2 closed (producer called `shutdown`), 3 claimed (one producer is taking over an object whose creator is gone; the others wait) |
| next_ring | u32 | rings handed out |
| meta_len | u32 | bytes of meta text published (release store after the bytes) |
| lost_no_ring | u64 | events lost because all 128 rings belonged to living threads |
| reused | u64 | times a retired ring went to a new thread |

An object can outlive its program. A producer that finds one whose creator is gone claims it with a compare-and-swap of
`state`, so that only one of several does. If that creator never recorded anything, the new one takes the object over, and a
collector that is attached already keeps following it; else the object is unlinked and made afresh.

## Record

32 bytes, little endian: `ts u64 | id u32 | ring u16 | weight u16 | a u64 | b u64`.

`ts` is the raw tick counter. On aarch64 that is `cntvct_el0`, read in a fraction of a nanosecond; its frequency is
in the header. An M5 Max reports and measures 1 GHz; earlier Apple chips are usually described as 24 MHz (not measured here), which makes one tick 41.7 ns. Do not assume a value, read it.
`weight` is 0 or 1 for an ordinary event, and the gap length for a sampled one.
Ids below 256 are reserved: 1 = string chunk, 2 = frame mark. Everything from 256 is the application's.

## Producer protocol

For each event: read the counter; if the ring is full (head - cached tail >= capacity) refresh the cached tail
with one acquire load, and if it is still full count a drop and return. Otherwise store the four words, bump
the thread's head, store it to `prov` (relaxed), and every 64th event store it to `head` (release).

The release store is the expensive instruction (about 75 ns on Apple Silicon), so it is amortised over 64 events.
The price is that the collector cannot see the last few events of a burst from `head` alone. It reads up to `prov`
instead once a ring has not moved for 20 ms. That rule is safe because by then the producer's stores have
long since drained from its store buffer. `frame_mark` closes the gap on purpose: it records a frame event and
publishes the head, so the collector sees everything up to the frame boundary right away.

## Sampling

`trace_sampled!(id, a, b, every)` keeps a per-thread, per-site countdown. The skip path is a decrement and
a branch. When the countdown ends the event is recorded with `weight` = the gap since the last record, and a new gap
is drawn uniformly from `1..=2*every-1` (xorshift32, mean `every`). Random gaps keep a periodic event from
lining up with the sampling period. The sum of weights is an unbiased count of calls; it is short by at most the
gap that was open when tracing stopped.

## Collector file

A series of zstd frames; `zstd -d` reads the whole file. The decoded stream is a series of blocks with a
32-byte header `u32 'RTBK' | u32 kind | u32 ring | u32 n | u64 base_ts | u64 0`.

| kind | payload |
|---|---|
| 0 | header text: `ringtrace=1`, `freq`, `start_ticks`, `pid`, `layout`, ..., then the producer's meta text |
| 1 | `n` records of one ring, timestamps replaced by deltas from the previous record (first one 0, absolute value in `base_ts`) |
| 2 | footer text: per ring `events` and `drops`, then `ring_reuses`, `lost_no_ring` and the totals (`total_drops` includes `lost_no_ring`) |
| 3 | the meta text again, read at the end (lines added after the collector attached) |

Kind 1 payload layouts, chosen with `--layout` and recorded as `layout=` in the header text:

- `cols`: four u64 columns (ts delta, id/ring/weight word, a, b)
- `planes`: 32 byte-planes, plane j holds byte j of every record (default; compresses best on the synthetic stream, see README)
- `rows`: records as they are

The collector stops when the producer calls `shutdown`, when the producer's pid no longer exists, or on SIGTERM and SIGINT; each
time it drains the rings and writes the footer. When the producer's pid cannot be seen from this host it ends after 30 s without a
record (`--idle-secs`). It writes to the file at least every `--flush-ms` (1000), so that a reader can follow a living run. An object left by a
program that is gone and never recorded is waited out for `--stale-secs` (60) in case a new producer takes it over. A size cap
(`--max-bytes`, default 32 GiB) stops a runaway trace from filling the disk; frames past it are counted and dropped.
`--refuse-internal` (macOS) refuses to start when the output is on the boot disk.
