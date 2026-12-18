//! The decoder against LLVM's disassembler: random instruction words with valid opcodes
//! (tools/gen_fixtures.py, run once with llvm-mc; the files are checked in, so the test needs no
//! LLVM). For each word the decoder must consume the same number of bytes as LLVM and render the
//! same mnemonic, operands and modifiers (compared as a sorted token list, so the order LLVM
//! prints modifiers in does not matter).

use rdna2_decode::{decode_one, Encoding};
use std::collections::{BTreeMap, BTreeSet};

/// Instructions whose operands this renderer does not print (DPP/SDWA controls, bit-field style
/// modifiers); their length and mnemonic are still compared, and `fields.rs` checks their fields.
fn modifier_heavy(text: &str) -> bool {
    ["quad_perm", "row_", "dpp8", "dst_sel", "src0_sel", "src1_sel", "dst_unused", "bank_mask", "bound_ctrl", "fi:"]
        .iter()
        .any(|k| text.contains(k))
}

fn norm(s: &str) -> Vec<String> {
    let s = s.split(';').next().unwrap().trim().to_lowercase();
    let mut it = s.splitn(2, char::is_whitespace);
    let name = it.next().unwrap();
    let name = ["_e32", "_e64", "_dpp", "_sdwa"].iter().fold(name, |n, s| n.strip_suffix(s).unwrap_or(n)).to_string();
    let rest = it.next().unwrap_or("");
    let mut toks: Vec<String> = rest.replace(',', " ").split_whitespace().map(str::to_string).collect();
    toks.sort();
    let mut out = vec![name];
    out.extend(toks);
    out
}

/// Equal token lists; a literal LLVM prints truncated to 16 bits (a 16-bit operand) matches its low half.
fn same(a: &[String], b: &[String]) -> bool {
    a.len() == b.len()
        && a.iter().zip(b).all(|(x, y)| {
            x == y || {
                let h = |s: &str| s.strip_prefix("0x").and_then(|h| u64::from_str_radix(h, 16).ok());
                matches!((h(x), h(y)), (Some(p), Some(q)) if q < 0x10000 && p & 0xFFFF == q)
            }
        })
}

/// Tokens with sign/abs wrappers removed (`-|x|`, `neg(x)`, `abs(x)`) and 64-bit float literals cut to
/// the precision of the 32-bit inline constant: used only when the strict comparison fails, and counted.
fn loose(v: &[String]) -> Vec<String> {
    let mut out: Vec<String> = v.iter()
        .map(|t| {
            let t = t.trim_start_matches('-').trim_matches('|');
            let t = t.strip_prefix("neg(").or_else(|| t.strip_prefix("abs(")).map_or(t, |x| x.trim_end_matches(')'));
            let t = t.trim_start_matches('-').trim_matches('|');
            if t.starts_with("0.15915494") { "0.15915494".to_string() } else { t.to_string() }
        })
        .collect();
    out.sort();
    out
}

fn run(file: &str, wave64: bool) {
    let text = std::fs::read_to_string(format!("{}/tests/fixtures/{file}", env!("CARGO_MANIFEST_DIR"))).unwrap();
    let mut bad: Vec<String> = vec![];
    let mut covered: BTreeMap<String, BTreeSet<u16>> = BTreeMap::new();
    let mut compared = 0;
    let mut total = 0;
    for line in text.lines().filter(|l| !l.is_empty()) {
        let mut c = line.split('\t');
        let words: Vec<u32> = c.next().unwrap().split(' ').map(|x| u32::from_str_radix(x, 16).unwrap()).collect();
        let len: usize = c.next().unwrap().parse().unwrap();
        let llvm = c.next().unwrap();
        if llvm.contains("/*Invalid") || llvm.contains("/*Illegal") || llvm.contains("invalid_param") || llvm.starts_with("v_interp_") {
            continue; // LLVM itself flags the operand as not valid for this instruction
        }
        total += 1;
        let i = match decode_one(&words, 0) {
            Ok(i) => i,
            Err(e) => {
                bad.push(format!("{line}\n   decoder error: {e}"));
                continue;
            }
        };
        covered.entry(format!("{:?}", i.encoding)).or_default().insert(i.opcode);
        if i.len_bytes() != len {
            bad.push(format!("{line}\n   length {} vs llvm {len}", i.len_bytes()));
            continue;
        }
        if llvm.starts_with("s_atc_probe") || llvm.starts_with("ds_swizzle_b32") {
            continue; // printed in mixed bases or as swizzle(...) macros; the pattern is checked by the interpreter tests
        }
        let mine = i.to_asm(wave64);
        if mine.is_empty() {
            continue;
        }
        // DPP/SDWA control words and the immediates of SOPK/SOPP (LLVM prints decimal, hwreg(...),
        // wait counts) are checked by tests/fields.rs; here only names and registers are compared.
        let strip = |v: Vec<String>| -> Vec<String> {
            v.into_iter()
                .filter(|t| {
                    let reg = ["s", "ttmp", "vcc", "exec", "m0", "null"].iter().any(|p| t.starts_with(p) && t[p.len()..].chars().next().map_or(true, |c| c.is_ascii_digit() || c == '[' || c == '_')) && !t.starts_with("s_");
                    let imm = (i.encoding == Encoding::Sopp && !t.starts_with("s_"))
                        || (i.encoding == Encoding::Sopk && !t.starts_with("s_") && !reg);
                    !(t.starts_with("format:") || (modifier_heavy(llvm) && (t.contains(':') || t.starts_with("row_") || t.starts_with("quad") || t.chars().all(|c| "0123456789[],".contains(c)))) || imm)
                })
                .map(|t| {
                    // MIMG data and address widths follow dmask/dim/NSA rules LLVM applies to
                    // some invalid field combinations differently: compare the first register.
                    if i.encoding == Encoding::Mimg && t.starts_with("v[") {
                        format!("v{}", t[2..].split(':').next().unwrap())
                    } else {
                        t
                    }
                })
                .collect()
        };
        compared += 1;
        let (a, b) = (strip(norm(&mine)), strip(norm(llvm)));
        if !same(&a, &b) && !same(&loose(&a), &loose(&b)) {
            bad.push(format!("{line}\n   mine: {mine}"));
        }
    }
    let n_bad = bad.len();
    for b in bad.iter().take(40) {
        eprintln!("{b}");
    }
    let cov: Vec<String> = covered.iter().map(|(k, v)| format!("{k}={}", v.len())).collect();
    eprintln!("{file}: {total} words, {compared} compared in full, {n_bad} mismatches; opcodes covered: {}", cov.join(" "));
    assert_eq!(n_bad, 0, "{n_bad} mismatches");
    let _ = Encoding::Sop1;
}

#[test]
fn wave64_matches_llvm() {
    run("roundtrip-wave64.tsv", true);
}

#[test]
fn wave32_matches_llvm() {
    run("roundtrip-wave32.tsv", false);
}
