# metalbits

Small building blocks for people who write or port a Metal renderer in Rust. Three independent pieces, each with a small API, tested
with synthetic data and on a real Metal device:

| piece | question it answers | needs Metal |
|---|---|---|
| `deps` | Which passes of a frame must wait for which, given what each one reads and writes? | no |
| `clock` + `retire` | Has the GPU finished everything that could still read this resource, so that I can free it? | no (`metal::track` ties it to a commit) |
| `encdedup` | Which encoder `set*` calls would change nothing, so that I can skip them? | no (`metal::RenderDedup`, `ComputeDedup`, `ArgumentDedup` wrap real encoders and argument tables) |

![metalbits: pass waits from memory reach, an epoch clock with a retire queue, and a redundant-state filter](https://raw.githubusercontent.com/fxd0h/metalportkit/main/docs/metalbits/overview.svg)

*Left to right, top to bottom: hazard-based waits between passes, the retire queue behind an epoch clock, and the encoder filter.*

Written in Rust (edition 2021). The pure parts depend on `libc` only. The `metal` feature (on by default, macOS only)
adds `objc2`, `objc2-metal` and `block2`. The `metal` module is Metal 4 only: it needs macOS 26 and a GPU of the Metal 4
family at run time (check `supportsFamily(MTLGPUFamily::Metal4)`). License MIT. Status 0.1.

One of the pieces of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and
measuring the result. It works without the rest.

## Why

A renderer that ports a frame from another API often has to answer three questions that Metal does not answer for it.

1. Metal 4 leaves synchronisation to you (barriers, fences, events). Chaining every pass
   behind the previous one is correct but serial. If you know each pass's reads and writes you can wait only where a
   hazard exists.
2. A resource the CPU has finished with may still be read by a command buffer in flight. Freeing it early is a
   use-after-free on the GPU, which shows up as flicker or a device hang, not as a crash. You need one rule for when
   freeing is safe, applied in one place.
3. Draw code written for another API sets all state before every draw. Most of those calls repeat the previous draw's
   values.

## deps

```rust
use metalbits::deps::{self, Access};

let mut a = Access::default();
a.read(0x1000, 256).write(0x2000, 256);   // ranges in any u64 address space you choose
let mut t = Access::default();
t.read_resource(7);                       // a whole resource by id (a texture)
a.normalize(); t.normalize();
let acc = vec![a, t /* ... */];
let waits = deps::deps_for(&acc);         // waits[i] = earlier passes pass i must wait for
assert!(deps::check(&acc, &waits).is_empty());
let depth = deps::critical_path(&waits);  // longest wait chain, in passes
```

`deps_for` takes every earlier pass with a read-after-write, write-after-write or write-after-read hazard and removes
the ones already implied by another wait (transitive reduction). A pass you cannot describe is
`Access::everything()`: it waits for all earlier passes and all later passes wait for it. A pass that orders itself
some other way is `Access::untracked()`. `check` takes the waits you actually encoded and lists the hazardous pairs
that are not ordered; run it in tests and in a debug mode.

Tests: unit tests for each hazard kind and the reduction; 300 random frames compared with a brute-force closure
(same ordering, never more edges). On a real device (`tests/metal_live.rs`): 4 independent chains of 6 compute passes,
interleaved, one `MTLFence` per wait from `deps_for`. The critical path is 6 passes instead of 24, no pass has more than
one wait, and every chain's words equal the CPU's.

## clock and retire

```rust,ignore
use metalbits::{clock::{Clock, mask}, retire::Retire, metal::track};

let clock = Clock::new(2);                    // domain 0: graphics queues, domain 1: upload queue
let owner = Retire::new(clock.clone());

let sub = clock.begin(0);                     // before encoding
track(&sub, &commit_options);                 // before commit: held until the commit feedback arrives
// ... encode, commit ...
drop(sub);

owner.retire(/*class*/ 2, mask(0), bytes, Box::new(texture));   // the drop of `texture` is the free
let freed = owner.reap();                     // from your frame tick: drops what the GPU is past
```

The clock gives a submission a number when it begins. The number ends when every command buffer it committed has
landed, or when the guard is dropped without committing. `done` is the highest N such that every number up to N ended,
so a newer command buffer that finishes first cannot make an older one look finished. A ticket is "submissions begun
so far". `passed(ticket, mask)` is one atomic load per domain. Domains are independent, so a slow upload does not hold
back freeing a graphics resource. If a command buffer is lost, `Landing::lost()` ends its number so nothing behind it
stalls, but tickets that cover it pass only after a later submission really lands.

`retire` costs one ticket and one ring write: no lock, no allocation after a thread's first call. `reap` runs the
payloads whose ticket passed, lowest `class` first (give views a lower class than the textures they name). It also
tracks retired-not-reaped bytes against a cap and runs your shrinkers over the cap or under OS memory pressure.
`Moved<T>` carries a value that is not `Send` by type, such as a Metal object, to the reaping thread.

Tests: contiguous watermark with out-of-order landing; dropped submission; split submission; lost work; masks; more
submissions than the in-flight ring holds; a race test (3 threads begin and land while another takes tickets: 78,398
passed tickets seen in one run, none covering a live submission); retire order, masks, cap and pressure; 1,000,000
payloads from 2 threads with none lost (about 38 % of them took the full-ring slow path in that run, which is counted
and never blocks). On a real device: a buffer retired while a kernel that reads it is still encoding is freed only
after the feedback of its commit arrives.

## encdedup

```rust,ignore
use metalbits::metal::{ArgumentDedup, RenderDedup};

let d = RenderDedup::new(&encoder);
d.set_pipeline(&pso);
d.set_scissor(rect);
let args = ArgumentDedup::new(&fragment_table);          // Metal 4 binds by address, through argument tables
unsafe { args.set_address(color.gpuAddress(), 0) };
unsafe { d.inner().drawPrimitives_vertexStart_vertexCount(MTLPrimitiveType::Triangle, 0, 3) };
let counts = d.counts();   // forwarded and dropped per kind
```

A Metal 4 encoder keeps pipeline and fixed-function state until it is set again, and an argument table keeps its
addresses, so a set call with the same value changes nothing the GPU sees. The filter remembers the last value per slot and says
whether a new call is redundant. `Filter` itself is plain Rust (pipeline id, fixed state as six words, buffer address
and offset per stage and index, inline bytes up to 256, for front ends that have them). Draws, dispatches, barriers and
`endEncoding` are never filtered. An encoder wrapper belongs to one encoder, an `ArgumentDedup` to one table.

Tests on a real device compare the output with and without the filter. Compute: 8 dispatches ping-ponging two buffers,
the constant changed halfway; the words equal the CPU's and 13 of 32 set calls are dropped. Render: 5 draws into a 16x16
target with scissor and colour changes; the pixels are identical and 16 of 25 set calls are dropped. These counts
describe the synthetic test, not a real frame. No timing is claimed: the saving per call has not been measured here.

## Build and test

```sh
cargo test --release -- --test-threads=1                          # 23 unit tests + 4 Metal tests (macOS)
cargo test --release --no-default-features                        # pure parts only, any platform
```

Metal tests print `SKIPPED` and pass when there is no Metal 4 device.

## Limits

- `deps` knows only what you tell it: a read you forget to declare is a wait that is missing. `Access::everything()` is the safe answer.
- The saving of the encoder filter was counted, not timed.
- The `metal` module does not work on virtual machines without a Metal 4 GPU.

## Related

The Metal pipeline-archive note is in [docs/mtl4-archive](https://github.com/fxd0h/metalportkit/blob/main/docs/mtl4-archive/README.md): why `serializeAsArchiveAndFlush`
returns NO unless the serializer is configured with `CaptureBinaries` alone.

## License

MIT (the repository root).
