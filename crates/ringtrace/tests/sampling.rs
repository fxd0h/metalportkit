//! Sampled sites: the sum of weights is an unbiased count of calls (exact up to the open gap), the record count is ~calls/every.
use ringtrace::{attach, decode, drain, REC};

#[test]
fn weights_recover_the_call_count() {
    let name = format!("rt-smp-{}", std::process::id());
    ringtrace::init(&name, 16).unwrap();
    let m = attach(&name).unwrap();
    let calls = 400_000u64;
    let every = 16u32;
    let mut evaluated = 0u64;
    for i in 0..calls {
        ringtrace::trace_sampled!(600, { evaluated += 1; i }, 0, every);
    }
    let mut v = Vec::new();
    drain(&m, 0, &mut v, u64::MAX, true);
    let recs: Vec<_> = v.chunks_exact(REC).map(decode).collect();
    let weight: u64 = recs.iter().map(|r| r.3 as u64).sum();
    assert_eq!(recs.len() as u64, evaluated, "arguments are evaluated only for recorded calls");
    // Exact up to the gap still open at the end (< 2*every).
    assert!(weight <= calls && calls - weight < 2 * every as u64, "weight {weight} of {calls}");
    // The record count is close to calls/every (gap mean = every; 400k/16 = 25k, sd ~ 100).
    let expect = (calls / every as u64) as f64;
    assert!((recs.len() as f64 - expect).abs() < expect * 0.03, "{} records, expected ~{expect}", recs.len());
    // Two sites are independent: a second site with a different rate.
    let before = recs.len();
    for i in 0..100_000u64 {
        ringtrace::trace_sampled!(601, i, 0, 64u32);
    }
    v.clear();
    drain(&m, 0, &mut v, u64::MAX, true);
    let r2: Vec<_> = v.chunks_exact(REC).map(decode).collect();
    let w2: u64 = r2.iter().map(|r| r.3 as u64).sum();
    assert!(r2.iter().all(|r| r.1 == 601));
    assert!(100_000 - w2 < 128, "weight {w2}");
    assert!(before > 0);
    ringtrace::shutdown();
    ringtrace::unlink(&name);
}
