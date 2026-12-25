# rdna2-decode

A decoder of RDNA 2 (GFX10.3) shader machine code, for people who write shader translators, disassemblers or emulators. Words go in;
the name, the registers and the modifiers of each instruction come out. No dependencies.

```rust
use rdna2_decode::{decode_one, decode_program};

let i = decode_one(&[0xBF81_0000], 0).unwrap();
assert_eq!(i.name(), Some("s_endpgm"));
assert_eq!(i.len_bytes(), 4);

// A whole program: control flow is followed from offset 0, so constants behind the end are not read as code.
let mut code = 0xBF81_0000u32.to_le_bytes().to_vec();
code.extend([0xFF; 8]);
assert_eq!(decode_program(&code).unwrap().len(), 1);
```

`Instruction::fields(wave64)` gives the operands, for waves of 64 or 32 lanes (a lane mask is wider in wave64).
`Instruction::to_asm(wave64)` prints LLVM's assembler syntax.

One of the pieces of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and
measuring the result. It works without the rest. [rdna2-oracle](https://github.com/fxd0h/metalportkit/blob/main/crates/rdna2-oracle/README.md) runs the decoded programs on the CPU.

## Where the data comes from

The field layouts are from AMD's "RDNA 2" Instruction Set Architecture reference guide, chapter "Microcode Formats". Mnemonics and
register widths come from the output of LLVM's AMDGPU disassembler (`tools/rdna2/gen_tables.py`). No code of either was copied.

`tests/roundtrip.rs` decodes about 9,900 random instruction words for each wave size and compares the text with what `llvm-mc` (LLVM
21.1.8, gfx1030) printed: 0 mismatches. The output of LLVM is in the tests, so they run without it. How many opcodes of each
format that covers is in the [table of rdna2-oracle](https://github.com/fxd0h/metalportkit/blob/main/crates/rdna2-oracle/README.md).

## Limits

- Only gfx1030. Instructions that exist on gfx1010 alone, such as `v_mad_f32`, are unknown to it.
- Calls and indirect jumps end the path they are on, because their target is not known.
- Image addresses in the NSA form together with `a16` are not checked. For `image_*_cd` and `*_g16` the register widths are not.
- DPP and SDWA control fields are decoded but not part of the comparison above.

It does not run shaders and does not translate them.

## Licence

MIT.
