# The framediff run format, version 3

A run is a directory. Writers: the Rust crate `framediff`, its C API (`include/framediff.h`), or any program that
writes these files. Readers: the Python tools in `tools/framediff/`. The format is open and versioned; this page is the whole
specification.

![A framediff run: a directory with framediff.json, one JSON file per frame and raw image files](format.svg)

*A run is `framediff.json`, one JSON file per frame under `frames/`, and raw pixel files under `images/`.*

## Files

```
RUN/framediff.json          header; written last, so a directory without it is not a finished run
RUN/frames/NNNNNN.json      one file per frame; NNNNNN is the frame number, zero padded to 6 digits (more if needed)
RUN/images/*.raw            raw pixels of targets, named by the writer and referenced from the frame file
```

All JSON is UTF-8. Readers must ignore fields they do not know. A change that breaks existing readers raises `version`.

### framediff.json

| field | type | meaning |
|---|---|---|
| `format` | string | always `"framediff"` |
| `version` | integer | `3` (writers); readers also accept `2` and `1`, whose digests use older algorithms and do not compare with version 3 digests (`mpk-base::digest::v2` recomputes version 2) |
| `producer` | string | the program that wrote the run (free text) |
| `frames` | integer | number of frame files |
| `meta` | object of strings | free key/values: scene, build id, machine, anything you want to find later |

### frames/NNNNNN.json

| field | type | meaning |
|---|---|---|
| `frame` | integer | frame number; runs are compared frame by frame, matched by this number |
| `label` | string, optional | a scene or step name |
| `passes` | array of pass | in the order the passes were recorded |

### pass

| field | type | meaning |
|---|---|---|
| `name` | string | pass name; a name that repeats in one frame is keyed `name#index` by the tools |
| `index` | integer | position in the frame |
| `gpu_ms` | number, optional | GPU time of the pass in milliseconds |
| `program` | string, optional | identifier of the shader program or pipeline (any string reproducible between runs) |
| `verdict` | string, optional | oracle verdict, by convention `MATCH`, `APPROX`, `MISMATCH`, `MISMATCH-TEMPORAL` |
| `targets` | array of target | images the pass produced |
| `buffers` | array of buffer | buffer ranges whose digest was recorded |

### target

| field | type | meaning |
|---|---|---|
| `name` | string | target name within the pass |
| `format` | string | one of `r8 rg8 rgba8 bgra8 r16f rgba16f r32f rgba32f` |
| `width`, `height` | integer | pixels |
| `row_bytes` | integer | bytes per row in the file, at least `width * bytes_per_pixel` |
| `file` | string | path of the raw pixel file, relative to the run directory |
| `digest` | string, optional | digest of the file's `row_bytes * height` bytes |

The pixel file has no header: `height` rows of `row_bytes` bytes. Bytes per pixel: r8 1, rg8 2, rgba8 4, bgra8 4,
r16f 2, rgba16f 8, r32f 4, rgba32f 16 (floats are little-endian IEEE 754, half or single). The tools compare images on a
0 to 255 scale: 8-bit values as they are; floats clamped to 0..1 and multiplied by 255; bgra8 is read as RGBA.

### buffer

| field | type | meaning |
|---|---|---|
| `name` | string | a name for the buffer or range owner |
| `offset` | integer | byte offset, or any address you use consistently |
| `length` | integer | bytes covered |
| `digest` | string | digest of those bytes |

Ranges are matched between runs by frame, pass, name, offset and length. A range present in one run only is reported as
missing or new, apart from ranges whose digest differs.

## The digest

128 bits, 32 lowercase hex characters, `a` then `b`. The algorithm and test vectors are owned by `mpk-base`:
see [docs/formats.md](../formats.md).

Writers may use another digest for their own `buffer` entries as long as it is the same function in every run they
compare; the tools only test digests for equality. Use 32 hex characters so the C API accepts them.

## Keys used by the export step

`framediff export` turns a run into files that `runkit-compare` reads (`key<TAB>value`):

- `signatures.tsv`: `f<frame>/<pass>/<target>` and the cell-grid signature of the image (comma separated integers).
- `digests.tsv`: the same key for each image's digest, and `f<frame>/<pass>/<buffer>@<offset>+<length>` for ranges.
- `times.tsv`: `f<frame>/<pass>` and `gpu_ms`.

## Not in this format

Command streams, API calls, pipeline state, shader binaries and memory images are not recorded. Capturing and replaying
those depends on the graphics API and on the program, so this project does not attempt it. The format records what came
out of the GPU, which is what you compare.
