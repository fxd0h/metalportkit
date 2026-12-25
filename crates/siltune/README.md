# siltune

Size and schedule threads on Apple Silicon Macs: for Rust programs that spread work over the fast cores and must not land on the slow ones. It depends only on `libc`. It reads what the machine is, sets QoS and real-time policy on threads, joins interval workgroups, and has a fan-out pool for spreading short jobs over the fast cores.

![M1-M4 have Performance and Efficiency clusters; M5 Pro and Max have Super and Performance; fast_cores counts every non-efficiency cluster](https://raw.githubusercontent.com/fxd0h/metalportkit/main/docs/siltune/cores.svg)

One of the pieces of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and measuring the result. It works without the rest.

**macOS only** for the parts that talk to the system (`qos`, `workgroup`, `fanout`, `Profile::measure`). The profile types, presets and overrides compile on any OS, so sizing code can be tested elsewhere. Status 0.1; tested on an Apple M5 Max and an Apple M5 Pro. Other chips are covered by presets from vendor specifications and have **not** been measured by this crate.

## Pieces

**`Profile`** reads the chip name, every CPU cluster (`hw.perflevelN.*`, fastest first), logical CPUs, GPU core count (IOKit `AGXAccelerator`), and unified memory.
`fast_cores()` counts every cluster that is not "Efficiency". On M5 Pro and Max the second cluster ("Performance") is a fast cluster too, so counting only level 0 undersizes pools by a factor of 3.
Presets `m1`, `m4-pro`, `m5-pro`, `m5-max` and per-field overrides (`with_overrides("MYAPP", &get)` reads `MYAPP_FAST`, `_EFF`, `_CPUS`, `_GPU_CORES`, `_RAM_GIB`) let you test the sizing code for a machine you do not have. A profile says whether it was `Measured`, a `Preset` or `Overridden`.

**`qos`**: `set(Class, relative)`, `get()`, `spawn(name, Class, relative, f)`, and `set_realtime(period, computation, constraint, preemptible)` for the Mach time-constraint policy (audio, a frame deadline).

**`workgroup`**: `Workgroup::new(name)` makes an interval workgroup (looked up with `dlsym`; `None` when this system lacks it), `join()` returns a guard that leaves on drop, `start(period_ns)` / `finish()` mark each interval.

**`fanout::Pool`**: `pool.run(n, &|i| ...)` runs `f(0)..f(n-1)` over the workers and the caller and returns when all are done. Workers have a QoS, can join a workgroup, and spin for a short window (default 200 microseconds) before sleeping. A panic in a task is reported after all tasks are done; the pool stays usable.

```rust
use siltune::{fanout::Pool, qos::Class, workgroup::Workgroup, Profile};
use std::sync::Arc;

fn main() -> std::io::Result<()> {
    let p = Profile::current().expect("not a Mac");
    println!("{p}");   // Apple M5 Pro [Measured]: Super 5 Performance 10 | 15 logical | GPU 16 cores | 24 GiB
    let mut b = Pool::builder().workers(p.fast_cores() as usize - 1).qos(Class::UserInteractive, 0);
    if let Some(g) = Workgroup::new("frame") { b = b.workgroup(Arc::new(g)); }
    let pool = b.build()?;
    pool.run(64, &|_i| { /* encode list _i */ });
    Ok(())
}
```

## Micro bench

`cargo run --release --example profile` prints the profile. `cargo run --release --example bench` compares one `run` of 8 items (about 20 us each of integer work) for the pool with and without spin, spawning scoped threads each time, and one thread.
Run on an Apple M5 Pro that was busy with other work and at background priority (`taskpolicy -b`, `nice 19`), medians of 300 to 3000 runs, two executions:

| per run of 8 items | run 1 | run 2 |
|---|---|---|
| pool, spin 200 us | 158.6 us | 44.2 us |
| pool, no spin | 80.0 us | 62.0 us |
| scoped threads spawned per run | 182.7 us | 119.3 us |
| one thread | 177.5 us | 200.2 us |

The two runs disagree a lot, so these numbers show only that a persistent pool beats spawning threads (about 2 to 4 times here) and that parallel runs are faster than serial on this load. They do not show the best case, and they do not show whether spin beats no spin. Repeat on an idle machine at normal priority before relying on a number.

## Tests

`cargo test --release`: presets are consistent (fast + efficiency = logical CPUs), overrides use the host's prefix, the measured profile is sane (needs a Mac), QoS reads back what was set, the real-time policy is accepted, a workgroup joins, starts, finishes and leaves, every fan-out item runs exactly once for several sizes, 2000 back-to-back small jobs with sleeps in between, a pool in a workgroup at QoS, a panicking task.

## Limits

- Presets are public specifications, not measurements; the real counts come from `Profile::measure`.
- GPU core count comes from an IOKit property that Apple does not document; `0` means it could not be read.
- No Metal limits (working set, threadgroup memory) in this crate; it has no Metal dependency.
- `Workgroup` objects are not released when dropped (there are few, and they live as long as the process).
- Real-time policy values are in nanoseconds and converted with the Mach timebase; bad values are not clamped beyond `u32` ticks.

## Licence

MIT.

## Settings

`Profile::with_overrides(prefix, get)` takes the host's own prefix; the default prefix of this repository is `MPK_SILTUNE` (keys `<PREFIX>_TOP`, `<PREFIX>_PERF`, ...).
