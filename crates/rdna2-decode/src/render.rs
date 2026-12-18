//! LLVM-syntax rendering of a decoded instruction, used to check the decoder against `llvm-mc`.

use crate::{Cache, Dpp, Encoding, Fields, Instruction, Operand, Valu};

fn reg(prefix: &str, n: u32, dwords: u8) -> String {
    if dwords <= 1 { format!("{prefix}{n}") } else { format!("{prefix}[{n}:{}]", n + u32::from(dwords) - 1) }
}

pub fn operand(o: &Operand, wave64: bool) -> String {
    match *o {
        Operand::Vector { reg: r, dwords } => reg("v", u32::from(r), dwords),
        Operand::Scalar { code, dwords } => scalar(code, dwords, wave64),
        Operand::Literal(x) => format!("{x:#x}"),
        Operand::Attr { index, chan, .. } => format!("attr{index}.{}", ["x", "y", "z", "w"][usize::from(chan & 3)]),
        Operand::Const(c) => match c {
            128 => "0".into(),
            129..=192 => format!("{}", c - 128),
            193..=208 => format!("-{}", c - 192),
            235 => "src_shared_base".into(),
            236 => "src_shared_limit".into(),
            237 => "src_private_base".into(),
            238 => "src_private_limit".into(),
            239 => "src_pops_exiting_wave_id".into(),
            240 => "0.5".into(),
            241 => "-0.5".into(),
            242 => "1.0".into(),
            243 => "-1.0".into(),
            244 => "2.0".into(),
            245 => "-2.0".into(),
            246 => "4.0".into(),
            247 => "-4.0".into(),
            248 => "0.15915494".into(),
            251 => "src_vccz".into(),
            252 => "src_execz".into(),
            253 => "src_scc".into(),
            254 => "src_lds_direct".into(),
            _ => format!("const{c}"),
        },
    }
}

fn scalar(code: u8, dwords: u8, wave64: bool) -> String {
    let c = u32::from(code);
    let two = dwords >= 2;
    match code {
        0..=105 => reg("s", c, dwords),
        106 => if two { "vcc".into() } else if wave64 { "vcc_lo".into() } else { "vcc_lo".into() },
        107 => "vcc_hi".into(),
        108..=123 => if dwords >= 2 { format!("ttmp[{}:{}]", c - 108, c - 108 + u32::from(dwords) - 1) } else { format!("ttmp{}", c - 108) },
        124 => "m0".into(),
        125 => "null".into(),
        126 => if two { "exec".into() } else { "exec_lo".into() },
        127 => "exec_hi".into(),
        _ => format!("sgpr{code}"),
    }
}

fn cache(c: &Cache, out: &mut Vec<String>) {
    if c.glc { out.push("glc".into()) }
    if c.slc { out.push("slc".into()) }
    if c.dlc { out.push("dlc".into()) }
}

fn list(bits: u8, n: usize) -> String {
    format!("[{}]", (0..n).map(|k| (bits >> k & 1).to_string()).collect::<Vec<_>>().join(","))
}

fn valu_mods(v: &Valu, enc: Encoding, name: &str, out: &mut Vec<String>) {
    let n = v.src.len();
    if enc == Encoding::Vop3p {
        let mix = name.starts_with("v_fma_mix");
        if v.opsel != 0 { out.push(format!("op_sel:{}", list(v.opsel, n))) }
        let def = if name.starts_with("v_fma_mix") { 0 } else { (1u8 << n) - 1 };
        if v.opsel_hi != def { out.push(format!("op_sel_hi:{}", list(v.opsel_hi, n))) }
        if v.neg != 0 && !mix { out.push(format!("neg_lo:{}", list(v.neg, n))) }
        if v.neg_hi != 0 && !mix { out.push(format!("neg_hi:{}", list(v.neg_hi, n))) }
    } else if enc == Encoding::Vop3 && v.opsel != 0 {
        out.push(format!("op_sel:{}", list(v.opsel, n + 1)));
    }
    if v.clamp { out.push("clamp".into()) }
    match v.omod { 1 => out.push("mul:2".into()), 2 => out.push("mul:4".into()), 3 => out.push("div:2".into()), _ => {} }
}

pub fn asm(i: &Instruction, wave64: bool) -> String {
    let name = i.row.1;
    let f = i.fields(wave64);
    let mut ops: Vec<String> = vec![];
    let mut mods: Vec<String> = vec![];
    let o = |x: &Operand| operand(x, wave64);
    match &f {
        Fields::Sop { dst, src, imm } => {
            ops.extend(dst.iter().map(o));
            ops.extend(src.iter().map(o));
            if let Some(m) = imm {
                if !matches!(name, "s_setreg_b32" | "s_setreg_imm32_b32" | "s_getreg_b32") {
                    ops.push(format!("{m:#x}"));
                } else {
                    ops.push(format!("{m:#x}"));
                }
            }
        }
        Fields::Sopp { imm } => {
            if !matches!(name, "s_endpgm" | "s_barrier" | "s_nop_none") || *imm != 0 {
                ops.push(format!("{imm:#x}"));
            }
        }
        Fields::Smem { data, base, offset, soffset, cache: c } => {
            ops.extend(data.iter().map(o));
            ops.push(o(base));
            let sh = |x: i32| if x < 0 { format!("-{:#x}", -(x as i64)) } else { format!("{x:#x}") };
            if matches!(soffset, Operand::Scalar { code: 125, .. }) {
                ops.push(sh(*offset));
            } else {
                ops.push(o(soffset));
                if *offset != 0 { mods.push(format!("offset:{}", sh(*offset))) }
            }
            cache(c, &mut mods);
        }
        Fields::Valu(v) => {
            let mix = name.starts_with("v_fma_mix");
            let neg = |k: usize, s: String, imm: bool| {
                let abs = if mix { v.neg_hi >> k & 1 != 0 } else { v.abs >> k & 1 != 0 };
                let ng = v.neg >> k & 1 != 0;
                if i.encoding == Encoding::Vop3p && !mix {
                    return s;
                }
                if imm && !matches!(s.as_str(), x if x.starts_with("src_") || x == "lds_direct" || x == "vccz" || x == "execz" || x == "scc") {
                    return match (abs, ng) {
                        (true, true) => format!("-|{s}|"),
                        (true, false) => format!("|{s}|"),
                        (false, true) => format!("neg({s})"),
                        _ => s,
                    };
                }
                let s = if abs { format!("|{s}|") } else { s };
                if ng { format!("-{s}") } else { s }
            };
            ops.extend(v.dst.iter().map(o));
            ops.extend(v.carry.iter().map(o));
            let e32_vcc = matches!(i.encoding, Encoding::Vop2 | Encoding::Vopc | Encoding::Vop1);
            let _ = e32_vcc;
            for (k, s) in v.src.iter().enumerate() {
                ops.push(neg(k, o(s), matches!(s, Operand::Const(_) | Operand::Literal(_))));
            }
            valu_mods(v, i.encoding, name, &mut mods);
            if v.sdwa.is_some() || v.dpp.is_some() {
                if let Some(Dpp::Row { ctrl, .. }) = v.dpp { mods.push(format!("dpp_ctrl:{ctrl:#x}")) }
            }
        }
        Fields::Vintrp { dst, src, attr } => {
            ops.push(o(dst));
            ops.push(o(src));
            ops.push(o(attr));
        }
        Fields::Ds { dst, addr, data, offset0, offset1, gds } => {
            ops.extend(dst.iter().map(o));
            ops.extend(addr.iter().map(o));
            ops.extend(data.iter().map(o));
            if name.contains("read2") || name.contains("write2") || name.contains("wrxchg2") {
                if *offset0 != 0 { mods.push(format!("offset0:{offset0}")) }
                if *offset1 != 0 { mods.push(format!("offset1:{offset1}")) }
            } else {
                let off = u32::from(*offset0) | u32::from(*offset1) << 8;
                if off != 0 { mods.push(format!("offset:{off}")) }
            }
            if *gds { mods.push("gds".into()) }
        }
        Fields::Buffer { data, addr, rsrc, soffset, offset, offen, idxen, format, lds, tfe, cache: c } => {
            ops.extend(data.iter().map(o));
            ops.push(match (offen, idxen) { (false, false) => "off".into(), _ => o(addr) });
            ops.push(o(rsrc));
            ops.push(o(soffset));
            if *offen { mods.push("offen".into()) }
            if *idxen { mods.push("idxen".into()) }
            if *offset != 0 { mods.push(format!("offset:{offset}")) }
            if let Some(fm) = format { mods.push(format!("format:{fm}")) }
            cache(c, &mut mods);
            if *lds { mods.push("lds".into()) }
            if *tfe { mods.push("tfe".into()) }
        }
        Fields::Image { data, addr, rsrc, sampler, dmask, dim, unorm, d16, tfe, lwe, a16, r128, cache: c } => {
            ops.push(o(data));
            ops.push(if addr.len() == 1 { o(&addr[0]) } else { format!("[{}]", addr.iter().map(o).collect::<Vec<_>>().join(", ")) });
            ops.push(o(rsrc));
            ops.extend(sampler.iter().map(o));
            if *dmask != 0 { mods.push(format!("dmask:{dmask:#x}")) }
            let dn = ["1D", "2D", "3D", "CUBE", "1D_ARRAY", "2D_ARRAY", "2D_MSAA", "2D_MSAA_ARRAY"][usize::from(*dim)];
            mods.push(format!("dim:SQ_RSRC_IMG_{dn}"));
            if *unorm { mods.push("unorm".into()) }
            cache(c, &mut mods);
            if *tfe { mods.push("tfe".into()) }
            if *lwe { mods.push("lwe".into()) }
            if *a16 { mods.push("a16".into()) }
            if *r128 { mods.push("r128".into()) }
            if *d16 { mods.push("d16".into()) }
        }
        Fields::Flat { dst, addr, data, saddr, offset, lds, cache: c } => {
            ops.extend(dst.iter().map(o));
            let off = i.encoding == Encoding::Global && saddr.is_none();
            let _ = off;
            if addr.is_none() && !name.contains("addtid") { ops.push("off".into()) }
            ops.extend(addr.iter().map(o));
            ops.extend(data.iter().map(o));
            match (i.encoding, saddr) {
                (Encoding::Flat, _) => {}
                (_, Some(s)) => ops.push(o(s)),
                (_, None) => ops.push("off".into()),
            }
            if *offset != 0 { mods.push(format!("offset:{offset}")) }
            cache(c, &mut mods);
            if *lds { mods.push("lds".into()) }
        }
        Fields::Exp { .. } => {}
    }
    let mut s = String::from(name);
    if !ops.is_empty() {
        s.push(' ');
        s.push_str(&ops.join(", "));
    }
    for m in mods {
        s.push(' ');
        s.push_str(&m);
    }
    s
}
