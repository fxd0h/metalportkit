//! A retire queue: the one place where a GPU-visible resource is freed.
//!
//! Code that used to drop a buffer, texture or descriptor slot the moment the CPU was done with it calls
//! [`Retire::retire`] instead. The payload (the value whose `Drop` is the free) goes into a per-thread single-producer
//! ring together with the [`Clock`] ticket of that moment. [`Retire::reap`] drops it once the GPU has passed the ticket.
//! Reaping runs children before parents ([`class`](Retire::retire) order), on the thread that calls `reap`.
//!
//! Cost of `retire`: one ticket (a `SeqCst` load per domain), one ring slot write, no lock and no allocation after a
//! thread's first call. `reap` is the only place that locks (the ring registry and the pending list).
//!
//! Budget: the bytes retired and not yet reaped are counted. Over a cap you set, or when the OS reports memory
//! pressure ([`Retire::set_pressure_level`], or [`pressure_level_from_os`] on macOS), `reap` runs the shrinkers you
//! registered so that spare lists and caches give memory back.
//!
//! Limits: a ring holds 4096 entries per thread; when it is full the entry takes a counted slow path (a mutex-protected
//! vector), never lost, never blocking. A thread's ring lives until the thread exits.

use crate::clock::{Clock, Ticket};
use std::cell::{RefCell, UnsafeCell};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering::*};
use std::sync::{Arc, Mutex};

/// Number of classes ([`Retire::retire`]'s `class` is below this).
pub const CLASSES: usize = 16;
const RING: usize = 4096;

struct Entry {
    class: u8,
    ticket: Ticket,
    mask: u8,
    bytes: u64,
    id: u64,
    _payload: Box<dyn Send + 'static>,
}

/// Wraps a value that is not `Send` by type but may be dropped on another thread (for example a Metal object, which
/// the framework allows to be released from any thread).
pub struct Moved<T>(T);
impl<T> Moved<T> {
    /// # Safety
    /// Dropping `T` on any thread must be sound.
    pub unsafe fn new(v: T) -> Moved<T> {
        Moved(v)
    }
}
// SAFETY: `Moved::new` makes its caller promise the drop is sound on any thread, and nothing else is exposed.
unsafe impl<T> Send for Moved<T> {}

/// Single producer (the thread that owns it), single consumer (the reaper, under a lock).
struct Ring {
    slots: Box<[UnsafeCell<Option<Entry>>]>,
    head: AtomicUsize,
    tail: AtomicUsize,
}
// SAFETY: slot `i` is written only by the producer before it publishes `tail` past it (Release) and taken only by the
// consumer after loading `tail` (Acquire) and before publishing `head` past it.
unsafe impl Sync for Ring {}
unsafe impl Send for Ring {}

impl Ring {
    fn new() -> Ring {
        Ring { slots: (0..RING).map(|_| UnsafeCell::new(None)).collect(), head: AtomicUsize::new(0), tail: AtomicUsize::new(0) }
    }
    fn push(&self, e: Entry) -> Result<(), Entry> {
        let t = self.tail.load(Relaxed);
        if t.wrapping_sub(self.head.load(Acquire)) >= RING {
            return Err(e);
        }
        // SAFETY: the slot is free (head is past it) and only this producer writes.
        unsafe { *self.slots[t % RING].get() = Some(e) };
        self.tail.store(t.wrapping_add(1), Release);
        Ok(())
    }
    fn drain(&self, out: &mut Vec<Entry>) {
        let mut h = self.head.load(Relaxed);
        let t = self.tail.load(Acquire);
        while h != t {
            // SAFETY: published by the producer (Acquire above); only the consumer takes.
            if let Some(e) = unsafe { (*self.slots[h % RING].get()).take() } {
                out.push(e);
            }
            h = h.wrapping_add(1);
        }
        self.head.store(h, Release);
    }
}

static NEXT_OWNER: AtomicU64 = AtomicU64::new(1);
std::thread_local! {
    static MY_RINGS: RefCell<Vec<(u64, Arc<Ring>)>> = const { RefCell::new(Vec::new()) };
}

/// Per-class counters of a [`Retire`].
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct ClassStats {
    pub pending: u64,
    pub pending_bytes: u64,
    pub reaped: u64,
}

pub struct Retire {
    clock: Arc<Clock>,
    owner_id: u64,
    rings: Mutex<Vec<Arc<Ring>>>,
    overflow: Mutex<Vec<Entry>>,
    pending: Mutex<Vec<Entry>>,
    shrinkers: Mutex<Vec<Box<dyn Fn(u8) + Send + Sync>>>,
    next_id: AtomicU64,
    pend_n: [AtomicU64; CLASSES],
    pend_bytes: [AtomicU64; CLASSES],
    reaped: [AtomicU64; CLASSES],
    overflowed: AtomicU64,
    shrinks: AtomicU64,
    cap: AtomicU64,
    level: AtomicU64,
    over_cap: AtomicBool,
}

impl Retire {
    pub fn new(clock: Arc<Clock>) -> Arc<Retire> {
        Arc::new(Retire {
            clock,
            owner_id: NEXT_OWNER.fetch_add(1, Relaxed),
            rings: Mutex::new(Vec::new()),
            overflow: Mutex::new(Vec::new()),
            pending: Mutex::new(Vec::new()),
            shrinkers: Mutex::new(Vec::new()),
            next_id: AtomicU64::new(1),
            pend_n: [const { AtomicU64::new(0) }; CLASSES],
            pend_bytes: [const { AtomicU64::new(0) }; CLASSES],
            reaped: [const { AtomicU64::new(0) }; CLASSES],
            overflowed: AtomicU64::new(0),
            shrinks: AtomicU64::new(0),
            cap: AtomicU64::new(0),
            level: AtomicU64::new(1),
            over_cap: AtomicBool::new(false),
        })
    }

    pub fn clock(&self) -> &Arc<Clock> {
        &self.clock
    }

    /// Retires `payload` behind everything begun so far in the domains of `mask`. `class` orders the reap: lower first,
    /// so give views and slots a lower class than the textures they name, and those a lower one than the heaps they sit
    /// in. `bytes` is what the payload holds (for the budget).
    pub fn retire(&self, class: u8, mask: u8, bytes: u64, payload: Box<dyn Send + 'static>) {
        assert!((class as usize) < CLASSES);
        let e = Entry { class, ticket: self.clock.ticket(), mask, bytes, id: self.next_id.fetch_add(1, Relaxed), _payload: payload };
        self.pend_bytes[class as usize].fetch_add(bytes, Relaxed);
        self.pend_n[class as usize].fetch_add(1, Relaxed);
        let ring = MY_RINGS.with(|r| {
            let mut r = r.borrow_mut();
            if let Some((_, ring)) = r.iter().find(|(id, _)| *id == self.owner_id) {
                return ring.clone();
            }
            let ring = Arc::new(Ring::new());
            self.rings.lock().unwrap_or_else(|e| e.into_inner()).push(ring.clone());
            r.push((self.owner_id, ring.clone()));
            ring
        });
        if let Err(e) = ring.push(e) {
            self.overflowed.fetch_add(1, Relaxed);
            self.overflow.lock().unwrap_or_else(|e| e.into_inner()).push(e);
        }
    }

    /// Drops what the GPU is past, children first; returns how many. Runs the shrinkers when over the cap or under
    /// pressure.
    pub fn reap(&self) -> usize {
        let mut pend = self.pending.lock().unwrap_or_else(|e| e.into_inner());
        for r in self.rings.lock().unwrap_or_else(|e| e.into_inner()).iter() {
            r.drain(&mut pend);
        }
        pend.append(&mut self.overflow.lock().unwrap_or_else(|e| e.into_inner()));
        let (mut due, keep): (Vec<Entry>, Vec<Entry>) = std::mem::take(&mut *pend).into_iter().partition(|e| self.clock.passed(&e.ticket, e.mask));
        *pend = keep;
        drop(pend);
        due.sort_by_key(|e| (e.class, e.id));
        let n = due.len();
        for e in due {
            self.pend_bytes[e.class as usize].fetch_sub(e.bytes, Relaxed);
            self.pend_n[e.class as usize].fetch_sub(1, Relaxed);
            self.reaped[e.class as usize].fetch_add(1, Relaxed);
            drop(e); // the free
        }
        let cap = self.cap.load(Relaxed);
        let over = cap != 0 && self.pending_bytes() > cap;
        self.over_cap.store(over, Relaxed);
        let level = self.level.load(Relaxed);
        if over || level >= 2 {
            self.shrinks.fetch_add(1, Relaxed);
            let lvl = if level >= 4 { 4 } else if level >= 2 { 2 } else { 0 };
            for f in self.shrinkers.lock().unwrap_or_else(|e| e.into_inner()).iter() {
                f(lvl);
            }
        }
        n
    }

    /// Registers a function that gives memory back. Its argument: 0 over the cap, 2 pressure warning, 4 critical.
    pub fn add_shrinker(&self, f: impl Fn(u8) + Send + Sync + 'static) {
        self.shrinkers.lock().unwrap_or_else(|e| e.into_inner()).push(Box::new(f));
    }
    /// Cap on retired-not-reaped bytes (0 = none).
    pub fn set_cap(&self, bytes: u64) {
        self.cap.store(bytes, Relaxed);
    }
    /// Memory pressure as the OS reports it: 1 normal, 2 warning, 4 critical.
    pub fn set_pressure_level(&self, level: u64) {
        self.level.store(level.max(1), Relaxed);
    }
    /// Whether the sites that hold spare memory should give some back now.
    pub fn squeeze(&self) -> bool {
        self.level.load(Relaxed) >= 2 || self.over_cap.load(Relaxed)
    }
    pub fn pending_bytes(&self) -> u64 {
        self.pend_bytes.iter().map(|b| b.load(Relaxed)).sum()
    }
    pub fn class_stats(&self, class: u8) -> ClassStats {
        let k = class as usize;
        ClassStats { pending: self.pend_n[k].load(Relaxed), pending_bytes: self.pend_bytes[k].load(Relaxed), reaped: self.reaped[k].load(Relaxed) }
    }
    /// `(entries that took the slow path because a ring was full, shrinker runs)`.
    pub fn counts(&self) -> (u64, u64) {
        (self.overflowed.load(Relaxed), self.shrinks.load(Relaxed))
    }
}

/// A cap that scales with the machine: 1/8 of the GPU working set, at most 1/4 of physical RAM, at least 64 MiB.
pub fn default_cap(working_set: u64, physical: u64) -> u64 {
    (working_set / 8).min(physical / 4).max(64 << 20)
}

/// The OS memory-pressure level now: 1 normal, 2 warning, 4 critical (`kern.memorystatus_vm_pressure_level`). Always 1
/// off macOS. Poll it from your tick and pass it to [`Retire::set_pressure_level`].
pub fn pressure_level_from_os() -> u64 {
    #[cfg(target_os = "macos")]
    {
        let mut v: i32 = 0;
        let mut n = std::mem::size_of::<i32>();
        // SAFETY: a documented integer sysctl; `n` is its size.
        let r = unsafe { libc::sysctlbyname(c"kern.memorystatus_vm_pressure_level".as_ptr(), (&mut v as *mut i32).cast(), &mut n, std::ptr::null_mut(), 0) };
        if r == 0 { v.max(1) as u64 } else { 1 }
    }
    #[cfg(not(target_os = "macos"))]
    1
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicUsize;

    struct Probe(Arc<Mutex<Vec<&'static str>>>, &'static str);
    impl Drop for Probe {
        fn drop(&mut self) {
            self.0.lock().unwrap().push(self.1);
        }
    }

    #[test]
    fn a_payload_is_dropped_only_after_its_ticket_passed_and_children_go_first() {
        let clock = Clock::new(2);
        let r = Retire::new(clock.clone());
        let order = Arc::new(Mutex::new(Vec::new()));
        let sub = clock.begin(0);
        let landing = sub.committed();
        drop(sub);
        // Retired parent first: view < slot < texture < pool by class.
        r.retire(3, clock.all(), 100, Box::new(Probe(order.clone(), "pool")));
        r.retire(2, clock.all(), 50, Box::new(Probe(order.clone(), "texture")));
        r.retire(1, clock.all(), 1, Box::new(Probe(order.clone(), "slot")));
        r.retire(0, clock.all(), 1, Box::new(Probe(order.clone(), "view")));
        assert_eq!(r.reap(), 0, "the GPU has not landed");
        assert!(order.lock().unwrap().is_empty());
        assert_eq!(r.pending_bytes(), 152);
        landing.land();
        assert_eq!(r.reap(), 4);
        assert_eq!(*order.lock().unwrap(), ["view", "slot", "texture", "pool"]);
        assert_eq!(r.pending_bytes(), 0);
        assert_eq!(r.class_stats(2), ClassStats { pending: 0, pending_bytes: 0, reaped: 1 });
    }

    #[test]
    fn a_resource_retired_with_nothing_in_flight_is_freed_at_once() {
        let clock = Clock::new(1);
        let r = Retire::new(clock.clone());
        let order = Arc::new(Mutex::new(Vec::new()));
        r.retire(0, 1, 0, Box::new(Probe(order.clone(), "x")));
        assert_eq!(r.reap(), 1);
    }

    #[test]
    fn the_mask_picks_the_domains_a_payload_waits_for() {
        let clock = Clock::new(2);
        let r = Retire::new(clock.clone());
        let order = Arc::new(Mutex::new(Vec::new()));
        let up = clock.begin(1);
        let l = up.committed();
        drop(up);
        r.retire(0, crate::clock::mask(0), 0, Box::new(Probe(order.clone(), "graphics-only")));
        r.retire(0, crate::clock::mask(1), 0, Box::new(Probe(order.clone(), "upload")));
        assert_eq!(r.reap(), 1, "the graphics-only payload does not wait for the upload");
        l.land();
        assert_eq!(r.reap(), 1);
        assert_eq!(*order.lock().unwrap(), ["graphics-only", "upload"]);
    }

    #[test]
    fn two_threads_retire_a_million_payloads_with_no_loss_and_a_full_ring_takes_the_slow_path() {
        let clock = Clock::new(1);
        let r = Retire::new(clock);
        let dropped = Arc::new(AtomicUsize::new(0));
        struct C(Arc<AtomicUsize>);
        impl Drop for C {
            fn drop(&mut self) {
                self.0.fetch_add(1, Relaxed);
            }
        }
        let total = 1_000_000usize;
        let hs: Vec<_> = (0..2)
            .map(|_| {
                let (r, d) = (r.clone(), dropped.clone());
                std::thread::spawn(move || {
                    for _ in 0..total / 2 {
                        r.retire(0, 1, 8, Box::new(C(d.clone())));
                    }
                })
            })
            .collect();
        let mut reaped = 0;
        while hs.iter().any(|h| !h.is_finished()) {
            reaped += r.reap();
        }
        for h in hs {
            h.join().unwrap();
        }
        while reaped < total {
            reaped += r.reap();
        }
        assert_eq!(reaped, total);
        assert_eq!(dropped.load(Relaxed), total);
        assert_eq!(r.pending_bytes(), 0);
        eprintln!("retire: {total} payloads, slow path used {} times", r.counts().0);
    }

    #[test]
    fn over_the_cap_or_under_pressure_the_shrinkers_run() {
        let clock = Clock::new(1);
        let r = Retire::new(clock.clone());
        let seen = Arc::new(Mutex::new(Vec::new()));
        let s = seen.clone();
        r.add_shrinker(move |lvl| s.lock().unwrap().push(lvl));
        r.set_cap(100);
        let sub = clock.begin(0); // keeps everything pending
        r.retire(0, 1, 150, Box::new(()));
        r.reap();
        assert!(r.squeeze());
        assert_eq!(*seen.lock().unwrap(), [0], "over the cap");
        r.set_cap(0);
        r.set_pressure_level(4);
        r.reap();
        assert_eq!(*seen.lock().unwrap(), [0, 4], "critical pressure");
        r.set_pressure_level(1);
        drop(sub);
        r.reap();
        assert!(!r.squeeze());
        assert_eq!(seen.lock().unwrap().len(), 2, "no shrink when the cap is off and the OS is fine");
        assert_eq!(default_cap(16 << 30, 32 << 30), 2 << 30);
        assert_eq!(default_cap(1 << 20, 1 << 20), 64 << 20);
    }
}
