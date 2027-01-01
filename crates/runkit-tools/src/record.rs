//! `sample`, `record`, `fields`, `cost`.

use crate::cols::*;
use crate::os::{about, Machine};
use crate::procs::{Role, Who};
use crate::report::json;
use crate::wait::{Waiter, Woke};
use crate::{allocations, clock, fail, Args, Stamp};
use mpk_base::exit;
use std::fmt::Write as _;
use std::io::Write as _;
use std::os::unix::process::ExitStatusExt;

pub const FORMAT: &str = "# runkit.machine 1";
/// Seconds between two samples: with the longer intervals of the dear groups this costs under 0.1 % of one core.
const EVERY: f64 = 5.0;
/// Text of the last samples stays in memory this long: what a kill of the recorder can lose.
const HOLD_NS: u64 = 30_000_000_000;
const HOLD: usize = 256 * 1024;
/// A sample with all its rows must fit in what is left when the text is written out.
const ROOM: usize = 32 * 1024;
const MAX_ROWS: usize = 40;
#[cfg(target_os = "macos")]
const MAX_THREAD_ROWS: usize = 40;
#[cfg(target_os = "macos")]
const MIN_THREAD_PCT: f64 = 0.5;

/// Below these a program gets no row of its own.
const MIN_GPU_PCT: f64 = 0.5;
const MIN_CPU_PCT: f64 = 2.0;
const MIN_DISK_MBS: f64 = 0.5;

/// What the counters of a row belong to.
#[derive(Clone, Copy, PartialEq)]
pub enum Kind {
    Process,
    /// Several processes that cannot be read one by one, named after the oldest.
    Family,
    /// What the readable members of a family do not explain: members that ended, and members that cannot be read.
    Rest,
}

impl Kind {
    fn word(self) -> &'static str {
        match self {
            Kind::Process => "process",
            Kind::Family => "family",
            Kind::Rest => "rest",
        }
    }
}

#[derive(Clone, Copy)]
struct Use {
    pid: i32,
    kind: Kind,
    dt: f64,
    cpu: f64,
    read: f64,
    written: f64,
    n: [u64; 6],
    /// Where it is in the table: a process, or a family.
    at: usize,
    who: Who,
}

struct Sampler {
    cols: Cols,
    m: Machine,
    v: Vec<Val>,
    last: [Option<Stamp>; GROUPS.len()],
    /// Samples between two readings of each group.
    ticks: [u64; GROUPS.len()],
    uses: Vec<Use>,
    /// The recording started the program, and did not join one that ran.
    started: bool,
}

impl Sampler {
    fn new(run_pid: i32, out: &str) -> Sampler {
        let mut cols = Cols::default();
        let m = Machine::open(&mut cols, run_pid, out);
        let v = vec![Val::No; cols.cols.len()];
        Sampler { cols, m, v, last: [None; GROUPS.len()], ticks: [1; GROUPS.len()], uses: Vec::with_capacity(1024), started: false }
    }
    /// The interval of each group: its own, or what `--period GROUP=S` says.
    fn periods(&mut self, every: f64, asked: &[String]) {
        let mut p = GROUPS.map(|g| g.period());
        for a in asked {
            let ok = a.split_once('=').and_then(|(g, s)| Some((GROUPS.iter().position(|x| x.name() == g)?, s.parse::<f64>().ok().filter(|s| *s >= 0.0)?)));
            let Some((g, s)) = ok else {
                fail(exit::USAGE, format!("--period {a:?} is not GROUP=SECONDS; the groups are {}", GROUPS.map(|g| g.name()).join(" ")))
            };
            p[g] = s;
        }
        self.ticks = p.map(|p| ((p / every).round() as u64).max(1));
    }
    fn clear(&mut self) {
        self.v.fill(Val::No);
    }
    /// Read one group; true when there was an earlier reading to compare with.
    fn read(&mut self, g: Group) -> Option<f64> {
        let now = Stamp::now();
        let old = self.last[g as usize].replace(now);
        self.m.read(g, &now, old.as_ref(), &mut self.v);
        old.map(|o| (now.up_ns - o.up_ns) as f64 / 1e9)
    }
    /// The programs that used CPU or disks in the last `dt` seconds, the heaviest first.
    fn users(&mut self, dt: f64) {
        self.uses.clear();
        let over = |u: &crate::procs::Usage, dt: f64| {
            let r = (u.cpu_ns as f64 / dt / 1e7, u.read as f64 / dt / 1e6, u.written as f64 / dt / 1e6);
            (r.0 >= MIN_CPU_PCT || r.1 >= MIN_DISK_MBS || r.2 >= MIN_DISK_MBS).then_some(r)
        };
        for (at, p) in self.m.table.now.iter().enumerate() {
            if let Some((cpu, read, written)) = over(&p.delta, dt) {
                if self.uses.len() < self.uses.capacity() {
                    self.uses.push(Use { pid: p.pid, kind: Kind::Process, dt, cpu, read, written, n: p.delta.n, at, who: p.who });
                }
            }
        }
        for (at, f) in self.m.table.fam.iter().enumerate() {
            if let Some((cpu, read, written)) = over(&f.rest, if f.dt_ns > 0 { f.dt_ns as f64 / 1e9 } else { dt }) {
                let dt = if f.dt_ns > 0 { f.dt_ns as f64 / 1e9 } else { dt };
                // only a family that is one unreadable process is that process; in any other the rest has no single owner
                let kind = match (f.members_n, f.unreadable) {
                    (1, 1) => Kind::Process,
                    (a, b) if a == b => Kind::Family,
                    _ => Kind::Rest,
                };
                if self.uses.len() < self.uses.capacity() {
                    self.uses.push(Use { pid: f.lead, kind, dt, cpu, read, written, n: f.rest.n, at: usize::MAX - at, who: f.who });
                }
            }
        }
        let weight = |u: &Use| (u.cpu / MIN_CPU_PCT).max((u.read + u.written) / MIN_DISK_MBS);
        self.uses.sort_unstable_by(|a, b| weight(b).total_cmp(&weight(a)));
        self.uses.truncate(MAX_ROWS);
        for u in &mut self.uses {
            u.who = if u.at > usize::MAX / 2 { self.m.name_family(usize::MAX - u.at) } else { self.m.name_proc(u.at) };
        }
    }
}

// ---- record --------------------------------------------------------------------------------------------------------

fn head(b: &mut String, s: &Sampler, every: f64, run_pid: i32, start: &Stamp) {
    let _ = writeln!(b, "{FORMAT}");
    let _ = writeln!(b, "row\tup_ms\tfields: m = about, f = a column, s = a sample, g = a program on the GPU, c = a program on CPU and disks, r = the run, t = a thread of the run, e = the end");
    let mut m = |k: &str, v: &str| {
        let _ = writeln!(b, "m\t{k}\t{}", v.replace(['\t', '\n'], " "));
    };
    for (k, v) in about() {
        m(k, &v);
    }
    m("cores", &s.m.cores().to_string());
    m("tool", concat!("runkit-machine ", env!("CARGO_PKG_VERSION")));
    m("every_s", &every.to_string());
    m("run_pid", &if run_pid > 0 { run_pid.to_string() } else { String::new() });
    m("started", if s.started { "command" } else if run_pid > 0 { "pid" } else { "" });
    m("start_utc_ms", &(start.utc_ns / 1_000_000).to_string());
    m("start_up_ms", &(start.up_ns / 1_000_000).to_string());
    m("least", &format!("a program has a row from {MIN_GPU_PCT} % of the GPU, {MIN_CPU_PCT} % of a core or {MIN_DISK_MBS} MB/s"));
    m("rows", "s: up_ms utc_ms slept_ms then the columns f in order, empty = not read in this sample; g: up_ms dt_ms pid gpu_pct role name owner; c: up_ms dt_ms pid cpu_pct read_mbs write_mbs kind role name owner COUNTS; r: up_ms dt_ms processes cpu_ms COUNTS; t: up_ms dt_ms pid tid cpu_ms name COUNTS; COUNTS: instructions cycles fast_instructions fast_cycles energy_nj fast_energy_nj, the fast ones on the fastest kind of core");
    for (i, c) in s.cols.cols.iter().enumerate() {
        let _ = writeln!(b, "f\t{i}\t{}\t{}\t{}\t{}\t{}\t{}\t{}", c.key, c.unit, c.group.name(), s.ticks[c.group as usize] as f64 * every, if c.low_is_bad { "low" } else { "high" }, c.note, c.why.as_deref().unwrap_or(""));
    }
}

struct Own {
    cpu_ns: u64,
    wakes: u64,
    mem: u64,
}

/// What the recorder itself has cost so far.
fn own() -> Own {
    let cpu_ns = clock(libc::CLOCK_PROCESS_CPUTIME_ID);
    #[cfg(target_os = "macos")]
    unsafe {
        let mut r: libc::rusage_info_v4 = std::mem::zeroed();
        libc::proc_pid_rusage(std::process::id() as i32, libc::RUSAGE_INFO_V4, &mut r as *mut _ as *mut libc::rusage_info_t);
        Own { cpu_ns, wakes: r.ri_pkg_idle_wkups + r.ri_interrupt_wkups, mem: r.ri_phys_footprint }
    }
    #[cfg(target_os = "linux")]
    unsafe {
        let mut r: libc::rusage = std::mem::zeroed();
        libc::getrusage(libc::RUSAGE_SELF, &mut r);
        Own { cpu_ns, wakes: r.ru_nvcsw as u64, mem: r.ru_maxrss as u64 * 1024 }
    }
}

struct Out {
    f: std::fs::File,
    b: Buf,
    at: u64,
    bytes: u64,
    broken: bool,
}

impl Out {
    fn flush(&mut self, now: u64) {
        if !self.broken {
            if let Err(e) = self.f.write_all(self.b.bytes()) {
                eprintln!("runkit-machine: the recording stops here, the file cannot be written: {e}");
                self.broken = true;
            }
        }
        self.bytes += self.b.bytes().len() as u64;
        self.b.clear();
        self.at = now;
    }
}

/// Instructions, cycles, and the part of both on the fastest kind of core, then nJ and the nJ of that part: empty where nothing
/// was counted, because a program that ran has never executed 0 instructions or used 0 energy.
fn counted(b: &mut Buf, n: [u64; 6]) {
    for (i, x) in n.into_iter().enumerate() {
        let there = if i < 4 { n[0] > 0 } else { n[4] > 0 };
        let _ = if there { write!(b, "\t{x}") } else { b.write_str("\t") };
    }
}

fn row(s: &mut Sampler, o: &mut Out, now: &Stamp, slept_ns: u64, n: u64, all: bool, only_run: bool) {
    s.clear();
    s.m.ask_all(all);
    let (mut gpu, mut procs) = (None, None);
    #[cfg(target_os = "macos")]
    let (mut run, mut threads) = (None, None);
    for g in GROUPS {
        if only_run && !matches!(g, Group::Run | Group::Threads) {
            continue;
        }
        if all || only_run || n % s.ticks[g as usize] == 0 {
            let dt = s.read(g);
            match g {
                Group::GpuProcs => gpu = dt,
                Group::Procs => procs = dt,
                #[cfg(target_os = "macos")]
                Group::Run => run = dt,
                #[cfg(target_os = "macos")]
                Group::Threads => threads = dt,
                _ => {}
            }
        }
    }
    let b = &mut o.b;
    let up = now.up_ns / 1_000_000;
    let _ = write!(b, "s\t{up}\t{}\t{}", now.utc_ns / 1_000_000, slept_ns / 1_000_000);
    for (v, c) in s.v.iter().zip(&s.cols.cols) {
        let _ = b.write_str("\t");
        b.val(*v, c.dec);
    }
    let _ = b.write_str("\n");
    if let Some(dt) = gpu.filter(|d| *d > 1e-3) {
        for u in s.m.gpu_use.iter().take(MAX_ROWS) {
            let dt = u.dt(dt);
            let pct = u.ns as f64 / dt / 1e7;
            if pct >= MIN_GPU_PCT {
                let _ = writeln!(b, "g\t{up}\t{:.0}\t{}\t{pct:.1}\t{}\t{}\t{}", dt * 1e3, u.pid, u.who.role.word(), u.who.name.str(), u.who.owner.str());
            }
        }
    }
    #[cfg(target_os = "macos")]
    if s.m.run.watched() {
        if let Some(dt) = run {
            let (d, n) = (s.m.run.delta, s.m.run.alive);
            let _ = write!(b, "r\t{up}\t{:.0}\t{n}\t{:.3}", dt * 1e3, d.cpu_ns as f64 / 1e6);
            counted(b, d.n);
            let _ = b.write_str("\n");
        }
        if let Some(dt) = threads.filter(|_| s.m.counts.is_ok()) {
            for t in s.m.run.threads.iter().take(MAX_THREAD_ROWS).filter(|t| t.delta.cpu_ns as f64 / dt / 1e7 >= MIN_THREAD_PCT) {
                let _ = write!(b, "t\t{up}\t{:.0}\t{}\t{}\t{:.3}\t{}", dt * 1e3, t.pid, t.tid, t.delta.cpu_ns as f64 / 1e6, crate::run::thread_name(t.pid, t.tid).str());
                counted(b, t.delta.n);
                let _ = b.write_str("\n");
            }
        }
    }
    if let Some(dt) = procs.filter(|d| *d > 1e-3) {
        s.users(dt);
        for u in &s.uses {
            let _ = write!(b, "c\t{up}\t{:.0}\t{}\t{:.1}\t{:.2}\t{:.2}\t{}\t{}\t{}\t{}", u.dt * 1e3, u.pid, u.cpu, u.read, u.written, u.kind.word(), u.who.role.word(), u.who.name.str(), u.who.owner.str());
            counted(b, u.n);
            let _ = b.write_str("\n");
        }
    }
    if o.b.left() < ROOM || now.up_ns - o.at > HOLD_NS {
        o.flush(now.up_ns);
    }
}

pub fn record(a: &Args) -> i32 {
    let Some(path) = a.get("--out") else { fail(exit::USAGE, "record needs --out FILE") };
    if !a.rest.is_empty() {
        fail(exit::USAGE, format!("unexpected {:?}; the command to record goes after --", a.rest[0]));
    }
    let every = a.num("--every", 0.1).unwrap_or(EVERY);
    let limit = a.num("--for", 0.0);
    let mut pid = a.num("--pid", 1.0).map(|p| p as i32);
    if pid.is_some() && !a.command.is_empty() {
        fail(exit::USAGE, "give --pid or a command, not both");
    }
    let dir = std::path::Path::new(path).parent().and_then(|p| p.to_str()).filter(|p| !p.is_empty()).unwrap_or(".");
    // opened before the command starts, so that its first second is not disturbed
    let mut s = Sampler::new(pid.unwrap_or(0), dir);
    s.periods(every, &a.all("--period"));
    let f = match std::fs::OpenOptions::new().append(true).create_new(true).open(path) {
        Ok(f) => f,
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => fail(exit::ENVIRONMENT, format!("{path} exists already; a recording is never written over")),
        Err(e) => fail(exit::ENVIRONMENT, format!("cannot write {path}: {e}")),
    };
    let mut child = None;
    if let Some((c, args)) = a.command.split_first() {
        match std::process::Command::new(c).args(args).spawn() {
            Ok(p) => {
                pid = Some(p.id() as i32);
                s.m.started(p.id() as i32, &mut s.cols);
                s.started = true;
                child = Some(p);
            }
            Err(e) => {
                let _ = std::fs::remove_file(path); // made just now, and empty
                fail(exit::WRAPPER_FAILED, format!("cannot start {c}: {e}"))
            }
        }
    }
    let mut w = Waiter::new(pid);
    #[cfg(target_os = "macos")]
    unsafe {
        crate::ffi_mac::pthread_set_qos_class_self_np(0x11, 0); // utility: behind the work that is measured
    }

    let start = Stamp::now();
    let mut o = Out { f, b: Buf::new(HOLD), at: start.up_ns, bytes: 0, broken: false };
    let mut text = String::new();
    head(&mut text, &s, every, pid.unwrap_or(0), &start);
    if o.f.write_all(text.as_bytes()).is_err() {
        o.broken = true;
        eprintln!("runkit-machine: cannot write {path}; the command runs without a recording");
    }
    o.bytes = text.len() as u64;
    s.clear();
    for g in GROUPS {
        s.read(g);
    }

    let step = (every * 1e9) as u64;
    let end = limit.map(|l| start.up_ns + (l * 1e9) as u64);
    let (mut last, mut n, mut next) = (start, 0u64, start.up_ns + step);
    let (mut loops, mut asked_to_stop) = (own(), false);
    let mut allocs = allocations();
    let why = loop {
        let now = clock_up();
        let until = end.map_or(next, |e| e.min(next));
        let woke = w.wait(until.saturating_sub(now));
        let t = Stamp::now();
        let why = match woke {
            Woke::Gone => Some("the process ended"),
            // the command gets the signal too, and the recording goes on until it has ended
            Woke::Stop(sig) => match &child {
                Some(c) if !asked_to_stop => {
                    asked_to_stop = true;
                    if sig != libc::SIGINT {
                        unsafe { libc::kill(c.id() as i32, sig) }; // a terminal sends SIGINT to both by itself
                    }
                    continue;
                }
                _ => Some("a signal"),
            },
            Woke::Time if end.is_some_and(|e| t.up_ns >= e) => Some("the time is over"),
            Woke::Time if t.up_ns < next => continue,
            Woke::Time => None,
        };
        // the last sample reads everything, unless one was just taken: then only the watched program, whose counts since
        // that sample are lost otherwise
        let short = why.is_some() && n > 0 && t.up_ns - last.up_ns <= 200_000_000;
        #[cfg(target_os = "macos")]
        let watched = s.m.run.watched();
        #[cfg(not(target_os = "macos"))]
        let watched = false;
        if !short || watched {
            n += 1;
            if !o.broken {
                row(&mut s, &mut o, &t, t.slept_ns(&last), n, why.is_some() && !short, short);
            }
            if n == 1 {
                // the first sample may set up what the system libraries keep; the loop is measured after it
                (loops, allocs) = (own(), allocations());
            }
            last = t;
        }
        if let Some(why) = why {
            break why;
        }
        // a late sample (the machine slept, or was full) does not make the next ones come in a burst
        next = if t.up_ns > next + step { t.up_ns + step } else { next + step };
    };
    let e = own();
    let _ = write!(
        o.b,
        "e\t{}\t{}\treason={why}\tsamples={n}\tcpu_ms={:.3}\tcpu_ms_a_sample={:.3}\tof_one_core_pct={:.4}\twakes={}\tour_allocations={}\tmemory_kb={}\tmemory_grew_kb={}",
        last.up_ns / 1_000_000,
        last.utc_ns / 1_000_000,
        (e.cpu_ns - loops.cpu_ns) as f64 / 1e6,
        (e.cpu_ns - loops.cpu_ns) as f64 / 1e6 / (n.max(2) - 1) as f64,
        (e.cpu_ns - loops.cpu_ns) as f64 / (last.up_ns.saturating_sub(start.up_ns)).max(1) as f64 * 100.0,
        e.wakes - loops.wakes,
        allocations() - allocs,
        e.mem / 1024,
        (e.mem as i64 - loops.mem as i64) / 1024,
    );
    let bytes = o.bytes + o.b.bytes().len() as u64;
    let _ = writeln!(o.b, "\tbytes={bytes}");
    o.flush(last.up_ns);
    match child {
        None if o.broken => exit::ENVIRONMENT,
        None => exit::OK,
        Some(mut c) => match c.wait() {
            Ok(s) => s.code().unwrap_or_else(|| exit::signal(s.signal().unwrap_or(0))),
            Err(_) => exit::WRAPPER_FAILED,
        },
    }
}

fn clock_up() -> u64 {
    Stamp::now().up_ns
}

// ---- sample, fields, cost ------------------------------------------------------------------------------------------

pub fn sample(a: &Args) -> i32 {
    let window = a.num("--window", 0.05).unwrap_or(1.0);
    let mut s = Sampler::new(0, ".");
    for g in GROUPS {
        s.read(g);
    }
    std::thread::sleep(std::time::Duration::from_secs_f64(window));
    s.clear();
    let mut dt = [0.0; GROUPS.len()];
    for g in GROUPS {
        dt[g as usize] = s.read(g).unwrap_or(0.0);
    }
    let now = Stamp::now();
    s.users(dt[Group::Procs as usize].max(1e-3));
    let gdt = dt[Group::GpuProcs as usize].max(1e-3);
    let gpu: Vec<_> = s.m.gpu_use.iter().map(|u| (u.pid, u.ns as f64 / u.dt(gdt) / 1e7, u.who)).filter(|u| u.1 >= MIN_GPU_PCT).collect();
    let uses: Vec<Use> = s.uses.iter().copied().filter(|u| u.who.role != Role::Recorder).collect();
    let get = |k: &str| s.cols.cols.iter().position(|c| c.key == k).map(|i| s.v[i]);
    if a.has("--json") {
        let mut o = String::new();
        let _ = write!(o, "{{\"format\":\"runkit.machine-sample\",\"version\":1,\"utc_ms\":{},\"up_ms\":{},\"window_s\":{window},\"values\":{{", now.utc_ns / 1_000_000, now.up_ns / 1_000_000);
        let mut first = true;
        for (v, c) in s.v.iter().zip(&s.cols.cols) {
            let x = match v {
                Val::No => continue,
                Val::Num(x) => format!("{x:.*}", c.dec as usize),
                Val::Word(w) => json(w),
            };
            let _ = write!(o, "{}{}:{x}", if first { "" } else { "," }, json(&c.key));
            first = false;
        }
        o += "},\"not_available\":{";
        let none: Vec<String> = s.cols.cols.iter().zip(&s.v).filter(|(_, v)| **v == Val::No).map(|(c, _)| format!("{}:{}", json(&c.key), json(c.why.as_deref().unwrap_or(NOT_NOW)))).collect();
        let _ = write!(o, "{}}},\"gpu_users\":[", none.join(","));
        let g: Vec<String> = gpu.iter().map(|(pid, pct, w)| format!("{{\"pid\":{pid},\"name\":{},\"owner\":{},\"gpu_pct\":{pct:.1}}}", json(w.name.str()), json(w.owner.str()))).collect();
        let _ = write!(o, "{}],\"cpu_users\":[", g.join(","));
        let c: Vec<String> = uses
            .iter()
            .map(|u| format!("{{\"pid\":{},\"name\":{},\"owner\":{},\"kind\":\"{}\",\"cpu_pct\":{:.1},\"read_mbs\":{:.2},\"write_mbs\":{:.2},\"instructions_g_s\":{:.4},\"cycles_g_s\":{:.4}}}", u.pid, json(u.who.name.str()), json(u.who.owner.str()), u.kind.word(), u.cpu, u.read, u.written, u.n[0] as f64 / u.dt / 1e9, u.n[1] as f64 / u.dt / 1e9))
            .collect();
        println!("{o}{}]}}", c.join(","));
        return exit::OK;
    }
    let show = |k: &str, unit: &str| match get(k) {
        Some(Val::Num(x)) => format!("{x:.0}{unit}"),
        Some(Val::Word(w)) => w.to_string(),
        _ => "n/a".to_string(),
    };
    let called = |w: &Who| crate::report::called(w.name.str(), w.owner.str());
    let g: Vec<String> = gpu.iter().take(3).map(|(_, p, w)| format!("{} {p:.0}%", called(w))).collect();
    let c: Vec<String> = uses.iter().filter(|u| u.cpu >= MIN_CPU_PCT).take(3).map(|u| format!("{} {:.0}%", called(&u.who), u.cpu)).collect();
    let busy = |k: &str| if get(k).is_some_and(|v| v != Val::No) { show(k, "%") } else { show("gpu.device_pct", "%") };
    println!(
        "gpu {} {} {} [{}] | cpu {} {} [{}] | system {} | thermal {} | power {} {} applied {} | free {}",
        busy("gpu.active_pct"),
        show("gpu.mhz", "MHz"),
        show("power.gpu_w", "W"),
        g.join(", "),
        show("cpu.busy_pct", "%"),
        show("power.cpu_w", "W"),
        c.join(", "),
        show("power.system_w", "W"),
        show("thermal.pressure", ""),
        show("power.source", ""),
        show("power.mode", ""),
        show("power.applied", ""),
        show("mem.free_mb", "MB"),
    );
    exit::OK
}

const NOT_NOW: &str = "no value in this sample (a clock while nothing ran, CPU power over less than 10 s, a disk that was taken away, a call that failed)";

pub fn fields(a: &Args) -> i32 {
    let s = Sampler::new(0, ".");
    for c in &s.cols.cols {
        if a.has("--json") {
            println!("{{\"format\":\"runkit.machine-field\",\"version\":1,\"key\":{},\"unit\":{},\"group\":\"{}\",\"note\":{},\"not_available\":{}}}", json(&c.key), json(c.unit), c.group.name(), json(&c.note), c.why.as_deref().map_or("null".into(), json));
        } else {
            println!("{:34} {:12} {:9} {}", c.key, c.unit, c.group.name(), c.why.as_ref().map_or(c.note.clone(), |w| format!("NOT AVAILABLE: {w}")));
        }
    }
    exit::OK
}

/// The CPU time of each group, with a pause between two readings as in service: a loop without a pause would find warm
/// caches and a high clock, and so a smaller number than the truth.
pub fn cost(a: &Args) -> i32 {
    let n = a.num("--n", 2.0).unwrap_or(20.0) as usize;
    let every = a.num("--every", 0.1).unwrap_or(EVERY);
    let mut s = Sampler::new(a.num("--pid", 1.0).map_or(0, |p| p as i32), ".");
    s.periods(every, &a.all("--period"));
    #[cfg(target_os = "macos")]
    unsafe {
        crate::ffi_mac::pthread_set_qos_class_self_np(0x11, 0);
    }
    let mut cpu = vec![Vec::with_capacity(n); GROUPS.len()];
    let mut wall = vec![Vec::with_capacity(n); GROUPS.len()];
    for i in 0..=n {
        std::thread::sleep(std::time::Duration::from_millis(200));
        for g in GROUPS {
            let (c, w) = (clock(libc::CLOCK_THREAD_CPUTIME_ID), clock_up());
            let dt = s.read(g);
            if let (Group::Procs, Some(dt)) = (g, dt) {
                s.users(dt);
            }
            if i > 0 {
                cpu[g as usize].push((clock(libc::CLOCK_THREAD_CPUTIME_ID) - c) as f64 / 1e3);
                wall[g as usize].push((clock_up() - w) as f64 / 1e3);
            }
        }
    }
    let mid = |v: &mut Vec<f64>| {
        v.sort_unstable_by(f64::total_cmp);
        (v[v.len() / 2], v[(v.len() * 95).div_ceil(100) - 1])
    };
    let mut sum = 0.0;
    if !a.has("--json") {
        println!("{:10} {:30} {:>8} {:>8} {:>8} {:>8} {:>12}", "group", "what", "cpu_us", "p95_us", "wall_us", "every_s", "% of a core");
    }
    for g in GROUPS {
        let ((c, p95), (w, _)) = (mid(&mut cpu[g as usize]), mid(&mut wall[g as usize]));
        let e = s.ticks[g as usize] as f64 * every;
        let pct = c / e / 1e4;
        sum += pct;
        if a.has("--json") {
            println!("{{\"format\":\"runkit.machine-cost\",\"version\":1,\"group\":\"{}\",\"cpu_us\":{c:.1},\"cpu_p95_us\":{p95:.1},\"wall_us\":{w:.1},\"every_s\":{e},\"of_one_core_pct\":{pct:.5}}}", g.name());
        } else {
            println!("{:10} {:30} {c:8.1} {p95:8.1} {w:8.1} {e:8} {pct:12.5}", g.name(), g.what());
        }
    }
    if !a.has("--json") {
        println!("all together {sum:.4} % of one core at --every {every} ({n} readings each, 200 ms apart)");
    }
    exit::OK
}
