//! Whole programs assembled with `llvm-mc -triple=amdgcn -mcpu=gfx1030` (sources in tests/asm, words
//! in tests/fixtures/programs.tsv, made by tools/gen_programs.py) run through the decoder and the
//! interpreter, against results worked out by hand from the ISA text. Every program takes the output
//! address in s[0:1] and lane `l` stores its results v1, v2, v3 at `out + 4 l`, `+ 0x100`, `+ 0x200`.

use rdna2_oracle::{run, Dispatch, FlatMemory, Limits, Mode, NoImages, Program, Schedule};

const OUT: u64 = 0x10000;

fn words(name: &str) -> (Vec<u32>, bool) {
    let text = std::fs::read_to_string(format!("{}/tests/fixtures/programs.tsv", env!("CARGO_MANIFEST_DIR"))).unwrap();
    let line = text.lines().find(|l| l.split('\t').next() == Some(name)).unwrap_or_else(|| panic!("no program {name}"));
    let mut c = line.split('\t').skip(1);
    let wave64 = c.next().unwrap() == "64";
    (c.next().unwrap().split(' ').map(|x| u32::from_str_radix(x, 16).unwrap()).collect(), wave64)
}

/// Runs `name` on one group; returns the three result columns of every lane.
fn exec(name: &str, setup: impl FnOnce(&mut FlatMemory)) -> [Vec<u32>; 3] {
    let (w, wave64) = words(name);
    let lanes = if wave64 { 64 } else { 32 };
    let mut mem = FlatMemory::new();
    mem.map(OUT, 0x2000);
    setup(&mut mem);
    let d = Dispatch {
        program: Program::from_words(&w, wave64).unwrap(),
        user_sgprs: vec![OUT as u32, (OUT >> 32) as u32],
        rsrc2: 2 << 1,
        threads: [lanes as u32, 1, 1],
        groups: [1, 1, 1],
        thread_limit: None,
        vgprs: 16,
        mode: Mode::COMPUTE,
        lds_bytes: Some(1024),
    };
    run(&d, &mut mem, &mut NoImages, Schedule::Lockstep, Limits::default(), false).unwrap_or_else(|e| panic!("{name}: {e}"));
    [0, 0x100, 0x200].map(|off| mem.get_u32s(OUT + off, lanes))
}

fn check(name: &str, expect: impl Fn(u32) -> [u32; 3]) {
    let r = exec(name, |_| {});
    for l in 0..r[0].len() as u32 {
        let e = expect(l);
        let got = [r[0][l as usize], r[1][l as usize], r[2][l as usize]];
        assert_eq!(got, e, "{name}: lane {l}: got {got:x?}, expected {e:x?}");
    }
}

#[test]
fn integer_alu() {
    check("int_mad", |l| [3 * l + 7, 100u32.wrapping_sub(l), l * l]);
}

#[test]
fn vcc_compare_and_cndmask() {
    // v_cmp_lt_u32 vcc, 31, v0 holds lanes 32..63: s4 = 0, s5 = all ones.
    check("vcc_cndmask", |l| [if l > 31 { l } else { 100 }, 0, 0xFFFF_FFFF]);
}

#[test]
fn v_cmpx_narrows_exec_and_the_restore_brings_it_back() {
    check("exec_mask", |l| [if l >= 32 { 5 } else { 1 }, 0, 0]);
}

#[test]
fn scalar_loop_shift_and_bitfield() {
    // 10 + 9 + ... + 1 = 55; 3 << 33 has high dword 6; bits 8..15 of 0xabcd1234 = 0x12.
    check("scalar_loop", |_| [55, 6, 0x12]);
}

#[test]
fn carry_chain() {
    check("carry", |l| [l.wrapping_add(0xFFFF_FFF0), u32::from(l >= 16), 5u32.wrapping_sub(l)]);
}

#[test]
fn float_alu() {
    let r = exec("float", |_| {});
    for l in 0..64u32 {
        assert_eq!(f32::from_bits(r[0][l as usize]), l as f32 * 0.5 + 1.0, "fma lane {l}");
        assert_eq!(f32::from_bits(r[2][l as usize]), (l as f32 * 0.5 + 1.0).floor(), "floor lane {l}");
    }
    for k in 0..8u32 {
        // perfect squares: the square root is exact whatever the unit's approximation
        assert_eq!(f32::from_bits(r[1][(k * k) as usize]), k as f32, "sqrt of {}", k * k);
    }
}

#[test]
fn bit_operations() {
    check("bitops", |l| [(l >> 2) & 7, l.count_ones(), l << 4 | 1]);
}

#[test]
fn lds_with_a_barrier() {
    check("lds_reverse", |l| [63 - l, 0, 0]);
}

#[test]
fn dpp_row_shift_and_readlane() {
    check("dpp_readlane", |l| [l, if l % 16 == 0 { 0 } else { l - 1 }, 5]);
}

#[test]
fn sdwa_byte_and_word_selects() {
    check("sdwa", |l| [0x1234_5600 + l, (l & 0xFF) << 8, (((0x5600 + l) & 0xFFFF) + l & 0xFFFF) << 16]);
}

#[test]
fn buffer_store_then_load() {
    check("buffer_store_load", |l| [1000 + l, 0, 0]);
}

#[test]
fn scalar_memory_load() {
    let r = exec("s_load", |m| m.put_u32s(OUT + 0x1000, &[0x1234_abcd, 0x55]));
    assert!(r[0].iter().all(|&x| x == 0x1234_abcd) && r[1].iter().all(|&x| x == 0x55));
}

#[test]
fn packed_and_half_precision() {
    check("f16_packed", |l| [0x3C00, 1 << 16 | (l + 1), 0x3F80_0000]);
}

#[test]
fn wave32() {
    check("wave32_basic", |l| [u32::from(l < 8), 0xFF, 0xFFFF_FFFF]);
}

#[test]
fn f16_wave_sum_with_dpp8_row_mirror_and_permlanex16() {
    // 0 + 1 + ... + 63 = 2016, exact in f16 whatever the order of the additions.
    let r = exec("f16_wave_sum", |_| {});
    assert!(r[0].iter().all(|&x| f32::from_bits(x) == 2016.0), "{:x?}", &r[0][..4]);
}
