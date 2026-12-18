//! An epoch clock that answers one question without locks: "has the GPU finished everything that could still read
//! this resource?".
//!
//! A submission takes a sequence number when it *begins* (before it resolves or encodes anything) in its domain and
//! keeps it until every command buffer it committed has landed, or until it is dropped before committing (an error
//! path: the guard ends the number, so nothing stalls). `done(domain)` is the highest N such that every sequence up to N
//! has ended: a contiguous watermark, so a newer submission landing first cannot lift it past an older one that is
//! still running. A [`Ticket`] is the number of submissions begun when a resource was last named; [`Clock::passed`] is
//! one atomic load per domain.
//!
//! Domains are independent clocks, for example one for graphics queues and one for an upload queue, so that a slow
//! upload does not delay freeing a graphics resource. A ticket check takes a mask of the domains it must wait for.
//!
//! Work that was lost (a command buffer the driver never reported on) is ended with [`Clock::lost`]: its number ends
//! so nothing behind it stalls, but a ticket that covers it passes only after a *later* submission really landed, since
//! an in-order queue then ran everything before it.
//!
//! `begin` and `ticket` use `SeqCst`, so a free that snapshots a ticket cannot miss a submission that just began.
//!
//! No global state: a [`Clock`] is an ordinary value (wrap it in an `Arc`), so tests do not interfere.

use std::sync::atomic::{AtomicU32, AtomicU64, Ordering::*};
use std::sync::Arc;

/// Most domains a clock can have (a [`Ticket`] holds one number per domain, and masks are a `u8`).
pub const MAX_DOMAINS: usize = 8;
/// In-flight window of a domain: submissions begun and not ended can be at most this many; `begin` yields while the
/// oldest live one is a whole ring behind.
const RING: usize = 4096;

/// Mask with only domain `d`.
pub const fn mask(d: usize) -> u8 {
    1 << d
}

struct Dom {
    begun: AtomicU64,
    done: AtomicU64,
    /// Highest sequence that ended by a real landing (not lost, not dropped).
    real: AtomicU64,
    lost_max: AtomicU64,
    lost_min: AtomicU64,
    /// References of the live submissions, by `seq % RING`; 0 = ended or never used.
    refs: Box<[AtomicU32]>,
}

impl Dom {
    fn new() -> Dom {
        Dom {
            begun: AtomicU64::new(0),
            done: AtomicU64::new(0),
            real: AtomicU64::new(0),
            lost_max: AtomicU64::new(0),
            lost_min: AtomicU64::new(u64::MAX),
            refs: (0..RING).map(|_| AtomicU32::new(0)).collect(),
        }
    }
    fn slot(&self, seq: u64) -> &AtomicU32 {
        &self.refs[(seq % RING as u64) as usize]
    }

    /// Takes the next sequence with one reference. The slot is claimed before `begun` moves, so the watermark cannot
    /// read a number that is given but not yet marked live as ended.
    fn begin(&self) -> u64 {
        loop {
            let b = self.begun.load(SeqCst);
            if b + 1 - self.done.load(SeqCst) >= RING as u64 {
                std::thread::yield_now();
                continue;
            }
            let slot = self.slot(b + 1);
            if slot.compare_exchange(0, 1, SeqCst, SeqCst).is_err() {
                continue;
            }
            if self.begun.compare_exchange(b, b + 1, SeqCst, SeqCst).is_ok() {
                return b + 1;
            }
            slot.store(0, SeqCst);
        }
    }

    fn add_ref(&self, seq: u64) {
        let slot = self.slot(seq);
        loop {
            let v = slot.load(SeqCst);
            if v == 0 || seq <= self.done.load(SeqCst) {
                return;
            }
            if slot.compare_exchange(v, v + 1, SeqCst, SeqCst).is_ok() {
                return;
            }
        }
    }

    /// Drops one reference; whether that ended the number.
    fn release(&self, seq: u64) -> bool {
        let slot = self.slot(seq);
        loop {
            let v = slot.load(SeqCst);
            if v == 0 {
                return false;
            }
            if slot.compare_exchange(v, v - 1, SeqCst, SeqCst).is_ok() {
                return v == 1;
            }
        }
    }

    /// Moves `done` over every ended number after it (lock-free; any thread may do it).
    fn advance(&self) {
        loop {
            let d = self.done.load(SeqCst);
            if d >= self.begun.load(SeqCst) || self.slot(d + 1).load(SeqCst) != 0 {
                return;
            }
            let _ = self.done.compare_exchange(d, d + 1, SeqCst, SeqCst);
        }
    }
}

/// What a resource's last use covers: the submissions begun so far in each domain.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct Ticket(pub [u64; MAX_DOMAINS]);

/// The clock. Cheap to share: wrap in an `Arc` ([`Clock::new`] does).
pub struct Clock {
    doms: Vec<Dom>,
    aborted: AtomicU64,
    lost_events: AtomicU64,
}

impl Clock {
    /// A clock with `domains` independent domains (1 to [`MAX_DOMAINS`]).
    pub fn new(domains: usize) -> Arc<Clock> {
        assert!((1..=MAX_DOMAINS).contains(&domains));
        Arc::new(Clock { doms: (0..domains).map(|_| Dom::new()).collect(), aborted: AtomicU64::new(0), lost_events: AtomicU64::new(0) })
    }

    pub fn domains(&self) -> usize {
        self.doms.len()
    }

    /// Mask of every domain.
    pub fn all(&self) -> u8 {
        ((1u16 << self.doms.len()) - 1) as u8
    }

    /// Begins a submission in `domain`: takes the next number, held until the guard and every landing have ended.
    pub fn begin(self: &Arc<Self>, domain: usize) -> Sub {
        Sub { clock: self.clone(), dom: domain, seq: self.doms[domain].begin() }
    }

    /// A command buffer of submission `seq` landed (completed or failed: the driver reported on it).
    pub fn landed(&self, domain: usize, seq: u64) {
        let d = &self.doms[domain];
        if d.release(seq) {
            d.real.fetch_max(seq, SeqCst);
        }
        d.advance();
    }

    /// A command buffer of submission `seq` will never be reported on. The number ends (nothing behind it stalls); tickets
    /// covering it wait for a later real landing.
    pub fn lost(&self, domain: usize, seq: u64) {
        let d = &self.doms[domain];
        self.lost_events.fetch_add(1, Relaxed);
        d.lost_max.fetch_max(seq, SeqCst);
        d.lost_min.fetch_min(seq, SeqCst);
        d.slot(seq).store(0, SeqCst);
        d.advance();
    }

    /// The ticket of now: every submission begun so far (encoding, committed or in flight) is covered.
    pub fn ticket(&self) -> Ticket {
        let mut t = Ticket::default();
        for (k, d) in self.doms.iter().enumerate() {
            t.0[k] = d.begun.load(SeqCst);
        }
        t
    }

    /// Whether everything the ticket covers, in the domains of `mask`, ended. A ticket over a lost number also needs a
    /// later real landing.
    pub fn passed(&self, t: &Ticket, mask: u8) -> bool {
        self.doms.iter().enumerate().all(|(k, d)| {
            if mask & (1 << k) == 0 || t.0[k] == 0 {
                return true;
            }
            if d.done.load(SeqCst) < t.0[k] {
                return false;
            }
            let lmax = d.lost_max.load(SeqCst);
            !(lmax != 0 && t.0[k] >= d.lost_min.load(SeqCst) && d.real.load(SeqCst) <= lmax)
        })
    }

    /// [`passed`](Self::passed), and when false, whether only a lost command buffer is in the way (`true`) rather than
    /// work still pending (`false`).
    pub fn passed_why(&self, t: &Ticket, mask: u8) -> (bool, bool) {
        if self.passed(t, mask) {
            return (true, false);
        }
        let pending = self.doms.iter().enumerate().any(|(k, d)| mask & (1 << k) != 0 && t.0[k] != 0 && d.done.load(SeqCst) < t.0[k]);
        (false, !pending)
    }

    /// Per domain, how many submission numbers the ticket still waits for.
    pub fn behind(&self, t: &Ticket) -> Vec<u64> {
        self.doms.iter().enumerate().map(|(k, d)| t.0[k].saturating_sub(d.done.load(SeqCst))).collect()
    }

    /// `(submissions dropped before commit, lost command buffers)` since creation.
    pub fn counts(&self) -> (u64, u64) {
        (self.aborted.load(Relaxed), self.lost_events.load(Relaxed))
    }
}

/// A submission's hold on its number: one reference for the encoding thread (dropped at commit or on any early
/// return), plus one for each [`committed`](Sub::committed) command buffer, released as each lands.
pub struct Sub {
    clock: Arc<Clock>,
    dom: usize,
    seq: u64,
}

/// Proof that one command buffer is in flight. Call [`Landing::land`] from its completion handler.
pub struct Landing {
    clock: Arc<Clock>,
    dom: usize,
    seq: u64,
}

impl Sub {
    pub fn seq(&self) -> u64 {
        self.seq
    }
    pub fn domain(&self) -> usize {
        self.dom
    }
    /// A command buffer of this submission is about to be committed: it holds the number until it lands. Call before
    /// `commit`, then move the token into the completion handler.
    pub fn committed(&self) -> Landing {
        self.clock.doms[self.dom].add_ref(self.seq);
        Landing { clock: self.clock.clone(), dom: self.dom, seq: self.seq }
    }
}

impl Landing {
    /// The command buffer completed or failed.
    pub fn land(self) {
        self.clock.landed(self.dom, self.seq);
    }
    /// The command buffer will never report (see [`Clock::lost`]).
    pub fn lost(self) {
        self.clock.lost(self.dom, self.seq);
    }
}

impl Drop for Sub {
    fn drop(&mut self) {
        let d = &self.clock.doms[self.dom];
        if d.release(self.seq) {
            // Dropped before anything was committed: an ended number, not a landing.
            self.clock.aborted.fetch_add(1, Relaxed);
            d.advance();
        }
    }
}

use std::sync::atomic::Ordering::Relaxed;

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    #[test]
    fn done_is_contiguous_and_a_dropped_submission_ends_its_number() {
        let c = Clock::new(1);
        let (a, b, d) = (c.begin(0), c.begin(0), c.begin(0));
        let t = c.ticket();
        assert!(!c.passed(&t, 1));
        let (la, lb, ld) = (a.committed(), b.committed(), d.committed());
        drop((a, b, d));
        ld.land();
        lb.land();
        assert!(!c.passed(&t, 1), "newer landed, older not: the watermark must not pass");
        la.land();
        assert!(c.passed(&t, 1));
        let e = c.begin(0);
        let t2 = c.ticket();
        assert!(!c.passed(&t2, 1), "encoding is covered");
        drop(e);
        assert!(c.passed(&t2, 1), "dropped before commit ends its number");
        assert_eq!(c.counts(), (1, 0));
    }

    #[test]
    fn a_split_submission_ends_when_its_last_piece_lands() {
        let c = Clock::new(1);
        let s = c.begin(0);
        let (l1, l2) = (s.committed(), s.committed());
        let t = c.ticket();
        drop(s);
        l1.land();
        assert!(!c.passed(&t, 1));
        l2.land();
        assert!(c.passed(&t, 1));
    }

    #[test]
    fn lost_work_ends_the_number_but_the_ticket_waits_for_a_later_real_landing() {
        let c = Clock::new(1);
        let s = c.begin(0);
        let l = s.committed();
        drop(s);
        let t = c.ticket();
        l.lost();
        assert!(!c.passed(&t, 1), "lost: not proven done");
        assert_eq!(c.passed_why(&t, 1), (false, true), "only a lost buffer is in the way");
        let n = c.begin(0);
        let ln = n.committed();
        drop(n);
        assert!(!c.passed(&t, 1));
        ln.land();
        assert!(c.passed(&t, 1), "a later real landing frees it");
        assert!(c.passed(&c.ticket(), 1), "numbers behind a lost one did not stall");
        assert_eq!(c.counts().1, 1);
    }

    #[test]
    fn domains_are_independent_by_mask() {
        let c = Clock::new(2);
        let up = c.begin(1);
        let l = up.committed();
        drop(up);
        let t = c.ticket();
        assert!(c.passed(&t, mask(0)), "a slow upload does not delay a graphics reap");
        assert!(!c.passed(&t, mask(1)));
        assert!(!c.passed(&t, c.all()));
        assert_eq!(c.behind(&t), vec![0, 1]);
        l.land();
        assert!(c.passed(&t, c.all()));
    }

    #[test]
    fn more_than_a_ring_of_submissions_in_sequence() {
        let c = Clock::new(1);
        for _ in 0..3 * RING {
            let s = c.begin(0);
            let l = s.committed();
            drop(s);
            l.land();
        }
        assert!(c.passed(&c.ticket(), 1));
        assert_eq!(c.ticket().0[0], 3 * RING as u64);
    }

    /// A store-buffer race: threads begin and land submissions while another snapshots tickets and checks that a passed
    /// ticket never has a live (not yet landed) submission at or below it.
    #[test]
    fn a_passed_ticket_never_covers_a_live_submission() {
        use std::sync::atomic::AtomicBool;
        let c = Clock::new(1);
        let stop = Arc::new(AtomicBool::new(false));
        let live: Arc<Mutex<std::collections::BTreeSet<u64>>> = Default::default();
        let hs: Vec<_> = (0..3)
            .map(|_| {
                let (c, stop, live) = (c.clone(), stop.clone(), live.clone());
                std::thread::spawn(move || {
                    while !stop.load(Relaxed) {
                        let s = c.begin(0);
                        live.lock().unwrap().insert(s.seq());
                        let l = s.committed();
                        let seq = s.seq();
                        drop(s);
                        std::thread::yield_now();
                        live.lock().unwrap().remove(&seq);
                        l.land();
                        std::thread::sleep(std::time::Duration::from_micros(200)); // idle gaps, so tickets can pass
                    }
                })
            })
            .collect();
        let (mut bad, mut checked) = (0u64, 0u64);
        // Loop until enough tickets passed (slow CI VMs see few idle gaps), capped by time.
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(20);
        while checked < 2000 && std::time::Instant::now() < deadline {
            let t = c.ticket();
            if c.passed(&t, 1) {
                checked += 1;
                if live.lock().unwrap().iter().any(|s| *s <= t.0[0]) {
                    bad += 1;
                }
            }
        }
        stop.store(true, Relaxed);
        for h in hs {
            h.join().unwrap();
        }
        eprintln!("epoch race: passed tickets {checked}, covering a live submission {bad}");
        assert_eq!(bad, 0);
        assert!(checked > 1000, "the test must see passed tickets to mean anything (saw {checked})");
    }
}
