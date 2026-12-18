//! Threads that come and go (completion handlers, pool workers) share rings; one test per file (global state).
use ringtrace::{attach, decode, drain, REC};
use std::sync::atomic::Ordering::Relaxed;

/// Many short-lived threads (completion handlers, pool workers) must not exhaust the rings: a dead thread's ring is
/// handed to the next thread. 400 threads x 50 events with `MAX_RINGS` = 128: every event is collected.
#[test]
fn short_lived_threads_reuse_rings() {
    let name = format!("rt-reuse-{}", std::process::id());
    ringtrace::init(&name, 12).unwrap();
    let m = attach(&name).unwrap();
    let (threads, per) = (400u64, 50u64);
    let mut seen = std::collections::HashMap::<u64, u64>::new();
    let mut buf = Vec::new();
    let mut take = |m: &ringtrace::Map, quiet: bool, seen: &mut std::collections::HashMap<u64, u64>| {
        for r in 0..m.rings() {
            buf.clear();
            drain(m, r, &mut buf, 1 << 16, quiet);
            for rec in buf.chunks_exact(REC) {
                let (_, idw, _, _, a, _) = decode(rec);
                assert_eq!(idw, 501);
                *seen.entry(a >> 32).or_default() += 1;
            }
        }
    };
    for t in 0..threads {
        std::thread::spawn(move || {
            for i in 0..per {
                ringtrace::trace!(501, t << 32 | i, 0);
            }
        })
        .join()
        .unwrap();
        take(&m, true, &mut seen); // a real collector drains continuously
    }
    take(&m, true, &mut seen);
    let total: u64 = seen.values().sum();
    assert_eq!(total, threads * per, "rings used {} reused {}", m.rings(), m.header().reused.load(Relaxed));
    assert!(seen.values().all(|&n| n == per), "each thread's events complete");
    assert_eq!(ringtrace::drops_total(), 0);
    assert!(m.rings() <= 2, "sequential threads share a ring, rings={}", m.rings());
    ringtrace::shutdown();
    ringtrace::unlink(&name);
}
