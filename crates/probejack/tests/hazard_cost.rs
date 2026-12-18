//! Cost of the hazard call sites. Off: one relaxed load and a branch, nothing counted or written. On: a ring write per
//! record. The thresholds are loose (a loaded CI machine); `probejack-bench hazards` prints the real numbers per kind.
//! Timing asserts run in release (`cargo test --release`); in debug the test only checks the off path is inert.
use probejack::hz;
use std::time::Instant;

fn per_call<F: FnMut(u64)>(n: u64, mut f: F) -> f64 {
    let mut best = f64::MAX;
    for _ in 0..5 {
        let t = Instant::now();
        for i in 0..n {
            f(std::hint::black_box(i));
        }
        best = best.min(t.elapsed().as_nanos() as f64 / n as f64);
    }
    best
}

#[test]
fn hazard_cost() {
    let n = 2_000_000;
    // off (never initialised): inert and cheap
    let off = per_call(n, |i| hz::read(i, i, 3, 1));
    let off1 = per_call(n, |i| hz::cb_commit(i, 1));
    assert_eq!(hz::coverage().iter().map(|c| c.emitted + c.dropped + c.lost_no_ring + c.skipped).sum::<u64>(), 0);
    println!("hazard off: read {off:.2} ns, cb_commit {off1:.2} ns");
    if !cfg!(debug_assertions) {
        assert!(off < 3.0 && off1 < 3.0, "off path too slow: {off} / {off1} ns");
    }
    // on, with a ring drained by a thread
    let name = format!("pj-hzcost-{}", std::process::id());
    std::env::set_var("MPK_PROBEJACK_LEVEL", "hazards");
    std::env::set_var("MPK_PROBEJACK_SHM", &name);
    std::env::set_var("MPK_PROBEJACK_CAP_LOG2", "22");
    probejack::init_from_env();
    let m = ringtrace::attach(&name).unwrap();
    let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let s2 = stop.clone();
    let h = std::thread::spawn(move || {
        let mut v = Vec::new();
        while !s2.load(std::sync::atomic::Ordering::Relaxed) {
            for i in 0..m.rings() {
                v.clear();
                ringtrace::drain(&m, i, &mut v, 1 << 20, true);
            }
            std::thread::yield_now();
        }
    });
    let on1 = per_call(500_000, |i| hz::cb_commit(i, 1));
    let on2 = per_call(500_000, |i| hz::read(i, i, 3, 1));
    hz::set_sample("read", 8);
    let sampled = per_call(500_000, |i| hz::read(i, i, 3, 1));
    println!("hazard on: cb_commit {on1:.1} ns, read {on2:.1} ns, read sampled 1/8 {sampled:.1} ns");
    let rd = hz::coverage().into_iter().find(|c| c.kind == "read").unwrap();
    assert_eq!(rd.skipped % 7, 0, "1/8 sampling skips 7 of every 8 calls: {rd:?}");
    assert!(rd.skipped > 0 && rd.rate == 8);
    if !cfg!(debug_assertions) {
        assert!(on1 < 100.0 && on2 < 150.0, "on path too slow: {on1} / {on2} ns");
        assert!(sampled < on2, "sampling must be cheaper than writing");
    }
    stop.store(true, std::sync::atomic::Ordering::Relaxed);
    h.join().unwrap();
    probejack::shutdown();
    ringtrace::unlink(&name);
}
