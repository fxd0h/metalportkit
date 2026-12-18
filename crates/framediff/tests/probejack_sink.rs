//! The framediff sink writes the run a probejack program's call sites describe.
#![cfg(feature = "probejack")]
use probejack::{pj_gpu_time, pj_pass_begin, pj_pass_end, pj_target};

#[test]
fn probejack_calls_become_a_framediff_run() {
    let base = std::env::var_os("MPK_TEST_DIR").map(std::path::PathBuf::from).unwrap_or_else(|| std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../target/mpk-test"));
    let dir = base.join(format!("fd-sink-{}", std::process::id()));
    framediff::probejack_sink::install_to(dir.to_str().unwrap(), "2-3", "test").unwrap();
    let px: Vec<u8> = (0..64u8).collect();
    for f in 1..=4u64 {
        probejack::frame_begin(f);
        pj_pass_begin!("gbuffer");
        pj_target!("albedo", "rgba8", 4, 4, 16, &px[..]);
        pj_pass_end!("gbuffer");
        pj_gpu_time!("gbuffer", 1_500_000);
        probejack::frame_end(f);
    }
    probejack::shutdown();
    let head = std::fs::read_to_string(dir.join("framediff.json")).unwrap();
    assert!(head.contains("\"frames\":2"), "{head}");
    assert!(dir.join("frames/000001.json").exists() == false && dir.join("frames/000002.json").exists() && dir.join("frames/000003.json").exists());
    let f2 = std::fs::read_to_string(dir.join("frames/000002.json")).unwrap();
    assert!(f2.contains("\"name\":\"gbuffer\"") && f2.contains("\"gpu_ms\":1.5") && f2.contains("\"name\":\"albedo\""), "{f2}");
    let want = framediff::digest(&px).hex();
    assert!(f2.contains(&format!("\"digest\":\"{want}\"")), "{f2}");
}
