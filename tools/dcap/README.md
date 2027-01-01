# dcap: capture one compute dispatch, replay it, judge a rewrite

For ports whose compute programs run through Metal Shader Converter's binding model (resource heap at buffer 0, sampler
heap at 1, top-level argument buffer at 2). `dcap.h` (header only, Objective-C, ARC) goes into the backend's encoder:
at the Nth dispatch of a chosen pipeline it copies, on the GPU timeline in the same command buffer, everything the
dispatch can read right before it, and the buffers and writable textures right after it, then writes a bundle.
`dcap-replay` runs the bundle again: the captured program must reproduce the captured outputs (that proves the capture
is complete), a candidate MSL kernel is diffed against it (bit-exact or ulp per channel), and both are timed on the GPU.

## Spec (`dcap_init`)

`group[;group...]`, group = `[label=]hex[,hex...]:n[@present]`. `hex` is a prefix of the 16-digit FNV-1a of the
pipeline's DXIL (what the backend logs). `n` counts dispatches (1-based) of any pipeline of the group from present
number `present` on. Bundle: `<out>/<label>-<n>/`.

## What is captured

- the resource heap and sampler heap buffers, whole; the top-level arguments (`tlab.bin`)
- every buffer that an argument-buffer word or a heap entry's address falls in, whole (sparse: all-zero 64 KiB chunks
  left out); after the dispatch, the 4 KiB pages that changed
- every texture a heap entry names (views: their parent, all levels, slices and planes; texture buffers: their buffer);
  after the dispatch, writable textures' subresources that changed
- samplers named by either heap or by the program's table of static samplers (their descriptor fields, from `dcap_note_sampler`)
- the program: the converter's output file (`pipeline.ir`, VMIR: magic, entry, reflection, metallib) or MSL source
  (`pipeline.metal`), and the DXIL
- indirect dispatches: the argument records the encoder read (groups resolved in the manifest)
- `manifest.json`: everything above, plus counts of heap words that named nothing known (`unmapped`)

Not captured: acceleration structures, MSAA and memoryless textures, formats outside the table in `dcap_block`
(listed with `skip`), pointers stored inside buffer data (not relocated by the replayer; a MATCH shows whether it matters).

## Replay

    tools/dcap/build.sh OUT && OUT/dcap-replay BUNDLE [--msl F --entry E] [--time --n 20] [--json R.json]
    OUT/dcap-replay BUNDLE --lib a.metallib --lib b.metallib --entry main0 --time --n 20     # A = captured, B, C

Exit 0 MATCH/EQUAL, 2 mismatch, 1 error, 3 unsupported (`--gfx10-oracle`: a bundle holds Metal-side state only).
A candidate is MSL source (`--msl`) or a compiled library (`--lib`); without `--entry`, a library gives the function named like
the captured one, or its only function. Both options repeat. With more than one candidate, or with `--interleave`, the timing runs
one of each in turn (A B C A B C...), so that a clock change lands on every variant, and reports the median per-round ratio to the
captured program. `--repeat K` times K overlapping copies of the dispatch in one encoder (a dispatch of a few groups is too short
to time alone); outputs are still compared after a single one. `--steady MS` starts every timed run
behind MS ms of plain arithmetic in the same command buffer, outside the timestamps, and puts the inputs back once instead of before
every run: after a pause the GPU's clock is low, and a dispatch of 0.3 ms measures the ramp. The report has every sample (`us`).
`candidates` in the report has one comparison per candidate (`candidate` stays the first); two candidates with the same `differs_fnv` wrote the same.
Buffers are compared as f32 words, textures per channel (f32/f16 formats in ulp, others in bytes).

## Static samplers, and what is refused

A program's static samplers lie in a table of their own behind a word of the top-level arguments. The converter's reflection (`pipeline.ir`) says where;
other backends call `dcap_note_static_samplers(handle, offset, count)`, and for an older bundle there is `--static-samplers OFFSET:COUNT` (or `none`).
The replayer gives each entry a sampler of its own process. What the bundle does not describe is made from the root signature in the program's DXIL
(`pipeline.dxil`, or `--dxil F` before any candidate), and what both describe must agree. Each program has its own list: give `--dxil F` after a candidate too,
else it reads the captured program's, and a line says so.

`NOT FAITHFUL ...`, exit 2 and nothing run: an entry that nothing describes, a disagreement, a table elsewhere, or files that the manifest names and the
folder does not hold (`--incomplete` runs those with unset inputs; good for a check of the tool, not for a picture or a time).
`--dump DIR --dump-only GLOB` writes only the files that fit, such as `'tex-12-*'`. With `--dump-buffers` the folder also
gets every buffer that has an after state, whole, as the captured program's replay left it (`buf-NNN.ref`, NNN = its place in
the manifest). In a heap or an argument buffer the addresses and resource ids are the replay's own, not the capture's.

## Which program was captured

A label can name a family of programs and the hash of the converted code changes with the translator, so neither tells whether a library is made from the
captured program. `dcap_note_source(handle, id)` puts the source program's own id into the manifest (`pipeline.source`); for an older bundle write it into
`source.txt` beside the manifest. A `--lib` must hold that id in its file name or be named with `--program ID`; else `NOT FAITHFUL another program`, exit 2.
`--sibling` runs other programs on these inputs and says so in the report. `--msl` is hand-written and not checked.

## Metal 4 only

`dcap-replay` submits on an `MTL4CommandQueue` and nothing else (macOS 26; `mtl4run.h`, with the SDK header line of each call). GPU time is the
difference of two timestamps of an MTL4 counter heap around the encoder. It prints one line, `queue MTL4 class=... commits=N feedback=N`, and exits 1 if
the queue is not a Metal 4 one, or if a commit was not answered by its feedback. `dcap.h` captures from a Metal 4
backend only (`dcap_before4` / `dcap_after4`: heap and argument addresses as bound in the argument table, the residency sets for what they can reach; heaps
must start their buffers). A program that submits on a Metal 3 queue is not captured: `dcap_before` prints
`dcap: <label> dispatch N NOT captured: the program submits on a Metal 3 queue ...` and leaves `failed.txt`, no bundle.

## A run counts only if the GPU ran through

A fault in one program restarts the GPU for every process, and the queue's feedback may carry no error. So each commit ends with a second small dispatch,
behind a barrier and outside the timed part, that writes the commit's number; and before anything is reported the kernel log is read over the run
(`tools/runkit/lib/runkit_gpurestart.py`). A mark that is missing, a restart (of any program) or a log that cannot be read: exit 4, no JSON, no rows.
`DCAP_LOG_COMMITS=FILE` lists every commit with its times and what it ran, to be laid beside the kernel log.
`ended N of N commits wrote their end mark  gpu_restarts=0` is the line of a sound run.

Heap entries and root pointers of a capture that name nothing in it would be addresses and ids of a process that is gone. Such a bundle is refused (exit 3);
`--zero-unmapped` makes them name a zero page and a 1 x 1 zero texture, and the report's `unmapped` says how many. A MATCH then shows whether it mattered.

## Synthetic inputs, no bundle

    OUT/dcap-replay --synthetic a=A.metallib b=B.metallib --threads 8,4 --groups 80,45 --repeat 8 --n 24 --seed 58

Compiled programs of the converter's binding model on made-up inputs (`synthetic-inputs.h` lists the options; `--threads` takes X,Y or X,Y,Z): the output of each against the first,
then interleaved times. Exit 2 if an output differs. The branches taken are not the captured program's: check that the seed enters the loops.

## Test

`tools/dcap/test/run.sh WORK_DIR` (needs a Metal GPU): direct and indirect capture of a synthetic program between work
that changes its inputs and clobbers its outputs; MATCH; positive controls (tampered input -> MISMATCH, 1-ulp candidate
-> ulp 1); timing n=20.
`tools/dcap/test/fault.sh WORK_DIR` makes a real GPU fault (a copy into a depth-stencil texture that is not resident) and checks that it is
reported as a restart. It restarts the GPU of the whole machine, so run it alone.
