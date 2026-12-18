//! More live threads than rings: the lost events are counted.
/// Live threads beyond `MAX_RINGS` cannot all have a ring: the lost events are counted, not silent.
#[test]
fn ring_exhaustion_is_counted() {
    let name = format!("rt-exh-{}", std::process::id());
    ringtrace::init(&name, 8).unwrap();
    let n = ringtrace::MAX_RINGS + 20;
    let gate = std::sync::Arc::new(std::sync::Barrier::new(n + 1));
    let hs: Vec<_> = (0..n)
        .map(|_| {
            let g = gate.clone();
            std::thread::spawn(move || {
                ringtrace::trace!(502, 1, 1);
                g.wait(); // all alive together
            })
        })
        .collect();
    gate.wait();
    for h in hs {
        h.join().unwrap();
    }
    assert_eq!(ringtrace::drops_total(), 20, "exactly the threads past MAX_RINGS are counted");
    ringtrace::shutdown();
    ringtrace::unlink(&name);
}
