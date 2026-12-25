# framediff

For people who change a renderer. Compare what it produced between two runs: render targets, buffer range digests, per-pass GPU times and
shader-oracle verdicts. Engines, ports and emulators record a run through a small Rust or C API into an open on-disk
format; Python tools compare runs, draw heatmaps, check pictures for obvious breakage, gate GPU time per pass and
store captures by content.

It answers the question a graphics change always raises: did the picture, the buffers or the speed change, and is that
more than the run-to-run wobble of a GPU? It does not record or replay command streams (that depends on the graphics
API and on the program), and it does not decide what counts as noise: that is `runkit-compare`'s job, see below.

![framediff and runkit together: record three runs, export, runkit-compare judges noise, framediff shows where](https://raw.githubusercontent.com/fxd0h/metalportkit/main/docs/framediff/flow.svg)

*Record three runs (two of the unchanged program, one of the changed one), export them, let runkit-compare judge against the noise, then look at where it changed.*

One of the pieces of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and
measuring the result. The Python tools that compare are in its folder `tools/framediff`.

Status: 0.1. Tested on macOS / Apple Silicon (Metal adapter and sample) and on the portable parts (format, Rust and C
API, Python tools). Vulkan and Direct3D 12 adapters are future work; the format does not depend on any API.

## Record

The Rust crate `framediff` depends only on `mpk-base`, which is std only. The C API (`include/framediff.h`) is the same code behind
`extern "C"`; build it with `cargo build --release -p framediff` and link `libframediff.a`.

```rust
use framediff::{Format, Run};

fn main() -> std::io::Result<()> {
    let (w, h, pixels, bytes) = (4, 4, [0u8; 64], [1u8; 16]);       // what your renderer read back
    let mut run = Run::create("out/run-a", "my-engine 1.0")?;
    run.meta("scene", "demo");                                      // anything you want to find later
    for n in 0..3 {
        let mut frame = run.frame(n)?;
        let mut pass = frame.pass("shadow");
        pass.gpu_ms(0.42).program("shadow-v3");                     // optional: time, program id, oracle verdict
        pass.target("depth", Format::R32F, w, h, 4 * w as usize, &pixels)?;   // raw pixels, any supported format
        pass.buffer("constants", 0, &bytes);                        // records the digest of the range
        pass.end();
        frame.finish()?;
    }
    run.finish()?;
    Ok(())
}
```

```c
FdRun *run = fd_run_create("out/run-a", "my-engine 1.0");
FdFrame *f = fd_frame_begin(run, 0);
FdPass *p = fd_pass_begin(f, "shadow");
fd_pass_gpu_ms(p, 0.42);
fd_pass_target(p, "depth", FD_FORMAT_R32F, w, h, row_bytes, pixels);
fd_pass_end(p); fd_frame_finish(f); fd_run_finish(run);      /* every call returns < 0 on failure: fd_last_error() */
```

`examples/c/record.c` is a complete C program. The on-disk format is specified in [docs/framediff/FORMAT.md](https://github.com/fxd0h/metalportkit/blob/main/docs/framediff/FORMAT.md): a
directory with `framediff.json`, one JSON file per frame and raw pixel files, plus a 128-bit digest with test vectors.
You can write it from any language.

![A framediff run: a directory with framediff.json, one JSON file per frame and raw image files](https://raw.githubusercontent.com/fxd0h/metalportkit/main/docs/framediff/format.svg)

*The format: one directory, plain JSON and raw bytes.*

### Metal adapter and sample

`crates/framediff-metal` reads a Metal texture back into CPU memory (`read_texture`, `record_texture`; any storage
mode; it blocks until the GPU is done). It is Metal 4 only (macOS 26). GPU times of commits come from `metalbits::metal::gpu_time`; the sample uses it. `crates/framediff-metal/examples/sample/` is a stand-alone sample with nothing else in it: a render pass that draws
a gradient and a compute pass that tints it, recorded for a few frames.

```sh
cargo run --release -p framediff-metal --example sample -- --out out/run-a  --frames 3
cargo run --release -p framediff-metal --example sample -- --out out/run-a2 --frames 3
cargo run --release -p framediff-metal --example sample -- --out out/run-b  --frames 3 --tint 0.2
```

## Compare

```sh
tools/install.sh            # links tools/framediff/bin/framediff; numpy is the only dependency, and only for pictures
# or: PYTHONPATH=tools/framediff python3 -m framediff ...
framediff info out/run-a
framediff compare out/run-a out/run-b --sheets out/sheets      # distance per target against a floor
framediff heat out/run-a out/run-b heat.png --target f0/tint/color
```

On the sample, `compare out/run-a out/run-a2` (two runs of the same code) reports 0 targets changed and
`compare out/run-a out/run-b` reports the three `tint` targets changed with signature distance about 40 of 255; the
`heat` sheet shows the red channel shift as a heatmap panel. (n=1 pair on one machine; the number depends on the sample's
colours and says nothing about your renderer.)

| command | what it does |
|---|---|
| `info RUN` | list frames, passes, targets, buffers, times |
| `export RUN OUT` | write `signatures.tsv`, `digests.tsv`, `times.tsv` in the formats runkit-compare reads |
| `compare REF RUN` | cell-grid signature distance per target against `--floor` (default 12, a starting value); no noise model |
| `judge OFF1 OFF2 [OFF3 ...] ON` | export every run and call `runkit-compare sig` and `digest`: the noise-aware verdict |
| `heat A B OUT.png` | contact sheet: A, B and a difference heatmap, for two images or one target of two runs |
| `ranges REF RUN` | buffer range digests with differing, missing and new kept apart |
| `sanity PATH...` | is a picture obviously broken: BLACK, WHITE-FLASH, MAGENTA, UNTEXTURED, DIFFERS-FROM-BASE (with a contact sheet) |
| `match --refs DIR PATH...` | which labelled reference does an image look like; `--calibrate` sweeps the threshold leaving one example out |
| `times RUN... --out DIR` | write one `name<TAB>ms` TSV per run (median of each pass over its frames): the input of `runkit-speed-gate` |
| `gate --ref RUN... --cand RUN...` | convenience: `times` of both sides, then `runkit-speed-gate compare` as a process (output and exit code pass through) |
| `verdict FILE` / `verdict --run RUN` | classify oracle results as MATCH, APPROX (ulp up to N) or MISMATCH; temporal programs must be bit-exact |
| `store --root DIR put/get/ls` | content-addressed chunk store for captures and blobs |

### How an image is compared

Each target becomes a signature: the mean of each cell of a rows x cols grid (default 8 x 8), per colour channel, on a
0 to 255 scale. The distance between two signatures is the largest difference of any one value. This survives the small
run-to-run noise of a GPU (atomics, scheduling) and moves when a region changes colour. It is coarse by design; use
`heat` to see where. The default floor of 12 comes from one pair of repeated runs of one renderer, where cells differed
by up to 8.5. Measure yours: run the unchanged program twice and look at the distances.

### framediff + runkit

[runkit](https://github.com/fxd0h/metalportkit/blob/main/tools/runkit/README.md) is the other half. It knows how runs are made and judged for any key/value
output: queueing, contention checks, freshness gates, and `runkit-compare`, which takes N runs of the unchanged program
and one of the changed one and reports only the differences that exceed what the unchanged runs show among themselves.
framediff knows what GPU output looks like. The two meet at three TSV files per run:

```sh
framediff judge out/run-a out/run-a2 out/run-b          # = export each run, then runkit-compare sig and digest
```

prints `CHANGED f0/tint/color distance=40 allowed=12` for the sample, and the digest verdict lists the stable keys that
differ. `judge` finds `runkit-compare` on `PATH`, in `$MPK_FRAMEDIFF_RUNKIT_COMPARE` or via `--runkit`. framediff does
not implement a noise judge of its own; `compare` is the quick look without one.

Buffer ranges: `ranges` and `runkit-compare digest` keep differing ranges apart from ranges missing in the changed run
(not compared, since there is nothing to compare). With repeated unchanged runs, runkit also reports the noisy keys
whose changed value lies outside the set seen in the baselines.

### The other checks

`sanity` measures mean and median luma, the share of near-black, saturated-white and magenta pixels and the share of
flat mid-tone blocks on a 960 x 540 analysis copy, ignoring letterbox rows. A run is flagged when a defect is on at least
half of its images; an isolated bad image is listed as `OK(1/4 WHITE-FLASH)`. The thresholds are starting values from
a few dozen frames of one renderer. UNTEXTURED has no real positive example behind it: a smooth gradient also counts as
flat, as the sample's output shows (`sanity out/run-a` reports UNTEXTURED for its gradient). Change thresholds with
`--set name=value`.

`match` thumbnails each image to 320 x 180 and compares a grey layout, a colour layout and a difference hash with
labelled examples (`refs/<label>/*.png`). Provide your own references; the tool ships none.

Timing is described here and judged by [runkit](https://github.com/fxd0h/metalportkit/blob/main/tools/runkit/README.md): `times` writes each run's per-pass
GPU time (the median over its frames) as `name<TAB>ms` files, which is exactly what `runkit-speed-gate compare` reads.
`gate` is only a shortcut that exports and runs that tool; framediff holds no thresholds, spreads or medians of repeats.

`verdict` is the classifier for a shader oracle that reports the largest error in ulp per program: `MATCH` when bit-exact,
`APPROX` when not exact, at most `--approx-ulp` (default 2) and not temporal, `MISMATCH` otherwise; programs matching
`--temporal-re` must be bit-exact (`MISMATCH-TEMPORAL`).

`store` cuts data into 64 KiB chunks named by SHA-256, compresses them with zlib and keeps one copy of each; a blob is a
manifest of chunks, so similar frames or runs share storage. Chunks are verified on read.

## Not in this project

Recording and replaying a command stream (API calls, pipeline state, memory images) is specific to a graphics API and to
the program being captured, so it stays out. The format records what came out of the GPU. Adapters for Vulkan and Direct3D
12 (read back an image, take timestamp queries) would be small and are listed as future work.

## Tests

```sh
cargo test --release                      # Rust unit tests (JSON, the C ABI, the probejack sink with --features probejack)
python3 tools/framediff/tests/test_framediff.py       # tests on synthetic data (numpy)
tests/e2e.sh                              # C example and Metal sample, then the Python tools (macOS)
```

The Python tests include `judge` against a real `runkit-compare` and check the Python digest against the vectors of docs/formats.md.

## License

MIT (the repository root).

## Owns, does not do, settings, exit codes

Owns: the run directory format and its writer (`Run`, `FrameWriter`, `PassWriter`, `fd_*`), the capture sink for
`probejack` (feature `probejack`), and describing and comparing outputs between runs. Does not: judge timing or noise
(that is `runkit`), define its own digest (it uses `mpk-base`), schedule runs.

Settings: `MPK_PROBEJACK_CAPTURE`, `MPK_PROBEJACK_CAPTURE_FRAMES` (the sink), `MPK_FRAMEDIFF_RUNKIT_COMPARE`,
`MPK_FRAMEDIFF_RUNKIT_SPEED_GATE` (tools).

Exit codes of the command line: 0 same or within tolerance, 1 different, 2 usage, 3 unreadable run or unknown
`framediff.json` version, 4 numpy or a runkit tool missing.

### As the capture sink of a probejack program

Build with `--features probejack`, call `framediff::probejack_sink::install()` (C: `fd_install_probejack_sink()`) once
after `probejack::init_from_env()`, and run with `MPK_PROBEJACK_CAPTURE=<dir>` (and optionally
`MPK_PROBEJACK_CAPTURE_FRAMES=3,10-20`). The program's `pj_target!` calls then write a run; frame numbers and pass
names are the ones `probejack` already carries. See [probejack](https://github.com/fxd0h/metalportkit/blob/main/crates/probejack/README.md).
