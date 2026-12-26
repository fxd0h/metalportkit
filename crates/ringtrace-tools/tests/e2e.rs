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

/// An object whose creator is `pid`: what a helper that shares the producer's environment leaves behind.
fn stale_object(shm: &str, pid: u32) {
    let map = ringtrace::create(shm, 16).unwrap();
    // SAFETY: the test owns the object; a plain header field, no producer yet.
    unsafe { (*(map.base as *mut ringtrace::Header)).pid = pid };
    map.unmap();
}

#[test]
fn a_helper_that_made_the_object_and_left_does_not_end_the_collection() {
    let dir = std::path::PathBuf::from(env!("CARGO_TARGET_TMPDIR"));
    let out = dir.join(format!("e2e-stale-{}.rtr.zst", std::process::id()));
    let shm = format!("rt-e2e-s-{}", std::process::id());
    let mut helper = Command::new("sleep").arg("30").spawn().unwrap();
    stale_object(&shm, helper.id());
    let collect = Command::new(env!("CARGO_BIN_EXE_ringtrace-collect"))
        .args(["--shm", &shm, "--out", out.to_str().unwrap(), "--wait-secs", "20", "--stale-secs", "20"])
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    std::thread::sleep(std::time::Duration::from_millis(500)); // the collector has seen the helper alive
    helper.kill().unwrap();
    helper.wait().unwrap();
    std::thread::sleep(std::time::Duration::from_millis(500)); // and now gone, with nothing produced
    let demo = Command::new(env!("CARGO_BIN_EXE_ringtrace-bench"))
        .args(["demo", "--shm", &shm, "--frames", "10", "--per-frame", "100", "--threads", "1"])
        .output()
        .unwrap();
    assert!(demo.status.success());
    let collected = collect.wait_with_output().unwrap();
    assert!(collected.status.success());
    let line = String::from_utf8_lossy(&collected.stdout).to_string();
    assert!(line.contains("events=1010 "), "collector: {line}");
}

#[test]
fn the_collector_gives_up_on_a_dead_creator_and_answers_a_signal() {
    let dir = std::path::PathBuf::from(env!("CARGO_TARGET_TMPDIR"));
    let out = dir.join(format!("e2e-gone-{}.rtr.zst", std::process::id()));
    let shm = format!("rt-e2e-g-{}", std::process::id());
    let start = |shm: &str, extra: &[&str]| {
        Command::new(env!("CARGO_BIN_EXE_ringtrace-collect"))
            .args(["--shm", shm, "--out", out.to_str().unwrap(), "--wait-secs", "60"])
            .args(extra)
            .stdout(Stdio::piped())
            .spawn()
            .unwrap()
    };
    let mut helper = Command::new("sleep").arg("30").spawn().unwrap();
    stale_object(&shm, helper.id());
    let began = std::time::Instant::now();
    let collect = start(&shm, &["--stale-secs", "1"]);
    std::thread::sleep(std::time::Duration::from_millis(500));
    helper.kill().unwrap();
    helper.wait().unwrap();
    assert!(collect.wait_with_output().unwrap().status.success());
    assert!(began.elapsed().as_secs() < 20);
    ringtrace::unlink(&shm);
    // no object at all: SIGTERM ends the wait
    let mut waiting = start(&format!("{shm}-none"), &[]);
    std::thread::sleep(std::time::Duration::from_millis(500));
    let began = std::time::Instant::now();
    assert!(Command::new("kill").args(["-TERM", &waiting.id().to_string()]).status().unwrap().success());
    assert_eq!(waiting.wait().unwrap().code(), Some(130));
    assert!(began.elapsed().as_secs() < 10);
}

/// A start-up helper with the same environment opens the ring first, writes a little and ends; the program meant comes after it.
/// With --next-secs both are in the file; without it only the helper is (the fault this option mends).
#[test]
fn the_next_producer_is_recorded_too() {
    let dir = std::path::PathBuf::from(env!("CARGO_TARGET_TMPDIR"));
    let field = |s: &str, k: &str| -> u64 { s.split_whitespace().find_map(|w| w.strip_prefix(&format!("{k}="))).unwrap().parse().unwrap() };
    for (name, next) in [("next", "3"), ("only", "0")] {
        let out = dir.join(format!("e2e-{name}-{}.rtr.zst", std::process::id()));
        let shm = format!("rt-e2e-{name}-{}", std::process::id());
        let collect = Command::new(env!("CARGO_BIN_EXE_ringtrace-collect"))
            .args(["--shm", &shm, "--out", out.to_str().unwrap(), "--wait-secs", "20", "--layout", "cols", "--next-secs", next])
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        for frames in ["1", "30"] {
            let demo = Command::new(env!("CARGO_BIN_EXE_ringtrace-bench"))
                .args(["demo", "--shm", &shm, "--frames", frames, "--per-frame", "100", "--threads", "1"])
                .output()
                .unwrap();
            assert!(demo.status.success());
            assert!(String::from_utf8_lossy(&demo.stdout).contains("drops=0"));
            std::thread::sleep(std::time::Duration::from_millis(300));
        }
        let line = String::from_utf8_lossy(&collect.wait_with_output().unwrap().stdout).to_string();
        let want = if next == "3" { 101 + 30 * 101 } else { 101 };
        assert_eq!(field(&line, "events"), want, "{name}: {line}");
        let reader = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tools/ringtrace/ringtrace-read.py");
        if have("zstd", &["-V"]) && have("python3", &["-c", "import numpy"]) {
            let stats = Command::new("python3").args(["-I", reader, out.to_str().unwrap(), "--stats"]).output().unwrap();
            let s = String::from_utf8_lossy(&stats.stdout).to_string();
            assert!(s.contains(&format!("records={want}")), "{name}: {s}");
        }
    }
}
