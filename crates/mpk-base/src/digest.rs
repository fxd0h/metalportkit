//! A fast 128-bit non-cryptographic digest ("mpk-digest 3"), the same value whether the bytes arrive whole or in pieces.
//!
//! It is for change detection (did this buffer or image change between two runs), not for security and not for
//! content addressing of untrusted data. Algorithm (also written out in `docs/formats.md`, with test vectors):
//! eight independent 64-bit accumulators take the eight little-endian words of each 64-byte block (`m = (acc[i] ^
//! w[i]) * P1` as 128 bits, `acc[i] = lo(m) ^ hi(m)`); the eight chains do not depend on each other, so the multiplies overlap. The last
//! partial block is zero padded and mixed too; the length in bytes is mixed in; the accumulators are folded in order
//! into lane `a` and lane `b` with the `splitmix64` finaliser. The digest prints as 32 lowercase hex characters, lane
//! `a` first, each lane as 16 hex digits of the big-endian value. Lane `a` alone is the 64-bit stream value
//! ([`lane_a`]); it costs the same as the full digest minus one finaliser.
//!
//! Version 1 (a two-lane serial chain, 2.4 GB/s) was replaced by version 2 in 0.1 because the serial dependency
//! made `probejack`'s digest records 3.6 times slower than the hash they replaced.
//!
//! Version 3 (this one) replaces the per-word step of version 2, `rotl((acc ^ w) * P1, 31)`, with the folded
//! 128-bit product `lo ^ hi` of `(acc ^ w) * P1`. SMHasher3 (docs/digest-quality.md) found that in version 2 a
//! change in the top bit of a word becomes a single-bit change in the accumulator, which the next block's word can
//! reproduce, so keys with one or two set bits in different blocks collided by the million. The folded product
//! spreads every input bit over both halves. Version 2 stays readable: [`v2`] recomputes the old digests.

/// The algorithm version, written next to digests in formats that store them (`framediff.json` version 3).
pub const VERSION: u32 = 3;

const P1: u64 = 0x9E37_79B9_7F4A_7C15;
const P2: u64 = 0xC2B2_AE3D_27D4_EB4F;
const P3: u64 = 0x1656_67B1_9E37_79F9;
const SEED: u64 = 0x243F_6A88_85A3_08D3;

const fn init() -> [u64; 8] {
    let mut a = [0u64; 8];
    let mut i = 0;
    while i < 8 {
        a[i] = SEED ^ (i as u64 + 1).wrapping_mul(P2);
        i += 1;
    }
    a
}
const INIT: [u64; 8] = init();

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Digest(pub u64, pub u64);

impl Digest {
    pub fn hex(&self) -> String {
        format!("{:016x}{:016x}", self.0, self.1)
    }
    pub fn parse(s: &str) -> Option<Digest> {
        if s.len() != 32 || !s.is_ascii() {
            return None;
        }
        Some(Digest(u64::from_str_radix(&s[..16], 16).ok()?, u64::from_str_radix(&s[16..], 16).ok()?))
    }
}

impl std::fmt::Display for Digest {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.hex())
    }
}

fn fin(mut x: u64) -> u64 {
    x = (x ^ (x >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    x ^ (x >> 31)
}

#[inline(always)]
fn block(acc: &mut [u64; 8], b: &[u8]) {
    for i in 0..8 {
        let w = u64::from_le_bytes(b[i * 8..i * 8 + 8].try_into().unwrap());
        let m = ((acc[i] ^ w) as u128).wrapping_mul(P1 as u128);
        acc[i] = (m as u64) ^ ((m >> 64) as u64);
    }
}

/// Fold the accumulators and the length into the two lanes.
fn finish_lanes(acc: &[u64; 8], len: u64) -> Digest {
    let mut h = len.wrapping_mul(P3) ^ SEED;
    for &x in acc {
        h = (h ^ x).wrapping_mul(P2);
        h ^= h >> 29;
    }
    let a = fin(h ^ len);
    let mut g = a ^ len.rotate_left(32);
    for &x in acc.iter().rev() {
        g = (g ^ x.rotate_left(17)).wrapping_mul(P3);
        g ^= g >> 31;
    }
    Digest(a, fin(g))
}

/// Incremental digest.
#[derive(Clone)]
pub struct Hasher {
    acc: [u64; 8],
    len: u64,
    buf: [u8; 64],
    n: usize,
}

impl Default for Hasher {
    fn default() -> Self {
        Self::new()
    }
}

impl Hasher {
    pub fn new() -> Hasher {
        Hasher { acc: INIT, len: 0, buf: [0; 64], n: 0 }
    }
    pub fn update(&mut self, mut data: &[u8]) {
        self.len += data.len() as u64;
        if self.n > 0 {
            let take = (64 - self.n).min(data.len());
            self.buf[self.n..self.n + take].copy_from_slice(&data[..take]);
            self.n += take;
            data = &data[take..];
            if self.n < 64 {
                return;
            }
            let b = self.buf;
            block(&mut self.acc, &b);
            self.n = 0;
        }
        let mut chunks = data.chunks_exact(64);
        for c in &mut chunks {
            block(&mut self.acc, c);
        }
        let rest = chunks.remainder();
        self.buf[..rest.len()].copy_from_slice(rest);
        self.n = rest.len();
    }
    pub fn finish(&self) -> Digest {
        let mut acc = self.acc;
        if self.n > 0 {
            let mut b = [0u8; 64];
            b[..self.n].copy_from_slice(&self.buf[..self.n]);
            block(&mut acc, &b);
        }
        finish_lanes(&acc, self.len)
    }
}

/// Lane `a` of the digest of `data` (what `digest(data).0` gives): the 64-bit stream value `probejack` writes in a
/// `DIGEST` record, equal to the first 16 hex digits of the full digest.
pub fn lane_a(data: &[u8]) -> u64 {
    let mut acc = INIT;
    let mut chunks = data.chunks_exact(64);
    for c in &mut chunks {
        block(&mut acc, c);
    }
    let rest = chunks.remainder();
    if !rest.is_empty() {
        let mut b = [0u8; 64];
        b[..rest.len()].copy_from_slice(rest);
        block(&mut acc, &b);
    }
    let len = data.len() as u64;
    let mut h = len.wrapping_mul(P3) ^ SEED;
    for &x in &acc {
        h = (h ^ x).wrapping_mul(P2);
        h ^= h >> 29;
    }
    fin(h ^ len)
}

/// Digest of `data` in one call.
pub fn digest(data: &[u8]) -> Digest {
    let mut h = Hasher::new();
    h.update(data);
    h.finish()
}

/// Version 2 of the digest (one-shot only), kept so digests stored with `"version": 2` can be recomputed and checked.
pub mod v2 {
    use super::{finish_lanes, Digest, INIT, P1};

    #[inline(always)]
    fn block(acc: &mut [u64; 8], b: &[u8]) {
        for i in 0..8 {
            let w = u64::from_le_bytes(b[i * 8..i * 8 + 8].try_into().unwrap());
            acc[i] = (acc[i] ^ w).wrapping_mul(P1).rotate_left(31);
        }
    }

    fn run(data: &[u8]) -> ([u64; 8], u64) {
        let mut acc = INIT;
        let mut chunks = data.chunks_exact(64);
        for c in &mut chunks {
            block(&mut acc, c);
        }
        let rest = chunks.remainder();
        if !rest.is_empty() {
            let mut b = [0u8; 64];
            b[..rest.len()].copy_from_slice(rest);
            block(&mut acc, &b);
        }
        (acc, data.len() as u64)
    }

    /// The version 2 digest of `data`.
    pub fn digest(data: &[u8]) -> Digest {
        let (acc, len) = run(data);
        finish_lanes(&acc, len)
    }

    /// Lane `a` of the version 2 digest.
    pub fn lane_a(data: &[u8]) -> u64 {
        digest(data).0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn whole_equals_pieces_at_every_split() {
        let data: Vec<u8> = (0..200u32).map(|i| (i * 31 + 7) as u8).collect();
        let whole = digest(&data);
        for cut in 0..data.len() {
            let mut h = Hasher::new();
            h.update(&data[..cut]);
            h.update(&data[cut..]);
            assert_eq!(h.finish(), whole, "split at {cut}");
        }
        let mut h = Hasher::new();
        for b in &data {
            h.update(std::slice::from_ref(b));
        }
        assert_eq!(h.finish(), whole, "byte by byte");
    }

    #[test]
    fn one_bit_or_one_length_changes_the_digest() {
        let mut a = vec![0u8; 64];
        let d0 = digest(&a);
        a[17] = 1;
        assert_ne!(digest(&a), d0);
        assert_ne!(digest(&[0u8; 63]), digest(&[0u8; 64]));
        assert_ne!(digest(&[0u8; 8]), digest(&[0u8; 9]), "zero padding does not alias a longer zero tail");
        assert_ne!(digest(b""), digest(&[0]));
    }

    #[test]
    fn lane_a_is_the_first_lane() {
        let data: Vec<u8> = (0..300u32).map(|i| (i * 13 + 5) as u8).collect();
        for n in 0..data.len() {
            assert_eq!(lane_a(&data[..n]), digest(&data[..n]).0, "len {n}");
        }
    }

    #[test]
    fn hex_round_trips() {
        let d = digest(b"hello");
        assert_eq!(d.hex().len(), 32);
        assert_eq!(Digest::parse(&d.hex()), Some(d));
        assert_eq!(Digest::parse("zz"), None);
    }

    #[test]
    fn single_bit_flips_spread_over_the_digest() {
        let base: Vec<u8> = (0..512u32).map(|i| (i * 7 + 3) as u8).collect();
        let d0 = digest(&base);
        let mut total = 0u32;
        for bit in 0..base.len() * 8 {
            let mut v = base.clone();
            v[bit / 8] ^= 1 << (bit % 8);
            let d = digest(&v);
            assert_ne!(d, d0, "flip {bit}");
            total += (d.0 ^ d0.0).count_ones() + (d.1 ^ d0.1).count_ones();
        }
        let mean = total as f64 / (base.len() * 8) as f64;
        assert!((54.0..74.0).contains(&mean), "mean flipped output bits {mean} of 128");
    }

    /// The vectors of docs/formats.md, repeated by `tools/lib/mpk_digest.py`: a second implementation must agree.
    #[test]
    fn vectors() {
        for (data, want) in vectors_data() {
            assert_eq!(digest(&data).hex(), want, "len {}", data.len());
        }
    }

    fn vectors_data() -> Vec<(Vec<u8>, &'static str)> {
        vec![
            (b"".to_vec(), "7f6f1c449aa96059837ac644a86479a2"),
            (b"abc".to_vec(), "3393659aa7a09c205fb9cc9b7cc3f805"),
            ((0..=255u8).collect(), "cf62b68412d4bfb3c678e14a0e5c36cd"),
            ((0..4096u32).map(|i| (i * 31) as u8).collect(), "4d0877cafd87b4a8a9a9a1140e1dd1a8"),
            ((0..64u8).collect(), "7a28fd10b57b1a076abd5fcaee464562"),
        ]
    }
}
