//! The watched program: its processes and their threads, and what they executed since the last reading. macOS keeps the
//! instructions and cycles of every process and thread itself, so reading them costs the program nothing.

use crate::cols::*;
use crate::os::usage_of;
use crate::procs::Usage;
use std::ffi::{c_int, c_void};

const MAX_MEMBERS: usize = 1024;
const MAX_THREADS: usize = 4096;
/// `PROC_PIDTHREADCOUNTS`: not in Apple's headers, but in the source of the kernel. Its answer is a count of core kinds and then
/// for each kind, the fastest first: instructions, cycles, user time, system time, energy.
const THREAD_COUNTS: c_int = 34;

struct Member {
    pid: i32,
    start: u64,
    total: Usage,
    seen: bool,
}

#[derive(Clone, Copy, Default)]
pub struct Thread {
    pub pid: i32,
    pub tid: u64,
    pub total: Usage,
    pub delta: Usage,
}

pub struct Run {
    pid: i32,
    /// The recorder started it, so all it did belongs to the recording, also before the first reading.
    ours: bool,
    members: Vec<Member>,
    kids: Vec<i32>,
    pub threads: Vec<Thread>,
    old: Vec<Thread>,
    ids: Vec<u64>,
    /// What the last reading found.
    pub delta: Usage,
    pub alive: usize,
    cols: usize,
    tick_ns: f64,
}

impl Run {
    pub fn open(c: &mut Cols, pid: i32, counts: Result<bool, String>, tick_ns: f64) -> Run {
        let g = Group::Run;
        let cols = c.add(g, "run.instructions_g_s", "G/s", 4, "instructions executed by the watched program and what it started, all threads, user and kernel; a child that ends takes its last interval with it");
        c.add(g, "run.cycles_g_s", "G/s", 4, "core cycles of the same; they stand still while a thread waits");
        c.add(g, "run.ipc", "", 3, "instructions for each cycle");
        c.add(g, "run.fast_instructions_pct", "%", 1, "share of the instructions on the fastest kind of core");
        c.add(g, "run.cpu_pct", "% of a core", 1, "");
        c.add(g, "run.energy_w", "W", 3, "energy on the processor that macOS bills to the watched program and what it started (rusage ri_energy_nj); not the GPU, memory, or work that a service of the system does for it");
        c.add(g, "run.fast_energy_pct", "%", 1, "share of that energy on the fastest kind of core");
        let why = match (&counts, pid) {
            (_, p) if p <= 0 => Some("no program is watched: give record a command or --pid".to_string()),
            (Err(w), _) => Some(w.clone()),
            _ => None,
        };
        for i in 0..7 {
            match &why {
                Some(w) if i != 4 || pid <= 0 => c.missing(cols + i, w.clone()),
                _ => {}
            }
        }
        if counts == Ok(false) {
            c.missing(cols + 3, "this system does not count by kind of core");
            c.missing(cols + 5, "this system does not bill energy by program");
            c.missing(cols + 6, "this system does not bill energy by program");
        }
        Run {
            pid,
            ours: false,
            members: Vec::with_capacity(MAX_MEMBERS),
            kids: vec![0; MAX_MEMBERS],
            threads: Vec::with_capacity(MAX_THREADS),
            old: Vec::with_capacity(MAX_THREADS),
            ids: vec![0; MAX_THREADS],
            delta: Usage::default(),
            alive: 0,
            cols,
            tick_ns,
        }
    }

    pub fn started(&mut self, pid: i32, c: &mut Cols, counts: &Result<bool, String>) {
        (self.pid, self.ours) = (pid, true);
        for i in 0..7 {
            c.cols[self.cols + i].why = counts.as_ref().err().filter(|_| i != 4).cloned();
        }
        if *counts == Ok(false) {
            c.missing(self.cols + 3, "this system does not count by kind of core");
            c.missing(self.cols + 5, "this system does not bill energy by program");
            c.missing(self.cols + 6, "this system does not bill energy by program");
        }
    }

    pub fn watched(&self) -> bool {
        self.pid > 0
    }

    fn join(&mut self, pid: i32) {
        if self.members.len() < MAX_MEMBERS && self.members.iter().all(|m| m.pid != pid) {
            self.members.push(Member { pid, start: 0, total: Usage::default(), seen: false });
        }
    }

    /// The processes: children of members join, and stay when their parent ends.
    pub fn read(&mut self, flavor: c_int, counts: &Result<bool, String>, dt: Option<f64>, v: &mut [Val]) {
        self.delta = Usage::default();
        if self.pid <= 0 {
            return;
        }
        let first = self.members.is_empty();
        self.join(self.pid);
        let mut i = 0;
        while i < self.members.len() {
            let n = unsafe { libc::proc_listpids(6, self.members[i].pid as u32, self.kids.as_mut_ptr() as *mut c_void, (self.kids.len() * 4) as c_int) };
            for k in 0..(n.max(0) as usize / 4).min(self.kids.len()) {
                if self.kids[k] > 0 {
                    self.join(self.kids[k]);
                }
            }
            i += 1;
        }
        let (tick, ours) = (self.tick_ns, self.ours);
        let sum = &mut self.delta;
        self.members.retain_mut(|m| {
            // a command of ours that has ended still answers until it is waited for: its last instructions are counted too
            let Some((start, now)) = usage_of(m.pid, flavor, tick) else { return false };
            if m.seen && m.start != start {
                return false; // the pid belongs to another process now
            }
            if m.seen {
                sum.add(now.since(m.total));
            } else if !first || ours {
                sum.add(now);
            }
            (m.start, m.total, m.seen) = (start, now, true);
            true
        });
        self.alive = self.members.len();
        let Some(dt) = dt else {
            if ours {
                self.members.clear(); // what it did before this first reading belongs to the first row
            }
            return;
        };
        let d = &self.delta;
        if counts.is_ok() {
            v[self.cols] = Val::Num(d.n[0] as f64 / dt / 1e9);
            v[self.cols + 1] = Val::Num(d.n[1] as f64 / dt / 1e9);
            v[self.cols + 2] = Val::from((d.n[1] > 0).then(|| d.n[0] as f64 / d.n[1] as f64));
            v[self.cols + 3] = Val::from((d.n[0] > 0 && *counts == Ok(true)).then(|| 100.0 * d.n[2] as f64 / d.n[0] as f64));
        }
        v[self.cols + 4] = Val::Num(d.cpu_ns as f64 / dt / 1e7);
        // no energy beside counted instructions is not 0 W: nothing is billed here
        v[self.cols + 5] = Val::from((d.n[4] > 0).then(|| d.n[4] as f64 / dt / 1e9));
        v[self.cols + 6] = Val::from((d.n[4] > 0).then(|| 100.0 * d.n[5] as f64 / d.n[4] as f64));
    }

    /// The threads of the members, the busiest first.
    pub fn read_threads(&mut self, first: bool) {
        std::mem::swap(&mut self.threads, &mut self.old);
        self.threads.clear();
        self.old.sort_unstable_by_key(|t| t.tid);
        for m in &self.members {
            let n = unsafe { libc::proc_pidinfo(m.pid, 28, 0, self.ids.as_mut_ptr() as *mut c_void, (self.ids.len() * 8) as c_int) };
            for &tid in &self.ids[..(n.max(0) as usize / 8).min(self.ids.len())] {
                let mut b = [0u64; 64];
                let n = unsafe { libc::proc_pidinfo(m.pid, THREAD_COUNTS, tid, b.as_mut_ptr() as *mut c_void, 512) };
                let Some(total) = thread_usage(&b, n.max(0) as usize, self.tick_ns) else { continue };
                if self.threads.len() == self.threads.capacity() {
                    break;
                }
                let old = self.old.binary_search_by_key(&tid, |t| t.tid).ok().map(|i| self.old[i].total);
                let delta = match old {
                    Some(o) => total.since(o),
                    None if first => Usage::default(),
                    None => total,
                };
                self.threads.push(Thread { pid: m.pid, tid, total, delta });
            }
        }
        if first && self.ours {
            self.threads.clear();
        }
        self.threads.sort_unstable_by_key(|t| std::cmp::Reverse((t.delta.n[1], t.delta.cpu_ns)));
    }
}

/// The answer of `THREAD_COUNTS`: one block of five numbers for each kind of core, the fastest first.
fn thread_usage(b: &[u64], bytes: usize, tick_ns: f64) -> Option<Usage> {
    let kinds = (b[0] & 0xffff) as usize;
    if !(1..=8).contains(&kinds) || bytes < 8 + kinds * 40 {
        return None;
    }
    let mut u = Usage::default();
    for (k, c) in b[1..].chunks_exact(5).take(kinds).enumerate() {
        u.n[0] += c[0];
        u.n[1] += c[1];
        u.n[4] += c[4];
        if k == 0 {
            (u.n[2], u.n[3], u.n[5]) = (c[0], c[1], c[4]);
        }
        u.cpu_ns += ((c[2] + c[3]) as f64 * tick_ns) as u64;
    }
    Some(u)
}

pub fn thread_name(pid: i32, tid: u64) -> Name {
    let mut b = [0u8; 112];
    let n = unsafe { libc::proc_pidinfo(pid, 15, tid, b.as_mut_ptr() as *mut c_void, 112) };
    if n == 112 {
        Name::new(&b[48..])
    } else {
        Name::default()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_counts_of_a_thread_by_kind_of_core() {
        let mut b = [0u64; 64];
        b[..11].copy_from_slice(&[2, 100, 50, 6, 3, 999, 40, 40, 1, 2, 999]);
        let u = thread_usage(&b, 88, 2.0).unwrap();
        assert_eq!((u.n, u.cpu_ns), ([140, 90, 100, 50, 1998, 999], 24));
        assert!(thread_usage(&b, 40, 2.0).is_none(), "an answer that is too short");
        b[0] = 0;
        assert!(thread_usage(&b, 88, 2.0).is_none());
    }
}
