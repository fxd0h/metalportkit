use ringctl::*;
use std::io::{Seek, SeekFrom, Write};
use std::path::PathBuf;
use std::time::Duration;

const T: Duration = Duration::from_millis(300);

fn dir(name: &str) -> PathBuf {
    let d = PathBuf::from(env!("CARGO_TARGET_TMPDIR")).join(format!("{name}-{}", std::process::id()));
    std::fs::create_dir_all(&d).unwrap();
    d.join("ctl.ring")
}

fn table() -> Vec<Key> {
    vec![Key::new("fog", Kind::Int(0, 3), "fog"), Key::new("weather", Kind::Choice(vec!["clear", "rain"]), "sky"), Key::new("shot", Kind::Verb("shot NAME"), "picture")]
}

/// Takes what waits, as a program's frame border would.
fn serve(s: &Server, frame: u64) -> usize {
    let batch = s.frame(frame);
    let n = batch.len();
    for (seq, r) in batch {
        s.answer(seq, frame, r.map(|r| (frame + 1, vec![("did".to_owned(), json_str(&format!("{r:?}")))])));
    }
    n
}

#[test]
fn taken_refused_and_two_senders() {
    let p = dir("two");
    let s = Server::create(&p, table()).unwrap();
    let (a, b) = (Client::open(&p).unwrap(), Client::open(&p).unwrap());
    assert!(!s.pending() && a.table().contains("fog\tint\t0..3\t"));
    let seqs: Vec<u64> = ["set fog=1 weather=rain", "set fog=9", "shot a.png", "shot ../x", "set nope=1", "rm -rf", "get all", ""].iter().enumerate().map(|(i, c)| if i % 2 == 0 { a.post(c) } else { b.post(c) }.unwrap()).collect();
    assert_eq!(serve(&s, 10), 8);
    let got: Vec<Outcome> = seqs.iter().map(|&q| a.wait(q, T)).collect();
    let codes: Vec<u8> = got.iter().map(Outcome::code).collect();
    assert_eq!(codes, [0, 1, 0, 1, 1, 1, 0, 1], "{got:?}");
    assert!(got[0].line().contains("\"acts_from\":11") && got[1].line().contains("wants int 0..3") && got[3].line().contains("path"));
}

#[test]
fn many_threads_lose_nothing() {
    let p = dir("many");
    let s = Server::create(&p, table()).unwrap();
    std::thread::scope(|t| {
        let senders: Vec<_> = (0..4).map(|_| t.spawn(|| (0..20).filter(|_| Client::open(&p).unwrap().send("set fog=2", Duration::from_secs(10)).code() == 0).count())).collect();
        let mut f = 0;
        while !senders.iter().all(|h| h.is_finished()) {
            serve(&s, f);
            f += 1;
            std::thread::sleep(Duration::from_millis(1));
        }
        // 4 threads with one command each in flight never outrun 32 answer cells.
        assert_eq!(senders.into_iter().map(|h| h.join().unwrap()).sum::<usize>(), 80);
    });
}

#[test]
fn full_long_junk_and_hostile_cells() {
    let p = dir("bad");
    let s = Server::create(&p, table()).unwrap();
    let c = Client::open(&p).unwrap();
    assert_eq!(c.post(&"x".repeat(100_000)).unwrap_err().code(), 1);
    for _ in 0..CMD_CELLS {
        c.post("\u{1}junk \u{fffd}").unwrap();
    }
    assert!(c.post("set fog=1").unwrap_err().line().contains("ring full"));
    assert_eq!(serve(&s, 1), 64);
    // A sender that died mid-write: the cell is half there and the tail did not move.
    let q = c.post("set fog=1").unwrap();
    serve(&s, 2);
    let mut f = std::fs::OpenOptions::new().write(true).open(&p).unwrap();
    f.seek(SeekFrom::Start((CMD_AT + ((q + 1) % CMD_CELLS) as usize * CMD_CELL) as u64)).unwrap();
    f.write_all(&[7; 100]).unwrap();
    assert_eq!(serve(&s, 3), 0);
    assert_eq!(c.send("set fog=1", Duration::from_millis(0)).code(), 2, "no border, no answer");
    // A hostile sender: length out of bounds, then a changed text under the old checksum.
    for (at, bytes) in [(8u64, &u32::MAX.to_le_bytes()[..]), (24, &b"set fog=3"[..])] {
        serve(&s, 4);
        let q = c.post("set fog=1").unwrap();
        f.seek(SeekFrom::Start((CMD_AT + (q % CMD_CELLS) as usize * CMD_CELL) as u64 + at)).unwrap();
        f.write_all(bytes).unwrap();
        serve(&s, 5);
        let o = c.wait(q, T);
        assert!(o.code() == 1 && (o.line().contains("bad length") || o.line().contains("checksum")), "{o:?}");
    }
    // A tail from nowhere is not walked.
    f.seek(SeekFrom::Start(128)).unwrap();
    f.write_all(&u64::MAX.to_le_bytes()).unwrap();
    assert_eq!(serve(&s, 6), 0);
}

#[test]
fn a_ring_left_by_a_dead_program_and_one_that_is_open_to_others() {
    use std::os::unix::fs::PermissionsExt;
    let p = dir("dead");
    drop(Server::create(&p, table()).unwrap());
    let c = Client::open(&p).unwrap();
    assert!(c.send("get all", T).line().contains("not running"));
    let s = Server::create(&p, table()).unwrap();
    assert_eq!(std::fs::metadata(&p).unwrap().permissions().mode() & 0o777, 0o600);
    std::fs::set_permissions(&p, std::fs::Permissions::from_mode(0o644)).unwrap();
    assert!(Client::open(&p).is_err());
    drop(s);
    let link = p.with_extension("link");
    let _ = std::fs::remove_file(&link);
    std::os::unix::fs::symlink(&p, &link).unwrap();
    assert!(Server::create(&link, table()).is_err() && Client::open(&link).is_err());
}

/// The cost of an empty ring at a frame border.
#[test]
fn idle_cost() {
    let p = dir("cost");
    let s = Server::create(&p, table()).unwrap();
    let n = 10_000_000u32;
    let t = std::time::Instant::now();
    let mut seen = 0;
    for _ in 0..n {
        seen += u32::from(std::hint::black_box(&s).pending());
    }
    let one = t.elapsed().as_secs_f64() * 1e9 / f64::from(n);
    let t = std::time::Instant::now();
    for f in 0..n {
        std::hint::black_box(&s).frame(u64::from(f));
    }
    println!("pending: {one:.2} ns; frame() with an empty ring: {:.2} ns", t.elapsed().as_secs_f64() * 1e9 / f64::from(n));
    assert_eq!(seen, 0);
}

/// The tool itself: `list` is answered inside a walk as on the command line.
#[test]
fn list_inside_a_walk() {
    let p = dir("walklist");
    let s = Server::create(&p, table()).unwrap();
    let file = p.with_file_name("walk.txt");
    std::fs::write(&file, "list\nwait seconds 0\nlist  # again\n").unwrap();
    let run = |args: &[&str]| std::process::Command::new(env!("CARGO_BIN_EXE_ringctl")).arg("-r").arg(&p).args(args).output().unwrap();
    let out = run(&["walk", file.to_str().unwrap()]);
    let text = String::from_utf8_lossy(&out.stdout);
    assert_eq!(out.status.code(), Some(0), "{text}");
    assert_eq!(text.matches("fog\tint\t0..3\t").count(), 2, "{text}");
    assert!(text.contains("3\tlist\t{\"status\":\"taken\"}"), "{text}");
    // A command nobody has is still refused, and ends the walk.
    std::fs::write(&file, "listing\nlist\n").unwrap();
    let t = std::thread::spawn(move || {
        for f in 1..400 {
            serve(&s, f);
            std::thread::sleep(Duration::from_millis(5));
        }
    });
    let out = run(&["walk", file.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(1), "{}", String::from_utf8_lossy(&out.stdout));
    t.join().unwrap();
}

/// Runs the sender on `list` against a program that answers all, or stops after `answers`.
fn walked(name: &str, list: &str, answers: usize) -> (Option<i32>, String) {
    let p = dir(name);
    let s = Server::create(&p, table()).unwrap();
    let file = p.with_file_name("list.txt");
    std::fs::write(&file, list).unwrap();
    let mut c = std::process::Command::new(env!("CARGO_BIN_EXE_ringctl"))
        .args(["-t", "0.5", "-r"]).arg(&p).arg("walk").arg(&file)
        .stdout(std::process::Stdio::piped()).spawn().unwrap();
    let (mut frame, mut n) = (0, 0);
    while c.try_wait().unwrap().is_none() {
        frame += 1;
        if n < answers {
            n += serve(&s, frame);
        }
        std::thread::sleep(Duration::from_millis(2));
    }
    let out = c.wait_with_output().unwrap();
    (out.status.code(), String::from_utf8(out.stdout).unwrap())
}

#[test]
fn a_walk_counts_its_answers() {
    let list = "set fog=1  # low\n\nwait frames 2\nset fog=2\nset fog=3\n";
    let (code, said) = walked("walk-good", list, 99);
    assert!(code == Some(0) && said.ends_with("walk sent=4 answered=4 of=4\n"), "{code:?} {said}");
    // The program answers no more after its second order.
    let (code, said) = walked("walk-silent", list, 2);
    assert!(code == Some(2) && said.ends_with("walk sent=4 answered=3 of=4\n"), "{code:?} {said}");
    let (code, said) = walked("walk-refused", "set fog=9\nset fog=1\n", 99);
    assert!(code == Some(1) && said.ends_with("walk sent=1 answered=0 of=2\n"), "{code:?} {said}");
    let (code, said) = walked("walk-empty", "# nothing\n", 99);
    assert!(code == Some(1) && said.ends_with("walk sent=0 answered=0 of=0\n"), "{code:?} {said}");
}

#[test]
fn a_ring_under_another_name_is_told() {
    let run = |k: &str| {
        let o = std::process::Command::new(env!("CARGO_BIN_EXE_ringctl")).env_remove("MPK_RINGCTL_RING").env(k, "/nowhere/ctl.ring").arg("list").output().unwrap();
        (o.status.code(), String::from_utf8(o.stderr).unwrap(), String::from_utf8(o.stdout).unwrap())
    };
    let (code, err, _) = run("OLD_CTL_RING");
    assert!(code == Some(1) && err.contains("OLD_CTL_RING is set but not read"), "{code:?} {err}");
    let (code, err, out) = run("MPK_RINGCTL_RING");
    assert!(code == Some(2) && err.is_empty() && !out.is_empty(), "{code:?} {err} {out}");
}
