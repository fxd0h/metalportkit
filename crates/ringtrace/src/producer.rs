//! Producer side: one single-producer ring per thread, registered lazily on the thread's first event.

use crate::clock::ticks;
use crate::shm::*;
use std::cell::{Cell, UnsafeCell};
use std::io;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering::*};

static ENABLED: AtomicBool = AtomicBool::new(false);
static MAP: AtomicU64 = AtomicU64::new(0); // *const Map (leaked)
static NO_PREFAULT: AtomicBool = AtomicBool::new(false);
static META_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

struct Tls {
    state: u8, // 0 unregistered, 1 active, 2 dead (no ring available)
    data: *mut u8,
    ctl: *const RingCtl,
    head: u64,
    tail_cache: u64,
    cap: u64,
    ring: u32,
}
thread_local! {
    static TLS: UnsafeCell<Tls> = const { UnsafeCell::new(Tls { state: 0, data: std::ptr::null_mut(), ctl: std::ptr::null(), head: 0, tail_cache: 0, cap: 0, ring: 0 }) };
}

/// One relaxed load. The [`trace!`](crate::trace) macro tests this before it evaluates anything.
#[inline(always)]
pub fn enabled() -> bool {
    ENABLED.load(Relaxed)
}

/// Start tracing into `name` with `2^cap_log2` records per thread ring (clamped to 8..=24).
/// `name` is a POSIX shm name, or a file path when it starts with `/` or `./`.
pub fn init(name: &str, cap_log2: u32) -> io::Result<()> {
    if MAP.load(Acquire) != 0 {
        return Ok(());
    }
    let m = Box::leak(Box::new(create(name, cap_log2.clamp(8, 24))?));
    MAP.store(m as *const Map as u64, Release);
    ENABLED.store(true, Release);
    Ok(())
}

/// Read `MPK_RINGTRACE_SHM=<name>`, `MPK_RINGTRACE_CAP_LOG2` (default 18: 8 MiB per thread) and `MPK_RINGTRACE_PREFAULT`.
/// Returns whether tracing is on. Unset, empty or `0` leaves tracing off. Same as [`init_from_env_prefix`]`("MPK_RINGTRACE")`.
/// The old names `RINGTRACE_*` still work for one release, with a warning.
pub fn init_from_env() -> bool {
    init_from_env_prefix(crate::compat::default_prefix())
}

/// Like [`init_from_env`], with your own variable names: `<prefix>_SHM`, `<prefix>_CAP_LOG2` (default 18) and
/// `<prefix>_PREFAULT` (`0` = do not pre-fault a ring's pages when its thread registers). For programs that already
/// have an environment-variable namespace for their tracing switches.
pub fn init_from_env_prefix(prefix: &str) -> bool {
    let Ok(name) = std::env::var(format!("{prefix}_SHM")) else { return false };
    if name.is_empty() || name == "0" {
        return false;
    }
    let cap = std::env::var(format!("{prefix}_CAP_LOG2")).ok().and_then(|v| v.parse().ok()).unwrap_or(18);
    if std::env::var_os(format!("{prefix}_PREFAULT")).is_some_and(|v| v == "0") {
        NO_PREFAULT.store(true, Relaxed);
    }
    match init(&name, cap) {
        Ok(()) => true,
        Err(e) => {
            eprintln!("ringtrace: cannot start on {name}: {e}");
            false
        }
    }
}

/// Stop producing and tell the collector to finish once it has drained.
pub fn shutdown() {
    ENABLED.store(false, Release);
    if let Some(m) = map() {
        m.header().state.store(ST_CLOSED, Release);
    }
}

/// The mapping, once tracing is on (leaked, lives for the whole process).
pub fn map() -> Option<&'static Map> {
    let p = MAP.load(Acquire);
    // SAFETY: the leaked Map is never freed.
    (p != 0).then(|| unsafe { &*(p as *const Map) })
}

/// Drops summed over all rings.
pub fn drops_total() -> u64 {
    map().map_or(0, |m| (0..m.rings()).map(|i| m.ctl(i).drops.load(Relaxed)).sum::<u64>() + m.header().lost_no_ring.load(Relaxed))
}

/// Append a `key=value` line to the header text the collector copies into its output (names of ids, build id, ...).
/// Cold path; returns false when the 8 KB area is full or tracing is off.
pub fn meta(key: &str, value: &str) -> bool {
    let Some(m) = map() else { return false };
    let line = format!("{key}={}\n", value.replace('\n', " "));
    let _g = META_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let h = m.header();
    let at = h.meta_len.load(Relaxed) as usize;
    if at + line.len() > HDR - HDR_STRUCT {
        return false;
    }
    // SAFETY: inside the meta area; the lock serialises writers and readers wait for the release store below.
    unsafe { std::ptr::copy_nonoverlapping(line.as_ptr(), m.base.add(HDR_STRUCT + at), line.len()) };
    h.meta_len.store((at + line.len()) as u32, Release);
    true
}

/// Claim a ring for a new thread: first a retired one (its thread is gone; head/tail counters simply continue), else a
/// fresh one. Returns `(index, reused)`.
fn claim_ring(m: &Map) -> Option<(usize, bool)> {
    let h = m.header();
    let reuse = || (0..m.rings()).find(|&i| m.ctl(i).state.compare_exchange(2, 3, AcqRel, Relaxed).is_ok());
    if let Some(i) = reuse() {
        return Some((i, true));
    }
    let mut n = h.next_ring.load(Acquire);
    while (n as usize) < MAX_RINGS {
        match h.next_ring.compare_exchange_weak(n, n + 1, AcqRel, Acquire) {
            Ok(_) => return Some((n as usize, false)),
            Err(x) => n = x,
        }
    }
    // Every ring exists: one more look, a thread may have retired meanwhile.
    reuse().map(|i| (i, true))
}

#[cold]
#[inline(never)]
fn register(t: &mut Tls) {
    let Some(m) = map() else { return };
    let Some((i, reused)) = claim_ring(m) else {
        t.state = 2;
        m.header().lost_no_ring.fetch_add(1, Relaxed);
        return;
    };
    let c = m.ctl(i);
    c.os_tid.store(crate::clock::os_tid(), Relaxed);
    t.ctl = c;
    t.data = m.data(i);
    t.cap = 1u64 << m.header().cap_log2;
    if reused {
        // The previous owner is gone (its state store was a release after its last record): continue its counters and
        // publish what it left, so the collector reads it all.
        t.head = c.prov.load(Acquire);
        t.tail_cache = c.tail.load(Acquire);
        c.head.store(t.head, Release);
        m.header().reused.fetch_add(1, Relaxed);
    } else if !NO_PREFAULT.load(Relaxed) && crate::compat::var_os("PREFAULT").is_none_or(|v| v != "0") {
        // Pre-fault the ring here (cold, once per thread): a first touch inside `emit` costs ~25 us per 16 KB page.
        let mut o = 0usize;
        while o < (t.cap as usize) * REC {
            // SAFETY: inside this ring's data region; nobody reads it before the first head store.
            unsafe { t.data.add(o).write_volatile(0) };
            o += 4096;
        }
    }
    t.ring = i as u32;
    c.state.store(1, Release);
    t.state = 1;
    RETIRE.with(|r| r.0.set(true)); // arms the thread-exit marker (cold path only)
}

/// Thread-exit marker: when the thread dies still owning its ring, the ring is retired so a later thread can claim it
/// (threads come and go: GCD handler threads, pools; without reuse the rings run out and events are lost).
struct Retire(Cell<bool>);
impl Drop for Retire {
    fn drop(&mut self) {
        if self.0.get() {
            retire_current();
        }
    }
}
// The destructor-bearing TLS is only touched in `register` (cold); the hot path uses TLS above, which has none.
thread_local! { static RETIRE: Retire = const { Retire(Cell::new(false)) }; }

/// Mark the calling thread's ring retired: no more events from this thread, and the ring may be claimed by a new thread.
/// Optional (thread exit does it): the collector drains the ring either way.
pub fn retire_current() {
    // try_with: this also runs from a thread-local destructor; the const, destructor-free TLS stays accessible there.
    let _ = TLS.try_with(|t| {
        // SAFETY: thread-local, no aliasing.
        let t = unsafe { &mut *t.get() };
        if t.state == 1 {
            t.state = 2;
            // SAFETY: ctl points into the leaked mapping. Release: the ring's last records come before the state.
            unsafe { (*t.ctl).state.store(2, Release) };
        }
    });
}

/// Record one event. Wait-free: a full ring drops the event and counts it. Call only when `enabled()` (the macros do).
#[inline(always)]
pub fn emit(id: u32, a: u64, b: u64) {
    emit_w(id, a, b, 1)
}

/// Like [`emit`], with a weight: the record stands for `weight` events (sampling).
#[inline(always)]
pub fn emit_w(id: u32, a: u64, b: u64, weight: u16) {
    let _ = emit_try(id, a, b, weight);
}

/// Result of [`emit_try`]: the record is in the ring.
pub const EMIT_OK: u8 = 0;
/// Result of [`emit_try`]: the ring was full, the record was dropped and counted in the ring's `drops`.
pub const EMIT_DROPPED: u8 = 1;
/// Result of [`emit_try`]: this thread has no ring (all rings taken), the record was counted in `lost_no_ring`.
pub const EMIT_NO_RING: u8 = 2;

/// Like [`emit_w`], and tells the caller what happened: [`EMIT_OK`], [`EMIT_DROPPED`] or [`EMIT_NO_RING`]. For layers
/// that keep their own per-kind coverage counters. Same cost as `emit_w` (the result is a register).
#[inline(always)]
pub fn emit_try(id: u32, a: u64, b: u64, weight: u16) -> u8 {
    let ts = ticks();
    TLS.with(|t| {
        // SAFETY: thread-local, no aliasing.
        let t = unsafe { &mut *t.get() };
        if t.state != 1 {
            if t.state == 2 {
                if let Some(m) = map() {
                    m.header().lost_no_ring.fetch_add(1, Relaxed);
                }
                return EMIT_NO_RING;
            }
            register(t);
            if t.state != 1 {
                return EMIT_NO_RING;
            }
        }
        // SAFETY: ctl points into the leaked mapping; this thread is the ring's only producer.
        let c = unsafe { &*t.ctl };
        if t.head - t.tail_cache >= t.cap {
            t.tail_cache = c.tail.load(Acquire);
            if t.head - t.tail_cache >= t.cap {
                c.drops.store(c.drops.load(Relaxed) + 1, Relaxed);
                return EMIT_DROPPED;
            }
        }
        let w1 = id as u64 | ((t.ring as u64) << 32) | ((weight as u64) << 48);
        // SAFETY: the slot index is in range; the consumer does not read it before the stores below are published.
        unsafe {
            let p = t.data.add(((t.head & (t.cap - 1)) as usize) * REC) as *mut u64;
            #[cfg(all(target_arch = "aarch64", feature = "neon-store"))]
            {
                use std::arch::aarch64::{vld1q_u64, vst1q_u64};
                let w = [ts, w1, a, b];
                vst1q_u64(p, vld1q_u64(w.as_ptr()));
                vst1q_u64(p.add(2), vld1q_u64(w.as_ptr().add(2)));
            }
            #[cfg(not(all(target_arch = "aarch64", feature = "neon-store")))]
            {
                p.write(ts);
                p.add(1).write(w1);
                p.add(2).write(a);
                p.add(3).write(b);
            }
        }
        t.head += 1;
        c.prov.store(t.head, Relaxed);
        if t.head & (PUB - 1) == 0 {
            c.head.store(t.head, Release);
        }
        EMIT_OK
    })
}

/// Write `bytes` (at most [`EVENT_MAX_BYTES`](crate::EVENT_MAX_BYTES), zero-padded to 16) as one event: a head record
/// `id` with the first 16 bytes in `a`, `b`, then one [`id::CONT`](crate::id::CONT) record per further 16 bytes (its
/// weight is its index 1, 2, ...). All or none: when the ring has no room for every record, nothing is written and the
/// ring's drop counter grows by the record count. Use through [`event!`](crate::event); call only when `enabled()`.
pub fn emit_bytes(id: u32, bytes: &[u8]) -> u8 {
    let bytes = &bytes[..bytes.len().min(crate::EVENT_MAX_BYTES)];
    let n = bytes.len().div_ceil(16).max(1) as u64;
    let mut w = [0u64; crate::EVENT_MAX_BYTES / 8];
    for (k, c) in bytes.chunks(8).enumerate() {
        let mut x = [0u8; 8];
        x[..c.len()].copy_from_slice(c);
        w[k] = u64::from_le_bytes(x);
    }
    let ts = ticks();
    TLS.with(|t| {
        // SAFETY: thread-local, no aliasing.
        let t = unsafe { &mut *t.get() };
        if t.state != 1 {
            if t.state == 0 {
                register(t);
            }
            if t.state != 1 {
                if let Some(m) = map() {
                    m.header().lost_no_ring.fetch_add(n, Relaxed);
                }
                return EMIT_NO_RING;
            }
        }
        // SAFETY: ctl points into the leaked mapping; this thread is the ring's only producer.
        let c = unsafe { &*t.ctl };
        if t.head + n - t.tail_cache > t.cap {
            t.tail_cache = c.tail.load(Acquire);
            if t.head + n - t.tail_cache > t.cap {
                c.drops.store(c.drops.load(Relaxed) + n, Relaxed);
                return EMIT_DROPPED;
            }
        }
        for k in 0..n {
            let (rid, weight) = if k == 0 { (id, 1u64) } else { (crate::id::CONT, k) };
            let w1 = rid as u64 | ((t.ring as u64) << 32) | (weight << 48);
            // SAFETY: the slot index is in range; the consumer does not read it before the head stores below.
            unsafe {
                let p = t.data.add((((t.head + k) & (t.cap - 1)) as usize) * REC) as *mut u64;
                p.write(ts);
                p.add(1).write(w1);
                p.add(2).write(w[2 * k as usize]);
                p.add(3).write(w[2 * k as usize + 1]);
            }
        }
        let before = t.head;
        t.head += n;
        c.prov.store(t.head, Relaxed);
        if (before & !(PUB - 1)) != (t.head & !(PUB - 1)) {
            c.head.store(t.head, Release);
        }
        EMIT_OK
    })
}

/// End of a frame (or any unit of work) on this thread: record a [`id::FRAME`](crate::id::FRAME) event with
/// `a = frame` and publish the thread's ring with a release store, so the collector sees everything up to the
/// frame boundary without waiting for the ring to go quiet. Costs one release store (~75 ns on Apple Silicon),
/// so call it per frame, not per event.
pub fn frame_mark(frame: u64) {
    if !enabled() {
        return;
    }
    emit(crate::id::FRAME, frame, 0);
    TLS.with(|t| {
        // SAFETY: thread-local, no aliasing.
        let t = unsafe { &*t.get() };
        if t.state == 1 {
            // SAFETY: ctl points into the leaked mapping; this thread is the producer.
            unsafe { (*t.ctl).head.store(t.head, Release) };
        }
    });
}

/// Send `text` (its last 48 bytes) as [`id::STR`](crate::id::STR) records. Cold path only.
/// Record layout: `a = kind << 56 | index << 32 | chunk << 8 | chunks`, `b` = 8 bytes of text.
pub fn emit_str(kind: u8, index: u32, text: &str) {
    if !enabled() {
        return;
    }
    let t = text.as_bytes();
    let t = &t[t.len().saturating_sub(48)..];
    let chunks = t.len().div_ceil(8).max(1) as u64;
    for c in 0..chunks {
        let mut w = [0u8; 8];
        let part = &t[(c as usize * 8)..((c as usize + 1) * 8).min(t.len())];
        w[..part.len()].copy_from_slice(part);
        emit(crate::id::STR, (kind as u64) << 56 | (index as u64) << 32 | c << 8 | chunks, u64::from_le_bytes(w));
    }
}

/// Per-thread, per-site sampling countdown with a randomised gap (so a periodic event cannot alias with the gap).
/// Use through [`trace_sampled!`](crate::trace_sampled); each use site owns a `thread_local` instance.
///
/// Every `every`-th call on average (gap uniform in `1..=2*every-1`) fires, and the record carries the gap as its
/// weight: the sum of weights is an unbiased count of calls, exact up to the gap still open when tracing stops.
pub struct Sampler {
    left: Cell<u32>,
    gap: Cell<u32>,
    rng: Cell<u32>,
}

impl Sampler {
    pub const fn new() -> Self {
        Sampler { left: Cell::new(0), gap: Cell::new(0), rng: Cell::new(0x9E37_79B9) }
    }

    /// `Some(weight)` when this call should be recorded. The skip path is a decrement of a thread-local counter.
    #[inline(always)]
    pub fn tick(&self, every: u32) -> Option<u16> {
        let l = self.left.get();
        if l > 1 {
            self.left.set(l - 1);
            return None;
        }
        self.fire(every)
    }

    #[cold]
    #[inline(never)]
    fn fire(&self, every: u32) -> Option<u16> {
        let every = every.clamp(1, 32768);
        let w = self.gap.get().max(1) as u16;
        // xorshift32, seeded per thread from the stack address so threads do not move in lock step
        let mut x = self.rng.get();
        if self.gap.get() == 0 {
            x ^= (&x as *const u32 as usize >> 4) as u32 | 1;
        }
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
        self.rng.set(x);
        let g = if every == 1 { 1 } else { 1 + x % (2 * every - 1) };
        self.gap.set(g);
        self.left.set(g);
        Some(w)
    }
}

impl Default for Sampler {
    fn default() -> Self {
        Self::new()
    }
}
