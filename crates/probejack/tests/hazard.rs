//! Hazard events: off costs nothing and counts nothing; on, every call becomes the records documented in
//! `hz::id`, the decoder returns what was sent, and the coverage counters separate written from dropped records.
//! One test function: the level word and the ring are process-global.
use probejack::hz::{self, Decoder, Event, Reason, ResKind, Write, NONE};
use probejack::level;

fn drain_events(m: &ringtrace::Map) -> (Vec<Event>, u64, Vec<(u32, u64, u64)>) {
    ringtrace::frame_mark(0); // publishes this thread's ring
    let mut v = Vec::new();
    for i in 0..m.rings() {
        ringtrace::drain(m, i, &mut v, u64::MAX, false);
    }
    let mut dec = Decoder::default();
    let mut ev = Vec::new();
    let mut raw = Vec::new();
    for r in v.chunks(ringtrace::REC) {
        let (_ts, id, _ring, _w, a, b) = ringtrace::decode(r);
        if (hz::id::FIRST..=hz::id::LAST).contains(&id) {
            raw.push((id, a, b));
        }
        if let Some(e) = dec.push(id, a, b) {
            ev.push(e);
        }
    }
    (ev, dec.torn, raw)
}

fn total(c: &[hz::Coverage]) -> (u64, u64, u64) {
    c.iter().fold((0, 0, 0), |t, k| (t.0 + k.emitted, t.1 + k.dropped, t.2 + k.lost_no_ring))
}

#[test]
fn hazard_events_roundtrip_coverage_and_off() {
    // ---- off: nothing is written or counted, even with a ring
    let pid = std::process::id();
    let shm = format!("pj-hz-{pid}");
    std::env::set_var("MPK_PROBEJACK_LEVEL", "all"); // `all` does not include hazards
    std::env::set_var("MPK_PROBEJACK_SHM", &shm);
    std::env::set_var("MPK_PROBEJACK_CAP_LOG2", "8"); // 256 records
    assert_eq!(probejack::init_from_env(), level::ALL);
    assert_eq!(level::ALL & level::HAZARDS, 0);
    let m = ringtrace::attach(&shm).unwrap();
    hz::cb_commit(1, 2);
    hz::read(1, 2, 3, 4);
    hz::label(1, "x");
    assert_eq!(total(&hz::coverage()), (0, 0, 0), "off must count nothing");
    assert!(drain_events(&m).2.is_empty(), "off must write nothing");

    // ---- on: every event, once, in order
    probejack::set_level(level::HAZARDS);
    assert_eq!(probejack::level() & level::HAZARDS, level::HAZARDS);
    let (q, cb, set, res, tab, ev, prog) = (7u64, hz::submission_id(), 0x20u64, 0x30u64, 0x40u64, 0x50u64, 0x60u64);
    assert!(hz::submission_id() > cb && cb != 0 && cb != NONE);
    hz::label(res, "tex.a");
    hz::resource_create(res, ResKind::Texture, 4096, true, NONE);
    hz::cb_encode(cb, q);
    hz::gpu_write(res, cb, Write::Compute, 1);
    hz::barrier(cb, hz::scope::TEXTURES | hz::scope::BUFFERS);
    hz::residency_add(set, res);
    hz::residency_remove(set, 0x31);
    hz::residency_commit(set, q);
    hz::residency_attach(set, q);
    hz::residency_use(set, cb);
    hz::table_bind(tab, cb);
    hz::read(res, cb, prog, 1);
    hz::table_update(tab, 3, res);
    hz::fence_signal(cb, 0x70, 0, q);
    hz::fence_wait(cb, 0x70, 0, NONE);
    hz::event_signal(cb, ev, 9, q);
    hz::event_wait(cb, ev, 9, q);
    hz::cb_commit(cb, q);
    hz::cb_scheduled(cb, q);
    hz::cb_completed(cb, q);
    hz::cpu_write(res, 2, 16, 32);
    hz::cpu_upload(res, 3, 0, 0);
    hz::upload_decided(res, 2, hz::Decision::KeptOldCopy);
    hz::resource_create_backed(res, ResKind::Texture, 8, false, NONE, hz::Backing::Copied);
    hz::resource_destroy(res, Reason::Kept);
    hz::resource_destroy(res, Reason::Destroyed);

    let (got, torn, raw) = drain_events(&m);
    assert_eq!(torn, 0);
    let want = vec![
        Event::Label { obj: res, name_index: 0 },
        Event::ResourceCreate { res, size: 4096, kind: ResKind::Texture as u8, resident: true, replaces: NONE, backing: 0 },
        Event::CbEncode { cb, queue: q },
        Event::GpuWrite { res, cb, how: Write::Compute as u64, gen: 1 },
        Event::Barrier { cb, scope: 3 },
        Event::ResidencyAdd { set, res },
        Event::ResidencyRemove { set, res: 0x31 },
        Event::ResidencyCommit { set, queue: q },
        Event::ResidencyAttach { set, queue: q },
        Event::ResidencyUse { set, cb },
        Event::TableBind { table: tab, cb },
        Event::Read { res, cb, program: prog, gen: 1 },
        Event::TableUpdate { table: tab, slot: 3, res },
        Event::FenceSignal { cb, obj: 0x70, value: 0, queue: q },
        Event::FenceWait { cb, obj: 0x70, value: 0, queue: NONE },
        Event::EventSignal { cb, obj: ev, value: 9, queue: q },
        Event::EventWait { cb, obj: ev, value: 9, queue: q },
        Event::CbCommit { cb, queue: q },
        Event::CbScheduled { cb, queue: q },
        Event::CbCompleted { cb, queue: q },
        Event::CpuWrite { res, gen: 2, off: 16, size: 32, upload: false },
        Event::CpuWrite { res, gen: 3, off: 0, size: 0, upload: true },
        Event::UploadDecided { res, gen: 2, decision: 2 },
        Event::ResourceCreate { res, size: 8, kind: ResKind::Texture as u8, resident: false, replaces: NONE, backing: 2 },
        Event::ResourceDestroy { res, reason: 1 },
        Event::ResourceDestroy { res, reason: 0 },
    ];
    assert_eq!(got, want);
    // 1:1 with the documented ids: head and continuation records of the two-word events
    let ids: Vec<u32> = raw.iter().map(|r| r.0).collect();
    assert_eq!(ids.iter().filter(|&&i| i == hz::id::CONT).count(), 12);
    assert!(ids.contains(&hz::id::FENCE_WAIT) && ids.contains(&hz::id::CPU_UPLOAD) && ids.contains(&hz::id::RES_USE));
    let c = hz::coverage();
    assert_eq!(total(&c), (want.len() as u64, 0, 0));
    for k in &c {
        assert_eq!(k.dropped + k.lost_no_ring, 0);
    }
    assert_eq!(c.iter().find(|k| k.kind == "read").unwrap().emitted, 1);
    assert_eq!(c.iter().find(|k| k.kind == "resource_destroy").unwrap().emitted, 2);
    assert_eq!(hz::kind_name(hz::id::READ), Some("read"));
    assert_eq!(hz::kind_name(0x0100), None);

    // ---- a full ring: events are dropped and counted per kind, never half-written (a dropped head writes no continuation)
    let before = total(&hz::coverage());
    for i in 0..600u64 {
        hz::read(i, i, 1, 1); // 2 records each; the ring holds 256
    }
    for i in 0..300u64 {
        hz::cb_commit(i, 1);
    }
    let c = hz::coverage();
    let rd = c.iter().find(|k| k.kind == "read").unwrap();
    let cm = c.iter().find(|k| k.kind == "cb_commit").unwrap();
    assert!(rd.dropped > 0 && cm.dropped > 0, "{rd:?} {cm:?}");
    assert_eq!(rd.emitted + rd.dropped, 601, "every read call is counted once");
    assert_eq!(cm.emitted + cm.dropped, 301);
    let after = total(&c);
    assert_eq!(after.0 + after.1 + after.2 - (before.0 + before.1 + before.2), 900);
    let (got2, torn2, _) = drain_events(&m);
    assert_eq!(torn2, hz::torn(), "the reader sees exactly the heads the producer wrote without a continuation");
    assert!(got2.iter().filter(|e| matches!(e, Event::Read { .. })).count() as u64 <= rd.emitted - 1);

    // ---- coverage is published where a reader finds it
    hz::publish_coverage();
    let meta = m.meta();
    assert!(meta.contains(&format!("pj.hz.read={},{},{},{},{}\n", rd.emitted, rd.dropped, rd.lost_no_ring, rd.skipped, rd.rate)), "{meta}");
    probejack::shutdown();
    ringtrace::unlink(&shm);
}

#[test]
fn decoder_pairs_records() {
    let mut d = Decoder::default();
    assert_eq!(d.push(hz::id::READ, 1, 2), None);
    assert_eq!(d.push(hz::id::CONT, 3, 4), Some(Event::Read { res: 1, cb: 2, program: 3, gen: 4 }));
    assert_eq!(d.push(hz::id::CONT, 3, 4), None); // continuation without head
    assert_eq!(d.push(hz::id::READ, 1, 2), None);
    assert_eq!(d.push(hz::id::CB_COMMIT, 5, 6), Some(Event::CbCommit { cb: 5, queue: 6 })); // head interrupted
    assert_eq!(d.torn, 2);
    assert_eq!(d.push(0x1000, 1, 1), None); // not ours
    assert_eq!(d.push(0x0204, 1, 1), None);
}
