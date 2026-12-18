//! End to end: collector in one process, a demo producer in another, then the Python reader (skipped when
//! python3 + numpy or zstd are missing).
use std::process::{Command, Stdio};

fn have(cmd: &str, args: &[&str]) -> bool {
    Command::new(cmd).args(args).stdout(Stdio::null()).stderr(Stdio::null()).status().map(|s| s.success()).unwrap_or(false)
}

#[test]
fn collector_and_reader_agree_with_the_producer() {
    let dir = std::path::PathBuf::from(env!("CARGO_TARGET_TMPDIR"));
    let out = dir.join(format!("e2e-{}.rtr.zst", std::process::id()));
    let shm = format!("rt-e2e-{}", std::process::id());
    let collect = Command::new(env!("CARGO_BIN_EXE_ringtrace-collect"))
        .args(["--shm", &shm, "--out", out.to_str().unwrap(), "--wait-secs", "20", "--layout", "cols"])
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let demo = Command::new(env!("CARGO_BIN_EXE_ringtrace-bench"))
        .args(["demo", "--shm", &shm, "--frames", "40", "--per-frame", "1000", "--threads", "2"])
        .output()
        .unwrap();
    assert!(demo.status.success());
    let demo_out = String::from_utf8_lossy(&demo.stdout).to_string();
    let collected = collect.wait_with_output().unwrap();
    assert!(collected.status.success());
    let line = String::from_utf8_lossy(&collected.stdout).to_string();
    let field = |s: &str, k: &str| -> u64 { s.split_whitespace().find_map(|w| w.strip_prefix(&format!("{k}="))).unwrap().parse().unwrap() };
    let emitted = field(&demo_out, "emitted");
    let drops = field(&demo_out, "drops");
    assert_eq!(emitted, 2 * 40 * 1001);
    assert_eq!(field(&line, "events") + field(&line, "drops"), emitted, "collector: {line} / producer: {demo_out}");
    assert_eq!(field(&line, "drops"), drops);

    let reader = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tools/ringtrace/ringtrace-read.py");
    if have("zstd", &["-V"]) && have("python3", &["-c", "import numpy"]) {
        let stats = Command::new("python3").args(["-I", reader, out.to_str().unwrap(), "--stats", "--frames"]).output().unwrap();
        assert!(stats.status.success(), "{}", String::from_utf8_lossy(&stats.stderr));
        let s = String::from_utf8_lossy(&stats.stdout).to_string();
        assert!(s.contains(&format!("records={}", emitted - drops)), "{s}");
        assert!(s.contains("name=DEMO_EVENT"), "{s}");
        if drops == 0 {
            assert!(s.contains("frame=39 events=1000"), "{s}");
            assert!(s.contains("id=2 name=FRAME records=80"), "{s}");
        }
    } else {
        eprintln!("reader check skipped (needs zstd and python3 with numpy)");
    }
}
