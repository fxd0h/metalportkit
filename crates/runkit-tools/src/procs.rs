//! Which process used what since the last reading. Counters that only grow are turned into differences here, with the cases
//! that spoil them: a process that ended, a process id used again, a counter that fell or wrapped. No system calls: the
//! platform files fill the tables, so every case has a test.

use crate::cols::Name;

pub const MAX_PROCS: usize = 8192;

/// The growth of a counter that only grows. A counter that fell was started again: the growth is not known.
pub fn grew(before: u64, now: u64) -> Option<u64> {
    now.checked_sub(before)
}

/// The growth of a 32-bit counter that wraps. Growth over half its range is a fall, not a wrap.
pub fn grew32(before: u32, now: u32) -> Option<u64> {
    let d = now.wrapping_sub(before);
    (d < 1 << 31).then_some(d as u64)
}

#[derive(Clone, Copy, Default, PartialEq, Debug)]
pub struct Usage {
    pub cpu_ns: u64,
    pub read: u64,
    pub written: u64,
    /// Instructions, cycles, and the part of both on the fastest kind of core; then the energy on the processor in nJ and the
    /// part of it on that kind (0 = not billed here).
    pub n: [u64; 6],
}

impl Usage {
    /// Growth of each counter; one that fell counts as nothing, because what it did is not known.
    pub fn since(self, before: Usage) -> Usage {
        let d = |a, b| grew(a, b).unwrap_or(0);
        Usage { cpu_ns: d(before.cpu_ns, self.cpu_ns), read: d(before.read, self.read), written: d(before.written, self.written), n: std::array::from_fn(|i| d(before.n[i], self.n[i])) }
    }
    pub fn add(&mut self, o: Usage) {
        self.cpu_ns += o.cpu_ns;
        self.read += o.read;
        self.written += o.written;
        self.n.iter_mut().zip(o.n).for_each(|(a, b)| *a += b);
    }
}

/// Who a process is: its name, the application that is answerable for it, and its part in the run.
#[derive(Clone, Copy, Default)]
pub struct Who {
    pub name: Name,
    pub owner: Name,
    pub role: Role,
    pub known: bool,
}

#[derive(Clone, Copy, Default, PartialEq, Eq, Debug)]
pub enum Role {
    #[default]
    Other,
    /// The recorded command (or `--pid`) and what it started.
    Run,
    Recorder,
}

impl Role {
    pub fn word(self) -> &'static str {
        match self {
            Role::Other => "other",
            Role::Run => "run",
            Role::Recorder => "recorder",
        }
    }
}

#[derive(Clone, Copy, Default)]
pub struct Proc {
    pub pid: i32,
    /// When it started, in the unit of the system: with the pid it names one process, also when the pid is used again.
    pub start: u64,
    /// The family the system accounts it to (macOS: its resource coalition); 0 = none.
    pub family: u64,
    /// Its own counters can be read (macOS gives them only for processes of the same user).
    pub readable: bool,
    pub total: Usage,
    pub delta: Usage,
    pub who: Who,
}

/// A family of processes with counters of its own, that also hold what its ended members did.
#[derive(Clone, Copy, Default)]
pub struct Family {
    pub id: u64,
    pub ok: bool,
    pub total: Usage,
    /// Growth that no readable member explains: unreadable members, and members that ended.
    pub rest: Usage,
    /// Its live members, and those of them that cannot be read. It is named after the oldest.
    pub members_n: u32,
    pub unreadable: u32,
    pub lead: i32,
    /// When its counters were read, and the time that `rest` covers.
    asked_ns: u64,
    pub dt_ns: u64,
    /// What its members did since then.
    members: Usage,
    /// Readings in a row in which it did next to nothing.
    quiet: u8,
    pub who: Who,
}

pub struct Table {
    pub now: Vec<Proc>,
    old: Vec<Proc>,
    pub fam: Vec<Family>,
    fam_old: Vec<Family>,
    first: bool,
    round: u64,
    now_ns: u64,
    /// Read every family: the last reading of a recording must leave nothing out.
    pub ask_all: bool,
    /// Processes that were there at the last reading and are not there now.
    pub ended: usize,
    /// Processes that did not fit in the table.
    pub dropped: usize,
}

impl Default for Table {
    fn default() -> Self {
        Table::with_capacity(MAX_PROCS)
    }
}

impl Table {
    pub fn with_capacity(n: usize) -> Table {
        Table {
            now: Vec::with_capacity(n),
            old: Vec::with_capacity(n),
            fam: Vec::with_capacity(n),
            fam_old: Vec::with_capacity(n),
            first: true,
            round: 0,
            now_ns: 0,
            ask_all: false,
            ended: 0,
            dropped: 0,
        }
    }

    pub fn begin(&mut self, now_ns: u64) {
        self.round += 1;
        self.now_ns = now_ns;
        std::mem::swap(&mut self.now, &mut self.old);
        std::mem::swap(&mut self.fam, &mut self.fam_old);
        self.now.clear();
        self.fam.clear();
        self.ended = 0;
        self.dropped = 0;
    }

    /// The record of this process at the last reading. Call in rising order of pid; `at` starts at 0.
    pub fn before(&self, at: &mut usize, pid: i32) -> Option<&Proc> {
        while *at < self.old.len() && self.old[*at].pid < pid {
            *at += 1;
        }
        self.old.get(*at).filter(|p| p.pid == pid)
    }

    /// One process, in rising order of pid.
    pub fn see(&mut self, p: Proc) {
        if self.now.len() < self.now.capacity() {
            self.now.push(p);
        } else {
            self.dropped += 1;
        }
    }

    /// Differences of the processes, then the families: `read_family` gives the counters of one.
    pub fn end(&mut self, mut read_family: impl FnMut(u64) -> Option<Usage>) {
        let newest = self.old.iter().map(|p| p.start).max().unwrap_or(0);
        let mut at = 0;
        let mut kept = 0;
        for i in 0..self.now.len() {
            let mut p = self.now[i];
            while at < self.old.len() && self.old[at].pid < p.pid {
                at += 1;
            }
            let same = self.old.get(at).filter(|o| o.pid == p.pid && o.start == p.start);
            match same {
                Some(o) => {
                    kept += 1;
                    p.who = o.who;
                    if p.readable && o.readable {
                        p.delta = p.total.since(o.total);
                    }
                }
                // started since the last reading (also when its pid was seen before): all it did is new. One that began before the
                // newest process of the last reading was there and was missed: what it did since is not known
                None if !self.first && p.readable && p.start >= newest => p.delta = p.total,
                None => {}
            }
            self.now[i] = p;
        }
        self.ended = self.old.len() - kept;

        for p in &self.now {
            if p.family != 0 && self.fam.len() < self.fam.capacity() {
                self.fam.push(Family { id: p.family, ..Default::default() });
            }
        }
        self.fam.sort_unstable_by_key(|f| f.id);
        self.fam.dedup_by_key(|f| f.id);
        for p in &self.now {
            if let Ok(i) = self.fam.binary_search_by_key(&p.family, |f| f.id) {
                let f = &mut self.fam[i];
                f.rest.add(p.delta); // for now the sum of the members
                if f.lead == 0 {
                    f.lead = p.pid;
                }
                f.members_n += 1;
                f.unreadable += !p.readable as u32;
            }
        }
        let mut at = 0;
        for f in &mut self.fam {
            while at < self.fam_old.len() && self.fam_old[at].id < f.id {
                at += 1;
            }
            let old = self.fam_old.get(at).filter(|o| o.id == f.id);
            f.members = std::mem::take(&mut f.rest);
            f.asked_ns = self.now_ns;
            if let Some(o) = old {
                f.members.add(o.members);
                if o.lead == f.lead {
                    f.who = o.who;
                }
                // most families are services that sleep, and asking is dear: those are asked in one reading of four, and
                // what they did meanwhile is spread over the time since they were asked
                if o.ok && o.quiet >= 2 && !self.ask_all && (self.round + f.id) % 4 != 0 {
                    (f.ok, f.total, f.asked_ns, f.quiet) = (true, o.total, o.asked_ns, o.quiet);
                    continue;
                }
            }
            let members = std::mem::take(&mut f.members);
            let Some(t) = read_family(f.id) else { continue };
            f.ok = true;
            f.total = t;
            let grown = match old {
                Some(o) if o.ok => {
                    f.dt_ns = self.now_ns.saturating_sub(o.asked_ns);
                    t.since(o.total)
                }
                Some(_) => continue,
                // No member was alive at the last reading. The family itself can be hours old and hold all that its ended members
                // ever did, and nothing tells how much of it is new: this reading is only its start. What its live members did is
                // in their own rows. (Counted whole, a shell's family once "used" 173 cores of 18.)
                None => continue,
            };
            f.rest = grown.since(members);
            let idle = grown.cpu_ns < f.dt_ns / 1000 && grown.read + grown.written < f.dt_ns / 100_000;
            f.quiet = if idle { old.map_or(0, |o| o.quiet).saturating_add(1) } else { 0 };
        }
        self.first = false;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn u(cpu: u64, read: u64) -> Usage {
        Usage { cpu_ns: cpu, read, written: 0, n: [cpu * 3, cpu, 0, 0, cpu * 2, 0] }
    }
    fn p(pid: i32, start: u64, total: Usage) -> Proc {
        Proc { pid, start, readable: true, total, ..Default::default() }
    }
    fn take(t: &mut Table, ps: &[Proc], fam: &[(u64, Usage)]) {
        t.begin(t.now_ns + 1_000_000_000);
        for &x in ps {
            t.see(x);
        }
        t.end(|id| fam.iter().find(|f| f.0 == id).map(|f| f.1));
    }

    #[test]
    fn counters_that_fall_or_wrap() {
        assert_eq!(grew(5, 9), Some(4));
        assert_eq!(grew(9, 5), None);
        assert_eq!(grew32(u32::MAX - 1, 3), Some(5));
        assert_eq!(grew32(1000, 10), None);
    }

    #[test]
    fn the_first_reading_is_only_a_start() {
        let mut t = Table::with_capacity(8);
        take(&mut t, &[p(1, 1, u(500, 0))], &[]);
        assert_eq!(t.now[0].delta, u(0, 0));
        take(&mut t, &[p(1, 1, u(700, 3))], &[]);
        assert_eq!(t.now[0].delta, u(200, 3));
    }

    #[test]
    fn a_process_that_ended_and_one_that_began() {
        let mut t = Table::with_capacity(8);
        take(&mut t, &[p(1, 1, u(10, 0)), p(2, 1, u(10, 0))], &[]);
        take(&mut t, &[p(2, 1, u(11, 0)), p(3, 9, u(7, 0))], &[]);
        assert_eq!(t.ended, 1);
        assert_eq!(t.now[0].delta, u(1, 0));
        assert_eq!(t.now[1].delta, u(7, 0), "all that a new process did is new");
    }

    #[test]
    fn a_pid_used_again_is_another_process() {
        let mut t = Table::with_capacity(8);
        let mut old = p(7, 100, u(1_000_000, 0));
        old.who.known = true;
        take(&mut t, &[old], &[]);
        take(&mut t, &[p(7, 200, u(40, 0))], &[]);
        assert_eq!(t.now[0].delta, u(40, 0));
        assert!(!t.now[0].who.known, "the name of the old process must not stay");
        assert_eq!(t.ended, 1);
        // and with a larger counter than the old one, which a difference alone would take for growth
        take(&mut t, &[p(7, 300, u(90, 0))], &[]);
        assert_eq!(t.now[0].delta, u(90, 0));
    }

    #[test]
    fn a_counter_that_fell_counts_as_nothing() {
        let mut t = Table::with_capacity(8);
        take(&mut t, &[p(1, 1, u(100, 100))], &[]);
        take(&mut t, &[p(1, 1, u(40, 130))], &[]);
        assert_eq!(t.now[0].delta, u(0, 30));
    }

    #[test]
    fn a_family_holds_what_its_ended_and_unreadable_members_did() {
        let mut t = Table::with_capacity(8);
        let fam = |pid, total| Proc { family: 5, ..p(pid, 1, total) };
        let hidden = Proc { family: 6, readable: false, ..p(3, 1, u(0, 0)) };
        take(&mut t, &[fam(1, u(100, 0)), fam(2, u(100, 0)), hidden], &[(5, u(300, 0)), (6, u(50, 0))]);
        assert_eq!(t.fam[0].rest, u(0, 0));
        // process 2 did 80 more and ended, process 1 did 10, process 3 cannot be read but its family grew by 25
        take(&mut t, &[fam(1, u(110, 0)), hidden], &[(5, u(390, 0)), (6, u(75, 0))]);
        assert_eq!((t.fam[0].rest, t.fam[0].unreadable, t.fam[0].lead), (u(80, 0), 0, 1));
        assert_eq!((t.fam[1].rest, t.fam[1].unreadable, t.fam[1].lead), (u(25, 0), 1, 3));
    }

    #[test]
    fn a_family_that_comes_back_does_not_bring_its_life_with_it() {
        let mut t = Table::with_capacity(8);
        let fam = |pid, start, total| Proc { family: 5, ..p(pid, start, total) };
        take(&mut t, &[p(1, 1, u(0, 0)), fam(2, 1, u(900, 0))], &[(5, u(1_000_000, 0))]);
        take(&mut t, &[p(1, 1, u(0, 0))], &[(5, u(1_000_000, 0))]); // its last member has ended, the family lives on
        take(&mut t, &[p(1, 1, u(0, 0)), fam(3, 9, u(7, 0))], &[(5, u(1_000_007, 0))]);
        assert_eq!((t.now[1].delta, t.fam[0].rest), (u(7, 0), u(0, 0)));
        // and from then on it is counted: member 3 did 3, one that came and went 20
        take(&mut t, &[p(1, 1, u(0, 0)), fam(3, 9, u(10, 0))], &[(5, u(1_000_030, 0))]);
        assert_eq!((t.now[1].delta, t.fam[0].rest), (u(3, 0), u(20, 0)));
    }

    #[test]
    fn a_process_that_one_reading_missed_does_not_bring_its_life_with_it() {
        let mut t = Table::with_capacity(8);
        take(&mut t, &[p(1, 5, u(1, 0)), p(2, 3, u(5_000, 0))], &[]);
        take(&mut t, &[p(1, 5, u(1, 0))], &[]);
        take(&mut t, &[p(1, 5, u(1, 0)), p(2, 3, u(5_010, 0)), p(3, 6, u(4, 0))], &[]);
        assert_eq!((t.now[1].delta, t.now[2].delta), (u(0, 0), u(4, 0)));
        take(&mut t, &[p(1, 5, u(1, 0)), p(2, 3, u(5_012, 0)), p(3, 6, u(4, 0))], &[]);
        assert_eq!(t.now[1].delta, u(2, 0));
    }

    #[test]
    fn a_family_that_cannot_be_read_says_nothing() {
        let mut t = Table::with_capacity(8);
        let x = Proc { family: 5, readable: false, ..p(1, 1, u(0, 0)) };
        take(&mut t, &[x], &[]);
        take(&mut t, &[x], &[(5, u(999, 0))]);
        assert_eq!(t.fam[0].rest, u(0, 0), "there is no earlier reading to compare with");
        take(&mut t, &[x], &[(5, u(1009, 0))]);
        assert_eq!(t.fam[0].rest, u(10, 0));
    }

    #[test]
    fn a_family_that_sleeps_is_asked_less_often_and_loses_nothing() {
        let mut t = Table::with_capacity(8);
        let x = Proc { family: 5, readable: false, ..p(1, 1, u(0, 0)) };
        let (mut asked, mut seen, mut covered) = (0, 0, 0);
        for i in 0..40u64 {
            t.begin(t.now_ns + 1_000_000_000);
            t.see(x);
            t.ask_all = i == 39;
            // it wakes at the twentieth reading
            let total = if i < 20 { 0 } else { (i - 19) * 400_000_000 };
            t.end(|_| {
                asked += 1;
                Some(u(total, 0))
            });
            let f = t.fam[0];
            if f.rest.cpu_ns > 0 {
                seen += f.rest.cpu_ns;
                covered += f.dt_ns;
            }
        }
        assert!(asked < 32, "asked {asked} times");
        assert_eq!(seen, 20 * 400_000_000, "all it did is there");
        assert!((20_000_000_000..=24_000_000_000).contains(&covered), "over the time since it was asked: {covered}");
    }

    #[test]
    fn a_full_table_counts_what_it_leaves_out() {
        let mut t = Table::with_capacity(2);
        take(&mut t, &[p(1, 1, u(1, 0)), p(2, 1, u(1, 0)), p(3, 1, u(1, 0))], &[]);
        assert_eq!((t.now.len(), t.dropped), (2, 1));
    }
}
