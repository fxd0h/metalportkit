#!/usr/bin/env python3
"""Generates tests/fixtures/roundtrip-wave{64,32}.tsv: random instruction words with valid opcodes, as
disassembled by `llvm-mc` (LLVM 21, gfx1030). Columns: hex dwords (up to 3), byte length llvm consumed
for the first instruction, llvm's text. The Rust test decodes the words with rdna2-decode and compares.
Usage: gen_fixtures.py <llvm-mc> <tables.rs> <outdir> [per-opcode=3]
"""
import random, re, subprocess, sys
from concurrent.futures import ThreadPoolExecutor

LLVM_MC, TABLES, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
PER = int(sys.argv[4]) if len(sys.argv) > 4 else 3
random.seed(20261211)

# encoding table name -> (base, shift, dwords)  (same layouts as gen_tables.py)
ENC = {
    "SOP2": (0x80000000, 23, 1), "SOP1": (0xBE800000, 8, 1), "SOPC": (0xBF000000, 16, 1),
    "SOPP": (0xBF800000, 16, 1), "SOPK": (0xB0000000, 23, 1), "SMEM": (0xF4000000, 18, 2),
    "VOP2": (0, 25, 1), "VOP1": (0x7E000000, 9, 1), "VOPC": (0x7C000000, 17, 1),
    "VOP3": (0xD4000000, 16, 2), "VOP3P": (0xCC000000, 16, 2), "VINTRP": (0xC8000000, 16, 1),
    "DS": (0xD8000000, 18, 2), "MUBUF": (0xE0000000, 18, 2), "MTBUF": (0xE8000000, 16, 2), "MTBUF_D16": (0xE8000000, 16, 2),
    "FLAT": (0xDC000000, 18, 2), "SCRATCH": (0xDC004000, 18, 2), "GLOBAL": (0xDC008000, 18, 2),
    "MIMG": (0xF0000000, 18, 2),
}
# bits of the first dword that are not the opcode or the format tag
OPMASK = {
    "SOP2": 0x007FFFFF, "SOP1": 0x007F00FF, "SOPC": 0x0000FFFF, "SOPP": 0x0000FFFF, "SOPK": 0x007FFFFF,
    "SMEM": 0x0003FFFF, "VOP2": 0x01FFFFFF, "VOP1": 0x01FE01FF, "VOPC": 0x0001FFFF,
    "VOP3": 0x0000FFFF, "VOP3P": 0x0000FFFF, "VINTRP": 0x0303FFFF, "DS": 0x0003FFFF,
    "MUBUF": 0x0003FFFF, "MTBUF": 0x0207FFFF & ~0x70000, "MTBUF_D16": 0x0207FFFF & ~0x70000, "FLAT": 0x0003FFFF, "SCRATCH": 0x0003FFFF, "GLOBAL": 0x0003FFFF,
    "MIMG": 0x0003FFFF,
}

def rows(name):
    txt = open(TABLES).read()
    m = re.search(r"pub static %s: &\[Row\] = &\[(.*?)\n\];" % name, txt, re.S)
    return [int(x) for x in re.findall(r"^\s+\((\d+), ", m.group(1), re.M)]

VOP3B = {"v_add_co_u32","v_sub_co_u32","v_subrev_co_u32","v_add_co_ci_u32","v_sub_co_ci_u32","v_subrev_co_ci_u32","v_div_scale_f32","v_div_scale_f64","v_mad_u64_u32","v_mad_i64_i32"}
def nsrc_of(enc, op):
    txt = open(TABLES).read()
    m = re.search(r"pub static %s: &\[Row\] = &\[(.*?)\n\];" % enc, txt, re.S)
    for mm in re.finditer(r'^\s+\((\d+), "([^"]*)", &\[([^\]]*)\]', m.group(1), re.M):
        if int(mm.group(1)) == op:
            n = len([x for x in mm.group(3).split(",") if x.strip()])
            name = mm.group(2)
            nd = 0 if name.startswith("v_cmpx") else 2 if name in VOP3B else 1 if n else 0
            return max(0, n - nd), name
    return 3, ""

def rnd_field():
    return random.getrandbits(32)

def make(enc, op):
    base, shift, n = ENC[enc]
    w0 = base | (op << shift) | (rnd_field() & OPMASK[enc])
    if enc == "MIMG":
        w0 = (w0 & ~(0x7F << 18) & ~1) | ((op & 0x7F) << 18) | (op >> 7)
    if enc in ("FLAT", "SCRATCH", "GLOBAL"):
        w0 = (w0 & ~0xC000) | ({"FLAT": 0, "SCRATCH": 1, "GLOBAL": 2}[enc] << 14)
    # small register numbers make valid operands likelier
    w1 = rnd_field()
    if random.random() < 0.7:
        w1 &= 0x1F1F1F1F if enc not in ("VOP3", "VOP3P") else 0xFFFFFFFF
    w2 = rnd_field()
    def src9():
        return random.choice([random.randrange(0, 40), random.randrange(256, 300), random.randrange(128, 255), random.randrange(106, 128), 255])
    if enc in ("VOP3", "VOP3P"):
        ns, nm = nsrc_of(enc, op)
        s = [src9() if k < ns else 0 for k in range(3)]
        w1 = s[0] | s[1] << 9 | s[2] << 18 | (random.getrandbits(5) << 27)
        if nm.startswith("v_interp_"):
            w1 = s[0] | random.randrange(0, 256) << 9
        w0 = (w0 & ~0xFF) | random.randrange(0, 20) if random.random() < 0.5 else w0
        if random.random() < 0.6:  # plain: no modifiers (LLVM rejects many random modifier bits)
            w1 &= 0x07FFFFFF
            w0 &= ~0xFF00 if enc == "VOP3" else ~0xFF00
    if enc == "SMEM":
        w0 &= 0xFFFF5FFF | 0xFC000000 | 0x3FC0000
        w0 &= ~0x8000 & ~0x20000
        w1 = (random.getrandbits(21)) | (random.choice([random.randrange(0, 106), 0x7D]) << 25)
    if enc == "MIMG":
        op7 = ((op & 0x7F) << 18) | (op >> 7)
        w0 = 0xF0000000 | op7 | random.randrange(0, 8) << 3 | random.randrange(1, 16) << 8 | (random.getrandbits(3) & random.getrandbits(3)) << 12 | random.choice([0, 0, 1 << 25]) | random.choice([0, 0, 1 << 7])
        w1 = random.randrange(0, 16) | random.randrange(0, 16) << 8 | random.randrange(0, 8) << 16 | random.randrange(0, 8) << 21
    if enc == "DS":  # unused operand fields must be zero: zero each at random
        w1 = sum((random.getrandbits(5) if random.random() < 0.5 else 0) << (8 * k) for k in range(4))
        w0 &= ~0x20000 if random.random() < 0.5 else 0xFFFFFFFF
    if enc in ("FLAT", "SCRATCH", "GLOBAL"):
        sa = 0x7D if enc == "FLAT" or random.random() < 0.5 else random.randrange(0, 104)
        w1 = sum((random.getrandbits(5) if random.random() < 0.6 else 0) << (8 * k) for k in (0, 1, 3)) | sa << 16
    if enc == "MTBUF":
        w1 &= ~0x200000
    if enc == "MTBUF_D16":
        w1 |= 0x200000
    return [w0, w1, w2]

def run(args):
    enc, words, wave = args
    b = b"".join(w.to_bytes(4, "little") for w in words)
    line = ",".join("0x%02x" % x for x in b)
    mattr = "+wavefrontsize64" if wave == 64 else "+wavefrontsize32"
    p = subprocess.run([LLVM_MC, "--disassemble", "--show-encoding", "-triple=amdgcn", "-mcpu=gfx1030", "-mattr=" + mattr],
                       input=line + "\n", capture_output=True, text=True)
    out = [l for l in p.stdout.splitlines() if l.strip()]
    if not out or "v_illegal" in out[0]:
        return None
    text, _, encs = out[0].strip().partition("; encoding:")
    got = bytes(int(x, 16) for x in re.findall(r"0x([0-9a-fA-F]{2})", encs))
    nbytes = len(got)
    if nbytes == 0 or nbytes % 4 or got != b[:nbytes]:
        return None  # llvm skipped an invalid first dword and decoded a later one
    return " ".join("%08x" % w for w in words) + "\t%d\t%s" % (nbytes, " ".join(text.split()))

for wave in (64, 32):
    jobs = []
    for enc in ENC:
        for op in rows(enc):
            for _ in range(PER * (3 if enc in ("DS", "FLAT", "GLOBAL", "SCRATCH", "MUBUF", "MIMG") else 1)):
                jobs.append((enc, make(enc, op), wave))
    with ThreadPoolExecutor(16) as ex:
        res = [r for r in ex.map(run, jobs) if r]
    seen = sorted(set(res))
    open("%s/roundtrip-wave%d.tsv" % (OUT, wave), "w").write("\n".join(seen) + "\n")
    print(wave, len(jobs), "->", len(seen), file=sys.stderr)
