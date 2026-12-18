"""Image files without Pillow: PNG (8-bit, non-interlaced; gray, gray+alpha, RGB, RGBA) and binary PPM/PGM in, PNG out.
Images are numpy arrays shaped (height, width, channels), dtype uint8 unless noted."""
import os
import struct
import zlib

import numpy as np


def read_png(path):
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("%s: not a PNG" % path)
    pos, idat, hdr = 8, [], None
    while pos < len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        pos += 12 + n
        if kind == b"IHDR":
            hdr = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
    if hdr is None:
        raise ValueError("%s: no IHDR" % path)
    w, h, depth, ctype, _, _, interlace = hdr
    if depth != 8 or interlace != 0 or ctype not in (0, 2, 4, 6):
        raise ValueError("%s: only 8-bit non-interlaced gray/RGB/RGBA PNG is supported (depth %d, type %d, interlace %d)" % (path, depth, ctype, interlace))
    ch = {0: 1, 2: 3, 4: 2, 6: 4}[ctype]
    raw = zlib.decompress(b"".join(idat))
    stride = w * ch
    out = np.zeros((h, stride), np.uint8)
    prev = np.zeros(stride, np.int32)
    p = 0
    for y in range(h):
        f = raw[p]
        line = np.frombuffer(raw, np.uint8, stride, p + 1).astype(np.int32)
        p += 1 + stride
        if f == 0:
            cur = line
        elif f == 1:
            cur = line.copy()
            for i in range(ch, stride):   # sequential dependency: Sub
                cur[i] = (cur[i] + cur[i - ch]) & 255
        elif f == 2:
            cur = (line + prev) & 255
        elif f == 3:
            cur = line.copy()
            for i in range(stride):
                left = cur[i - ch] if i >= ch else 0
                cur[i] = (cur[i] + ((left + prev[i]) >> 1)) & 255
        elif f == 4:
            cur = line.copy()
            for i in range(stride):
                a = cur[i - ch] if i >= ch else 0
                b = prev[i]
                c = prev[i - ch] if i >= ch else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                cur[i] = (cur[i] + pr) & 255
        else:
            raise ValueError("%s: bad PNG filter %d" % (path, f))
        out[y] = cur
        prev = cur
    return out.reshape(h, w, ch)


def write_png(path, a):
    a = np.asarray(a)
    if a.ndim == 2:
        a = a[..., None]
    a = np.clip(a, 0, 255).astype(np.uint8)
    h, w, ch = a.shape
    ctype = {1: 0, 2: 4, 3: 2, 4: 6}[ch]
    raw = b"".join(b"\x00" + a[y].tobytes() for y in range(h))

    def chunk(k, b):
        c = struct.pack(">I", len(b)) + k + b
        return c + struct.pack(">I", zlib.crc32(k + b) & 0xFFFFFFFF)

    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ctype, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def read_ppm(path):
    with open(path, "rb") as fh:
        data = fh.read()
    tok, pos = [], 0
    while len(tok) < 4:
        while data[pos:pos + 1].isspace():
            pos += 1
        if data[pos:pos + 1] == b"#":
            while data[pos:pos + 1] != b"\n":
                pos += 1
            continue
        e = pos
        while not data[e:e + 1].isspace():
            e += 1
        tok.append(data[pos:e])
        pos = e
    pos += 1
    magic, w, h, mx = tok[0], int(tok[1]), int(tok[2]), int(tok[3])
    ch = {b"P6": 3, b"P5": 1}.get(magic)
    if ch is None or mx != 255:
        raise ValueError("%s: only binary 8-bit PPM (P6) and PGM (P5) are supported" % path)
    return np.frombuffer(data, np.uint8, w * h * ch, pos).reshape(h, w, ch).copy()


def load_image(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".png":
        return read_png(path)
    if ext in (".ppm", ".pgm"):
        return read_ppm(path)
    raise ValueError("%s: unsupported image type (png, ppm, pgm)" % path)


def to_rgb(a):
    """(h, w, c) any channel count -> (h, w, 3) float32 in 0..255."""
    a = a.astype(np.float32)
    if a.shape[2] == 1:
        return np.repeat(a, 3, axis=2)
    if a.shape[2] == 2:
        return np.repeat(a[..., :1], 3, axis=2)
    return a[..., :3]


def _resize_axis(a, n_out, axis):
    """Area-average one axis to n_out samples: the mean of the piecewise-constant signal over each output interval,
    from the integral (cumulative sum) of the signal. Exact for any ratio; no matrix products."""
    n_in = a.shape[axis]
    if n_in == n_out:
        return a
    a = np.moveaxis(a, axis, 0).astype(np.float64)
    c = np.concatenate([np.zeros((1,) + a.shape[1:]), np.cumsum(a, axis=0)], axis=0)
    edges = np.arange(n_out + 1) * (n_in / n_out)
    i = np.minimum(edges.astype(np.int64), n_in - 1)
    frac = (edges - i).reshape((-1,) + (1,) * (a.ndim - 1))
    integral = c[i] + frac * a[i]
    out = (integral[1:] - integral[:-1]) / (n_in / n_out)
    return np.moveaxis(out, 0, axis)


def box_resize(a, h, w):
    """Area-average resize of (H, W, C) to (h, w, C), float32."""
    a = np.asarray(a)
    return _resize_axis(_resize_axis(a, h, 0), w, 1).astype(np.float32)
