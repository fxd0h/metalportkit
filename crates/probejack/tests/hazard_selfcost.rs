//! Self-cost meter: exact deterministic 1-in-64 timing, per kind, with sampled counts exact and ns > 0.
use probejack::hz;

#[test]
fn self_cost_counts_exact() {
    let name = format!("pj-hzself-{}", std::process::id());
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
    // one thread, exact counts: 64_000 barriers, 6_400 + 63 table updates (sampled 1/4 on top), no reads at all
    hz::set_sample("table_update", 4);
    for i in 0..64_000u64 {
        hz::barrier(i, 3);
    }
    for i in 0..6_463u64 {
        hz::table_update(1, i & 63, i);
    }
    let c = hz::cost();
    let b = c.iter().find(|c| c.kind == "barrier").unwrap();
    assert_eq!(b.emits, 64_000);
    assert_eq!(b.sampled, 1_000, "exactly one call in 64 is timed");
    assert!(b.sampled_ns > 0.0 && b.ns_per_emit.is_some() && b.est_ms.unwrap() >= 0.0);
    let t = c.iter().find(|c| c.kind == "table_update").unwrap();
    assert_eq!(t.emits, 6_463, "emits include calls skipped by sampling");
    assert_eq!(t.sampled, 6_463 / 64);
    assert!(c.iter().all(|c| c.kind != "read"), "a kind never called has no cost row");

    let lines = hz::cost_lines(100, 50.0, &["read"]);
    println!("{}", lines.join("\n"));
    assert!(lines.iter().any(|l| l.starts_with("probe-cost kind=barrier emits=64000 sampled=1000 ns_per_emit=")));
    assert!(lines.iter().any(|l| l == "probe-cost kind=read emits=n/a sampled=n/a ns_per_emit=n/a est_ms=n/a"), "never 0 for what was not seen");
    let tot = lines.last().unwrap();
    assert!(tot.starts_with("probe-cost total est_ms_total=") && tot.contains(" est_ms_per_frame=") && tot.contains("pct_of_frame="), "{tot}");
    let nof = hz::cost_lines(0, 0.0, &[]);
    assert!(nof.last().unwrap().contains("est_ms_per_frame=n/a pct_of_frame=n/a") && !nof.last().unwrap().contains("est_ms_total=n/a"), "{nof:?}");

    stop.store(true, std::sync::atomic::Ordering::Relaxed);
    h.join().unwrap();
    probejack::shutdown();
    ringtrace::unlink(&name);
}
