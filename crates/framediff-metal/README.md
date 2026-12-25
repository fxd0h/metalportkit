# framediff-metal

The Metal adapter of [framediff](https://github.com/fxd0h/metalportkit/blob/main/crates/framediff/README.md), for renderers on Metal 4: read render targets back from textures and record them in
a run, so that two runs can be compared. macOS only (the crate is empty elsewhere). Metal 4 only: macOS 26 and a GPU of the Metal 4 family; `read_texture`
and `record_texture` take an `MTL4CommandQueue`.

One of the pieces of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and
measuring the result.

```rust
#[cfg(target_os = "macos")]
use framediff_metal::format_of;

#[cfg(target_os = "macos")]
fn main() {
    use objc2_metal::MTLPixelFormat;
    assert!(format_of(MTLPixelFormat::RGBA8Unorm).is_some());    // a format that can be recorded
}
#[cfg(not(target_os = "macos"))]
fn main() {}
```

A complete program, from the device to two recorded runs, is the sample:

```sh
git clone https://github.com/fxd0h/metalportkit && cd metalportkit
cargo run --release -p framediff-metal --example sample -- --out out/run-a --frames 3
```

## What it owns

`format_of` (Metal pixel format to framediff format), `read_texture` (blocking readback of mip 0 slice 0),
`record_texture` (readback and record), and the stand-alone sample `examples/sample/`.

## What it does not do

GPU timing: commit timestamps are `metalbits::metal::gpu_time` / `gpu_ms` (the sample uses them). Comparing
runs: that is `tools/framediff`. Judging timing: that is `runkit-speed-gate`. A readback waits for the GPU, so do not time a frame that
makes one.

## Settings

None.

## Formats

Writes the run format of [docs/framediff/FORMAT.md](https://github.com/fxd0h/metalportkit/blob/main/docs/framediff/FORMAT.md).

## Exit codes

A library: errors are `std::io::Error`. The sample exits 0, or 1 with a message on stderr.
