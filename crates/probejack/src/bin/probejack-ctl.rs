//! probejack-ctl: attach to a running program's control block and read or change its level, no relink.
//!   probejack-ctl NAME status
//!   probejack-ctl NAME set all|off|events,frames,digests,counters,hazards
use probejack::{parse_level, Ctl, CtlWord};

fn main() {
    let a: Vec<String> = std::env::args().skip(1).collect();
    if a.first().is_some_and(|x| x == "--version") {
        println!("probejack-ctl {}", env!("CARGO_PKG_VERSION"));
        return;
    }
    if a.first().is_some_and(|x| x == "-h" || x == "--help") {
        println!("usage: probejack-ctl NAME status | NAME set all|off|events,frames,digests,counters,hazards");
        return;
    }
    if a.len() < 2 || !matches!(a[1].as_str(), "status" | "set") || (a[1] == "set" && a.len() != 3) {
        eprintln!("usage: probejack-ctl NAME status | NAME set all|off|events,frames,digests,counters,hazards");
        std::process::exit(2);
    }
    let c = match Ctl::open(&a[0], false) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("probejack-ctl: cannot attach to {}: {e}", a[0]);
            std::process::exit(3);
        }
    };
    if a[1] == "set" {
        let want = parse_level(&a[2]);
        if !c.request(want, 3000) {
            eprintln!("probejack-ctl: no answer in 3 s (program stopped, or exited)");
            std::process::exit(1);
        }
    }
    println!("pid={} level={} heartbeat={}", c.get(CtlWord::Pid), c.get(CtlWord::Level), c.get(CtlWord::Heartbeat));
}
