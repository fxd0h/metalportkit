#!/usr/bin/env python3
"""Decode a file written by ringtrace-collect.

  ringtrace-read.py FILE --stats                 per ring and per id: records, weighted count, rate, drops
  ringtrace-read.py FILE --tsv [--names ids.tsv] one line per record: t_ns ring id name weight a b  (sorted by time)
  ringtrace-read.py FILE --frames                events per frame, cut at FRAME records (id 2), per ring
  ringtrace-read.py FILE --header | --footer | --meta   the text blocks

`--names` is a TSV `id<TAB>name`; names the producer registered with ringtrace::meta("names", "513:A,514:B") are used
too. A record with weight w stands for w calls (sampled sites): "weighted" counts add the weights.
Needs `zstd` on the PATH and numpy.
"""
import argparse, os, shutil, struct, subprocess, sys
import numpy as np

MAGIC = 0x4b425452  # "RTBK"
FRAME_ID, STR_ID = 2, 1


def find_zstd():
    """zstd on the PATH, else the Homebrew directories (missing from the PATH of ssh and `curl | sh` shells)."""
    extra = os.pathsep.join(d for d in ("/opt/homebrew/bin", "/usr/local/bin") if os.path.isdir(d))
    z = shutil.which("zstd") or shutil.which("zstd", path=extra)
    if not z:
        sys.exit("zstd not found: macOS `brew install zstd`, Linux `apt install zstd`")
    return z


def load(path):
    data = subprocess.run([find_zstd(), "-dc", path], capture_output=True, check=True).stdout
    texts = {0: [], 2: [], 3: []}
    chunks = []  # (ring, n, base, payload offset)
    off = 0
    while off + 32 <= len(data):
        magic, kind, ring, n, base, _ = struct.unpack_from("<IIIIQQ", data, off)
        if magic != MAGIC:
            sys.exit("bad block magic at offset %d" % off)
        off += 32
        if kind == 1:
            chunks.append((ring, n, base, off))
            off += 32 * n
        else:
            # text blocks have no length field: they run to the next block magic
            e = data.find(struct.pack("<I", MAGIC), off)
            e = len(data) if e < 0 else e
            texts[kind].append(data[off:e].decode(errors="replace"))
            off = e
    return data, texts, chunks


def kv(text):
    out = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def records(data, chunks, layout):
    """-> dict of numpy arrays: ts, id, ring, weight, a, b (all records, ring order then time)."""
    cols = []
    for ring, n, base, off in chunks:
        if layout == "cols":
            c = np.frombuffer(data, dtype="<u8", count=4 * n, offset=off).reshape(4, n)
            dts, w1, a, b = c[0], c[1], c[2], c[3]
        else:
            if layout == "planes":
                rec = np.ascontiguousarray(np.frombuffer(data, dtype=np.uint8, count=32 * n, offset=off).reshape(32, n).T)
            else:
                rec = np.frombuffer(data, dtype=np.uint8, count=32 * n, offset=off).reshape(n, 32)
            dts = rec[:, 0:8].copy().view("<u8").ravel()
            w1 = rec[:, 8:16].copy().view("<u8").ravel()
            ab = rec[:, 16:32].copy().view("<u8").reshape(n, 2)
            a, b = ab[:, 0], ab[:, 1]
        ts = np.cumsum(dts, dtype=np.uint64) + np.uint64(base)
        cols.append((ts, (w1 & np.uint64(0xffffffff)).astype(np.uint32), ((w1 >> np.uint64(32)) & np.uint64(0xffff)).astype(np.uint16),
                     (w1 >> np.uint64(48)).astype(np.uint16), a, b))
    if not cols:
        return None
    ts, ident, ring, weight, a, b = (np.concatenate(c) for c in zip(*cols))
    weight = np.where(weight == 0, 1, weight).astype(np.uint64)
    return dict(ts=ts, id=ident, ring=ring, weight=weight, a=a, b=b)


def names_from(meta_texts, names_file):
    names = {}
    for t in meta_texts:
        for item in kv(t).get("names", "").split(","):
            if ":" in item:
                i, n = item.split(":", 1)
                names[int(i, 0)] = n
    if names_file:
        for line in open(names_file):
            p = line.rstrip("\n").split("\t")
            if len(p) >= 2 and not line.startswith("#"):
                names[int(p[0], 0)] = p[1]
    names.setdefault(FRAME_ID, "FRAME")
    names.setdefault(STR_ID, "STR")
    return names


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--tsv", action="store_true")
    ap.add_argument("--frames", action="store_true")
    ap.add_argument("--header", action="store_true")
    ap.add_argument("--footer", action="store_true")
    ap.add_argument("--meta", action="store_true")
    ap.add_argument("--names")
    a = ap.parse_args()
    data, texts, chunks = load(a.file)
    if a.header:
        print("".join(texts[0]), end="")
    if a.footer:
        print("".join(texts[2]), end="")
    if a.meta:
        print("".join(texts[3] or texts[0]), end="")
    if not (a.stats or a.tsv or a.frames):
        return
    hdr = kv("".join(texts[0]))
    freq = float(hdr.get("freq", "1e9"))
    r = records(data, chunks, hdr.get("layout", "cols"))
    if r is None:
        print("no records")
        return
    names = names_from(texts[3] + texts[0], a.names)
    t0 = int(r["ts"].min())
    order = np.argsort(r["ts"], kind="stable")
    if a.tsv:
        for i in order:
            idv = int(r["id"][i])
            print("%d\t%d\t%d\t%s\t%d\t%d\t%d" % ((int(r["ts"][i]) - t0) * 1e9 / freq, r["ring"][i], idv, names.get(idv, "-"), r["weight"][i], r["a"][i], r["b"][i]))
    if a.stats:
        span = (int(r["ts"].max()) - t0) / freq
        print("records=%d span_s=%.3f rate_per_s=%.0f" % (len(r["ts"]), span, len(r["ts"]) / span if span else 0))
        foot = texts[2][-1] if texts[2] else ""
        for line in foot.splitlines():
            if line.startswith(("ring=", "total_")):
                print("footer " + line)
        for ident in np.unique(r["id"]):
            m = r["id"] == ident
            print("id=%d name=%s records=%d weighted=%d" % (ident, names.get(int(ident), "-"), m.sum(), r["weight"][m].sum()))
    if a.frames:
        for ring in np.unique(r["ring"]):
            m = r["ring"] == ring
            ts, ident = r["ts"][m], r["id"][m]
            o = np.argsort(ts, kind="stable")
            ident, fa = ident[o], r["a"][m][o]
            count, w = 0, r["weight"][m][o]
            for k in range(len(ident)):
                if ident[k] == FRAME_ID:
                    print("ring=%d frame=%d events=%d" % (ring, fa[k], count))
                    count = 0
                else:
                    count += int(w[k])


if __name__ == "__main__":
    main()
