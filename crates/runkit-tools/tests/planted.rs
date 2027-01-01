//! The recorder beside loads of a known size: does it see them, does it name them, and what does it leave behind when it is
//! stopped, killed or run where an interface of the system is missing.

#[allow(dead_code)]
#[path = "../examples/load.rs"]
mod load;

use std::path::PathBuf;
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::Mutex;
use std::time::{Duration, Instant};

const BIN: &str = env!("CARGO_BIN_EXE_runkit-machine-bin");
/// One load at a time: each test measures shares of this machine.
static ALONE: Mutex<()> = Mutex::new(());

fn alone() -> std::sync::MutexGuard<'static, ()> {
    ALONE.lock().unwrap_or_else(|e| e.into_inner())
}

fn file(name: &str) -> PathBuf {
    let d = std::env::var_os("MPK_TEST_DIR").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../target/mpk-test"));
    std::fs::create_dir_all(&d).unwrap();
    let f = d.join(format!("machine-{}-{name}", std::process::id()));
    let _ = std::fs::remove_file(&f);
    f
}

fn run(args: &[&str]) -> Output {
    Command::new(BIN).args(args).output().unwrap()
}

fn text(o: &[u8]) -> String {
    String::from_utf8_lossy(o).into_owned()
}

/// The object of the list `key` that holds this pid, as text.
fn user(json: &str, key: &str, pid: u32) -> Option<String> {
    let at = json.find(&format!("\"{key}\":["))?;
    let list = &json[at..];
    let list = &list[..list.find(']')?];
    list.split('{').find(|o| o.contains(&format!("\"pid\":{pid},"))).map(|s| s.to_string())
}

fn number(obj: &str, key: &str) -> f64 {
    let s = obj.split(&format!("\"{key}\":")).nth(1).unwrap_or_else(|| panic!("no {key} in {obj}"));
    s[..s.find([',', '}']).unwrap()].parse().unwrap()
}

/// `f` while `n` threads of this process do `work` until told to stop.
fn during<T>(n: usize, work: impl Fn(&AtomicBool) + Sync, f: impl FnOnce() -> T) -> T {
    let stop = AtomicBool::new(false);
    std::thread::scope(|s| {
        for _ in 0..n {
            s.spawn(|| work(&stop));
        }
        std::thread::sleep(Duration::from_millis(200));
        let r = f();
        stop.store(true, Relaxed);
        r
    })
}

fn spin_until(stop: &AtomicBool) {
    while !stop.load(Relaxed) {
        load::spin(1 << 16);
    }
}

#[test]
fn a_load_on_the_cpu_is_seen_and_named() {
    let _a = alone();
    let o = during(2, spin_until, || run(&["sample", "--window", "1.5", "--json"]));
    let j = text(&o.stdout);
    let u = user(&j, "cpu_users", std::process::id()).unwrap_or_else(|| panic!("this process is not among the users: {j}"));
    let pct = number(&u, "cpu_pct");
    assert!((60.0..=230.0).contains(&pct), "two busy threads, seen as {pct} %");
    assert!(u.contains("\"name\":\"planted"), "{u}");
}

#[test]
fn a_load_on_a_disk_is_seen_and_named() {
    let _a = alone();
    let f = file("disk-load");
    let o = during(1, |_| load::write_disk(&f, Instant::now() + Duration::from_millis(2500)), || run(&["sample", "--window", "1.5", "--json"]));
    std::fs::remove_file(&f).unwrap();
    let j = text(&o.stdout);
    let u = user(&j, "cpu_users", std::process::id()).unwrap_or_else(|| panic!("this process is not among the users: {j}"));
    let w = number(&u, "write_mbs");
    assert!((10.0..=130.0).contains(&w), "64 MB/s were written, seen as {w}");
}

#[cfg(target_os = "macos")]
#[test]
fn a_metal_load_is_seen_and_named() {
    let _a = alone();
    let Some(g) = load::gpu::Gpu::new() else {
        let _ = std::io::Write::write_all(&mut std::io::stderr(), b"SKIPPED planted::a_metal_load_is_seen_and_named: no Metal 4 device\n");
        return;
    };
    // in this thread: Metal objects stay where they were made
    let sample = std::thread::spawn(|| {
        std::thread::sleep(Duration::from_millis(200));
        run(&["sample", "--window", "1.5", "--json"])
    });
    let (mut ms, t) = (0.0, Instant::now());
    while !sample.is_finished() {
        ms += g.batch();
    }
    let truth = ms / t.elapsed().as_secs_f64() / 10.0;
    let j = text(&sample.join().unwrap().stdout);
    let u = user(&j, "gpu_users", std::process::id()).unwrap_or_else(|| panic!("this process is not among the users: {j}"));
    let pct = number(&u, "gpu_pct");
    // the time from start to end of a batch also holds what another program did on the GPU meanwhile, so it is an upper bound
    assert!(pct < truth + 15.0 && pct > truth * 0.3, "the GPU says at most {truth:.0} %, the recorder {pct} %");
}

#[test]
fn a_command_is_recorded_and_its_exit_code_comes_back() {
    let _a = alone();
    let f = file("command.tsv");
    let p = f.to_str().unwrap();
    let o = run(&["record", "--out", p, "--every", "0.5", "--period", "procs=0.5", "--", "/bin/sh", "-c", "i=0; while [ $i -lt 400000 ]; do i=$((i+1)); done; sleep 1; exit 7"]);
    assert_eq!(o.status.code(), Some(7), "{}", text(&o.stderr));
    let t = std::fs::read_to_string(&f).unwrap();
    assert!(t.starts_with("# runkit.machine 1\n"));
    let end = t.lines().last().unwrap();
    assert!(end.starts_with("e\t") && end.contains("reason=the process ended"), "{end}");
    assert!(end.contains("\tour_allocations=0\t"), "the loop must allocate nothing: {end}");
    let r = text(&run(&["report", p, "--json"]).stdout);
    assert!(r.contains("\"format\":\"runkit.machine-report\"") && r.contains("\"role\":\"run\"") && !r.contains("\"name\":\"\",\"owner\":\"\",\"role\":\"run\""), "{r}");
    // a stretch before the recording has no sample, and that is not a success
    assert_eq!(run(&["report", p, "--from", "0", "--to", "10"]).status.code(), Some(1));
    // a second recording does not write over the first
    assert_eq!(run(&["record", "--out", p, "--for", "1"]).status.code(), Some(4));
    assert_eq!(std::fs::read_to_string(&f).unwrap(), t);
}

/// The load of the test below, in a process of its own: a compiled loop, so that its instructions grow with its rounds.
/// `MPK_LOAD="rounds=N"` or `"ms=N"`; it says what the system counted for it, then a frame for each thousand of N.
#[cfg(target_os = "macos")]
#[test]
fn the_load_of_the_instruction_test() {
    let Ok(ask) = std::env::var("MPK_LOAD") else { return };
    let (kind, n) = ask.split_once('=').unwrap();
    let n: u64 = n.parse().unwrap();
    if kind == "ms" {
        let end = Instant::now() + Duration::from_millis(n);
        while Instant::now() < end {
            load::spin(1 << 16);
        }
    } else {
        load::spin(n);
    }
    let mut r: libc::rusage_info_v4 = unsafe { std::mem::zeroed() };
    unsafe { libc::proc_pid_rusage(std::process::id() as i32, libc::RUSAGE_INFO_V4, &mut r as *mut _ as *mut libc::rusage_info_t) };
    println!("\nown {}\nframe {}", r.ri_instructions, n / 1000);
}

/// Instructions are a count of the work: the recorder's count is the one the program reads for itself, also when the program
/// ends soon after a sample, and twice the work gives twice the count.
#[cfg(target_os = "macos")]
#[test]
fn instructions_of_the_run_are_counted_whole() {
    let _a = alone();
    let me = std::env::current_exe().unwrap();
    let count = |ask: &str, every: &str| {
        let f = file(&format!("instructions-{ask}.tsv"));
        let log = file(&format!("instructions-{ask}.log"));
        let o = Command::new(BIN)
            .args(["record", "--out", f.to_str().unwrap(), "--every", every, "--period", &format!("threads={every}"), "--"])
            .arg(&me)
            .args(["--exact", "the_load_of_the_instruction_test", "--nocapture"])
            .env("MPK_LOAD", ask)
            .output()
            .unwrap();
        std::fs::write(&log, &o.stdout).unwrap();
        let end = std::fs::read_to_string(&f).unwrap();
        assert!(end.contains("\tour_allocations=0\t"), "{}", end.lines().last().unwrap());
        let own = text(&o.stdout).lines().find_map(|l| l.strip_prefix("own ")).unwrap_or_else(|| panic!("the load said nothing: {}", text(&o.stdout))).parse::<f64>().unwrap();
        (own, text(&run(&["report", f.to_str().unwrap(), "--json", "--frames-log", log.to_str().unwrap(), "--frames-re", "^frame ([0-9]+)"]).stdout))
    };
    let of = |j: &str, part: &str| number(&j[j.find(&format!("\"{part}\":{{")).unwrap_or_else(|| panic!("no {part}: {j}"))..], "instructions");
    // 1.1 s of work sampled each second: it ends 0.1 s after a sample, and that tenth is a part of the count
    let (own, tail) = count("ms=1100", "1");
    if tail.contains("\"run\":null") {
        assert!(tail.contains("the system counts no instructions here"), "{tail}");
        return; // a virtual machine: said, and not 0
    }
    // the program reads its own count a little before its end
    assert!((0.98..=1.03).contains(&(of(&tail, "run") / own)), "counted {} of {own}", of(&tail, "run"));
    let ((own1, one), (own2, two)) = (count("rounds=300000000", "0.5"), count("rounds=600000000", "0.5"));
    let (a, b) = (of(&one, "run"), of(&two, "run"));
    for (counted, own) in [(a, own1), (b, own2)] {
        assert!((0.98..=1.03).contains(&(counted / own)), "counted {counted} of {own}");
    }
    assert!((1.9..=2.05).contains(&(b / a)), "{a} and {b}");
    let (fa, fb) = (of(&one, "per_frame"), of(&two, "per_frame"));
    assert!((fa / (a / 300000.0) - 1.0).abs() < 0.01 && (fb / fa - 1.0).abs() < 0.1, "{fa} and {fb}");
    assert!(two.contains("\"threads\":[{\"tid\":"), "{two}");
}

/// Energy is billed to the program that runs: twice the work about twice the joules, and a program that sleeps next to none.
#[cfg(target_os = "macos")]
#[test]
fn energy_of_the_run_follows_the_work() {
    let _a = alone();
    let load = file("energy-script");
    std::fs::write(&load, "i=0; while [ $i -lt $1 ]; do i=$((i+1)); done; sleep $2\n").unwrap();
    let joules = |n: &str, rest: &str| {
        let f = file(&format!("energy-{n}-{rest}.tsv"));
        let o = run(&["record", "--out", f.to_str().unwrap(), "--every", "0.5", "--period", "threads=0.5", "--", "/bin/bash", load.to_str().unwrap(), n, rest]);
        assert!(o.status.success(), "{}", text(&o.stderr));
        let j = text(&run(&["report", f.to_str().unwrap(), "--json"]).stdout);
        let at = j.find("\"run\":{")?;
        let of = &j[at..at + j[at..].find('}').unwrap() + 1];
        (!of.contains("\"joules\":null")).then(|| (number(of, "joules"), number(of, "fast_joules"), number(of, "instructions")))
    };
    // a virtual machine bills nothing: the report says null, and not 0
    let Some(one) = joules("1000000", "0") else { return };
    let (two, idle) = (joules("2000000", "0").unwrap(), joules("1", "1").unwrap());
    // what one instruction costs depends on the clock and the kind of core, which a test does not fix; and the shell spends a few
    // per cent more on each turn of a loop whose numbers have a digit more (2.09 times measured)
    let (work, energy) = (two.2 / one.2, two.0 / one.0);
    assert!((1.8..=2.3).contains(&work) && (1.3..=3.0).contains(&energy), "{work} times the instructions, {energy} times the joules");
    assert!(idle.0 < one.0 * 0.1, "asleep {} J, busy {} J", idle.0, one.0);
    assert!(one.1 <= one.0 * 1.001 && one.0 > 0.0);
}

fn start(f: &std::path::Path, more: &[&str]) -> std::process::Child {
    let c = Command::new(BIN).args(["record", "--out", f.to_str().unwrap(), "--every", "0.2"]).args(more).stderr(Stdio::null()).spawn().unwrap();
    let t = Instant::now();
    while !std::fs::read_to_string(f).is_ok_and(|x| x.contains("\nf\t")) {
        assert!(t.elapsed() < Duration::from_secs(20), "the recorder did not start");
        std::thread::sleep(Duration::from_millis(20));
    }
    c
}

#[test]
fn a_signal_and_the_end_of_a_process_close_the_file() {
    let _a = alone();
    let f = file("signal.tsv");
    let mut c = start(&f, &[]);
    std::thread::sleep(Duration::from_millis(900));
    unsafe { libc::kill(c.id() as i32, libc::SIGTERM) };
    assert_eq!(c.wait().unwrap().code(), Some(0));
    let t = std::fs::read_to_string(&f).unwrap();
    assert!(t.contains("\treason=a signal\t") && t.lines().filter(|l| l.starts_with("s\t")).count() >= 3, "{t}");

    let f = file("pid.tsv");
    let mut other = Command::new("/bin/sleep").arg("1").spawn().unwrap();
    let pid = other.id().to_string();
    let mut c = start(&f, &["--pid", &pid]);
    other.wait().unwrap();
    assert_eq!(c.wait().unwrap().code(), Some(0));
    assert!(std::fs::read_to_string(&f).unwrap().contains("\treason=the process ended\t"));
}

#[test]
fn a_killed_recorder_leaves_a_file_that_says_so() {
    let _a = alone();
    let f = file("killed.tsv");
    let mut c = start(&f, &[]);
    c.kill().unwrap();
    c.wait().unwrap();
    // it had written its head only: the samples were still in memory
    let o = run(&["report", f.to_str().unwrap()]);
    assert_eq!(o.status.code(), Some(3), "{}", text(&o.stderr));
    // one that ran longer has samples and no end
    let t = std::fs::read_to_string(&f).unwrap();
    let n = t.lines().filter(|l| l.starts_with("f\t")).count();
    let up: u64 = t.lines().find_map(|l| l.strip_prefix("m\tstart_up_ms\t")).unwrap().parse().unwrap();
    std::fs::write(&f, format!("{t}s\t{}\t{}\t0{}\ns\t{}", up + 200, 1_800_000_000_000u64, "\t".repeat(n), up + 400)).unwrap();
    let o = run(&["report", f.to_str().unwrap()]);
    assert!(o.status.success() && text(&o.stdout).contains("the recording has no end"), "{}", text(&o.stdout));
}

#[test]
fn a_file_that_is_no_recording_is_refused() {
    let f = file("other.txt");
    std::fs::write(&f, "# runkit.machine 9\n").unwrap();
    assert_eq!(run(&["report", f.to_str().unwrap()]).status.code(), Some(3));
    assert_eq!(run(&["report", "/nowhere/x"]).status.code(), Some(3));
    let f = file("never.tsv");
    let y = f.to_str().unwrap();
    for bad in [&["record"][..], &["record", "--every", "x", "--out", y], &["nothing"], &["sample", "--bad"], &["record", "--out", y, "--period", "moon=3"]] {
        assert_eq!(run(bad).status.code(), Some(2), "{bad:?}");
    }
    assert_eq!(run(&["record", "--out", y, "--", "/no/such/command"]).status.code(), Some(125));
    assert!(!f.exists(), "a recording that never began leaves no file");
}

/// Without an interface its values are not available, with the reason, and never 0; the rest goes on.
#[cfg(target_os = "macos")]
#[test]
fn a_missing_interface_is_a_reason_and_never_a_zero() {
    let _a = alone();
    let o = Command::new(BIN).args(["sample", "--window", "0.3", "--json"]).env("MPK_RUNKIT_TEST_ABSENT", "ioreport,smc,coalition,gpu").output().unwrap();
    let j = text(&o.stdout);
    assert!(o.status.success(), "{}", text(&o.stderr));
    let (values, none) = j.split_once("\"not_available\"").unwrap();
    for (key, why) in [("power.cpu_w", "libIOReport"), ("power.gpu_w", "libIOReport"), ("gpu.mhz", "libIOReport"), ("fan.rpm", "AppleSMC"), ("power.system_w", "AppleSMC"), ("gpu.device_pct", "no GPU"), ("gpu.procs", "no GPU")] {
        assert!(!values.contains(&format!("\"{key}\":")), "{key} has a value: {values}");
        let at = none.split(&format!("\"{key}\":")).nth(1).unwrap_or_else(|| panic!("{key} has no reason: {none}"));
        assert!(at[..at.find("\",").unwrap_or(at.len())].contains(why), "{key}: {at}");
    }
    assert!(values.contains("\"cpu.busy_pct\":") && values.contains("\"mem.free_mb\":"), "{values}");
}
