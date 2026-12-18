# Shared formats (owner: mpk-base)

Formats of one component live in that component's `docs/<comp>/formats.md` or README. This file holds what several
components share: the digest and the header conventions (ARCHITECTURE.md 3.5).

## The digest (mpk-digest 3)

128 bits, non-cryptographic, for change detection. Written as 32 lowercase hex characters, `a` then `b`, each as 16
hex digits. The value is the same whether the bytes are fed whole or in pieces. Implementations: `mpk-base::digest`
(Rust, `digest::VERSION` = 3), `tools/lib/mpk_digest.py` (Python reference). A `probejack` `DIGEST` record carries lane
`a`, so it equals the first 16 hex digits.

Version 1 (a two-lane serial chain) was replaced because the dependency between consecutive words made it 3.6 times
slower than the hash `probejack` used before; version 2 has eight independent chains. Digests of the two versions are
Version 3 replaces the word step `rotl((acc ^ w) * P1, 31)` of version 2 by the folded 128-bit product (SMHasher3 found million-fold collisions of sparse keys in version 2, docs/digest-quality.md); `mpk-base::digest::v2` and `mpk_digest.digest128(data, version=2)` still compute version 2. Digests of different versions are
not comparable; formats that store digests say which one (`framediff.json` `"version": 2`).

```
P1 = 0x9E3779B97F4A7C15  P2 = 0xC2B2AE3D27D4EB4F  P3 = 0x165667B19E3779F9  SEED = 0x243F6A8885A308D3   (mod 2^64)
acc[i] = SEED ^ ((i+1) * P2)                                   i = 0..7
for each 64-byte block (the last one zero padded to 64 bytes), w[i] = little-endian u64 at byte 8*i:
    m = (acc[i] ^ w[i]) * P1  (128-bit product);  acc[i] = lo64(m) ^ hi64(m)     i = 0..7, independent of each other
fin(x): x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9
        x = (x ^ (x >> 27)) * 0x94D049BB133111EB
        x ^ (x >> 31)
n = byte count
h = (n * P3) ^ SEED
for i = 0..7:          h = (h ^ acc[i]) * P2;  h ^= h >> 29
a = fin(h ^ n)
g = a ^ rotl(n, 32)
for i = 7 down to 0:   g = (g ^ rotl(acc[i], 17)) * P3;  g ^= g >> 31
b = fin(g)
digest = hex(a) + hex(b)         (the empty input has no blocks: acc stays at its start values)
```

Test vectors (`bytes(0..256)` is the bytes 0 to 255; `K4096` is byte i = (i * 31) mod 256 for i in 0..4095):

| input | digest |
|---|---|
| `""` | `7f6f1c449aa96059837ac644a86479a2` |
| `"abc"` | `3393659aa7a09c205fb9cc9b7cc3f805` |
| bytes 0 to 63 | `7a28fd10b57b1a076abd5fcaee464562` |
| bytes 0 to 255 | `cf62b68412d4bfb3c678e14a0e5c36cd` |
| K4096 | `4d0877cafd87b4a8a9a9a1140e1dd1a8` |

## Headers

| kind | layout |
|---|---|
| binary | 4 ASCII magic bytes, then `u32` version little endian (8 bytes); `mpk-base::filehdr` |
| text, TSV | first line `# <comp>.<kind> <N>`; for TSV a column header line follows |
| JSON | top-level `"format": "<comp>.<kind>"` and `"version": N` |

A reader accepts versions up to the one it knows and refuses a newer one (exit 3).

## Env files

`KEY=VALUE` lines, `#` comments, optional `export `, one pair of quotes around the value removed; the same names as
the environment (`MPK_<COMP>_<KEY>`); named by `MPK_<COMP>_ENV_FILE`; the environment wins over the file.
