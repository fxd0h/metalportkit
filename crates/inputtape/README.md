# inputtape

Record gamepad, keyboard and mouse state to a small text file and play it back, for repeatable tests of programs that read input. A Rust crate without dependencies. You record one session by hand, then replay it, cut it down, or replay it on a slower or faster machine and get the same input at the same place.

![Two runs of one tape: the phase marker arrives at frame 30 when recording and frame 500 when replaying; replay follows the frames since the marker](https://raw.githubusercontent.com/fxd0h/metalportkit/main/docs/inputtape/tape.svg)

*The host names a phase. The tape counts frames and microseconds since that marker, so a different load time does not shift the input.*

One of the pieces of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and
measuring the result. It works without the rest.

Status: 0.1. Tests pass on macOS / Apple Silicon, and on Linux x86_64 in CI. The crate has no operating-system code, and no clock of its own.

## What it does

- **Recorder**: writes a line only when a state changed. An idle controller costs nothing.
- **Two clocks in every line**: the host's frame count and wall microseconds. Replay follows frames (the same place at any frame rate, the default) or wall time.
- **Phase markers set by the host**: `recorder.phase(clock, "level-2")`. Every line also carries the frames and microseconds since the latest marker. A replay calls `begin_phase("level-2", now)` when it reaches the same place, even if getting there took longer.
- **Devices**: any number of pads (buttons bitmask, two triggers, four stick axes), the set of keys down, and the mouse (buttons, position, wheel total).
- **`inputtape` tool**: `info`, `cut`, `trim`, `walk`.
- **Replayer is pure**: you give it the host's `Clock` every step. Nothing reads the system time, so it also works in a fixed-step simulation or in a unit test.

## Use

```rust
use inputtape::*;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let ck = |f| Clock { frame: f, wall_us: f * 16_667 };

    // record
    let mut rec = Recorder::new(std::fs::File::create("run.tape")?, ck(0))?;
    rec.phase(ck(30), "gameplay")?;
    rec.pad(ck(45), 0, &PadState { buttons: 1, left_x: 1.0, ..Default::default() })?;
    drop(rec);

    // replay
    let tape = Tape::parse(&std::fs::read_to_string("run.tape")?)?;
    let mut rp = Replayer::new(tape, Align::Frame, ck(0));
    rp.begin_phase("gameplay", ck(500));          // the host got there at frame 500 this time
    let _now = rp.step(ck(515));                  // &Snapshot: pads, keys, mouse held at that point
    Ok(())
}
```

`cargo run --example record_replay` prints a tape and a replay. Merging the replayed state with live input
(for example adding it during a boot phase and replacing live input later) is up to the host: the snapshot is data.

Environment: the host chooses its own variable prefix (the default is `MPK_INPUTTAPE`), `Config::from_env("MYAPP_INPUT")` reads
`MYAPP_INPUT_RECORD=<file>`, `MYAPP_INPUT_REPLAY=<file>`, `MYAPP_INPUT_ALIGN=frame|wall`.

## The `inputtape` tool

```sh
cargo run --release --bin inputtape -- info run.tape
inputtape cut  run.tape --from 100 --to 600 -o short.tape        # absolute frames
inputtape cut  run.tape --phase gameplay --from 0 --to 300 --wall   # with --wall, --from/--to are microseconds
inputtape trim run.tape --margin 30 -o trimmed.tape                # drop the idle start, keep 30 frames before the first press
inputtape walk run.tape --step 60                                  # the held state every 60 frames, per phase
```

A cut rebases frames and microseconds to 0 at `from`, restarts the clocks of the phase active at `from`, and
writes the state held at `from` (a button held during the cut point stays held). When you cut on frames, the wall
time of the cut point is taken from the last record before it, so the wall clock can be off by one idle gap.

## File format (version 2)

One record per line: `M` phase marker, `P` pad, `K` keys, `S` mouse, `E` host event (not input, to help choose a marker).
Every line starts with a stamp of five numbers: `frame phase phase_frame wall_us phase_wall_us`. Floats are
written shortest-round-trip, so they come back bit-exact. Details in `src/format.rs`. Version 1 files (an earlier private
format) are not read.

## Tests

`cargo test --release`: text round trip is byte-exact; unchanged state writes nothing; replay is aligned by frame
and by wall time across different start offsets; forward stepping equals random access; for 20 random tapes and four cut
ranges, replaying the cut tape equals replaying the original over the same span; phase cuts; trim; config prefix; error line numbers.

## Limits

- Mouse is absolute position plus wheel total. Raw relative deltas are not stored; take differences between samples.
- No end-of-tape marker: a tape ends at its last record, and the replayer holds the last state after that.
- Phase names are one word; whitespace becomes `_`. If a name repeats, `begin_phase` finds the first one.

## Licence

MIT.
