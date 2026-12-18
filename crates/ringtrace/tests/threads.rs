//! Four producer threads and one drainer: no event lost or reordered within a ring, ring per thread.
use ringtrace::{attach, decode, drain, REC};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering::*};
use std::sync::Arc;

#[test]
fn four_threads_no_loss() {
    let name = format!("rt-thr-{}", std::process::id());
    ringtrace::init(&name, 16).unwrap();
    let m = Arc::new(attach(&name).unwrap());
    let done = Arc::new(AtomicBool::new(false));
    let per = 200_000u64;
    // Backpressure by count, not by sleeping: a slow build (debug, loaded VM) must slow the producers, not drop events.
    let produced = Arc::new(AtomicU64::new(0));
    let consumed = Arc::new(AtomicU64::new(0));

    let drainer = {
        let (m, done, consumed) = (m.clone(), done.clone(), consumed.clone());
        std::thread::spawn(move || {
            let mut next = vec![0u64; ringtrace::MAX_RINGS];
            let mut seen = vec![0u64; ringtrace::MAX_RINGS];
            let mut buf = Vec::new();
            loop {
                let finished = done.load(Acquire);
                let mut any = false;
                for r in 0..m.rings() {
                    buf.clear();
                    let n = drain(&m, r, &mut buf, 1 << 16, finished);
                    any |= n > 0;
                    consumed.fetch_add((buf.len() / REC) as u64, Release);
                    for rec in buf.chunks_exact(REC) {
                        let (_, idw, ring, _, a, b) = decode(rec);
                        assert_eq!(idw, 500);
                        assert_eq!(ring as usize, r);
                        assert_eq!(a, next[r], "ring {r}: gap or reorder");
                        assert_eq!(b, !a);
                        next[r] += 1;
                        seen[r] += 1;
                    }
                }
                if finished && !any {
                    break;
                }
            }
            seen
        })
    };
    let hs: Vec<_> = (0..4)
        .map(|_| {
            let (produced, consumed) = (produced.clone(), consumed.clone());
            std::thread::spawn(move || {
                // Bursts of 4096; before each burst wait (deadline 120 s) until the global backlog is <= 32768, so no
                // ring (65,536 records) can overflow whatever the speed of the drainer: no drops expected.
                for i in 0..per {
                    if i % 4096 == 0 {
                        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(120);
                        while produced.load(Acquire).saturating_sub(consumed.load(Acquire)) > 32768 {
                            assert!(std::time::Instant::now() < deadline, "drainer made no progress");
                            std::thread::yield_now();
                        }
                        produced.fetch_add(4096.min(per - i), AcqRel);
                    }
                    ringtrace::trace!(500, i, !i);
                }
            })
        })
        .collect();
    for h in hs {
        h.join().unwrap();
    }
    done.store(true, Release);
    let seen = drainer.join().unwrap();
    let total: u64 = seen.iter().sum();
    let drops = ringtrace::drops_total();
    // Whatever happens, every event is either seen or counted as dropped.
    assert_eq!(total + drops, 4 * per, "seen {total} drops {drops}");
    assert_eq!(m.rings(), 4);
    assert_eq!(drops, 0, "paced producers must not drop");
    ringtrace::shutdown();
    ringtrace::unlink(&name);
}
