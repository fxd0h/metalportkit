#!/usr/bin/env python3
"""Write a small synthetic ringtrace file with typed events (the layout ringtrace::event! writes) for the query tests.

lookup_call|obj:u32,x:f32,y:f32,z:f32,ret:u32,caller:addr,frame:u64  (36 bytes -> head + 2 CONT records), two rings,
records of the two rings split over interleaved chunks, one incomplete event (head with no CONT), FRAME marks.
Usage: make_typed_trace.py OUT.rtr.zst
"""
import shutil, struct, subprocess, sys

MAGIC, EV, CONT, FRAME = 0x4b425452, 0x1400, 3, 2
A, B = 0x140001000, 0x140002000
# (ring, obj, x, y, z, ret, caller)
EVENTS = [(0, 1, 10, 10, 10, 0, A), (1, 2, 11, 12, 13, 0, A), (0, 3, 15, 15, 15, 0, A), (1, 4, 19, 19, 19, 0, A),
          (0, 5, 12, 12, 12, 0, B), (1, 6, 18, 11, 14, 0, B),
          (0, 7, 12, 12, 12, 1, A), (1, 8, 13, 13, 13, 1, B),            # in the box, ret=1
          (0, 9, 50, 12, 12, 0, A), (1, 10, 12, 12, float("nan"), 0, B)]  # outside the box (x, NaN z)


def recs_for(ev, ts):
    ring, obj, x, y, z, ret, caller = ev
    raw = struct.pack("<IfffIQQ", obj, x, y, z, ret, caller, 1 + obj // 6) + b"\0" * 12
    w = struct.unpack("<6Q", raw)
    return [(ts, EV | ring << 32 | 1 << 48, w[0], w[1]),
            (ts, CONT | ring << 32 | 1 << 48, w[2], w[3]),
            (ts, CONT | ring << 32 | 2 << 48, w[4], w[5])]


def main():
    rings = {0: [], 1: []}
    ts = 1000
    for k, ev in enumerate(EVENTS):
        ts += 10
        rings[ev[0]] += recs_for(ev, ts)
        if k == 4:
            ts += 10
            rings[0].append((ts, FRAME, 1, 0))
    ts += 10
    rings[1].append((ts, EV | 1 << 32 | 1 << 48, 0, 0))  # incomplete: no CONT follows on ring 1
    ts += 10
    rings[0].append((ts, FRAME, 2, 0))
    out = bytearray()
    text = lambda kind, s: struct.pack("<IIIIQQ", MAGIC, kind, 0, 0, 0, 0) + s.encode()
    out += text(0, "freq=1000000000\nlayout=cols\n")
    # two chunks per ring, interleaved: ring0[:half], ring1[:half], ring0[half:], ring1[half:]
    parts = []
    for r in (0, 1):
        h = len(rings[r]) // 2
        parts.append((r, 0, rings[r][:h]))
        parts.append((r, 1, rings[r][h:]))
    parts.sort(key=lambda p: (p[1], p[0]))
    for r, _, recs in parts:
        n = len(recs)
        base = recs[0][0]
        dts = [0] + [recs[i][0] - recs[i - 1][0] for i in range(1, n)]
        cols = dts + [x[1] for x in recs] + [x[2] for x in recs] + [x[3] for x in recs]
        out += struct.pack("<IIIIQQ", MAGIC, 1, r, n, base, 0) + struct.pack("<%dQ" % (4 * n), *cols)
    out += text(3, "schema.%d=lookup_call|obj:u32,x:f32,y:f32,z:f32,ret:u32,caller:addr,frame:u64\n" % EV)
    out += text(2, "ring=0 events=1 drops=0\nring=1 events=1 drops=0\n")
    z = shutil.which("zstd") or "/opt/homebrew/bin/zstd"
    open(sys.argv[1], "wb").write(subprocess.run([z, "-q", "-c"], input=bytes(out), capture_output=True, check=True).stdout)


if __name__ == "__main__":
    main()
