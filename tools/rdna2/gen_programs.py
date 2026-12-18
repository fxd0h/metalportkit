#!/usr/bin/env python3
"""Assembles tests/asm/*.s with llvm-mc (gfx1030) into crates/rdna2-oracle/tests/fixtures/programs.tsv.
Each program's first line is `; wave64` or `; wave32`. Usage: gen_programs.py <llvm-mc> <asm dir> <out.tsv>
"""
import glob, os, re, subprocess, sys
mc, adir, out = sys.argv[1:4]
rows = []
for path in sorted(glob.glob(os.path.join(adir, "*.s"))):
    src = open(path).read()
    wave = 32 if src.startswith("; wave32") else 64
    p = subprocess.run([mc, "-triple=amdgcn", "-mcpu=gfx1030", "-mattr=+wavefrontsize%d" % wave, "-show-encoding"],
                       input=src.replace(";", "//", 1) if False else src, capture_output=True, text=True)
    if p.returncode:
        sys.exit("%s: %s" % (path, p.stderr))
    b = bytearray()
    for m in re.finditer(r"encoding: \[([^\]]*)\]", p.stdout):
        b += bytes(int(x, 16) for x in m.group(1).split(","))
    words = [int.from_bytes(b[i:i + 4], "little") for i in range(0, len(b), 4)]
    rows.append("%s\t%d\t%s" % (os.path.basename(path)[:-2], wave, " ".join("%08x" % w for w in words)))
open(out, "w").write("\n".join(rows) + "\n")
print(len(rows), "programs", file=sys.stderr)
