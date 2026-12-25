# mpk-digest quality (SMHasher3)

Suite: SMHasher3 (gitlab.com/fwojcik/smhasher3, commit 45f870d), default `--test=All` (avalanche, BIC, differential,
sparse, permutation, cyclic, two-bytes, text, zeroes, bitflip, seed tests incl. seed avalanche/BIC, hashmap, sanity).
The digest has no seed in production: the test shim (`digest-quality-smhasher3-shim.cpp` beside this page, a C++ port of `mpk-base::digest`, self-tested against the
vectors of `docs/formats.md`) folds a nonzero seed into the accumulator start values; seed 0 equals the production
digest. Machine: Apple M5 Pro (MacBook Pro, 15 cores), macOS, clang -O3 Release, `nice 19` + `taskpolicy -b`,
other load present (load average 2-6), so speeds are for ratios only.

## Results

| digest | tests passed | failures |
|---|---|---|
| mpk-digest 2 (128-bit) | 172 / 188 | Sparse (1.4-2.3 million 128-bit collisions in 1280-byte keys with up to 2 bits set; also 96/128/256/512/1024 byte keys), TwoBytes 1024/2048/4096 (64,745 collisions of 1,044,480 keys of 4096 bytes with one non-zero byte), Text "long alnum" 1968-2128 and 4016-4176 (36,564 collisions) |
| mpk-digest 3 (128-bit) | **188 / 188** | none |

Cause in version 2: the step `acc = rotl((acc ^ w) * P1, 31)` turns a change of the top bit of a word into a
single-bit change of the accumulator (the multiply never carries downward, the rotate moves bit 63 to bit 30). The
next block's word can reproduce exactly that bit: key A has bit 63 set in block j, key B has bit 30 set in block
j+1, and both reach the same state. Any sparse key set finds this by the million.

Fix (version 3, `digest::VERSION` = 3): the step is `m = (acc ^ w) * P1` as a 128-bit product, `acc = lo(m) ^ hi(m)`.
Every input bit now changes both halves. Version 2 stays recomputable (`mpk_base::digest::v2`,
`mpk_digest.digest128(data, version=2)`); `framediff.json` is now version 3 (readers accept 1, 2, 3; digests of
different versions do not compare). Trade-off: the step is not a bijection of `acc ^ w` (a fold), like wyhash.

The raw logs of both runs (v2 and v3) are not kept in the repository; the SMHasher3 shim above reproduces them.
Lane `a` alone is the same computation up to the final fold; its collision counts follow the 128-bit result
(not run separately).

## Speed (SMHasher3 speed test, same machine and session)

Bulk is the 256 KiB-key test in bytes per cycle (frequency not measured; the suite's GiB/s assumes 3.5 GHz and is
not used). Small is the mean cycles per hash for 1-31 byte keys.

| hash | bulk B/cycle | small cycles/hash |
|---|---|---|
| rapidhash v3 | 17.7 | 21.8 |
| XXH3-128 | 12.7 | 29.7 |
| XXH3-64 | 12.4 | 26.6 |
| mpk-digest 2, lane a | 10.3 | 73.3 |
| mpk-digest 3, lane a | 10.1-10.2 | 85.5 |
| mpk-digest 3, 128-bit | 10.2 | 145.8 |
| wyhash v4.2 | 8.9-9.4 | 22.3 |
| BLAKE3 (portable build) | 0.28 | 244 |

Version 3 costs about 1-2 % on bulk data against version 2. For small keys the digest is slow (the 64-byte zero
padded block plus the two-lane finalisation): it is meant for buffers and images, not hash tables.
Not run: other machines, multi-thread speed, the `--extra` tests.
