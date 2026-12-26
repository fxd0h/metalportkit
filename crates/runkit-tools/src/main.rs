//! `runkit-machine-bin`: what a machine does while something is measured, read so lightly that the measurement does not
//! notice. See the README of the crate; users call it as `runkit-machine`.

mod cols;
mod common;
#[cfg(target_os = "macos")]
mod ffi_mac;
#[cfg(target_os = "macos")]
mod ioreport;
#[cfg(target_os = "linux")]
#[path = "linux.rs"]
mod os;
#[cfg(target_os = "macos")]
#[path = "mac.rs"]
mod os;
mod frames;
mod procs;
mod record;
mod report;
#[cfg(target_os = "macos")]
mod run;
#[cfg(target_os = "macos")]
mod smc;
mod wait;

use mpk_base::exit;
use std::alloc::{GlobalAlloc, Layout, System};
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};

const HELP: &str = "runkit-machine: what this machine does while something is measured, and which program does it

  runkit-machine sample [--window S] [--json]       one reading over S seconds (default 1; CPU power needs 10)
  runkit-machine record --out FILE [options] [-- COMMAND...]
                                                    read every S seconds into FILE until COMMAND or --pid ends, --for is over,
                                                    or SIGTERM or SIGINT comes; returns the exit code of COMMAND
      --every S      seconds between two samples (default 5, at least 0.1); dear readings have a longer interval of their own
      --period G=S   read group G every S seconds (repeat it); `cost` lists the groups, what each costs and its interval
      --for S        stop after S seconds
      --pid PID      stop when this process ends; it and what it starts count as the run
  runkit-machine report FILE [--from T] [--to T] [--own NAME]... [--all] [--json]
                                                    median, p95 and worst of each value, and who else used GPU, CPU and disks
      T              +SECONDS from the first sample, a UTC time (2026-01-31T10:00:00Z), seconds since 1970, or up:SECONDS
      --own NAME     a program that belongs to the run, by process name (repeat it)
      --frames N     frames the program made in that stretch: instructions, cycles and time for each frame
      --frames-log FILE --frames-re RE   count them in the program's log, for a whole recording of a COMMAND: RE (extended POSIX)
                     with a group is a frame number, and its last value counts; without a group each line that fits is a frame
      --all          the table of every value
  runkit-machine fields [--json]                    every value, where it comes from, and why one is not available
  runkit-machine cost [--n N] [--every S] [--period G=S]... [--pid PID] [--json]
                                                    CPU time of each reading on this machine, now

It reads only, needs no root and starts no process but COMMAND. A value that cannot be read is not available, never 0.
Exit: 0 done; 1 no sample in that window; 2 usage; 3 no such file or not a recording; 4 the file cannot be written.";

/// Counts the allocations of our own code: the loop must do none.
struct Counting;
static ALLOCS: AtomicU64 = AtomicU64::new(0);
unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, l: Layout) -> *mut u8 {
        ALLOCS.fetch_add(1, Relaxed);
        System.alloc(l)
    }
    unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
        System.dealloc(p, l)
    }
    unsafe fn realloc(&self, p: *mut u8, l: Layout, n: usize) -> *mut u8 {
        ALLOCS.fetch_add(1, Relaxed);
        System.realloc(p, l, n)
    }
}
#[global_allocator]
static A: Counting = Counting;

pub fn allocations() -> u64 {
    ALLOCS.load(Relaxed)
}

/// One moment on three clocks: time awake (macOS `mach_absolute_time` in ns, Linux CLOCK_MONOTONIC), time with sleep, UTC.
#[derive(Clone, Copy, Debug, Default)]
pub struct Stamp {
    pub up_ns: u64,
    pub all_ns: u64,
    pub utc_ns: u64,
}

pub fn clock(id: libc::clockid_t) -> u64 {
    let mut t = libc::timespec { tv_sec: 0, tv_nsec: 0 };
    unsafe { libc::clock_gettime(id, &mut t) };
    t.tv_sec as u64 * 1_000_000_000 + t.tv_nsec as u64
}

impl Stamp {
    pub fn now() -> Stamp {
        #[cfg(target_os = "macos")]
        let (up, all) = (libc::CLOCK_UPTIME_RAW, libc::CLOCK_MONOTONIC_RAW);
        #[cfg(target_os = "linux")]
        let (up, all) = (libc::CLOCK_MONOTONIC, libc::CLOCK_BOOTTIME);
        Stamp { up_ns: clock(up), all_ns: clock(all), utc_ns: clock(libc::CLOCK_REALTIME) }
    }
    /// How long the machine slept between two moments.
    pub fn slept_ns(&self, before: &Stamp) -> u64 {
        (self.all_ns.saturating_sub(before.all_ns)).saturating_sub(self.up_ns.saturating_sub(before.up_ns))
    }
}

pub fn fail(code: i32, msg: impl std::fmt::Display) -> ! {
    eprintln!("runkit-machine: {msg}");
    std::process::exit(code)
}

/// Tests take an interface of the system away by its name: MPK_RUNKIT_TEST_ABSENT=ioreport,smc,coalition,gpu.
#[cfg(target_os = "macos")]
pub fn absent(what: &str) -> bool {
    std::env::var("MPK_RUNKIT_TEST_ABSENT").is_ok_and(|v| v.split(',').any(|x| x == what))
}

/// The flags of a subcommand: `--key value` or `--key`, and the rest.
pub struct Args {
    pub flags: Vec<(String, String)>,
    pub rest: Vec<String>,
    pub command: Vec<String>,
}

impl Args {
    fn parse(argv: &[String], with_value: &[&str], alone: &[&str]) -> Args {
        let mut a = Args { flags: Vec::new(), rest: Vec::new(), command: Vec::new() };
        let mut i = 0;
        while i < argv.len() {
            let x = argv[i].as_str();
            if x == "--" {
                a.command = argv[i + 1..].to_vec();
                break;
            } else if with_value.contains(&x) {
                let Some(v) = argv.get(i + 1) else { fail(exit::USAGE, format!("{x} needs a value")) };
                a.flags.push((x.into(), v.clone()));
                i += 1;
            } else if alone.contains(&x) {
                a.flags.push((x.into(), String::new()));
            } else if x.starts_with("--") {
                fail(exit::USAGE, format!("unknown option {x} (see --help)"));
            } else {
                a.rest.push(x.into());
            }
            i += 1;
        }
        a
    }
    pub fn has(&self, k: &str) -> bool {
        self.flags.iter().any(|f| f.0 == k)
    }
    pub fn get(&self, k: &str) -> Option<&str> {
        self.flags.iter().rev().find(|f| f.0 == k).map(|f| f.1.as_str())
    }
    pub fn all(&self, k: &str) -> Vec<String> {
        self.flags.iter().filter(|f| f.0 == k).map(|f| f.1.clone()).collect()
    }
    pub fn num(&self, k: &str, min: f64) -> Option<f64> {
        self.get(k).map(|v| match v.parse::<f64>() {
            Ok(x) if x >= min && x.is_finite() => x,
            _ => fail(exit::USAGE, format!("{k} must be a number of at least {min}, not {v:?}")),
        })
    }
}

fn main() {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    let rest = argv.get(1..).unwrap_or(&[]);
    let own = rest.iter().take_while(|a| *a != "--");
    if own.clone().any(|a| a == "-h" || a == "--help") {
        println!("{HELP}");
        return;
    }
    let code = match argv.first().map(|s| s.as_str()) {
        Some("sample") => record::sample(&Args::parse(rest, &["--window"], &["--json"])),
        Some("record") => record::record(&Args::parse(rest, &["--out", "--every", "--for", "--pid", "--period"], &[])),
        Some("report") => report::report(&Args::parse(rest, &["--from", "--to", "--own", "--frames", "--frames-log", "--frames-re"], &["--json", "--all"])),
        Some("fields") => record::fields(&Args::parse(rest, &[], &["--json"])),
        Some("cost") => record::cost(&Args::parse(rest, &["--n", "--every", "--period", "--pid"], &["--json"])),
        Some("--version") => {
            println!("runkit-machine {}", env!("CARGO_PKG_VERSION"));
            exit::OK
        }
        Some("-h") | Some("--help") => {
            println!("{HELP}");
            exit::OK
        }
        _ => {
            eprintln!("{HELP}");
            exit::USAGE
        }
    };
    std::process::exit(code);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_sleep_is_the_difference_of_two_clocks() {
        let a = Stamp { up_ns: 100, all_ns: 1000, utc_ns: 0 };
        let b = Stamp { up_ns: 150, all_ns: 61_050, utc_ns: 0 };
        assert_eq!(b.slept_ns(&a), 60_000);
        assert_eq!(a.slept_ns(&b), 0);
        let (x, y) = (Stamp::now(), Stamp::now());
        assert!(y.up_ns >= x.up_ns && y.slept_ns(&x) < 1_000_000_000);
    }
}
