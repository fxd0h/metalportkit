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

#[test]
fn typed_events_collect_and_query() {
    let dir = std::path::PathBuf::from(env!("CARGO_TARGET_TMPDIR"));
    let out = dir.join(format!("e2e-typed-{}.rtr.zst", std::process::id()));
    let shm = format!("rt-e2e-t-{}", std::process::id());
    let collect = Command::new(env!("CARGO_BIN_EXE_ringtrace-collect"))
        .args(["--shm", &shm, "--out", out.to_str().unwrap(), "--wait-secs", "20"])
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let demo = Command::new(env!("CARGO_BIN_EXE_ringtrace-bench")).args(["demo-typed", "--shm", &shm, "--events", "1200"]).output().unwrap();
    assert!(demo.status.success());
    let demo_out = String::from_utf8_lossy(&demo.stdout).to_string();
    assert!(collect.wait_with_output().unwrap().status.success());
    assert!(demo_out.contains("drops=0"), "{demo_out}");
    let query = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tools/ringtrace/ringtrace-query.py");
    if !(have("zstd", &["-V"]) && have("python3", &["-c", "import numpy"])) {
        eprintln!("query check skipped (needs zstd and python3 with numpy)");
        return;
    }
    let q = |args: &[&str]| -> String {
        let o = Command::new("python3").arg("-I").arg(query).arg(out.to_str().unwrap()).args(args).output().unwrap();
        assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
        String::from_utf8_lossy(&o.stdout).to_string()
    };
    let d = q(&["--describe"]);
    assert!(d.contains("name=demo_call events=1200 incomplete=0 fields=obj:u32,x:f32,y:f32,z:f32,ret:u8,caller:addr,frame:u64"), "{d}");
    // the expected answer, computed from the demo's formulas
    let mut want = std::collections::BTreeMap::new();
    for i in 0..1200u64 {
        let (x, y, z) = (i % 10, i % 7, i % 5);
        if i % 3 != 0 && (2..=6).contains(&x) && y <= 3 && (1..=4).contains(&z) {
            *want.entry(0x1000 + (i % 4) * 0x10).or_insert(0u64) += 1;
        }
    }
    let g = q(&["-e", "demo_call", "-w", "ret==0", "--box", "2,0,1:6,3,4", "--group", "caller", "--csv"]);
    let mut got = std::collections::BTreeMap::new();
    for line in g.lines().skip(1) {
        let (c, n) = line.split_once(',').unwrap();
        got.insert(u64::from_str_radix(c.trim_start_matches("0x"), 16).unwrap(), n.parse::<u64>().unwrap());
    }
    assert_eq!(got, want, "{g}");
    // the implicit frame column agrees with the frame field (marks every 100 events)
    let rows = q(&["-e", "demo_call", "--fields", "frame,_frame", "--csv"]);
    assert!(rows.lines().skip(1).all(|l| { let (a, b) = l.split_once(',').unwrap(); a == b }), "{rows}");
}
