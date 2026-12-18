//! One process, one mapping: records round-trip, a full ring drops and counts, frame_mark publishes, meta is readable.
use ringtrace::{attach, closed, decode, drain, id, REC};

#[test]
fn roundtrip_drop_frame_meta() {
    let name = format!("rt-rt-{}", std::process::id());
    ringtrace::init(&name, 8).unwrap();
    assert!(ringtrace::enabled());
    assert!(ringtrace::meta("names", "300:A,301:B"));
    let m = attach(&name).unwrap();
    assert!(m.meta().contains("names=300:A,301:B\n"));

    // 1000 events into a 256-slot ring with nobody draining: never blocks, 744 dropped.
    let t0 = std::time::Instant::now();
    for i in 0..1000u64 {
        ringtrace::emit(300, i, i * 2);
    }
    assert!(t0.elapsed().as_millis() < 500, "producer blocked");
    assert_eq!(ringtrace::drops_total(), 744);
    let mut v = Vec::new();
    assert_eq!(drain(&m, 0, &mut v, u64::MAX, false), 256);
    for (k, rec) in v.chunks_exact(REC).enumerate() {
        let (ts, idw, ring, weight, a, b) = decode(rec);
        assert!(ts > 0);
        assert_eq!((idw, ring, weight, a, b), (300, 0, 1, k as u64, k as u64 * 2));
    }

    // The space was released: new events fit. They are not published yet (fewer than 64) ...
    v.clear();
    ringtrace::emit(301, 1, 1);
    assert_eq!(drain(&m, 0, &mut v, u64::MAX, false), 0);
    // ... until a frame mark publishes the ring with a release store.
    ringtrace::frame_mark(7);
    assert_eq!(drain(&m, 0, &mut v, u64::MAX, false), 2);
    let (_, i0, _, _, a0, _) = decode(&v[..REC]);
    let (_, i1, _, _, a1, _) = decode(&v[REC..]);
    assert_eq!((i0, a0, i1, a1), (301, 1, id::FRAME, 7));

    // strings
    v.clear();
    ringtrace::emit_str(2, 5, "hello-world-text");
    ringtrace::frame_mark(8);
    let n = drain(&m, 0, &mut v, u64::MAX, false);
    assert_eq!(n, 2 + 1); // 16 bytes = 2 chunks, plus the frame mark
    let (_, sid, _, _, sa, sb) = decode(&v[..REC]);
    assert_eq!(sid, id::STR);
    assert_eq!((sa >> 56, (sa >> 32) & 0xffffff, sa & 0xff), (2, 5, 2));
    assert_eq!(&sb.to_le_bytes(), b"hello-wo");

    ringtrace::shutdown();
    assert!(closed(&m));
    ringtrace::unlink(&name);
}
