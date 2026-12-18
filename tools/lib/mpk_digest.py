"""Reference implementation of the shared 128-bit digest, mpk-digest 3 (docs/formats.md). Slow: for tests and small
inputs. The Rust twin is `mpk-base::digest`; both must agree on the vectors in docs/formats.md."""
M = 0xFFFFFFFFFFFFFFFF
VERSION = 3
P1, P2, P3 = 0x9E3779B97F4A7C15, 0xC2B2AE3D27D4EB4F, 0x165667B19E3779F9
SEED = 0x243F6A8885A308D3


def _rotl(x, n):
    return ((x << n) | (x >> (64 - n))) & M


def _fin(x):
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & M
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & M
    return x ^ (x >> 31)


def digest128(data, version=3):
    acc = [(SEED ^ ((i + 1) * P2 & M)) for i in range(8)]
    n = len(data)

    def block(b):
        for i in range(8):
            w = int.from_bytes(b[i * 8:i * 8 + 8], "little")
            if version == 2:
                acc[i] = _rotl(((acc[i] ^ w) * P1) & M, 31)
            else:
                m = (acc[i] ^ w) * P1
                acc[i] = (m & M) ^ (m >> 64)

    full = n - n % 64
    for o in range(0, full, 64):
        block(data[o:o + 64])
    if n % 64:
        block(data[full:] + b"\0" * (64 - n % 64))
    h = ((n * P3) & M) ^ SEED
    for x in acc:
        h = ((h ^ x) * P2) & M
        h ^= h >> 29
    a = _fin(h ^ n)
    g = a ^ _rotl(n, 32)
    for x in reversed(acc):
        g = ((g ^ _rotl(x, 17)) * P3) & M
        g ^= g >> 31
    return "%016x%016x" % (a, _fin(g))
