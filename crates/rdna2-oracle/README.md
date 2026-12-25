# rdna2-oracle

A CPU reference interpreter for RDNA 2 (GFX10.3) compute shader machine code, written in Rust, to check shader
translators and GPU emulators against. You give it the bytes of a shader, the user SGPRs, the memory it reads and a
dispatch shape; it runs every wave lane by lane, as the ISA describes, and gives back the memory the shader wrote. Your
translated shader (Metal, SPIR-V, CPU code, anything) runs on the same input and you compare the two memories.

One of the pieces of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and
measuring the result. It works without the rest.

It is two crates:

- [`rdna2-decode`](https://github.com/fxd0h/metalportkit/blob/main/crates/rdna2-decode/README.md): a decoder of the RDNA 2 microcode formats. The field layouts come from the AMD "RDNA 2" Instruction Set
  Architecture reference guide (chapter "Microcode Formats"). Mnemonics and the register width of each operand come
  from LLVM's AMDGPU backend (`llvm-mc` driven as a black box by `tools/rdna2/gen_tables.py`). No code of either was copied.
- `rdna2-oracle`: the interpreter on top of it.

![decode to execute pipeline](https://raw.githubusercontent.com/fxd0h/metalportkit/main/docs/rdna2/pipeline.svg)

## Use

```rust
use rdna2_oracle::{run, Dispatch, FlatMemory, Limits, Mode, NoImages, Program, Schedule};

let words = [0xBF81_0000u32];                   // the shader, e.g. from llvm-mc; this one is only s_endpgm
let mut mem = FlatMemory::new();
mem.map(0x10000, 0x1000);                       // the buffer the shader writes
let d = Dispatch {
    program: Program::from_words(&words, /* wave64 */ true).unwrap(),
    user_sgprs: vec![0x10000, 0],               // s[0:1] = output pointer
    rsrc2: 2 << 1,                              // COMPUTE_PGM_RSRC2: 2 user SGPRs, thread id in v0
    threads: [64, 1, 1], groups: [1, 1, 1], thread_limit: None,
    vgprs: 16, mode: Mode::COMPUTE, lds_bytes: Some(1024),
};
run(&d, &mut mem, &mut NoImages, Schedule::Lockstep, Limits::default(), false).unwrap();
let out = mem.get_u32s(0x10000, 64);
```

`tests/programs.rs` has fifteen complete programs (sources in `tests/asm/*.s`) with their expected results. As an
oracle: run the same dispatch through your translation, compare memory dword by dword. `rdna2_oracle::compare` and
`rdna2_oracle::interval` help with the comparison: results that come from the approximate units (rcp, rsq, sqrt, exp,
log, sin, cos) are marked `approximate` and should match within a few ULPs; everything else must match bit for bit.
`races` reruns a dispatch under several wave schedules to find programs whose result depends on wave order.

## Coverage

Decoder: opcodes in the GFX10.3 tables, and how many of them the round-trip test decodes (see Validation).

| Format | Opcodes in tables | Decoded in round trip |
|---|---|---|
| SOP1 / SOP2 / SOPC / SOPK / SOPP | 65 / 79 / 18 / 28 / 37 | 62 / 50 / 18 / 25 / 29 |
| SMEM | 16 | 12 |
| VOP1 / VOP2 / VOPC | 81 / 46 / 190 | 78 / 43 / 190 |
| VOP3 (incl. VOP1/2/C in VOP3) / VOP3P | 330 / 29 | 312 / 15 |
| DS | 116 | 113 |
| MUBUF / MTBUF (+ D16 forms) | 67 / 16 | 61 / 8 |
| FLAT / GLOBAL / SCRATCH | 54 / 57 / 22 | 54 / 57 / 22 |
| MIMG | 110 | 109 |
| VINTRP, EXP | 3, - | decoded, not in the round trip |

DPP16, DPP8, SDWA and 32-bit literals are decoded. The round-trip counts are the larger of the wave32 and wave64 runs; a
few opcodes are not reached because random operand fields do not satisfy LLVM's checks for them.

Interpreter: the instruction families it executes (anything else stops with `Stop::Unsupported`, naming the opcode):

| Class | Executed |
|---|---|
| Scalar ALU (SOP1/2/C/K/P) | arithmetic, logic, shifts, bit fields, saveexec/wrexec, compares, branches, calls, hwreg get/set of MODE, `s_round_mode`, `s_denorm_mode` |
| SMEM | `s_load_*`, `s_buffer_load_*` (cache-control ops are no-ops; `s_memtime` is refused: no fixed result) |
| Vector ALU | about 260 VOP1/2/3/C/3P opcodes: f32/f16/f64 and integer arithmetic, `v_fma*`, mad/med3/min3/max3, bit ops, conversions, packed 16-bit (`v_pk_*`), `v_fma_mix*`, `v_cmp*`/`v_cmpx*` with EXEC, carries, `v_cndmask`, cross-lane (`v_readlane`, `v_writelane`, `v_permlane16/x16`), DPP, DPP8, SDWA, omod/clamp/neg/abs/op_sel |
| LDS (DS) | read/write (b8-b128, 2-address forms), atomics, `ds_swizzle/permute/bpermute`, with barriers across waves |
| Buffers | MUBUF/MTBUF load/store (typed formats, d16), atomics, structured and raw descriptors, out-of-range rules |
| FLAT / GLOBAL | load/store/atomics (not SCRATCH, not LDS-aperture accesses) |
| Images (MIMG) | `image_load/store` (+ mip), `image_sample*` (filters, LOD, gradients, compare), `image_gather4*`, `image_get_resinfo`, `image_get_lod`, atomics, cube and MSAA; BC1-BC7, RGB9E5 and common formats |
| Waves | wave32 and wave64, multi-wave groups, barriers, schedules |

## Validation

- `rdna2-decode/tests/roundtrip.rs`: about 9,900 random instruction words per wave size, each with a valid opcode, were
  disassembled with `llvm-mc -triple=amdgcn -mcpu=gfx1030` (LLVM 21.1.8; `tools/rdna2/gen_fixtures.py`, files in
  `tests/fixtures`). The decoder must consume the same number of bytes and render the same mnemonic, registers and
  modifiers. 0 mismatches in both wave sizes. The test needs no LLVM: the LLVM output is checked in.
- `rdna2-oracle/tests/programs.rs`: 15 programs assembled with `llvm-mc` (sources in `tests/asm`, words in
  `tests/fixtures/programs.tsv`), results worked out by hand from the ISA text.
- `rdna2-oracle` unit tests (68): scalar and vector ALU edge cases, float modes, buffers, LDS, images, BC decoding.
- `cargo test` runs all of it. `tools/rdna2/remote-test.sh` runs cargo on a remote Linux machine (`RDNA2_REMOTE=user@host`).

## Limitations

- Compute shaders only. Pixel-shader interpolation (`v_interp_*`, VINTRP) and exports (EXP) decode but stop with
  `Unsupported`. Ray-tracing instructions (`image_bvh_*`) are not modelled. SCRATCH memory, GDS, trap handlers and
  hardware registers other than MODE are not modelled.
- It is an interpreter for correctness, one lane at a time, no speed. Wave scheduling is simulated, not the hardware's.
- Behaviour that the ISA guide does not define is a choice, marked `GUESS` or `FINDING` in the code (for example how
  image sampling treats integer formats, the LDS contents before a write). Treat a disagreement there as a question,
  not a verdict.
- The transcendental unit is modelled as the exact result rounded; real hardware differs by a few ULPs. Results are
  marked approximate and `interval` mode shows how far a translation may move.
- The decoder's tables come from gfx1030. Instructions that exist only on gfx1010 (for example `v_mad_f32`) are
  not in them. NSA image addresses with `a16` are not validated. `image_*_cd` and `*_g16` data/address widths are not
  checked in the round trip (LLVM prints different widths for some invalid dmask values).
- DPP and SDWA control fields are covered by the program tests (row_shr, dpp8, byte/word selects), not by the text
  round trip.
- Tested on Linux x86-64. The code is portable Rust with no `unsafe`.

## Regenerating the data

`tools/rdna2/gen_tables.py` (needs `llvm-mc`) rewrites `crates/rdna2-decode/src/tables.rs`; `tools/rdna2/gen_fixtures.py` the round-trip
fixtures; `tools/rdna2/gen_programs.py` the program words from `tests/asm`.

## Licence

MIT (the repository root).

References: AMD, "RDNA 2" Instruction Set Architecture Reference Guide; LLVM AMDGPU backend (Apache-2.0 with LLVM
exception), used for mnemonics and operand widths.
