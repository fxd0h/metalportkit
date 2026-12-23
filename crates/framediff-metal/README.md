# framediff-metal

Metal adapter for [framediff](../framediff/README.md): read render targets back from Metal textures and record them in
a run. macOS only (the crate is empty elsewhere). Metal 4 only: macOS 26 and a GPU of the Metal 4 family; `read_texture`
and `record_texture` take an `MTL4CommandQueue`.

## What it owns

`format_of` (Metal pixel format to framediff format), `read_texture` (blocking readback of mip 0 slice 0),
`record_texture` (readback and record), and the stand-alone sample `examples/sample.rs`.

## What it does not do

GPU timing: commit timestamps are `metalbits::metal::gpu_time` / `gpu_ms` (the sample uses them). Comparing
runs: that is `tools/framediff`. Judging timing: that is `runkit-speed-gate`.

## Settings

None.

## Formats

Writes the run format of [docs/framediff/FORMAT.md](../../docs/framediff/FORMAT.md).

## Exit codes

A library: errors are `std::io::Error`. The sample exits 0, or 1 with a message on stderr.
