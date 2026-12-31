//! What macOS on Apple Silicon gives without root.

use crate::cols::*;
use crate::common::*;
use crate::ffi_mac::*;
use crate::ioreport::{self, Report, MAX_STATES};
use crate::procs::{grew, grew32, Proc, Role, Table, Usage, Who, MAX_PROCS};
use crate::run::Run;
use crate::smc::{Key, Smc};
use crate::Stamp;
use std::ffi::{c_char, c_int, c_void, CStr};

const MB: f64 = 1e6;
const MAX_CLIENTS: usize = 4096;
/// Sensors read for one temperature column, spread over all that carry the prefix: each costs about 20 us.
const MAX_SENSORS: usize = 8;

type FamilyInfo = unsafe extern "C" fn(u64, *mut c_void, usize) -> c_int;
type Responsible = unsafe extern "C" fn(i32) -> i32;
type PowerPrefs = unsafe extern "C" fn() -> CF;

/// One program that used the GPU in the last interval.
#[derive(Clone, Copy, Default)]
pub struct GpuUse {
    pub pid: i32,
    pub ns: u64,
    /// The time it was read over, in ns; 0 = since the last reading.
    dt_ns: u64,
    pub who: Who,
}

impl GpuUse {
    pub fn dt(&self, dt: f64) -> f64 {
        if self.dt_ns > 0 {
            self.dt_ns as f64 / 1e9
        } else {
            dt
        }
    }
}

struct Client {
    port: io_t,
    pid: i32,
    total: u64,
    seen: u32,
    asked_ns: u64,
    quiet: u8,
    who: Who,
}

struct Core {
    kind: usize,
    busy: u32,
    idle: u32,
}

struct Clock {
    chan: usize,
    idle: Vec<bool>,
    mhz: Option<Vec<f64>>,
    before: [u64; MAX_STATES],
    busy_col: usize,
    mhz_col: usize,
    /// Only for the GPU: busy time by clock, the nearest thing to a count of its work.
    cycles_col: Option<usize>,
}

struct Energy {
    chans: Vec<(usize, f64)>,
    now: Vec<u64>,
    before: Vec<u64>,
    /// When `before` was read; 0 = never.
    since_ns: u64,
    /// No value over a shorter time than this.
    least_ns: u64,
    col: usize,
    /// The counter of the CPU: it cannot stand still while the CPU runs this reading.
    cpu: bool,
}

/// A CPU counter that did not move in 10 s did not measure 0 W: the power manager stands (seen on an M5 Max, macOS 27.3).
/// The other counters of the same manager (`rest`) are not believed then either.
fn unless_still(watts: &mut [Option<f64>]) {
    if watts.first() == Some(&Some(0.0)) {
        watts.fill(None);
    }
}

/// The power manager publishes its energy counters every 1 or 2 s, and in between they stand still. Read every second they
/// say 0 W and then twice the truth, so a value is given only over a time that makes the step small.
const ENERGY_LEAST_NS: u64 = 9_500_000_000;

impl Energy {
    /// Mean power since the last value, from the counters in `now`.
    fn watts(&mut self, t_ns: u64) -> Option<f64> {
        let took = t_ns.saturating_sub(self.since_ns);
        if self.since_ns > 0 && took < self.least_ns.max(1_000_000) {
            return None;
        }
        let mut j = Some(0.0);
        for ((b, n), (_, unit)) in self.before.iter().zip(&self.now).zip(&self.chans) {
            j = j.zip(grew(*b, *n)).map(|(j, d)| j + d as f64 * unit);
        }
        let first = self.since_ns == 0;
        self.before.copy_from_slice(&self.now);
        self.since_ns = t_ns;
        j.filter(|_| !first).map(|j| j / (took as f64 / 1e9))
    }
}

struct Disk {
    port: io_t,
    before: [u64; 6],
    col: usize,
}

struct Fan {
    rpm: Option<Key>,
    min: Option<Key>,
    max: Option<Key>,
    mode: Option<Key>,
    col: usize,
}

#[derive(Default)]
struct Keys {
    app_usage: Option<Own>,
    gpu_time: Option<Own>,
    creator: Option<Own>,
    low_mode: Option<Own>,
    high_mode: Option<Own>,
    perf: Option<Own>,
    gpu: Vec<(Own, usize, f64)>,
    stats: Option<Own>,
    disk: Vec<Own>,
}

pub struct Machine {
    host: u32,
    tick_ns: f64,
    pub table: Table,
    pub gpu_use: Vec<GpuUse>,
    pub run_pid: i32,
    pub run: Run,
    /// Its name, taken while it runs: a process that has ended has none.
    run_name: Name,
    /// Whether instructions are counted, and by kind of core; and the form of the counters.
    pub counts: Result<bool, String>,
    flavor: c_int,
    me: i32,
    pids: Vec<i32>,
    keys: Keys,
    // cpu
    cores: Vec<Core>,
    kind_cols: Vec<usize>,
    cpu_cols: [usize; 3],
    // power
    gpu_power: Meter,
    cpu_power: Meter,
    // gpu
    accel: io_t,
    clients: Vec<Client>,
    round: u32,
    gpu_cols: [usize; 2],
    // procs
    family_info: Option<FamilyInfo>,
    responsible: Option<Responsible>,
    proc_cols: [usize; 3],
    /// Busy ticks of all cores so far, and their number at the last reading of the processes.
    busy_ticks: u64,
    busy_at_procs: u64,
    disks: Vec<Disk>,
    mem_cols: usize,
    swaps: [u64; 2],
    smc: Option<Smc>,
    fans: Vec<Fan>,
    system_w: Option<(Key, usize)>,
    temps: Vec<(Vec<Key>, usize)>,
    pressure: Option<c_int>,
    power_prefs: Option<PowerPrefs>,
    /// The notify states of the applied power mode: high, low.
    applied: [Option<c_int>; 2],
    state_cols: usize,
    space_cols: usize,
    out_dir: std::ffi::CString,
}

fn sysctl<T: Copy + Default>(name: &CStr) -> Option<T> {
    let mut v = T::default();
    let mut n = std::mem::size_of::<T>();
    let r = unsafe { libc::sysctlbyname(name.as_ptr(), &mut v as *mut T as *mut c_void, &mut n, std::ptr::null_mut(), 0) };
    (r == 0 && n == std::mem::size_of::<T>()).then_some(v)
}

pub fn sysctl_text(name: &CStr) -> Option<String> {
    let mut b = [0u8; 256];
    let mut n = b.len();
    let r = unsafe { libc::sysctlbyname(name.as_ptr(), b.as_mut_ptr() as *mut c_void, &mut n, std::ptr::null_mut(), 0) };
    (r == 0).then(|| Name::new(&b).str().to_string())
}

/// The names Apple gives the kinds of core ("Super", "Performance", "Efficiency"), fastest first.
fn levels() -> Vec<String> {
    let n: i32 = sysctl(c"hw.nperflevels").unwrap_or(0);
    (0..n)
        .filter_map(|i| {
            let k = std::ffi::CString::new(format!("hw.perflevel{i}.name")).ok()?;
            sysctl_text(&k).map(|s| s.to_lowercase())
        })
        .collect()
}

/// The device tree marks the fastest kind P, the middle M and the slowest E; which exist differs by chip.
fn kind_name(letter: char, present: &[char], levels: &[String]) -> String {
    let order: Vec<char> = ['P', 'M', 'E'].into_iter().filter(|c| present.contains(c)).collect();
    match order.iter().position(|&c| c == letter) {
        Some(i) if order.len() == levels.len() => levels[i].clone(),
        _ => format!("{}cores", letter.to_ascii_lowercase()),
    }
}

/// (letter, number) of a channel that speaks of a whole cluster: `PCPU`, `MCPU1`, `DIE_0_ECPU`. New chips also have `PCPM`,
/// `MCPM1`: the clock the cluster really ran at, below the state its cores were in when power or heat held it back.
pub fn cluster_of(name: &str) -> Option<(char, String)> {
    let last = name.rsplit('_').next()?;
    let rest = last.get(1..)?.strip_prefix("CP")?;
    let rest = rest.strip_prefix('M').or_else(|| rest.strip_prefix('U'))?;
    let l = last.chars().next().filter(|c| "PME".contains(*c))?;
    rest.chars().all(|c| c.is_ascii_digit()).then(|| {
        let die = name.strip_suffix(last).map(|d| d.chars().filter(|c| c.is_ascii_digit()).collect::<String>()).unwrap_or_default();
        (l, if die.is_empty() { rest.to_string() } else { format!("{die}.{rest}") })
    })
}

/// Clock tables of the power manager in the device tree, by property name.
fn clock_tables() -> Vec<(String, Vec<f64>)> {
    let mut v = Vec::new();
    for s in services(c"AppleARMIODevice") {
        let mut name = [0 as c_char; 128];
        unsafe { IORegistryEntryGetName(s, name.as_mut_ptr()) };
        if unsafe { CStr::from_ptr(name.as_ptr()) } == c"pmgr" {
            for i in 0..64 {
                for tail in ["-sram", ""] {
                    let k = format!("voltage-states{i}{tail}");
                    if let Some(d) = prop(s, &cfstr(&k)).filter(|d| is_data(d.0)) {
                        let raw = unsafe { std::slice::from_raw_parts(CFDataGetBytePtr(d.0), CFDataGetLength(d.0) as usize) };
                        v.push((k, ioreport::clock_table(raw)));
                    }
                }
            }
        }
        unsafe { IOObjectRelease(s) };
    }
    v
}

/// Start and totals of a process. `flavor` is 6, or 4 on a system that does not count by kind of core.
pub fn usage_of(pid: i32, flavor: c_int, tick_ns: f64) -> Option<(u64, Usage)> {
    // struct rusage_info_v6 of <sys/resource.h>: 16 bytes of uuid, then 64-bit numbers
    let mut r = [0u64; 64];
    if unsafe { libc::proc_pid_rusage(pid, flavor, r.as_mut_ptr() as *mut libc::rusage_info_t) } != 0 {
        return None;
    }
    let f = &r[2..];
    let cpu_ns = ((f[0] + f[1]) as f64 * tick_ns) as u64;
    Some((f[8], Usage { cpu_ns, read: f[16], written: f[17], n: [f[29], f[30], f[38], f[39], f[40], f[41]] }))
}

/// Does this machine count instructions, and by kind of core? Asked of this very process, which has executed some.
fn counting(flavor: c_int) -> Result<bool, String> {
    match usage_of(std::process::id() as i32, flavor, 1.0) {
        Some((_, u)) if u.n[0] > 0 && !crate::absent("counters") => Ok(flavor == 6),
        _ => Err("the system counts no instructions here (so it is on a virtual machine)".into()),
    }
}

#[repr(C)]
#[derive(Default)]
struct Short {
    pid: u32,
    ppid: u32,
    group: u32,
    status: u32,
    name: [u8; 16],
    rest: [u32; 8],
}

fn short(pid: i32) -> Option<Short> {
    let mut s = Short::default();
    let n = unsafe { libc::proc_pidinfo(pid, 13, 0, &mut s as *mut Short as *mut c_void, 64) };
    (n == 64).then_some(s)
}

fn parent(pid: i32) -> i32 {
    short(pid).map_or(0, |s| s.ppid as i32)
}

/// The name of a process. `proc_name` answers only for processes of the same user; for others the file name of the program
/// does, and last the 16 characters the kernel keeps.
fn name_of(pid: i32) -> Name {
    let mut b = [0u8; libc::PROC_PIDPATHINFO_MAXSIZE as usize];
    let len = b.len() as u32;
    let n = unsafe { libc::proc_name(pid, b.as_mut_ptr() as *mut c_void, 64) };
    if n > 0 {
        return Name::new(&b[..n as usize]);
    }
    let n = unsafe { libc::proc_pidpath(pid, b.as_mut_ptr() as *mut c_void, len) };
    if n > 0 {
        return Name::new(b[..n as usize].rsplit(|c| *c == b'/').next().unwrap_or(&[]));
    }
    short(pid).map_or(Name::default(), |s| Name::new(&s.name))
}

/// `pid 467, WindowServer` -> (467, "WindowServer")
pub fn creator(s: &str) -> Option<(i32, &str)> {
    let (pid, name) = s.strip_prefix("pid ")?.split_once(", ")?;
    Some((pid.parse().ok()?, name))
}

/// One subscription to IOReport and the columns it fills. There are two, because asking the power manager for any of its
/// channels costs 8 ms (it measures all of them again) and asking the GPU driver costs 1 ms.
#[derive(Default)]
struct Meter {
    report: Option<Report>,
    clocks: Vec<Clock>,
    energy: Vec<Energy>,
}

/// `ANE0`, `DRAM`: a name of these letters and at most a number.
fn part(name: &str, letters: &str) -> bool {
    name.strip_prefix(letters).is_some_and(|r| r.chars().all(|x| x.is_ascii_digit()))
}

impl Meter {
    fn open(c: &mut Cols, g: Group, tables: &[(String, Vec<f64>)]) -> Meter {
        let gpu = g == Group::GpuPower;
        let mut m = Meter::default();
        let r = if gpu {
            Report::open(&[("Energy Model", ""), ("GPU Stats", "GPU Performance States")], |g, n| if g == "Energy Model" { n.ends_with("GPU Energy") } else { n == "GPUPH" })
        } else {
            Report::open(&[("Energy Model", ""), ("CPU Stats", "CPU Complex Performance States")], |g, n| if g == "Energy Model" { n.ends_with("CPU Energy") || part(n, "ANE") || part(n, "DRAM") } else { cluster_of(n).is_some() })
        };
        let base = if gpu { "gpu" } else { "cpu.KIND" };
        let powers: &[(&str, &str)] = if gpu { &[("power.gpu_w", "GPU")] } else { &[("power.cpu_w", "CPU"), ("power.ane_w", "ANE"), ("power.dram_w", "DRAM")] };
        let r = match r {
            Ok(r) => r,
            Err(why) => {
                for (k, _) in powers {
                    c.none(g, k, "W", why.clone());
                }
                c.none(g, &format!("{base}.active_pct"), "%", why.clone());
                c.none(g, &format!("{base}.mhz"), "MHz", why);
                return m;
            }
        };
        for (key, what) in powers {
            let mut chans = Vec::new();
            let mut names = Vec::new();
            for (i, ch) in r.channels.iter().enumerate().filter(|(_, ch)| ch.group == "Energy Model" && (ch.name.ends_with(&format!("{what} Energy")) || part(&ch.name, what))) {
                if let Some(j) = ioreport::joules(&ch.unit) {
                    chans.push((i, j));
                    names.push(ch.name.as_str());
                }
            }
            if chans.is_empty() {
                c.none(g, key, "W", "IOReport has no such energy counter with a known unit on this chip");
                continue;
            }
            let col = c.add(g, *key, "W", 3, format!("IOReport energy counter {}{}", names.join("+"), if gpu { "" } else { ", published every 1 to 2 s: a value covers at least 10 s and can be a few per cent off" }));
            m.energy.push(Energy { now: vec![0; chans.len()], before: vec![0; chans.len()], since_ns: 0, least_ns: if gpu { 0 } else { ENERGY_LEAST_NS }, chans, col, cpu: *what == "CPU" });
        }
        let real = |ch: &ioreport::Channel| ch.name.trim_end_matches(|x: char| x.is_ascii_digit()).ends_with("CPM");
        let any_real = r.channels.iter().any(real);
        let used = |ch: &ioreport::Channel| !ch.states.is_empty() && (gpu || real(ch) == any_real);
        let letters: Vec<char> = r.channels.iter().filter(|ch| used(ch)).filter_map(|ch| cluster_of(&ch.name)).map(|x| x.0).collect();
        let lv = levels();
        for (i, ch) in r.channels.iter().enumerate().filter(|(_, ch)| used(ch)) {
            let (base, wanted) = match cluster_of(&ch.name) {
                _ if gpu => ("gpu".to_string(), "voltage-states9"),
                Some((l, n)) => {
                    let one = letters.iter().filter(|x| **x == l).count() == 1;
                    let t = match (l, n.ends_with('1')) {
                        ('P', _) => "voltage-states5-sram",
                        ('E', _) => "voltage-states1-sram",
                        (_, false) => "voltage-states22-sram",
                        (_, true) => "voltage-states23-sram",
                    };
                    let k = kind_name(l, &letters, &lv);
                    (if one { format!("cpu.{k}") } else { format!("cpu.{k}{}", if n.is_empty() { "0" } else { &n }) }, t)
                }
                None => continue,
            };
            let idle: Vec<bool> = ch.states.iter().map(|s| ioreport::idle_state(s)).collect();
            let n = idle.iter().filter(|x| !**x).count();
            let busy_col = c.add(g, format!("{base}.active_pct"), "%", 1, format!("{}, IOReport {}", if gpu { "time not idle" } else { "time with any part of the cluster awake; how busy the cores are is busy_pct" }, ch.name));
            let mhz_col = c.add(g, format!("{base}.mhz"), "MHz", 0, "mean clock while active; empty when nothing ran");
            // One clock for each state. The GPU driver lists spare states behind the last real one: they get no clock, and
            // time spent in one leaves the mean clock empty. Any other table that does not fit is not used.
            let table = tables.iter().find(|t| t.0 == wanted).filter(|t| t.1.len() == n || gpu && (2..n).contains(&t.1.len()));
            match table {
                Some(t) => c.cols[mhz_col].note += &format!("; clocks from {}", t.0),
                None => c.missing(mhz_col, format!("no clock table of this chip fits the {n} states of {}", ch.name)),
            }
            let mhz = table.map(|t| (0..n).map(|k| t.1.get(k).copied().unwrap_or(f64::NAN)).collect());
            let cycles_col = gpu.then(|| c.add(g, "gpu.active_cycles_g_s", "G/s", 4, "clock cycles in which the GPU was not idle: active time by clock, the whole GPU as one; not instructions"));
            m.clocks.push(Clock { chan: i, idle, mhz, before: [0; MAX_STATES], busy_col, mhz_col, cycles_col });
        }
        if m.clocks.is_empty() {
            c.none(g, &format!("{base}.active_pct"), "%", "IOReport has no such channel on this chip");
            c.none(g, &format!("{base}.mhz"), "MHz", "IOReport has no such channel on this chip");
        }
        if gpu {
            c.none(g, "gpu.instructions", "", "no counter of executed GPU instructions was found that another program can read: IOReport and the IOKit registry have none, and the profiler of Xcode reads its own; gpu.active_cycles_g_s is the nearest figure");
        }
        m.report = Some(r);
        m
    }

    fn read(&mut self, t: &Stamp, dt: Option<f64>, v: &mut [Val]) {
        let Some(r) = &self.report else { return };
        let Some(s) = r.sample() else { return };
        let mut watts = [None; 3];
        for (e, w) in self.energy.iter_mut().zip(&mut watts) {
            for ((ch, _), now) in e.chans.iter().zip(&mut e.now) {
                *now = r.counter(&s, *ch);
            }
            *w = e.watts(t.up_ns);
        }
        if self.energy.first().is_some_and(|e| e.cpu) {
            unless_still(&mut watts);
        }
        for (e, w) in self.energy.iter().zip(watts) {
            v[e.col] = Val::from(w);
        }
        for c in &mut self.clocks {
            let mut now = [0u64; MAX_STATES];
            r.residency(&s, c.chan, &mut now);
            let (busy, mhz) = ioreport::busy_and_clock(&c.before, &now, &c.idle, c.mhz.as_deref());
            c.before = now;
            if dt.is_some() {
                if let Some(col) = c.cycles_col {
                    // a rest without a clock is no cycle: a real 0, when the time idle is known
                    v[col] = if busy == Some(0.0) { Val::Num(0.0) } else { Val::from(busy.zip(mhz).map(|(b, m)| b * m / 1e3)) };
                }
                v[c.busy_col] = Val::from(busy.map(|b| b * 100.0));
                v[c.mhz_col] = Val::from(mhz);
            }
        }
    }
}

impl Machine {
    pub fn open(c: &mut Cols, run_pid: i32, out_dir: &str) -> Machine {
        let mut tb = [0u32; 2];
        unsafe { mach_timebase_info(&mut tb) };
        let tick_ns = tb[0] as f64 / tb[1].max(1) as f64;
        let flavor = if usage_of(std::process::id() as i32, 6, 1.0).is_some() { 6 } else { 4 };
        let counts = counting(flavor);
        let mut m = Machine {
            host: unsafe { mach_host_self() },
            tick_ns,
            run: Run::open(c, run_pid, counts.clone(), tick_ns),
            run_name: if run_pid > 0 { name_of(run_pid) } else { Name::default() },
            counts,
            flavor,
            table: Table::default(),
            gpu_use: Vec::with_capacity(MAX_CLIENTS),
            run_pid,
            me: std::process::id() as i32,
            pids: vec![0; MAX_PROCS],
            keys: Keys::default(),
            cores: Vec::new(),
            kind_cols: Vec::new(),
            cpu_cols: [0; 3],
            gpu_power: Meter::default(),
            cpu_power: Meter::default(),
            accel: 0,
            clients: Vec::with_capacity(MAX_CLIENTS),
            round: 0,
            gpu_cols: [0; 2],
            family_info: unsafe { sym(libc::RTLD_DEFAULT, c"coalition_info_resource_usage") }.filter(|_| !crate::absent("coalition")),
            responsible: unsafe { sym(libc::RTLD_DEFAULT, c"responsibility_get_pid_responsible_for_pid") },
            proc_cols: [0; 3],
            busy_ticks: 0,
            busy_at_procs: 0,
            disks: Vec::new(),
            mem_cols: 0,
            swaps: [0; 2],
            smc: None,
            fans: Vec::new(),
            system_w: None,
            temps: Vec::new(),
            pressure: None,
            power_prefs: unsafe { sym(libc::RTLD_DEFAULT, c"IOPMCopyActivePMPreferences") },
            applied: [None; 2],
            state_cols: 0,
            space_cols: 0,
            out_dir: std::ffi::CString::new(out_dir).unwrap_or_default(),
        };
        m.open_cpu(c);
        m.open_gpu(c);
        let tables = clock_tables();
        m.gpu_power = Meter::open(c, Group::GpuPower, &tables);
        m.cpu_power = Meter::open(c, Group::Power, &tables);
        m.open_procs(c);
        m.open_disks(c);
        m.open_mem(c);
        m.open_smc(c);
        m.open_state(c);
        m
    }

    fn open_cpu(&mut self, c: &mut Cols) {
        let mut kinds: Vec<(u32, char)> = Vec::new();
        unsafe {
            let cpus = IORegistryEntryFromPath(0, c"IODeviceTree:/cpus".as_ptr());
            let mut it = 0;
            if cpus != 0 && IORegistryEntryGetChildIterator(cpus, c"IODeviceTree".as_ptr(), &mut it) == 0 {
                let (kt, ki) = (cfstr("cluster-type"), cfstr("logical-cpu-id"));
                let le = |i: Vec<u8>| i.first_chunk::<4>().map(|b| u32::from_le_bytes(*b));
                loop {
                    let e = IOIteratorNext(it);
                    if e == 0 {
                        break;
                    }
                    let bytes = |k: &Own| prop(e, k).filter(|d| is_data(d.0)).map(|d| std::slice::from_raw_parts(CFDataGetBytePtr(d.0), CFDataGetLength(d.0) as usize).to_vec());
                    // a number on new systems, four bytes on older ones
                    let id = prop(e, &ki).and_then(|x| int(x.0)).map(|x| x as u32).or_else(|| bytes(&ki).and_then(le));
                    if let (Some(t), Some(i)) = (bytes(&kt).filter(|t| !t.is_empty()), id) {
                        kinds.push((i, t[0] as char));
                    }
                    IOObjectRelease(e);
                }
                IOObjectRelease(it);
            }
            if cpus != 0 {
                IOObjectRelease(cpus);
            }
        }
        self.cpu_cols[0] = c.add(Group::Cpu, "cpu.busy_pct", "%", 1, "all cores together, 100 = every core busy");
        let present: Vec<char> = kinds.iter().map(|k| k.1).collect();
        let lv = levels();
        let mut letters = present.clone();
        letters.sort_unstable_by_key(|l| "PME".find(*l));
        letters.dedup();
        let n = sysctl::<i32>(c"hw.logicalcpu").unwrap_or(0) as usize;
        for i in 0..n {
            let kind = kinds.iter().find(|k| k.0 as usize == i).and_then(|k| letters.iter().position(|l| *l == k.1)).unwrap_or(usize::MAX);
            self.cores.push(Core { kind, busy: 0, idle: 0 });
        }
        for (i, l) in letters.iter().enumerate() {
            let k = self.cores.iter().filter(|x| x.kind == i).count();
            self.kind_cols.push(c.add(Group::Cpu, format!("cpu.{}.busy_pct", kind_name(*l, &present, &lv)), "%", 1, format!("{k} cores")));
        }
        if letters.is_empty() {
            c.none(Group::Cpu, "cpu.KIND.busy_pct", "%", "the device tree does not say which core is of which kind");
        }
        self.cpu_cols[1] = c.add(Group::Cpu, "cpu.load1", "threads", 2, "load average of one minute");
    }

    fn open_gpu(&mut self, c: &mut Cols) {
        self.accel = if crate::absent("gpu") { 0 } else { unsafe { IOServiceGetMatchingService(0, IOServiceMatching(c"IOAccelerator".as_ptr())) } };
        let list = [("gpu.device_pct", "Device Utilization %", "%", 1.0), ("gpu.renderer_pct", "Renderer Utilization %", "%", 1.0), ("gpu.tiler_pct", "Tiler Utilization %", "%", 1.0), ("gpu.mem_used_mb", "In use system memory", "MB", MB), ("gpu.mem_alloc_mb", "Alloc system memory", "MB", MB)];
        let perf = cfstr("PerformanceStatistics");
        let now = if self.accel != 0 { prop(self.accel, &perf) } else { None };
        for (key, name, unit, div) in list {
            let k = cfstr(name);
            match &now {
                Some(d) if int(get(d.0, &k)).is_some() => {
                    let i = c.add(Group::Gpu, key, unit, 0, format!("driver counter \"{name}\""));
                    self.keys.gpu.push((k, i, div));
                }
                _ => {
                    c.none(Group::Gpu, key, unit, if self.accel == 0 { "no GPU in the IOKit registry" } else { "the GPU driver has no such counter" });
                }
            }
        }
        self.keys.perf = Some(perf);
        self.keys.app_usage = Some(cfstr("AppUsage"));
        self.keys.gpu_time = Some(cfstr("accumulatedGPUTime"));
        self.keys.creator = Some(cfstr("IOUserClientCreator"));
        self.gpu_cols[0] = c.add(Group::GpuProcs, "gpu.procs", "processes", 0, "processes that used the GPU since the last reading");
        self.gpu_cols[1] = c.add(Group::GpuProcs, "gpu.procs_pct", "%", 1, "GPU time of all processes; work that overlaps on the GPU counts twice, so it can pass 100");
        if self.accel == 0 {
            c.missing(self.gpu_cols[0], "no GPU in the IOKit registry");
            c.missing(self.gpu_cols[1], "no GPU in the IOKit registry");
        }
    }

    fn open_procs(&mut self, c: &mut Cols) {
        self.proc_cols[0] = c.add(Group::Procs, "cpu.procs", "processes", 0, "processes over 2 % of one core since the last reading");
        self.proc_cols[1] = c.add(Group::Procs, "cpu.no_name_pct", "% of a core", 1, "CPU time that no process or family explains: the kernel, and short processes that ended");
        self.proc_cols[2] = c.add(Group::Procs, "procs", "processes", 0, "all processes");
        if self.family_info.is_none() {
            c.cols[self.proc_cols[1]].note += "; this system has no coalition_info_resource_usage, so processes of other users are in here too";
        }
    }

    fn open_disks(&mut self, c: &mut Cols) {
        let (stats, bsd, proto, inter) = (cfstr("Statistics"), cfstr("BSD Name"), cfstr("Protocol Characteristics"), cfstr("Physical Interconnect"));
        for s in services(c"IOBlockStorageDriver") {
            let up = Own::some(unsafe { IORegistryEntrySearchCFProperty(s, SERVICE.as_ptr(), proto.0, std::ptr::null(), 3) });
            let kind = up.map(|p| string(get(p.0, &inter))).unwrap_or_default();
            let name = Own::some(unsafe { IORegistryEntrySearchCFProperty(s, SERVICE.as_ptr(), bsd.0, std::ptr::null(), 1) }).map(|n| string(n.0)).unwrap_or_default();
            if name.is_empty() || kind == "Virtual Interface" || prop(s, &stats).is_none() {
                unsafe { IOObjectRelease(s) };
                continue;
            }
            let col = disk_cols(c, &name, &kind);
            self.disks.push(Disk { port: s, before: [0; 6], col });
        }
        if self.disks.is_empty() {
            c.none(Group::Disk, "disk.NAME.read_mbs", "MB/s", "no physical disk with counters in the IOKit registry");
        }
        self.keys.disk = ["Bytes (Read)", "Bytes (Write)", "Operations (Read)", "Operations (Write)", "Total Time (Read)", "Total Time (Write)"].iter().map(|k| cfstr(k)).collect();
        self.keys.stats = Some(stats);
    }

    fn open_mem(&mut self, c: &mut Cols) {
        self.mem_cols = mem_cols(c);
    }

    fn open_smc(&mut self, c: &mut Cols) {
        let smc = match Smc::open() {
            Ok(s) => s,
            Err(why) => {
                for (k, u) in [("fan.rpm", "rpm"), ("power.system_w", "W")] {
                    c.none(Group::Fans, k, u, why.clone());
                }
                c.none(Group::Temps, "temp.max_c", "C", why);
                return;
            }
        };
        let n = smc.key("FNum").and_then(|k| smc.read(k)).unwrap_or(-1.0);
        for i in 0..n.max(0.0) as usize {
            let rpm = smc.key(&format!("F{i}Ac"));
            let col = c.add(Group::Fans, format!("fan{i}.rpm"), "rpm", 0, format!("SMC key F{i}Ac; 0 = the fan stands still"));
            c.add(Group::Fans, format!("fan{i}.min_rpm"), "rpm", 0, format!("SMC key F{i}Mn: the slowest speed the fan runs at"));
            c.add(Group::Fans, format!("fan{i}.max_rpm"), "rpm", 0, format!("SMC key F{i}Mx"));
            c.add(Group::Fans, format!("fan{i}.mode"), "", 0, format!("SMC key F{i}md or F{i}Md: 0 automatic, 1 forced"));
            if rpm.is_none() {
                c.missing(col, "the SMC has no such key");
            }
            let mode = smc.key(&format!("F{i}md")).or_else(|| smc.key(&format!("F{i}Md")));
            if mode.is_none() {
                c.missing(col + 3, "the SMC has no such key");
            }
            self.fans.push(Fan { rpm, min: smc.key(&format!("F{i}Mn")), max: smc.key(&format!("F{i}Mx")), mode, col });
        }
        if n <= 0.0 {
            c.none(Group::Fans, "fan.rpm", "rpm", if n == 0.0 { "this machine has no fan" } else { "the SMC does not say how many fans there are" });
        }
        match smc.key("PSTR") {
            Some(k) if smc.read(k).is_some() => self.system_w = Some((k, c.add(Group::Fans, "power.system_w", "W", 1, "SMC key PSTR: the whole machine"))),
            _ => {
                c.none(Group::Fans, "power.system_w", "W", "the SMC has no key PSTR");
            }
        }
        for prefix in ["Tp", "Tg"] {
            let all: Vec<_> = smc.keys(prefix).into_iter().filter(|(_, k)| smc.read(*k).is_some_and(|t| (5.0..=130.0).contains(&t))).collect();
            let key = format!("temp.smc_{prefix}_max_c");
            if all.is_empty() {
                c.none(Group::Temps, &key, "C", format!("the SMC has no readable key {prefix}.."));
                continue;
            }
            let take = all.len().min(MAX_SENSORS);
            let some: Vec<_> = (0..take).map(|i| all[i * all.len() / take].clone()).collect();
            let names: Vec<_> = some.iter().map(|x| x.0.as_str()).collect();
            let col = c.add(Group::Temps, key, "C", 1, format!("hottest of {take} of the {} SMC keys {prefix}.. ({}); Apple does not document where they sit", all.len(), names.join(" ")));
            self.temps.push((some.iter().map(|x| x.1).collect(), col));
        }
        self.smc = Some(smc);
    }

    fn open_state(&mut self, c: &mut Cols) {
        self.state_cols = c.add(Group::Cpu, "thermal.pressure", "", 0, "nominal, moderate, heavy, trapping, sleeping");
        let mut tok = 0;
        if unsafe { notify_register_check(c"com.apple.system.thermalpressurelevel".as_ptr(), &mut tok) } == 0 {
            self.pressure = Some(tok);
        } else {
            c.missing(self.state_cols, "the system does not publish com.apple.system.thermalpressurelevel");
        }
        c.add(Group::State, "power.source", "", 0, "mains or battery");
        let i = c.add(Group::State, "power.mode", "", 0, "automatic, low or high: the setting for the power source in use");
        if self.power_prefs.is_none() {
            c.missing(i, "this system has no IOPMCopyActivePMPreferences");
        }
        // the mode in force, which powerd publishes; the columns above hold what is set
        let applied = c.add(Group::State, "power.applied", "", 0, "automatic, low or high: the mode macOS applies (notify states of powerd, documented for no program)");
        for (tok, name) in self.applied.iter_mut().zip([c"com.apple.system.highpowermode", c"com.apple.system.lowpowermode"]) {
            let mut t = 0;
            *tok = (unsafe { notify_register_check(name.as_ptr(), &mut t) } == 0).then_some(t);
        }
        if self.applied.contains(&None) {
            c.missing(applied, "the notify states of the power mode cannot be read");
        }
        self.keys.low_mode = Some(cfstr("LowPowerMode"));
        self.keys.high_mode = Some(cfstr("HighPowerMode"));
        self.space_cols = space_cols(c);
    }

    pub fn read(&mut self, g: Group, t: &Stamp, before: Option<&Stamp>, v: &mut [Val]) {
        let dt = before.map(|b| (t.up_ns - b.up_ns) as f64 / 1e9).filter(|d| *d > 1e-3);
        match g {
            Group::Cpu => self.read_cpu(dt, v),
            Group::GpuPower => self.gpu_power.read(t, dt, v),
            Group::Power => self.cpu_power.read(t, dt, v),
            Group::Gpu => self.read_gpu(v),
            Group::GpuProcs => self.read_gpu_procs(t, dt, v),
            Group::Run => self.run.read(self.flavor, &self.counts, dt, v),
            Group::Threads => self.run.read_threads(before.is_none()),
            Group::Procs => self.read_procs(t, dt, v),
            Group::Disk => self.read_disks(dt, v),
            Group::Mem => self.read_mem(dt, v),
            Group::Fans => self.read_fans(v),
            Group::Temps => self.read_temps(v),
            Group::State => self.read_state(v),
            Group::Space => read_space(&self.out_dir, self.space_cols, c"/System/Volumes/Data", v),
        }
    }

    fn read_cpu(&mut self, dt: Option<f64>, v: &mut [Val]) {
        let (mut n, mut info, mut cnt) = (0u32, std::ptr::null_mut::<u32>(), 0u32);
        let mut sum = [[0u64; 2]; 5];
        let mut good = true;
        unsafe {
            if host_processor_info(self.host, 2, &mut n, &mut info, &mut cnt) == 0 {
                let ticks = std::slice::from_raw_parts(info, cnt as usize);
                for (core, t) in self.cores.iter_mut().zip(ticks.chunks_exact(4)) {
                    // user, system, idle, nice; 32-bit counts of 10 ms that wrap
                    let (busy, idle) = (t[0].wrapping_add(t[1]).wrapping_add(t[3]), t[2]);
                    match (grew32(core.busy, busy), grew32(core.idle, idle)) {
                        (Some(b), Some(i)) => {
                            for s in [4, core.kind.min(3)] {
                                sum[s][0] += b;
                                sum[s][1] += i;
                            }
                        }
                        _ => good = false,
                    }
                    (core.busy, core.idle) = (busy, idle);
                }
                vm_deallocate(mach_task_self_, info as usize, cnt as usize * 4);
            } else {
                good = false;
            }
        }
        if dt.is_some() {
            self.busy_ticks += sum[4][0];
        }
        let pct = |s: [u64; 2]| Val::from((dt.is_some() && good && s[0] + s[1] > 0).then(|| 100.0 * s[0] as f64 / (s[0] + s[1]) as f64));
        v[self.cpu_cols[0]] = pct(sum[4]);
        for (i, c) in self.kind_cols.iter().enumerate().take(3) {
            v[*c] = pct(sum[i]);
        }
        let mut l = [0f64; 1];
        v[self.cpu_cols[1]] = Val::from((unsafe { libc::getloadavg(l.as_mut_ptr(), 1) } == 1).then_some(l[0]));
        if let Some(tok) = self.pressure {
            let mut s = 0;
            let ok = unsafe { notify_get_state(tok, &mut s) } == 0;
            v[self.state_cols] = match s {
                _ if !ok => Val::No,
                0 => Val::Word("nominal"),
                1 => Val::Word("moderate"),
                2 => Val::Word("heavy"),
                3 => Val::Word("trapping"),
                4 => Val::Word("sleeping"),
                _ => Val::No,
            };
        }
    }

    fn read_gpu(&mut self, v: &mut [Val]) {
        let Some(d) = self.keys.perf.as_ref().filter(|_| self.accel != 0).and_then(|k| prop(self.accel, k)) else { return };
        for (k, col, div) in &self.keys.gpu {
            v[*col] = Val::from(int(get(d.0, k)).map(|x| x as f64 / div));
        }
    }

    fn read_gpu_procs(&mut self, t: &Stamp, dt: Option<f64>, v: &mut [Val]) {
        self.gpu_use.clear();
        let (Some(k_use), Some(k_time), Some(k_who)) = (&self.keys.app_usage, &self.keys.gpu_time, &self.keys.creator) else { return };
        let mut it = 0;
        if self.accel == 0 || unsafe { IORegistryEntryGetChildIterator(self.accel, SERVICE.as_ptr(), &mut it) } != 0 {
            return;
        }
        self.round = self.round.wrapping_add(1);
        loop {
            let port = unsafe { IOIteratorNext(it) };
            if port == 0 {
                break;
            }
            // while a client is held here its port keeps its number: the same number is the same client
            let known = self.clients.iter().position(|c| c.port == port);
            let i = match known {
                Some(i) => {
                    unsafe { IOObjectRelease(port) };
                    i
                }
                None if self.clients.len() < MAX_CLIENTS => {
                    let mut b = [0u8; 128];
                    let w = prop(port, k_who);
                    let (pid, name) = w.as_ref().and_then(|w| text(w.0, &mut b)).and_then(creator).unwrap_or((-1, ""));
                    self.clients.push(Client { port, pid, total: 0, seen: 0, asked_ns: 0, quiet: 0, who: Who { name: Name::new(name.as_bytes()), ..Default::default() } });
                    self.clients.len() - 1
                }
                None => {
                    unsafe { IOObjectRelease(port) };
                    continue;
                }
            };
            let c = &mut self.clients[i];
            c.seen = self.round;
            if c.pid < 0 {
                continue; // not a user of the GPU: a service of the driver
            }
            // most clients draw nothing: those are asked in one reading of four, each at its own turn
            if c.quiet >= 2 && !self.table.ask_all && self.round.wrapping_add(port >> 8) % 4 != 0 {
                continue;
            }
            let Some(a) = prop(port, k_use).filter(|a| is_array(a.0)) else { continue };
            let mut total = 0u64;
            for k in 0..unsafe { CFArrayGetCount(a.0) } {
                total += int(get(unsafe { CFArrayGetValueAtIndex(a.0, k) }, k_time)).unwrap_or(0).max(0) as u64;
            }
            // a client not seen before began since the last reading, so all its time is new
            let ns = grew(c.total, total).unwrap_or(0);
            c.total = total;
            let since = if c.asked_ns > 0 { t.up_ns - c.asked_ns } else { 0 };
            c.asked_ns = t.up_ns;
            c.quiet = if ns < since / 2000 { c.quiet.saturating_add(1) } else { 0 };
            if dt.is_none() || ns == 0 {
                continue;
            }
            match self.gpu_use.iter_mut().find(|u| u.pid == c.pid) {
                Some(u) => {
                    u.ns += ns;
                    u.dt_ns = u.dt_ns.max(since);
                }
                None => {
                    if !c.who.known {
                        c.who = who(c.pid, c.who.name, self.responsible, self.run_pid, self.me);
                    }
                    self.gpu_use.push(GpuUse { pid: c.pid, ns, dt_ns: since, who: c.who });
                }
            }
        }
        let whole = unsafe { IOIteratorIsValid(it) } != 0;
        unsafe { IOObjectRelease(it) };
        if whole {
            // clients that are gone; a list that changed while it was read proves nothing about them
            let round = self.round;
            self.clients.retain(|c| {
                if c.seen != round {
                    unsafe { IOObjectRelease(c.port) };
                }
                c.seen == round
            });
        }
        let Some(dt) = dt else { return };
        self.gpu_use.sort_unstable_by_key(|u| std::cmp::Reverse(u.ns));
        v[self.gpu_cols[0]] = Val::Num(self.gpu_use.len() as f64);
        v[self.gpu_cols[1]] = Val::Num(self.gpu_use.iter().map(|u| u.ns as f64 / u.dt(dt)).sum::<f64>() / 1e7);
    }

    fn read_procs(&mut self, t: &Stamp, dt: Option<f64>, v: &mut [Val]) {
        let n = unsafe { libc::proc_listallpids(self.pids.as_mut_ptr() as *mut c_void, (self.pids.len() * 4) as c_int) };
        if n <= 0 {
            return;
        }
        let n = (n as usize).min(self.pids.len());
        self.pids[..n].sort_unstable();
        self.table.begin(t.up_ns);
        let mut at = 0;
        for i in 0..n {
            let pid = self.pids[i];
            if pid <= 0 {
                continue;
            }
            let old = self.table.before(&mut at, pid).map(|p| (p.start, p.family));
            let mut p = Proc { pid, ..Default::default() };
            if let Some((start, total)) = usage_of(pid, self.flavor, self.tick_ns) {
                (p.start, p.total, p.readable) = (start, total, true);
            }
            p.family = match old {
                // the family of a process does not change. One that is not ours has no start time to tell a pid used again
                // by, so its family is asked again now and then.
                Some((s, f)) if s == p.start && f != 0 && (p.readable || pid % 8 != (self.round % 8) as i32) => f,
                _ => {
                    let mut ids = [0u64; 5];
                    let r = unsafe { libc::proc_pidinfo(pid, 20, 1, ids.as_mut_ptr() as *mut c_void, 40) };
                    if r > 0 {
                        ids[0]
                    } else {
                        0
                    }
                }
            };
            self.table.see(p);
        }
        let (info, tick) = (self.family_info, self.tick_ns);
        self.table.end(|id| {
            let mut u = [0u64; 64];
            let r = unsafe { info?(id, u.as_mut_ptr() as *mut c_void, 512) };
            (r == 0).then(|| Usage { cpu_ns: (u[3] as f64 * tick) as u64, read: u[6], written: u[7], n: [u[31], u[32], u[35], u[36], 0, 0] })
        });
        let Some(dt) = dt else {
            self.busy_at_procs = self.busy_ticks;
            return;
        };
        let floor = (dt * 0.02 * 1e9) as u64;
        let (mut over, mut sum) = (0u32, 0u64);
        for p in &self.table.now {
            over += (p.delta.cpu_ns >= floor) as u32;
            sum += p.delta.cpu_ns;
        }
        for f in &self.table.fam {
            over += (f.rest.cpu_ns >= floor) as u32;
            sum += f.rest.cpu_ns;
        }
        v[self.proc_cols[0]] = Val::Num(over as f64);
        v[self.proc_cols[2]] = Val::Num(n as f64);
        let busy = (self.busy_ticks - self.busy_at_procs) as f64 * 1e7; // a tick is 10 ms
        v[self.proc_cols[1]] = Val::Num((busy - sum as f64).max(0.0) / dt / 1e7);
        self.busy_at_procs = self.busy_ticks;
    }

    /// Names are asked only for a process that gets a row, once.
    /// The command of the recording: all it does from its start is counted.
    pub fn started(&mut self, pid: i32, c: &mut Cols) {
        self.run_pid = pid;
        self.run_name = name_of(pid);
        self.run.started(pid, c, &self.counts);
    }

    /// The next readings leave no quiet client or family out.
    pub fn ask_all(&mut self, yes: bool) {
        self.table.ask_all = yes;
    }

    pub fn name_proc(&mut self, i: usize) -> Who {
        let (r, run, me) = (self.responsible, self.run_pid, self.me);
        let p = &mut self.table.now[i];
        if !p.who.known {
            p.who = who(p.pid, if p.pid == run { self.run_name } else { Name::default() }, r, run, me);
        }
        p.who
    }
    pub fn name_family(&mut self, i: usize) -> Who {
        let (r, run, me) = (self.responsible, self.run_pid, self.me);
        let f = &mut self.table.fam[i];
        if !f.who.known {
            f.who = who(f.lead, Name::default(), r, run, me);
        }
        f.who
    }
    pub fn cores(&self) -> usize {
        self.cores.len()
    }

    fn read_disks(&mut self, dt: Option<f64>, v: &mut [Val]) {
        let Some(k) = &self.keys.stats else { return };
        for d in &mut self.disks {
            let Some(p) = prop(d.port, k) else { continue }; // taken away: the cells stay empty
            let mut now = [0u64; 6];
            for (x, key) in now.iter_mut().zip(&self.keys.disk) {
                *x = int(get(p.0, key)).unwrap_or(0).max(0) as u64;
            }
            put_disk(d.col, &d.before, &now, dt, v);
            d.before = now;
        }
    }

    fn read_mem(&mut self, dt: Option<f64>, v: &mut [Val]) {
        let mut s: libc::vm_statistics64 = unsafe { std::mem::zeroed() };
        let mut n = (std::mem::size_of::<libc::vm_statistics64>() / 4) as u32;
        let page = unsafe { libc::vm_page_size } as f64;
        let i = self.mem_cols;
        if unsafe { host_statistics64(self.host, 4, &mut s as *mut _ as *mut c_void, &mut n) } == 0 {
            let mb = |p: u32| Val::Num(p as f64 * page / MB);
            v[i] = mb(s.free_count);
            v[i + 1] = mb(s.external_page_count);
            v[i + 2] = mb(s.compressor_page_count);
            for (k, now) in [s.swapins, s.swapouts].into_iter().enumerate() {
                v[i + 4 + k] = Val::from(dt.zip(grew(self.swaps[k], now)).map(|(dt, d)| d as f64 * page / MB / dt));
                self.swaps[k] = now;
            }
        }
        v[i + 3] = Val::from(sysctl::<[u64; 4]>(c"vm.swapusage").map(|u| u[2] as f64 / MB));
        v[i + 6] = match sysctl::<i32>(c"kern.memorystatus_vm_pressure_level") {
            Some(1) => Val::Word("normal"),
            Some(2) => Val::Word("warning"),
            Some(4) => Val::Word("critical"),
            _ => Val::No,
        };
    }

    fn read_fans(&mut self, v: &mut [Val]) {
        let Some(s) = &self.smc else { return };
        for f in &self.fans {
            for (k, key) in [f.rpm, f.min, f.max].into_iter().enumerate() {
                v[f.col + k] = Val::from(key.and_then(|k| s.read(k)));
            }
            v[f.col + 3] = match f.mode.and_then(|k| s.read(k)) {
                Some(0.0) => Val::Word("automatic"),
                Some(1.0) => Val::Word("forced"),
                x => Val::from(x),
            };
        }
        if let Some((k, col)) = self.system_w {
            v[col] = Val::from(s.read(k));
        }
    }

    fn read_temps(&mut self, v: &mut [Val]) {
        let Some(s) = &self.smc else { return };
        for (keys, col) in &self.temps {
            v[*col] = Val::from(keys.iter().filter_map(|k| s.read(*k)).reduce(f64::max));
        }
    }

    fn read_state(&mut self, v: &mut [Val]) {
        let [high, low] = self.applied.map(|tok| {
            let mut s = 0;
            tok.filter(|&t| unsafe { notify_get_state(t, &mut s) } == 0).map(|_| s)
        });
        v[self.state_cols + 3] = applied_mode(high, low);
        let info = Own::some(unsafe { IOPSCopyPowerSourcesInfo() });
        let src = info.as_ref().map(|i| unsafe { IOPSGetProvidingPowerSourceType(i.0) });
        let mut b = [0u8; 64];
        v[self.state_cols + 1] = match src.and_then(|s| text(s, &mut b)) {
            Some("AC Power") => Val::Word("mains"),
            Some("Battery Power") => Val::Word("battery"),
            Some("UPS Power") => Val::Word("ups"),
            _ => Val::No,
        };
        if let (Some(f), Some(src)) = (self.power_prefs, src.filter(|s| !s.is_null())) {
            let d = Own::some(unsafe { f() });
            let one = d.as_ref().map(|d| get(d.0, &Own(unsafe { CFRetain(src) })));
            let at = |k: &Option<Own>| k.as_ref().zip(one).and_then(|(k, o)| int(get(o, k)));
            v[self.state_cols + 2] = match one.map(|_| (at(&self.keys.low_mode), at(&self.keys.high_mode))) {
                Some((_, Some(1))) | Some((Some(2), _)) => Val::Word("high"),
                Some((Some(1), _)) => Val::Word("low"),
                Some((Some(0), _)) => Val::Word("automatic"),
                _ => Val::No,
            };
        }
    }
}

/// The mode in force from the two notify states. One that was not read, another value, or both on: no value.
fn applied_mode(high: Option<u64>, low: Option<u64>) -> Val {
    match (high, low) {
        (Some(1), Some(0)) => Val::Word("high"),
        (Some(0), Some(1)) => Val::Word("low"),
        (Some(0), Some(0)) => Val::Word("automatic"),
        _ => Val::No,
    }
}

fn who(pid: i32, known: Name, responsible: Option<Responsible>, run: i32, me: i32) -> Who {
    let own = name_of(pid);
    let mut w = Who { name: if own.is_empty() { known } else { own }, known: true, ..Default::default() };
    if let Some(f) = responsible {
        let r = unsafe { f(pid) };
        if r > 0 && r != pid {
            w.owner = name_of(r);
        }
    }
    w.role = if pid == me { Role::Recorder } else { Role::Other };
    let mut p = pid;
    for _ in 0..32 {
        if w.role == Role::Other && run > 0 && p == run {
            w.role = Role::Run;
        }
        if p <= 1 {
            break;
        }
        p = parent(p);
    }
    w
}

/// Model and system, for the head of a file. Not the name of the machine.
pub fn about() -> Vec<(&'static str, String)> {
    let t = |k: &CStr| sysctl_text(k).unwrap_or_else(|| "unknown".into());
    vec![("chip", t(c"machdep.cpu.brand_string")), ("model", t(c"hw.model")), ("os", format!("macOS {} ({})", t(c"kern.osproductversion"), t(c"kern.osversion")))]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_cpu_counter_that_stands_still_is_no_value_and_never_0_w() {
        let mut still = [Some(0.0), Some(0.0), Some(0.0)];
        unless_still(&mut still);
        assert_eq!(still, [None; 3]);
        let mut moves = [Some(3.5), Some(0.0), Some(0.4)];
        unless_still(&mut moves);
        assert_eq!(moves, [Some(3.5), Some(0.0), Some(0.4)], "an idle neural engine is a real 0");
    }

    #[test]
    fn channel_names_of_clusters() {
        let c = |s| cluster_of(s).map(|(l, n)| format!("{l}{n}"));
        assert_eq!(c("PCPU"), Some("P".into()));
        assert_eq!(c("MCPU1"), Some("M1".into()));
        assert_eq!(c("DIE_1_ECPU"), Some("E1.".into()));
        assert_eq!((c("PCPM"), c("MCPM0")), (Some("P".into()), Some("M0".into())));
        for other in ["PCPM_IDLE", "GPUPH", "PCPU DTL", "PACC", ""] {
            assert_eq!(c(other), None, "{other}");
        }
    }

    #[test]
    fn a_counter_that_is_published_late_is_not_zero_watts() {
        let mut e = Energy { chans: vec![(0, 1e-3)], now: vec![5000], before: vec![0], since_ns: 0, least_ns: ENERGY_LEAST_NS, col: 0, cpu: true };
        let s = 1_000_000_000;
        assert_eq!(e.watts(100 * s), None, "the first reading is only a start");
        assert_eq!(e.watts(101 * s), None, "it stood still: no value, and not 0 W");
        e.now[0] = 45_000;
        assert_eq!(e.watts(102 * s), None, "too short to be true");
        e.now[0] = 105_000;
        assert_eq!(e.watts(110 * s), Some(10.0), "over the whole time since the last value");
        e.now[0] = 1000;
        assert_eq!(e.watts(120 * s), None, "a counter that fell");
        e.now[0] = 21_000;
        assert_eq!(e.watts(130 * s), Some(2.0));
    }

    #[test]
    fn kinds_take_the_names_the_system_gives() {
        let l = |v: &[&str]| v.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert_eq!(kind_name('M', &['M', 'P'], &l(&["super", "performance"])), "performance");
        assert_eq!(kind_name('E', &['E', 'P'], &l(&["performance", "efficiency"])), "efficiency");
        assert_eq!(kind_name('E', &['E', 'P'], &l(&["one"])), "ecores");
    }

    #[test]
    fn the_applied_power_mode_is_never_guessed() {
        assert!(applied_mode(Some(1), Some(0)) == Val::Word("high"));
        assert!(applied_mode(Some(0), Some(1)) == Val::Word("low"));
        assert!(applied_mode(Some(0), Some(0)) == Val::Word("automatic"));
        for (h, l) in [(None, Some(0)), (Some(0), None), (Some(1), Some(1)), (Some(2), Some(0))] {
            assert!(applied_mode(h, l) == Val::No, "{h:?} {l:?}");
        }
    }

    #[test]
    fn who_made_a_gpu_client() {
        assert_eq!(creator("pid 467, WindowServer"), Some((467, "WindowServer")));
        assert_eq!(creator("pid 9, A, B"), Some((9, "A, B")));
        assert_eq!(creator("WindowServer"), None);
    }
}
