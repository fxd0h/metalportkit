//! What /proc and /sys give on Linux without root. What they do not give (energy counters are for root only, GPU time by
//! process has no common place) is a column with its reason.

use crate::cols::*;
use crate::common::*;
use crate::procs::{grew, Proc, Role, Table, Usage, Who, MAX_PROCS};
use crate::Stamp;
use std::ffi::CString;
use std::fmt::Write;

#[derive(Clone, Copy, Default)]
pub struct GpuUse {
    pub pid: i32,
    pub ns: u64,
    pub who: Who,
}

impl GpuUse {
    pub fn dt(&self, dt: f64) -> f64 {
        dt
    }
}

struct Disk {
    name: String,
    before: [u64; 6],
    col: usize,
}

pub struct Machine {
    pub table: Table,
    pub gpu_use: Vec<GpuUse>,
    pub run_pid: i32,
    me: i32,
    buf: Vec<u8>,
    pids: Vec<i32>,
    path: Buf,
    tick_ns: f64,
    cores: usize,
    cpu_col: usize,
    mhz: Vec<CString>,
    mhz_col: usize,
    cpu: [u64; 2],
    busy_ns: f64,
    busy_at_procs: f64,
    proc_cols: usize,
    gpu: Vec<(CString, usize, f64)>,
    disks: Vec<Disk>,
    mem_col: usize,
    swaps: [u64; 2],
    fans: Vec<(CString, usize)>,
    temps: Vec<(CString, usize)>,
    mains: Option<CString>,
    state_col: usize,
    space_col: usize,
    out_dir: CString,
}

/// Read a small file into a buffer of ours. Returns the text, or None.
fn slurp<'a>(path: &std::ffi::CStr, buf: &'a mut [u8]) -> Option<&'a str> {
    unsafe {
        let fd = libc::open(path.as_ptr(), libc::O_RDONLY | libc::O_CLOEXEC);
        if fd < 0 {
            return None;
        }
        let mut n = 0;
        while n < buf.len() {
            let r = libc::read(fd, buf[n..].as_mut_ptr() as *mut libc::c_void, buf.len() - n);
            if r <= 0 {
                break;
            }
            n += r as usize;
        }
        libc::close(fd);
        let b = &buf[..n];
        match std::str::from_utf8(b) {
            Ok(s) => Some(s),
            Err(e) => std::str::from_utf8(&b[..e.valid_up_to()]).ok(),
        }
    }
}

fn number(path: &std::ffi::CStr, buf: &mut [u8]) -> Option<f64> {
    slurp(path, buf)?.trim().parse().ok()
}

fn field(s: &str, key: &str) -> Option<u64> {
    s.lines().find_map(|l| l.strip_prefix(key))?.split_whitespace().next()?.trim_end_matches(':').parse().ok()
}

/// (name, user + system ticks, start tick, parent) of `/proc/PID/stat`. The name may hold spaces and brackets.
pub fn stat(s: &str) -> Option<(&str, u64, u64, i32)> {
    let (a, b) = (s.find('(')?, s.rfind(')')?);
    let mut f = s.get(b + 2..)?.split(' ');
    let parent = f.nth(1)?.parse().ok()?;
    let user: u64 = f.nth(9)?.parse().ok()?;
    let system: u64 = f.next()?.parse().ok()?;
    let start = f.nth(6)?.parse().ok()?;
    Some((s.get(a + 1..b)?, user + system, start, parent))
}

fn c(s: &std::path::Path) -> Option<CString> {
    CString::new(s.to_str()?).ok()
}

fn list(dir: &str) -> Vec<std::path::PathBuf> {
    let mut v: Vec<_> = std::fs::read_dir(dir).map(|d| d.flatten().map(|e| e.path()).collect()).unwrap_or_default();
    v.sort();
    v
}

impl Machine {
    pub fn open(k: &mut Cols, run_pid: i32, out_dir: &str) -> Machine {
        let mut m = Machine {
            table: Table::default(),
            gpu_use: Vec::new(),
            run_pid,
            me: std::process::id() as i32,
            buf: vec![0; 1 << 16],
            pids: Vec::with_capacity(MAX_PROCS),
            path: Buf::new(64),
            tick_ns: 1e9 / (unsafe { libc::sysconf(libc::_SC_CLK_TCK) }).max(1) as f64,
            cores: (unsafe { libc::sysconf(libc::_SC_NPROCESSORS_ONLN) }).max(1) as usize,
            cpu_col: 0,
            mhz: Vec::new(),
            mhz_col: 0,
            cpu: [0; 2],
            busy_ns: 0.0,
            busy_at_procs: 0.0,
            proc_cols: 0,
            gpu: Vec::new(),
            disks: Vec::new(),
            mem_col: 0,
            swaps: [0; 2],
            fans: Vec::new(),
            temps: Vec::new(),
            mains: None,
            state_col: 0,
            space_col: 0,
            out_dir: CString::new(out_dir).unwrap_or_default(),
        };
        m.cpu_col = k.add(Group::Cpu, "cpu.busy_pct", "%", 1, "all cores together, 100 = every core busy");
        k.add(Group::Cpu, "cpu.load1", "threads", 2, "load average of one minute");
        for i in 0..m.cores {
            m.mhz.extend(c(std::path::Path::new(&format!("/sys/devices/system/cpu/cpu{i}/cpufreq/scaling_cur_freq"))).filter(|p| number(p, &mut [0; 64]).is_some()));
        }
        m.mhz_col = k.add(Group::Cpu, "cpu.mhz", "MHz", 0, "mean of scaling_cur_freq over the cores at the moment of the sample");
        if m.mhz.is_empty() {
            k.missing(m.mhz_col, "the kernel has no cpufreq files here");
        }
        for key in ["power.cpu_w", "power.gpu_w", "power.system_w"] {
            k.none(Group::Power, key, "W", "the energy counters of Linux are for root only, or not there");
        }
        for card in list("/sys/class/drm") {
            let d = card.join("device");
            if card.file_name().and_then(|n| n.to_str()).is_some_and(|n| n.starts_with("card") && !n.contains('-')) {
                for (f, key, u, div) in [("gpu_busy_percent", "gpu.device_pct", "%", 1.0), ("mem_info_vram_used", "gpu.mem_used_mb", "MB", 1e6)] {
                    if let Some(p) = c(&d.join(f)).filter(|p| m.gpu.iter().all(|g| k.cols[g.1].key != key) && number(p, &mut [0; 64]).is_some()) {
                        m.gpu.push((p, k.add(Group::Gpu, key, u, 0, format!("sysfs {f}")), div));
                    }
                }
            }
        }
        if m.gpu.is_empty() {
            k.none(Group::Gpu, "gpu.device_pct", "%", "no GPU driver here gives gpu_busy_percent in sysfs");
        }
        k.none(Group::GpuProcs, "gpu.procs", "processes", "Linux has no common place for the GPU time of a process");
        for key in ["run.instructions_g_s", "run.cycles_g_s", "run.ipc"] {
            k.none(Group::Run, key, "", "not read on Linux: perf_event_open would have to be allowed");
        }
        m.proc_cols = k.add(Group::Procs, "cpu.procs", "processes", 0, "processes over 2 % of one core since the last reading");
        k.add(Group::Procs, "cpu.no_name_pct", "% of a core", 1, "CPU time that no process explains: the kernel, and processes that ended");
        k.add(Group::Procs, "procs", "processes", 0, "all processes");
        for d in list("/sys/block") {
            let name = d.file_name().and_then(|n| n.to_str()).unwrap_or("").to_string();
            if d.join("device").exists() {
                let col = disk_cols(k, &name, "");
                m.disks.push(Disk { name, before: [0; 6], col });
            }
        }
        if m.disks.is_empty() {
            k.none(Group::Disk, "disk.NAME.read_mbs", "MB/s", "no physical disk in /sys/block");
        }
        m.mem_col = mem_cols(k);
        k.missing(m.mem_col + 2, "Linux keeps compressed memory only with zram or zswap, which are not read");
        k.missing(m.mem_col + 6, "Linux has no such level");
        for h in list("/sys/class/hwmon") {
            for f in list(h.to_str().unwrap_or("")) {
                let n = f.file_name().and_then(|n| n.to_str()).unwrap_or("").to_string();
                if n.starts_with("fan") && n.ends_with("_input") {
                    let i = k.add(Group::Fans, format!("fan{}.rpm", m.fans.len()), "rpm", 0, f.display().to_string());
                    m.fans.extend(c(&f).map(|p| (p, i)));
                }
            }
        }
        if m.fans.is_empty() {
            k.none(Group::Fans, "fan.rpm", "rpm", "no fan in /sys/class/hwmon");
        }
        for z in list("/sys/class/thermal") {
            let kind = std::fs::read_to_string(z.join("type")).unwrap_or_default();
            if let Some(p) = c(&z.join("temp")).filter(|p| number(p, &mut [0; 64]).is_some()) {
                let i = k.add(Group::Temps, format!("temp.zone{}_c", m.temps.len()), "C", 1, format!("thermal zone \"{}\"", kind.trim()));
                m.temps.push((p, i));
            }
        }
        if m.temps.is_empty() {
            k.none(Group::Temps, "temp.zone_c", "C", "no thermal zone in /sys/class/thermal");
        }
        k.none(Group::Cpu, "thermal.pressure", "", "Linux has no such level");
        m.state_col = k.add(Group::State, "power.source", "", 0, "mains or battery");
        m.mains = list("/sys/class/power_supply").iter().filter(|p| std::fs::read_to_string(p.join("type")).is_ok_and(|t| t.trim() == "Mains")).find_map(|p| c(&p.join("online")));
        if m.mains.is_none() {
            k.missing(m.state_col, "no mains adapter in /sys/class/power_supply");
        }
        k.none(Group::State, "power.mode", "", "not read on Linux");
        k.none(Group::State, "power.applied", "", "not read on Linux");
        m.space_col = space_cols(k);
        m
    }

    pub fn read(&mut self, g: Group, t: &Stamp, before: Option<&Stamp>, v: &mut [Val]) {
        let dt = before.map(|b| (t.up_ns - b.up_ns) as f64 / 1e9).filter(|d| *d > 1e-3);
        match g {
            Group::Cpu => self.read_cpu(dt, v),
            Group::Gpu => {
                for (p, col, div) in &self.gpu {
                    v[*col] = Val::from(number(p, &mut self.buf).map(|x| x / div));
                }
            }
            Group::Procs => self.read_procs(t, dt, v),
            Group::Disk => self.read_disks(dt, v),
            Group::Mem => self.read_mem(dt, v),
            Group::Fans => {
                for (p, col) in &self.fans {
                    v[*col] = Val::from(number(p, &mut self.buf));
                }
            }
            Group::Temps => {
                for (p, col) in &self.temps {
                    v[*col] = Val::from(number(p, &mut self.buf).map(|x| x / 1000.0));
                }
            }
            Group::State => {
                if let Some(p) = &self.mains {
                    v[self.state_col] = match number(p, &mut self.buf) {
                        Some(1.0) => Val::Word("mains"),
                        Some(0.0) => Val::Word("battery"),
                        _ => Val::No,
                    };
                }
            }
            Group::Space => read_space(&self.out_dir, self.space_col, c"/", v),
            Group::Power | Group::GpuPower | Group::GpuProcs | Group::Run | Group::Threads => {}
        }
    }

    fn read_cpu(&mut self, dt: Option<f64>, v: &mut [Val]) {
        if let Some(s) = slurp(c"/proc/stat", &mut self.buf) {
            // user nice system idle iowait irq softirq steal
            let mut t = [0u64; 8];
            for (x, w) in t.iter_mut().zip(s.lines().next().unwrap_or("").split_whitespace().skip(1)) {
                *x = w.parse().unwrap_or(0);
            }
            let now = [t[0] + t[1] + t[2] + t[5] + t[6] + t[7], t[3] + t[4]];
            if let (Some(_), Some(b), Some(i)) = (dt, grew(self.cpu[0], now[0]), grew(self.cpu[1], now[1])) {
                self.busy_ns += b as f64 * self.tick_ns;
                v[self.cpu_col] = Val::from((b + i > 0).then(|| 100.0 * b as f64 / (b + i) as f64));
            }
            self.cpu = now;
        }
        v[self.cpu_col + 1] = Val::from(slurp(c"/proc/loadavg", &mut self.buf).and_then(|s| s.split(' ').next()?.parse().ok()));
        let (mut sum, mut n) = (0.0, 0.0);
        for p in &self.mhz {
            if let Some(x) = number(p, &mut self.buf) {
                (sum, n) = (sum + x / 1000.0, n + 1.0);
            }
        }
        v[self.mhz_col] = Val::from((n > 0.0).then(|| sum / n));
    }

    fn path(p: &mut Buf, pid: i32, file: &str) {
        p.clear();
        let _ = write!(p, "/proc/{pid}/{file}\0");
    }

    fn read_procs(&mut self, t: &Stamp, dt: Option<f64>, v: &mut [Val]) {
        self.pids.clear();
        unsafe {
            let d = libc::opendir(c"/proc".as_ptr());
            if d.is_null() {
                return;
            }
            loop {
                let e = libc::readdir(d);
                if e.is_null() {
                    break;
                }
                let name = std::ffi::CStr::from_ptr((*e).d_name.as_ptr());
                if let Some(pid) = name.to_str().ok().and_then(|s| s.parse().ok()) {
                    if self.pids.len() < self.pids.capacity() {
                        self.pids.push(pid);
                    }
                }
            }
            libc::closedir(d);
        }
        self.pids.sort_unstable();
        self.table.begin(t.up_ns);
        for i in 0..self.pids.len() {
            let pid = self.pids[i];
            let mut p = Proc { pid, ..Default::default() };
            Self::path(&mut self.path, pid, "stat");
            let Ok(path) = std::ffi::CStr::from_bytes_with_nul(self.path.bytes()) else { continue };
            // a process that ended since the list was read is not there any more
            let Some((_, ticks, start, _)) = slurp(path, &mut self.buf).and_then(stat) else { continue };
            (p.start, p.readable, p.total.cpu_ns) = (start, true, (ticks as f64 * self.tick_ns) as u64);
            Self::path(&mut self.path, pid, "io");
            if let Some(s) = std::ffi::CStr::from_bytes_with_nul(self.path.bytes()).ok().and_then(|f| slurp(f, &mut self.buf)) {
                p.total.read = field(s, "read_bytes:").unwrap_or(0);
                p.total.written = field(s, "write_bytes:").unwrap_or(0);
            }
            self.table.see(p);
        }
        self.table.end(|_| None::<Usage>);
        if let Some(dt) = dt {
            let floor = (dt * 0.02 * 1e9) as u64;
            let sum: u64 = self.table.now.iter().map(|p| p.delta.cpu_ns).sum();
            v[self.proc_cols] = Val::Num(self.table.now.iter().filter(|p| p.delta.cpu_ns >= floor).count() as f64);
            v[self.proc_cols + 1] = Val::Num((self.busy_ns - self.busy_at_procs - sum as f64).max(0.0) / dt / 1e7);
            v[self.proc_cols + 2] = Val::Num(self.pids.len() as f64);
        }
        self.busy_at_procs = self.busy_ns;
    }

    pub fn started(&mut self, pid: i32, _: &mut Cols) {
        self.run_pid = pid;
    }
    pub fn ask_all(&mut self, _: bool) {}

    pub fn name_proc(&mut self, i: usize) -> Who {
        let pid = self.table.now[i].pid;
        if !self.table.now[i].who.known {
            let mut w = Who { known: true, ..Default::default() };
            let mut p = pid;
            for depth in 0..32 {
                if p <= 0 {
                    break;
                }
                if p == self.run_pid {
                    w.role = Role::Run;
                }
                Self::path(&mut self.path, p, "stat");
                let Some((name, _, _, up)) = std::ffi::CStr::from_bytes_with_nul(self.path.bytes()).ok().and_then(|f| slurp(f, &mut self.buf)).and_then(stat) else { break };
                if depth == 0 {
                    w.name = Name::new(name.as_bytes());
                }
                p = up;
            }
            if pid == self.me {
                w.role = Role::Recorder;
            }
            self.table.now[i].who = w;
        }
        self.table.now[i].who
    }
    pub fn name_family(&mut self, _: usize) -> Who {
        Who::default()
    }
    pub fn cores(&self) -> usize {
        self.cores
    }

    fn read_disks(&mut self, dt: Option<f64>, v: &mut [Val]) {
        let Some(s) = slurp(c"/proc/diskstats", &mut self.buf) else { return };
        for l in s.lines() {
            let mut w = l.split_whitespace().skip(2);
            let Some(name) = w.next() else { continue };
            let Some(d) = self.disks.iter_mut().find(|d| d.name == name) else { continue };
            let mut f = [0u64; 11];
            for (x, t) in f.iter_mut().zip(w) {
                *x = t.parse().unwrap_or(0);
            }
            // sectors of 512 bytes; the tenth field is the time with work under way, in ms
            let now = [f[2] * 512, f[6] * 512, f[0], f[4], f[9] * 1_000_000, 0];
            put_disk(d.col, &d.before, &now, dt, v);
            d.before = now;
        }
    }

    fn read_mem(&mut self, dt: Option<f64>, v: &mut [Val]) {
        let i = self.mem_col;
        if let Some(s) = slurp(c"/proc/meminfo", &mut self.buf) {
            let mb = |k| field(s, k).map(|x| x as f64 * 1024.0 / 1e6);
            v[i] = Val::from(mb("MemFree:"));
            v[i + 1] = Val::from(mb("Cached:"));
            v[i + 3] = Val::from(mb("SwapTotal:").zip(mb("SwapFree:")).map(|(a, b)| a - b));
        }
        if let Some(s) = slurp(c"/proc/vmstat", &mut self.buf) {
            for (k, key) in ["pswpin ", "pswpout "].into_iter().enumerate() {
                if let Some(now) = field(s, key) {
                    v[i + 4 + k] = Val::from(dt.zip(grew(self.swaps[k], now)).map(|(dt, d)| d as f64 * 4096.0 / 1e6 / dt));
                    self.swaps[k] = now;
                }
            }
        }
    }
}

pub fn about() -> Vec<(&'static str, String)> {
    let os = std::fs::read_to_string("/proc/sys/kernel/osrelease").unwrap_or_default();
    let cpu = std::fs::read_to_string("/proc/cpuinfo").unwrap_or_default();
    let chip = cpu.lines().find(|l| l.starts_with("model name")).and_then(|l| l.split(": ").nth(1)).unwrap_or("unknown");
    vec![("chip", chip.to_string()), ("os", format!("Linux {}", os.trim()))]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_stat_line_with_a_difficult_name() {
        let s = "42 (a) b (c) S 7 42 42 0 -1 4194560 100 0 0 0 30 12 0 0 20 0 1 0 5555 1000 10 184";
        assert_eq!(stat(s), Some(("a) b (c", 42, 5555, 7)));
        assert_eq!(stat("42 (x"), None);
    }

    #[test]
    fn a_field_of_a_table() {
        assert_eq!(field("rchar: 5\nread_bytes: 4096\n", "read_bytes:"), Some(4096));
        assert_eq!(field("rchar: 5\n", "read_bytes:"), None);
    }
}
