//! On: a frame with passes, GPU time, digests, counters and an event goes through a ring and decodes back; the
//! identity file carries the binary's SHA-1, switches and cache key.
use probejack::schema::{decode_record, NameAsm, Rec};
use probejack::{kind, pj_counter, pj_record, pj_digest, pj_digest_value, pj_event, pj_gpu_time, pj_pass_begin, pj_pass_end};

#[test]
fn frame_roundtrip_and_identity() {
    let pid = std::process::id();
    let shm = format!("pj-on-{pid}");
    let base = std::env::var_os("MPK_TEST_DIR").map(std::path::PathBuf::from).unwrap_or_else(|| std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../target/mpk-test"));
    let out = base.join(format!("pj-on-{pid}"));
    std::env::set_var("MPK_PROBEJACK_LEVEL", "all");
    std::env::set_var("MPK_PROBEJACK_SHM", &shm);
    std::env::set_var("MPK_PROBEJACK_CAP_LOG2", "10");
    std::env::set_var("MPK_PROBEJACK_OUT", &out);
    std::env::set_var("MPK_PROBEJACK_SWITCH_PREFIX", "PJTEST_");
    std::env::set_var("PJTEST_FAST", "1");
    assert_eq!(probejack::init_from_env(), probejack::level::ALL);
    probejack::set_cache_key("key-42");
    probejack::set_switch("MANUAL", "x\"y");
    probejack::target_info("gbuf", "4x4 rgba8");

    let m = ringtrace::attach(&shm).unwrap();
    let px = [7u8; 64];
    probejack::frame_begin(5);
    pj_pass_begin!("shadow");
    pj_event!(0x1000, 3, 4);
    pj_record!(0x1001, "typed", k: u32 = 9u32, v: f32 = 0.5f32, at: probejack::Addr = 0x40u64);
    pj_counter!("draws", 10);
    pj_counter!("draws", 2);
    pj_pass_end!("shadow");
    pj_gpu_time!("shadow", 1234);
    pj_digest!("gbuf", &px[..]);
    pj_digest_value!("gbuf2", 99);
    probejack::frame_end(5);

    let mut v = Vec::new();
    for i in 0..m.rings() {
        ringtrace::drain(&m, i, &mut v, u64::MAX, false);
    }
    let mut names = NameAsm::default();
    let mut got = Vec::new();
    let mut table = std::collections::HashMap::new();
    let mut typed = Vec::new();
    for r in v.chunks(ringtrace::REC) {
        let (_ts, id, _ring, _w, a, b) = ringtrace::decode(r);
        if id == ringtrace::id::STR {
            if let Some((k, i, t)) = names.push(a, b) {
                table.insert((k, i), t);
            }
        } else if id == 0x1001 {
            typed.push((a, b));
        } else if let Some(x) = decode_record(id, a, b) {
            got.push(x);
        }
    }
    let shadow = *table.iter().find(|(_, t)| t.as_str() == "shadow").unwrap().0;
    assert_eq!(shadow.0, kind::PASS);
    let gbuf = *table.iter().find(|(k, t)| k.0 == kind::TARGET && t.as_str() == "gbuf").unwrap().0;
    assert_eq!(table[&(kind::TARGET_INFO, gbuf.1)], "4x4 rgba8");
    assert_eq!(got[0], Rec::FrameBegin { frame: 5 });
    assert_eq!(got[1], Rec::PassBegin { pass: shadow.1, frame: 5 });
    assert_eq!(got[2], Rec::User { id: 0x1000, a: 3, b: 4 });
    assert_eq!(got[3], Rec::PassEnd { pass: shadow.1, frame: 5 });
    assert_eq!(got[4], Rec::GpuTime { pass: shadow.1, ns: 1234 });
    assert_eq!(got[5], Rec::Digest { target: gbuf.1, frame: 5, digest: mpk_base::digest::lane_a(&px) });
    assert!(matches!(got[6], Rec::Digest { digest: 99, .. }));
    let ctr = got.iter().find_map(|r| if let Rec::Counter { value, .. } = r { Some(*value) } else { None }).unwrap();
    assert_eq!(ctr, 12);
    assert_eq!(*got.last().unwrap(), Rec::FrameEnd { frame: 5 });
    assert_eq!(probejack::counter_value("draws"), 12);
    // pj_record!: one 16-byte event (u32 + f32 + addr), fields packed in order, schema in the meta text
    assert_eq!(typed, vec![(9 | (u64::from(0.5f32.to_bits()) << 32), 0x40)]);
    assert!(m.meta().contains("schema.4097=typed|k:u32,v:f32,at:addr\n"), "{}", m.meta());

    // identity: SHA-1 equals what the system tool says about this very test binary
    probejack::shutdown();
    let text = std::fs::read_to_string(out.join(format!("identity-{pid}.json"))).unwrap();
    let exe = std::env::current_exe().unwrap();
    if let Ok(o) = std::process::Command::new("shasum").args(["-a", "1"]).arg(&exe).output() {
        let want = String::from_utf8_lossy(&o.stdout).split_whitespace().next().unwrap_or("").to_string();
        assert!(!want.is_empty() && text.contains(&format!("\"sha1\":\"{want}\"")), "{text}");
        assert!(text.contains(&format!("\"sha1_8\":\"{}\"", &want[..8])));
    }
    assert!(text.contains("\"format\":\"probejack.identity\",\"version\":1"), "{text}");
    assert!(text.contains("\"cache_key\":\"key-42\""));
    assert!(text.contains("\"PJTEST_FAST\":\"1\"") && text.contains("\"MANUAL\":\"x\\\"y\""), "{text}");
    assert!(text.contains("\"draws\":12") && text.contains("\"ring_drops\":0"), "{text}");
    assert!(m.meta().contains("ident.cache_key=key-42\n"));
    assert!(ringtrace::closed(&m));
    ringtrace::unlink(&shm);
}
