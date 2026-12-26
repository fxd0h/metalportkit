#!/usr/bin/env python3
"""Write a made-up frame queue as a ringtrace file: make_frames_trace.py KIND OUT.rtr.zst
  even      every 36 ms a frame ends, its copy goes out at once
  copylate  the GPU ends its frames every 36 ms, but every second copy waits behind the whole next frame: the presents beat
  gpubeat   the GPU itself ends two frames close together (20 and 52 ms); the copies follow at once
"""
import shutil, struct, subprocess, sys

MAGIC, CONT, START, PRESENT, GPU = 0x4b425452, 3, 0x1500, 0x1501, 0x1502
MS = 1000000


def pack(ident, raw, ts):
    raw += b"\0" * (-len(raw) % 16)
    w = struct.unpack("<%dQ" % (len(raw) // 8), raw)
    return [(ts, (ident if k == 0 else CONT) | max(k, 1) << 48, w[2 * k], w[2 * k + 1]) for k in range(len(w) // 2)]


def main():
    kind, out = sys.argv[1:3]
    recs, ends, copies = [], [], []
    t = 1000 * MS
    for f in range(1, 401):
        step = (20 if f % 2 else 52) * MS if kind == "gpubeat" else 36 * MS
        begin, t = t, t + step
        ends.append(t)
        copies.append(t + (36 * MS if kind == "copylate" and f % 2 else 0) + MS)
        commit = begin - 30 * MS
        for k in range(4):   # four commits a frame, one after another on the GPU
            a, b = begin + step * k // 4, begin + step * (k + 1) // 4
            recs += pack(GPU, struct.pack("<IBBHQQQQ", f, 0, k == 3, 1, commit + k * MS, a, b, b + MS // 10), b)
        c = copies[-1]
        recs += pack(GPU, struct.pack("<IBBHQQQQ", f, 1, 2, 1, t, c - MS // 2, c, c + MS // 10), c)
        got = (max(copies[f - 3], copies[f - 4] if f > 3 else 0) if f > 2 else begin) + MS // 10   # two slots, given back in order
        recs += pack(PRESENT, struct.pack("<IIQQQ", f, f % 2, got - 5 * MS, got, got + MS), got)
        recs += pack(START, struct.pack("<IIQ", f + 7, 0, begin - 40 * MS), begin)
    rec = struct.pack("<IIIIQQ", MAGIC, 0, 0, 0, 0, 0) + b"freq=1000000000\nlayout=cols\n"
    base = recs[0][0]
    dts, last = [], base
    for r in recs:
        dts.append((r[0] - last) & (1 << 64) - 1)
        last = r[0]
    n = len(recs)
    rec += struct.pack("<IIIIQQ", MAGIC, 1, 0, n, base, 0) + struct.pack("<%dQ" % (4 * n), *dts, *[r[1] for r in recs], *[r[2] for r in recs], *[r[3] for r in recs])
    rec += struct.pack("<IIIIQQ", MAGIC, 3, 0, 0, 0, 0) + (
        "schema.%d=frame_start|frame:u32,which:u32,at:u64\nschema.%d=frame_present|frame:u32,slot:u32,entry:u64,got:u64,ret:u64\n"
        "schema.%d=gpu_work|frame:u32,lane:u8,kind:u8,n:u16,commit:u64,start:u64,end:u64,seen:u64\n" % (START, PRESENT, GPU)).encode()
    rec += struct.pack("<IIIIQQ", MAGIC, 2, 0, 0, 0, 0) + b"ring=0 events=1 drops=0\n"
    z = shutil.which("zstd") or "/opt/homebrew/bin/zstd"
    open(out, "wb").write(subprocess.run([z, "-q", "-c"], input=rec, capture_output=True, check=True).stdout)


if __name__ == "__main__":
    main()
