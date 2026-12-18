//! The digest test vectors of docs/formats.md (mpk-digest 3).
use mpk_base::digest::{digest, lane_a, Hasher};

#[test]
fn documented_vectors() {
    assert_eq!(digest(b"").hex(), "7f6f1c449aa96059837ac644a86479a2");
    assert_eq!(digest(b"abc").hex(), "3393659aa7a09c205fb9cc9b7cc3f805");
    let all: Vec<u8> = (0..=255u8).collect();
    assert_eq!(digest(&all).hex(), "cf62b68412d4bfb3c678e14a0e5c36cd");
    let big: Vec<u8> = (0..4096u32).map(|i| (i * 31) as u8).collect();
    assert_eq!(digest(&big).hex(), "4d0877cafd87b4a8a9a9a1140e1dd1a8");
    assert_eq!(digest(&(0..64u8).collect::<Vec<_>>()).hex(), "7a28fd10b57b1a076abd5fcaee464562");
    assert_eq!(format!("{:016x}", lane_a(&big)), "4d0877cafd87b4a8a9a9a1140e1dd1a8"[..16]);
    let mut h = Hasher::new();
    h.update(&all[..100]);
    h.update(&all[100..]);
    assert_eq!(h.finish(), digest(&all));
}


/// Version 2 stays recomputable (`digest::v2`).
#[test]
fn version_2_vectors() {
    use mpk_base::digest::v2;
    let all: Vec<u8> = (0..=255u8).collect();
    let big: Vec<u8> = (0..4096u32).map(|i| (i * 31) as u8).collect();
    assert_eq!(v2::digest(b"abc").hex(), "30fe6f5e4305049d6dd26201e758187c");
    assert_eq!(v2::digest(&all).hex(), "5bc8091bdfc04400bb6d2277449acff9");
    assert_eq!(v2::digest(&big).hex(), "267ff2cfcb29b4caa69b1865fdd6c673");
    assert_eq!(format!("{:016x}", v2::lane_a(&big)), "267ff2cfcb29b4ca");
}
