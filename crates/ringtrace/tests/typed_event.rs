//! Typed events: fields packed in order over a head record plus CONT records, schema in the meta text, all or none.
use ringtrace::{attach, decode, drain, event, id, Addr, REC};

#[test]
fn typed_event_layout_schema_and_all_or_none() {
    // off: one load, the values are not evaluated
    fn side() -> u32 {
        panic!("evaluated while off")
    }
    assert!(!ringtrace::enabled());
    event!(0x1500, "never", v: u32 = side());
    event!(0x1501, "nofields");

    let name = format!("rt-ev-{}", std::process::id());
    ringtrace::init(&name, 8).unwrap(); // 256 slots (the minimum)
    let m = attach(&name).unwrap();
    const EV: u32 = 0x1400;
    ringtrace::declare_event!(0x1402, "silent", hit: bool, at: Addr);
    assert!(m.meta().contains("schema.5122=silent|hit:bool,at:addr\n"), "{}", m.meta());
    let (obj, key, ret, ra, frame) = (7u32, 0x1122_3344_5566_7788u64, 0u8, 0x1_4000_1234u64, 99u64);
    let (x, y, z) = (1.5f32, -2.25f32, f32::NAN);
    // 4 + 8 + 12 + 1 + 8 + 8 = 41 bytes -> 3 records
    event!(EV, "probe_call", obj: u32 = obj, key: u64 = key, x: f32 = x, y: f32 = y, z: f32 = z, ret: u8 = ret,
           caller: Addr = ra, frame: u64 = frame);
    assert!(m.meta().contains("schema.5120=probe_call|obj:u32,key:u64,x:f32,y:f32,z:f32,ret:u8,caller:addr,frame:u64\n"), "{}", m.meta());
    ringtrace::frame_mark(1);
    let mut v = Vec::new();
    assert_eq!(drain(&m, 0, &mut v, u64::MAX, false), 4);
    let recs: Vec<_> = v.chunks_exact(REC).map(decode).collect();
    assert_eq!((recs[0].1, recs[0].3), (EV, 1));
    assert_eq!((recs[1].1, recs[1].3), (id::CONT, 1));
    assert_eq!((recs[2].1, recs[2].3), (id::CONT, 2));
    assert_eq!(recs[3].1, id::FRAME);
    let mut bytes = Vec::new();
    for r in &recs[..3] {
        bytes.extend_from_slice(&r.4.to_le_bytes());
        bytes.extend_from_slice(&r.5.to_le_bytes());
    }
    let mut want = Vec::new();
    want.extend_from_slice(&obj.to_le_bytes());
    want.extend_from_slice(&key.to_le_bytes());
    for f in [x, y, z] {
        want.extend_from_slice(&f.to_le_bytes());
    }
    want.push(ret);
    want.extend_from_slice(&ra.to_le_bytes());
    want.extend_from_slice(&frame.to_le_bytes());
    assert_eq!(&bytes[..41], &want[..]);
    assert!(bytes[41..].iter().all(|&b| b == 0));
    // the schema is written once per call site
    assert_eq!(m.meta().matches("schema.5120=").count(), 1);

    // all or none: 256 slots, 3 records per event -> 85 fit, the 86th drops whole (3 drops)
    v.clear();
    for i in 0..86u32 {
        event!(EV + 1, "small3", a: u64 = i, b: u64 = i, c: u64 = i, d: u64 = i, e: u32 = i);
    }
    ringtrace::frame_mark(2);
    assert_eq!(ringtrace::drops_total(), 3); // the 86th event: 3 records, none written
    assert_eq!(drain(&m, 0, &mut v, u64::MAX, false), 256); // 255 + the frame mark in the last free slot
    let ids: Vec<u32> = v.chunks_exact(REC).map(|r| decode(r).1).collect();
    assert_eq!(ids.iter().filter(|&&i| i == EV + 1).count(), 85);
    assert!(ids[..255].chunks(3).all(|c| c == [EV + 1, id::CONT, id::CONT]));
    assert_eq!(ids[255], id::FRAME);
    ringtrace::shutdown();
    ringtrace::unlink(&name);
}
