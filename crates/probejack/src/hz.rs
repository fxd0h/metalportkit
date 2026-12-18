//! GPU hazard events: the call sites a Metal 4 (or any explicit-sync) port places so `runkit-hazards` can tell, per
//! resource, whether a GPU read can see wrong content. One function per event of the `runkit-hazards` schema
//! (`runkit-hazards --list-schema`); the reader needs no project adapter.
//!
//! * Off (the default; `level::HAZARDS` clear) every function is one relaxed load and a branch.
//! * On, a function writes one ringtrace record, or two for events that carry more than two words (a *head* record and a
//!   *continuation* record, written back to back by the same thread; the reader pairs them, see [`Decoder`]).
//! * Heavy kinds can be sampled ([`set_sample`], `MPK_PROBEJACK_HZ_SAMPLE=read=8`): one in N is written, the rest counted exactly.
//! * Every function also counts, per event kind, whether the record was written, dropped (ring full) or lost (no ring
//!   for this thread): [`coverage`]. [`publish_coverage`] (called by `shutdown`) puts the counts in the trace header and the
//!   identity file, so a report can say `n/a (read: 12 dropped)` instead of a bare 0.
//!
//! Handles (`cb`, `queue`, `res`, `set`, `table`, `event`, `program`) are any 64-bit identifier the port chooses: a pointer, an
//! index, a hash. They only need to be stable and distinct for the lifetime they matter. For command buffers use a
//! *submission id* ([`submission_id`]): a pooled command buffer object is reused, a submission is not. Use
//! [`NONE`] where a handle or value is unknown.
//!
//! ```no_run
//! use probejack::hz;
//! probejack::init_from_env(); // MPK_PROBEJACK_LEVEL=hazards MPK_PROBEJACK_SHM=run1
//! let (q, cb) = (1u64, hz::submission_id());
//! hz::cb_encode(cb, q);
//! hz::gpu_write(7 /*res*/, cb, hz::Write::Compute, 1 /*generation*/);
//! hz::cb_commit(cb, q);
//! hz::event_signal(cb, 99 /*event*/, 5 /*value*/, q);
//! ```

use crate::{kind, level, on};
use std::cell::Cell;
use std::sync::atomic::{AtomicU32, AtomicU64, Ordering::Relaxed};

/// "No value": an unknown queue, generation, resource or replaced resource.
pub const NONE: u64 = u64::MAX;

/// Record ids of the hazard events. `0x0300..=0x03FF` is reserved for them.
pub mod id {
    pub const CB_ENCODE: u32 = 0x0300;
    pub const CB_COMMIT: u32 = 0x0301;
    pub const CB_SCHEDULED: u32 = 0x0302;
    pub const CB_COMPLETED: u32 = 0x0303;
    pub const BARRIER: u32 = 0x0304;
    pub const FENCE_SIGNAL: u32 = 0x0305;
    pub const FENCE_WAIT: u32 = 0x0306;
    pub const EVENT_SIGNAL: u32 = 0x0307;
    pub const EVENT_WAIT: u32 = 0x0308;
    pub const RES_ADD: u32 = 0x0309;
    pub const RES_REMOVE: u32 = 0x030A;
    pub const RES_COMMIT: u32 = 0x030B;
    pub const RES_ATTACH: u32 = 0x030C;
    pub const RES_USE: u32 = 0x030D;
    pub const TABLE_BIND: u32 = 0x030E;
    pub const TABLE_UPDATE: u32 = 0x030F;
    pub const RES_CREATE: u32 = 0x0310;
    pub const RES_DESTROY: u32 = 0x0311;
    pub const READ: u32 = 0x0312;
    pub const GPU_WRITE: u32 = 0x0313;
    pub const CPU_WRITE: u32 = 0x0314;
    pub const CPU_UPLOAD: u32 = 0x0315;
    pub const LABEL: u32 = 0x0316;
    pub const UPLOAD_DECIDED: u32 = 0x0317;
    /// Second record of an event with more than two words; follows its head record on the same ring.
    pub const CONT: u32 = 0x03FF;
    pub const FIRST: u32 = 0x0300;
    pub const LAST: u32 = 0x03FF;
}

/// Event kinds, for the coverage counters (index = id - 0x0300, except `LABEL`).
const NAMES: [&str; 24] = [
    "cb_encode", "cb_commit", "cb_scheduled", "cb_completed", "barrier", "fence_signal", "fence_wait", "event_signal", "event_wait",
    "residency_add", "residency_remove", "residency_commit", "residency_attach", "residency_use", "table_bind", "table_update",
    "resource_create", "resource_destroy", "read", "gpu_write", "cpu_write", "cpu_upload", "label", "upload_decided",
];
const NK: usize = NAMES.len();

/// What a resource is, for `resource_create`.
#[repr(u8)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ResKind {
    Other = 0,
    Buffer = 1,
    Texture = 2,
    Heap = 3,
    AccelerationStructure = 4,
}

/// Why `resource_destroy` was called. Only `Destroyed` ends the resource's life: a read after it is READ_AFTER_DESTROY.
#[repr(u8)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Reason {
    /// The object is gone (released, memory returned).
    Destroyed = 0,
    /// Its backing memory or residency was dropped but the resource id stays valid and may be read again (evicted, pooled, recycled).
    Kept = 1,
}

/// What backs a resource's content, for `resource_create_backed`. Decides whether a CPU write into the *source* memory while the GPU
/// reads is a hazard (`Shared`) or only information (`Copied`).
#[repr(u8)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Backing {
    /// Not stated (`resource_create`): the report treats it as shared and says so.
    Unspecified = 0,
    /// The GPU reads the very memory the CPU writes (zero-copy / shared storage).
    Shared = 1,
    /// The producer copies the source into its own GPU object (upload, detile): a write to the source memory does not touch what the GPU reads.
    Copied = 2,
}

/// What a producer decided when it noticed that a resource's source memory was written (`upload_decided`).
#[repr(u8)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Decision {
    /// The new content was uploaded / copied.
    Uploaded = 0,
    /// Skipped on purpose: the GPU copy already needs no refresh (the content is unchanged, or the change is the producer's own write).
    SkippedUnchanged = 1,
    /// Skipped although the content changed: the GPU keeps reading the old copy (a real staleness).
    KeptOldCopy = 2,
    /// Postponed to a later frame / job: the GPU reads the old copy until then.
    Deferred = 3,
}

/// How the GPU wrote a resource.
#[repr(u8)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Write {
    /// Blit / copy.
    Copy = 0,
    /// Compute dispatch.
    Compute = 1,
    /// Render pass attachment or UAV write.
    Render = 2,
}

/// Barrier scope bits (`barrier(cb, scope)`): which resource classes the barrier orders.
pub mod scope {
    pub const BUFFERS: u64 = 1;
    pub const TEXTURES: u64 = 2;
    pub const RENDER_TARGETS: u64 = 4;
    pub const ALL: u64 = 7;
}

// ---- coverage counters -----------------------------------------------------------------------------------------------

const SHARDS: usize = 16;
#[repr(align(128))]
struct Shard {
    emitted: [AtomicU64; NK],
    dropped: [AtomicU64; NK],
    lost: [AtomicU64; NK],
    skipped: [AtomicU64; NK],
    /// Self-cost meter: calls timed (1 in [`COST_EVERY`] per thread and kind) and the clock ticks they took.
    cost_n: [AtomicU64; NK],
    cost_ticks: [AtomicU64; NK],
    /// Continuation records written without a head, or heads without a continuation (a drop between the two).
    torn: AtomicU64,
}
#[allow(clippy::declare_interior_mutable_const)]
const SHARD0: Shard = Shard { emitted: [const { AtomicU64::new(0) }; NK], dropped: [const { AtomicU64::new(0) }; NK], lost: [const { AtomicU64::new(0) }; NK], skipped: [const { AtomicU64::new(0) }; NK], cost_n: [const { AtomicU64::new(0) }; NK], cost_ticks: [const { AtomicU64::new(0) }; NK], torn: AtomicU64::new(0) };
static SHARD_TAB: [Shard; SHARDS] = [SHARD0; SHARDS];
static NEXT_SHARD: AtomicU32 = AtomicU32::new(0);
/// Per-thread state in one place (one TLS lookup per call): shard index, sampling tick and self-cost tick per kind.
struct Tls {
    shard: Cell<usize>,
    tick: [Cell<u32>; NK],
    ctick: [Cell<u32>; NK],
}
thread_local! {
    static TLS: Tls = const { Tls { shard: Cell::new(usize::MAX), tick: [const { Cell::new(0) }; NK], ctick: [const { Cell::new(0) }; NK] } };
}
/// Sampling rate per kind: 1 = every event; N = one in N per thread (the rest are counted in `skipped`, exactly).
static RATE: [AtomicU32; NK] = [const { AtomicU32::new(1) }; NK];

/// Write only one in `n` events of `kind` (a name from [`Coverage::kind`], e.g. `"read"`), per thread; the others are
/// counted exactly (`Coverage::skipped`) and the report says `sampled 1/N, total M`. `n <= 1` turns sampling off. Returns false for an
/// unknown kind. Sampling drops information: a hazard involving a sampled kind can be missed; the coverage line says so.
pub fn set_sample(kind: &str, n: u32) -> bool {
    match NAMES.iter().position(|x| *x == kind) {
        Some(k) => {
            RATE[k].store(n.max(1), Relaxed);
            true
        }
        None => false,
    }
}

/// `read=8,cpu_write=2` (what `MPK_PROBEJACK_HZ_SAMPLE` holds).
pub fn set_sample_spec(spec: &str) {
    for it in spec.split(',') {
        if let Some((k, v)) = it.split_once('=') {
            if let Ok(n) = v.trim().parse() {
                set_sample(k.trim(), n);
            }
        }
    }
}

/// Count a call that sampling skips; true when this call must be skipped.
#[inline(always)]
fn skip(k: usize) -> bool {
    let r = RATE[k].load(Relaxed);
    if r <= 1 {
        return false;
    }
    let hit = TLS.with(|t| {
        let c = t.tick[k].get() + 1;
        if c >= r {
            t.tick[k].set(0);
            false
        } else {
            t.tick[k].set(c);
            true
        }
    });
    if hit {
        shard().skipped[k].fetch_add(1, Relaxed);
    }
    hit
}

#[inline(always)]
fn shard() -> &'static Shard {
    shard_due(usize::MAX).0
}

/// This thread's shard and, for kind `k` (`usize::MAX` = none), whether the self-cost meter times this call: one TLS lookup for both.
#[inline(always)]
fn shard_due(k: usize) -> (&'static Shard, bool) {
    TLS.with(|t| {
        let mut i = t.shard.get();
        if i == usize::MAX {
            i = NEXT_SHARD.fetch_add(1, Relaxed) as usize % SHARDS;
            t.shard.set(i);
        }
        let due = if k < NK {
            // free-running counter, every COST_EVERY-th call is timed (power of two)
            let c = t.ctick[k].get().wrapping_add(1);
            t.ctick[k].set(c);
            c & (COST_EVERY - 1) == 0
        } else {
            false
        };
        (&SHARD_TAB[i], due)
    })
}

/// Per event kind: records written, dropped because the ring was full, lost because the thread had no ring. One event
/// counts once (a two-record event is "emitted" only when both records were written).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Coverage {
    pub kind: &'static str,
    pub emitted: u64,
    pub dropped: u64,
    pub lost_no_ring: u64,
    /// Calls not written because of sampling (exact).
    pub skipped: u64,
    /// Sampling rate in force: 1 = every event, N = one in N.
    pub rate: u32,
}

/// Counts since the process started (only calls made while `level::HAZARDS` was on are counted).
pub fn coverage() -> Vec<Coverage> {
    (0..NK)
        .map(|k| {
            let sum = |f: &dyn Fn(&Shard) -> &AtomicU64| SHARD_TAB.iter().map(|s| f(s).load(Relaxed)).sum::<u64>();
            Coverage { kind: NAMES[k], emitted: sum(&|s| &s.emitted[k]), dropped: sum(&|s| &s.dropped[k]), lost_no_ring: sum(&|s| &s.lost[k]), skipped: sum(&|s| &s.skipped[k]), rate: RATE[k].load(Relaxed) }
        })
        .collect()
}

static GAPS: AtomicU64 = AtomicU64::new(0);

/// The hazard level was switched on again after having been off (a producer that flips the category at run time calls this at
/// each resume). The report says the trace has gaps and distrusts the classes that need a complete history.
pub fn note_gap() {
    GAPS.fetch_add(1, Relaxed);
}

/// Heads written whose continuation was dropped.
pub fn torn() -> u64 {
    SHARD_TAB.iter().map(|s| s.torn.load(Relaxed)).sum()
}

/// Write the coverage counts where a reader finds them: the trace's meta text (`pj.hz.<kind>=emitted,dropped,lost`, one line per
/// kind with any count; the last one wins) and the identity file (`kv`). `shutdown` calls it; call it earlier to
/// make a trace that may never reach `shutdown` (a crash) still carry them. Cold path.
pub fn publish_coverage() {
    let cov = coverage();
    if cov.iter().all(|c| c.emitted + c.dropped + c.lost_no_ring + c.skipped == 0) {
        return;
    }
    for c in &cov {
        if c.emitted + c.dropped + c.lost_no_ring + c.skipped == 0 {
            continue;
        }
        let v = format!("{},{},{},{},{}", c.emitted, c.dropped, c.lost_no_ring, c.skipped, c.rate);
        ringtrace::meta(&format!("pj.hz.{}", c.kind), &v);
        crate::set_kv(&format!("hz.{}", c.kind), &v);
    }
    let g = GAPS.load(Relaxed);
    if g != 0 {
        ringtrace::meta("pj.hz.gaps", &g.to_string());
        crate::set_kv("hz.gaps", &g.to_string());
    }
    let t = torn();
    if t != 0 {
        ringtrace::meta("pj.hz.torn", &t.to_string());
        crate::set_kv("hz.torn", &t.to_string());
    }
}

// ---- self-cost meter ------------------------------------------------------------------------------------------------

/// The meter times every `COST_EVERY`-th call of each kind on each thread (a plain per-thread counter, no RNG: with `n` calls
/// on a thread, exactly `n / COST_EVERY` are timed). A timed call includes the sampling test and the ring write.
pub const COST_EVERY: u32 = 64; // power of two

#[inline(always)]
fn cost_add(s: &Shard, k: usize, ticks: u64) {
    s.cost_n[k].fetch_add(1, Relaxed);
    s.cost_ticks[k].fetch_add(ticks, Relaxed);
}

/// Monotonic clock ticks (`mach_absolute_time` on macOS, nanoseconds elsewhere). Resolution can be coarse (41.7 ns on some
/// Apple Silicon): the mean over many timed calls is what means something, one timed call does not.
#[inline(always)]
#[allow(deprecated)]
fn now_ticks() -> u64 {
    #[cfg(target_os = "macos")]
    {
        // SAFETY: no arguments, no preconditions.
        unsafe { libc::mach_absolute_time() }
    }
    #[cfg(not(target_os = "macos"))]
    {
        use std::sync::OnceLock;
        static T0: OnceLock<std::time::Instant> = OnceLock::new();
        T0.get_or_init(std::time::Instant::now).elapsed().as_nanos() as u64
    }
}

/// Nanoseconds per tick of [`now_ticks`].
#[allow(deprecated)]
fn tick_ns() -> f64 {
    #[cfg(target_os = "macos")]
    {
        let mut tb = libc::mach_timebase_info { numer: 0, denom: 0 };
        // SAFETY: valid out pointer.
        unsafe { libc::mach_timebase_info(&mut tb) };
        if tb.denom == 0 {
            1.0
        } else {
            tb.numer as f64 / tb.denom as f64
        }
    }
    #[cfg(not(target_os = "macos"))]
    {
        1.0
    }
}

/// Mean cost in ns of the timing itself (two clock reads around nothing), measured once; subtracted from every timed call.
fn timer_overhead_ns() -> f64 {
    static V: std::sync::OnceLock<f64> = std::sync::OnceLock::new();
    *V.get_or_init(|| {
        let n = 20_000u64;
        let mut sum = 0u64;
        for _ in 0..n {
            let t = std::hint::black_box(now_ticks());
            sum += std::hint::black_box(now_ticks()).wrapping_sub(t);
        }
        sum as f64 * tick_ns() / n as f64
    })
}

/// Self-cost of one event kind (see [`cost`]).
#[derive(Debug, Clone, PartialEq)]
pub struct Cost {
    pub kind: &'static str,
    /// Calls that reached the writer (written + dropped + lost + skipped by sampling): exact.
    pub emits: u64,
    /// Calls that were timed (exactly one in [`COST_EVERY`] per thread).
    pub sampled: u64,
    /// Total time of the timed calls, ns, as measured (timer cost included).
    pub sampled_ns: f64,
    /// Mean cost of one call, ns, timer cost subtracted; `None` when nothing was timed.
    pub ns_per_emit: Option<f64>,
    /// `emits * ns_per_emit`, ms; `None` when nothing was timed.
    pub est_ms: Option<f64>,
}

/// Self-cost of every kind that has calls, since the process started. Cold path.
pub fn cost() -> Vec<Cost> {
    let cov = coverage();
    let (tns, ov) = (tick_ns(), timer_overhead_ns());
    (0..NK)
        .map(|k| {
            let n: u64 = SHARD_TAB.iter().map(|s| s.cost_n[k].load(Relaxed)).sum();
            let ticks: u64 = SHARD_TAB.iter().map(|s| s.cost_ticks[k].load(Relaxed)).sum();
            let c = &cov[k];
            let emits = c.emitted + c.dropped + c.lost_no_ring + c.skipped;
            let ns = ticks as f64 * tns;
            let per = (n > 0).then(|| (ns / n as f64 - ov).max(0.0));
            Cost { kind: NAMES[k], emits, sampled: n, sampled_ns: ns, ns_per_emit: per, est_ms: per.map(|p| emits as f64 * p / 1e6) }
        })
        .filter(|c| c.emits != 0 || c.sampled != 0)
        .collect()
}

/// Text lines for a coverage report: one `probe-cost kind=<k> emits=N sampled=M ns_per_emit=X est_ms=Y` per kind with calls, plus
/// one for every kind in `always` that has none (`n/a`, never 0: no call was seen, so nothing was measured), then
/// `probe-cost total est_ms_total=… est_ms_per_frame=… pct_of_frame=…` from `frames` rendered so far and the mean `frame_ms`. `n/a` also when a
/// kind has too few calls to have been timed, or `frames`/`frame_ms` is 0.
pub fn cost_lines(frames: u64, frame_ms: f64, always: &[&str]) -> Vec<String> {
    let mut v = cost();
    for a in always {
        if !v.iter().any(|c| c.kind == *a) {
            if let Some(k) = NAMES.iter().position(|x| x == a) {
                v.push(Cost { kind: NAMES[k], emits: 0, sampled: 0, sampled_ns: 0.0, ns_per_emit: None, est_ms: None });
            }
        }
    }
    let f = |o: Option<f64>, p: usize| o.map_or("n/a".to_string(), |x| format!("{x:.p$}"));
    let mut out: Vec<String> = v
        .iter()
        .map(|c| {
            if c.emits == 0 {
                format!("probe-cost kind={} emits=n/a sampled=n/a ns_per_emit=n/a est_ms=n/a", c.kind)
            } else {
                format!("probe-cost kind={} emits={} sampled={} ns_per_emit={} est_ms={}", c.kind, c.emits, c.sampled, f(c.ns_per_emit, 1), f(c.est_ms, 3))
            }
        })
        .collect();
    let timed: Vec<&Cost> = v.iter().filter(|c| c.est_ms.is_some()).collect();
    let untimed = v.iter().filter(|c| c.emits != 0 && c.est_ms.is_none()).count();
    let note = if untimed > 0 { format!(" untimed_kinds={untimed}") } else { String::new() };
    if timed.is_empty() {
        out.push("probe-cost total est_ms_total=n/a est_ms_per_frame=n/a pct_of_frame=n/a".to_string());
    } else {
        let total: f64 = timed.iter().map(|c| c.est_ms.unwrap()).sum();
        let (per_frame, pct) = if frames == 0 {
            ("n/a".to_string(), "n/a".to_string())
        } else {
            let pf = total / frames as f64;
            (format!("{pf:.4}"), if frame_ms > 0.0 { format!("{:.3}", pf / frame_ms * 100.0) } else { "n/a".into() })
        };
        out.push(format!("probe-cost total est_ms_total={total:.3} est_ms_per_frame={per_frame} pct_of_frame={pct}{note}"));
    }
    out
}

// ---- writing ---------------------------------------------------------------------------------------------------------

#[inline(always)]
fn count(s: &Shard, k: usize, r: u8) {
    let c = match r {
        ringtrace::EMIT_OK => &s.emitted[k],
        ringtrace::EMIT_DROPPED => &s.dropped[k],
        _ => &s.lost[k],
    };
    c.fetch_add(1, Relaxed);
}

#[inline(always)]
fn put(k: usize, rid: u32, a: u64, b: u64) {
    if !ringtrace::enabled() {
        return;
    }
    let (s, due) = shard_due(k);
    if due {
        return put_timed(s, k, rid, a, b);
    }
    put_in(s, k, rid, a, b)
}

#[inline(never)]
#[cold]
fn put_timed(s: &Shard, k: usize, rid: u32, a: u64, b: u64) {
    let t = now_ticks();
    put_in(s, k, rid, a, b);
    cost_add(s, k, now_ticks().wrapping_sub(t));
}

#[inline(always)]
fn put_in(s: &Shard, k: usize, rid: u32, a: u64, b: u64) {
    if skip(k) {
        return;
    }
    count(s, k, ringtrace::emit_try(rid, a, b, 1));
}

#[inline(always)]
fn put2(k: usize, rid: u32, a: u64, b: u64, c: u64, d: u64) {
    if !ringtrace::enabled() {
        return;
    }
    let (s, due) = shard_due(k);
    if due {
        return put2_timed(s, k, rid, a, b, c, d);
    }
    put2_in(s, k, rid, a, b, c, d)
}

#[inline(never)]
#[cold]
fn put2_timed(s: &Shard, k: usize, rid: u32, a: u64, b: u64, c: u64, d: u64) {
    let t = now_ticks();
    put2_in(s, k, rid, a, b, c, d);
    cost_add(s, k, now_ticks().wrapping_sub(t));
}

#[inline(always)]
fn put2_in(s: &Shard, k: usize, rid: u32, a: u64, b: u64, c: u64, d: u64) {
    if skip(k) {
        return;
    }
    let r = ringtrace::emit_try(rid, a, b, 1);
    if r != ringtrace::EMIT_OK {
        count(s, k, r);
        return; // no orphan continuation
    }
    let r2 = ringtrace::emit_try(id::CONT, c, d, 1);
    if r2 != ringtrace::EMIT_OK {
        s.torn.fetch_add(1, Relaxed);
    }
    count(s, k, r2);
}

/// A fresh submission id (never 0, never [`NONE`]). Use one per command buffer *use*, not per command buffer object.
pub fn submission_id() -> u64 {
    static N: AtomicU64 = AtomicU64::new(1);
    N.fetch_add(1, Relaxed)
}

macro_rules! gate {
    () => {
        if !on(level::HAZARDS) {
            return;
        }
    };
}

/// Benchmark only: the same call as [`barrier`] / [`table_update`] without the meter's per-call counter, to measure what the meter adds.
#[doc(hidden)]
#[inline(always)]
pub fn bench_unmetered_barrier(cb: u64, scope: u64) {
    gate!();
    if ringtrace::enabled() {
        put_in(shard(), 4, id::BARRIER, cb, scope)
    }
}
#[doc(hidden)]
#[inline(always)]
pub fn bench_unmetered_table_update(table: u64, slot: u64, res: u64) {
    gate!();
    if ringtrace::enabled() {
        put2_in(shard(), 15, id::TABLE_UPDATE, table, slot, res, 0)
    }
}

// command buffers
/// First command of `cb` is recorded (CPU), on `queue` (or [`NONE`]).
#[inline(always)]
pub fn cb_encode(cb: u64, queue: u64) {
    gate!();
    put(0, id::CB_ENCODE, cb, queue)
}
/// `cb` is committed to `queue`. Commit order per queue is the order of these events.
#[inline(always)]
pub fn cb_commit(cb: u64, queue: u64) {
    gate!();
    put(1, id::CB_COMMIT, cb, queue)
}
/// The GPU started `cb` (scheduled handler).
#[inline(always)]
pub fn cb_scheduled(cb: u64, queue: u64) {
    gate!();
    put(2, id::CB_SCHEDULED, cb, queue)
}
/// `cb` finished on the GPU (completion handler, or a wait that saw it complete).
#[inline(always)]
pub fn cb_completed(cb: u64, queue: u64) {
    gate!();
    put(3, id::CB_COMPLETED, cb, queue)
}
/// A barrier recorded in `cb` (`scope` bits: [`scope`]).
#[inline(always)]
pub fn barrier(cb: u64, scope: u64) {
    gate!();
    put(4, id::BARRIER, cb, scope)
}

// fences and events. `cb` is the command buffer the operation is attached to: for a signal, the one that produced the
// signalled work; for a wait, the first one that must wait. `queue` is the queue the operation was issued on.
/// `fence` is signalled after `cb`'s work (value 0 for a binary fence).
#[inline(always)]
pub fn fence_signal(cb: u64, fence: u64, value: u64, queue: u64) {
    gate!();
    put2(5, id::FENCE_SIGNAL, cb, fence, value, queue)
}
/// `cb` waits for `fence`.
#[inline(always)]
pub fn fence_wait(cb: u64, fence: u64, value: u64, queue: u64) {
    gate!();
    put2(6, id::FENCE_WAIT, cb, fence, value, queue)
}
/// A shared event is signalled with `value` after `cb`'s work. A wait for `v` is met by any signal `<= v` (events are monotonic).
#[inline(always)]
pub fn event_signal(cb: u64, event: u64, value: u64, queue: u64) {
    gate!();
    put2(7, id::EVENT_SIGNAL, cb, event, value, queue)
}
/// `cb` waits for `event` to reach `value`.
#[inline(always)]
pub fn event_wait(cb: u64, event: u64, value: u64, queue: u64) {
    gate!();
    put2(8, id::EVENT_WAIT, cb, event, value, queue)
}

// residency sets
/// `res` is added to residency set `set` (takes effect at [`residency_commit`]).
#[inline(always)]
pub fn residency_add(set: u64, res: u64) {
    gate!();
    put(9, id::RES_ADD, set, res)
}
/// `res` is removed from `set` (takes effect at [`residency_commit`]).
#[inline(always)]
pub fn residency_remove(set: u64, res: u64) {
    gate!();
    put(10, id::RES_REMOVE, set, res)
}
/// `set` is committed (its pending adds and removes become visible). `queue`: the queue it is committed for, or [`NONE`].
#[inline(always)]
pub fn residency_commit(set: u64, queue: u64) {
    gate!();
    put(11, id::RES_COMMIT, set, queue)
}
/// `set` is attached to `queue` (`addResidencySet` on the queue): its resources are resident for every command buffer committed to it.
#[inline(always)]
pub fn residency_attach(set: u64, queue: u64) {
    gate!();
    put(12, id::RES_ATTACH, set, queue)
}
/// `set` is used by command buffer `cb` (`useResidencySet` on the command buffer).
#[inline(always)]
pub fn residency_use(set: u64, cb: u64) {
    gate!();
    put(13, id::RES_USE, set, cb)
}

// argument tables
/// `cb` uses argument table `table`.
#[inline(always)]
pub fn table_bind(table: u64, cb: u64) {
    gate!();
    put(14, id::TABLE_BIND, table, cb)
}
/// The CPU rewrites entry `slot` of `table` with `res` ([`NONE`] when not known).
#[inline(always)]
pub fn table_update(table: u64, slot: u64, res: u64) {
    gate!();
    put2(15, id::TABLE_UPDATE, table, slot, res, 0)
}

// resources
/// A resource exists. `size` in bytes (0 unknown). `resident`: backed by a heap that is resident for every command buffer (no
/// residency set needed). `replaces`: the resource this one takes the place of (a resize or a re-create under the same
/// name), or [`NONE`].
#[inline(always)]
pub fn resource_create(res: u64, kind: ResKind, size: u64, resident: bool, replaces: u64) {
    resource_create_backed(res, kind, size, resident, replaces, Backing::Unspecified)
}
/// [`resource_create`] with the resource's [`Backing`]: `Copied` when the producer copies the source memory into this GPU object
/// (a CPU write to the source while the GPU reads is then not WRITE_WHILE_IN_FLIGHT), `Shared` when the GPU reads the CPU-written memory itself.
#[inline(always)]
pub fn resource_create_backed(res: u64, kind: ResKind, size: u64, resident: bool, replaces: u64, backing: Backing) {
    gate!();
    put2(16, id::RES_CREATE, res, size, kind as u64 | (resident as u64) << 8 | (backing as u64) << 16, replaces)
}
/// A resource is released or its backing is dropped; see [`Reason`]. Only `Reason::Destroyed` makes a later read a hazard.
#[inline(always)]
pub fn resource_destroy(res: u64, reason: Reason) {
    gate!();
    put(17, id::RES_DESTROY, res, reason as u64)
}

// reads and writes
/// A GPU command in `cb` (a submission id) reads `res` with `program` (a shader, pipeline or pass id; [`NONE`] unknown). `gen`
/// is the content generation the reader was bound to, [`NONE`] if not known: the reader flags `gen` older than the
/// newest write seen before the read.
#[inline(always)]
pub fn read(res: u64, cb: u64, program: u64, gen: u64) {
    gate!();
    put2(18, id::READ, res, cb, program, gen)
}
/// A GPU command in `cb` writes `res`; `gen` is the content generation after the write.
#[inline(always)]
pub fn gpu_write(res: u64, cb: u64, how: Write, gen: u64) {
    gate!();
    put2(19, id::GPU_WRITE, res, cb, how as u64, gen)
}
/// The CPU writes bytes `off..off+size` of `res` (`size` 0 = the whole resource) in GPU-visible memory, now. `gen` is the new
/// content generation. A CPU write while a command buffer that reads `res` has not completed is WRITE_WHILE_IN_FLIGHT.
#[inline(always)]
pub fn cpu_write(res: u64, gen: u64, off: u64, size: u64) {
    gate!();
    put2(20, id::CPU_WRITE, res, gen, off, size)
}
/// Like [`cpu_write`], for a new upload of the contents (a whole-resource refill from a staging copy).
#[inline(always)]
pub fn cpu_upload(res: u64, gen: u64, off: u64, size: u64) {
    gate!();
    put2(21, id::CPU_UPLOAD, res, gen, off, size)
}
/// The producer noticed a write to the source memory of `res` (generation `gen`, the one given to `cpu_write`) and decided what to do about
/// the GPU copy: see [`Decision`]. Call it at every exit of the upload decision, so that a notice without a decision is visible as such.
/// `runkit-hazards` raises STALE_READ only for `KeptOldCopy` / `Deferred`; a notice with no decision at all is NO_UPLOAD_DECISION.
#[inline(always)]
pub fn upload_decided(res: u64, gen: u64, decision: Decision) {
    gate!();
    put2(23, id::UPLOAD_DECIDED, res, gen, decision as u64, 0)
}
/// Give `obj` (a resource, queue, program, set...) a name the report prints. Cold path; call once per object.
pub fn label(obj: u64, name: &str) {
    gate!();
    let i = crate::intern(kind::LABEL, name);
    put(22, id::LABEL, obj, i as u64)
}

// ---- reading ---------------------------------------------------------------------------------------------------------

/// One decoded hazard event (what `runkit-hazards` reads). Field names follow its schema.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Event {
    CbEncode { cb: u64, queue: u64 },
    CbCommit { cb: u64, queue: u64 },
    CbScheduled { cb: u64, queue: u64 },
    CbCompleted { cb: u64, queue: u64 },
    Barrier { cb: u64, scope: u64 },
    FenceSignal { cb: u64, obj: u64, value: u64, queue: u64 },
    FenceWait { cb: u64, obj: u64, value: u64, queue: u64 },
    EventSignal { cb: u64, obj: u64, value: u64, queue: u64 },
    EventWait { cb: u64, obj: u64, value: u64, queue: u64 },
    ResidencyAdd { set: u64, res: u64 },
    ResidencyRemove { set: u64, res: u64 },
    ResidencyCommit { set: u64, queue: u64 },
    ResidencyAttach { set: u64, queue: u64 },
    ResidencyUse { set: u64, cb: u64 },
    TableBind { table: u64, cb: u64 },
    TableUpdate { table: u64, slot: u64, res: u64 },
    ResourceCreate { res: u64, size: u64, kind: u8, resident: bool, replaces: u64, backing: u8 },
    ResourceDestroy { res: u64, reason: u64 },
    Read { res: u64, cb: u64, program: u64, gen: u64 },
    GpuWrite { res: u64, cb: u64, how: u64, gen: u64 },
    CpuWrite { res: u64, gen: u64, off: u64, size: u64, upload: bool },
    UploadDecided { res: u64, gen: u64, decision: u8 },
    Label { obj: u64, name_index: u32 },
}

/// Turns `(id, a, b)` of ringtrace records (one ring, in order) into [`Event`]s, pairing head and continuation records.
/// A head without its continuation, or a continuation without a head, is counted in `torn` and produces no event.
#[derive(Default)]
pub struct Decoder {
    head: Option<(u32, u64, u64)>,
    pub torn: u64,
}

impl Decoder {
    /// `None` for ids that are not hazard events, for a head that waits for its continuation, and for torn records.
    pub fn push(&mut self, rid: u32, a: u64, b: u64) -> Option<Event> {
        if rid == id::CONT {
            return match self.head.take() {
                Some((h, ha, hb)) => Some(Self::two(h, ha, hb, a, b)),
                None => {
                    self.torn += 1;
                    None
                }
            };
        }
        if !(id::FIRST..id::CONT).contains(&rid) {
            return None;
        }
        if self.head.take().is_some() {
            self.torn += 1;
        }
        match rid {
            id::FENCE_SIGNAL | id::FENCE_WAIT | id::EVENT_SIGNAL | id::EVENT_WAIT | id::TABLE_UPDATE | id::RES_CREATE | id::READ | id::GPU_WRITE
            | id::CPU_WRITE | id::CPU_UPLOAD | id::UPLOAD_DECIDED => {
                self.head = Some((rid, a, b));
                None
            }
            id::CB_ENCODE => Some(Event::CbEncode { cb: a, queue: b }),
            id::CB_COMMIT => Some(Event::CbCommit { cb: a, queue: b }),
            id::CB_SCHEDULED => Some(Event::CbScheduled { cb: a, queue: b }),
            id::CB_COMPLETED => Some(Event::CbCompleted { cb: a, queue: b }),
            id::BARRIER => Some(Event::Barrier { cb: a, scope: b }),
            id::RES_ADD => Some(Event::ResidencyAdd { set: a, res: b }),
            id::RES_REMOVE => Some(Event::ResidencyRemove { set: a, res: b }),
            id::RES_COMMIT => Some(Event::ResidencyCommit { set: a, queue: b }),
            id::RES_ATTACH => Some(Event::ResidencyAttach { set: a, queue: b }),
            id::RES_USE => Some(Event::ResidencyUse { set: a, cb: b }),
            id::TABLE_BIND => Some(Event::TableBind { table: a, cb: b }),
            id::RES_DESTROY => Some(Event::ResourceDestroy { res: a, reason: b }),
            id::LABEL => Some(Event::Label { obj: a, name_index: b as u32 }),
            _ => None,
        }
    }

    fn two(h: u32, a: u64, b: u64, c: u64, d: u64) -> Event {
        match h {
            id::FENCE_SIGNAL => Event::FenceSignal { cb: a, obj: b, value: c, queue: d },
            id::FENCE_WAIT => Event::FenceWait { cb: a, obj: b, value: c, queue: d },
            id::EVENT_SIGNAL => Event::EventSignal { cb: a, obj: b, value: c, queue: d },
            id::EVENT_WAIT => Event::EventWait { cb: a, obj: b, value: c, queue: d },
            id::TABLE_UPDATE => Event::TableUpdate { table: a, slot: b, res: c },
            id::RES_CREATE => Event::ResourceCreate { res: a, size: b, kind: c as u8, resident: (c >> 8) & 1 != 0, replaces: d, backing: ((c >> 16) & 0xFF) as u8 },
            id::UPLOAD_DECIDED => Event::UploadDecided { res: a, gen: b, decision: c as u8 },
            id::READ => Event::Read { res: a, cb: b, program: c, gen: d },
            id::GPU_WRITE => Event::GpuWrite { res: a, cb: b, how: c, gen: d },
            id::CPU_WRITE => Event::CpuWrite { res: a, gen: b, off: c, size: d, upload: false },
            _ => Event::CpuWrite { res: a, gen: b, off: c, size: d, upload: true },
        }
    }
}

/// Name of the event kind behind a record id (`None` for ids that are not hazard events).
pub fn kind_name(rid: u32) -> Option<&'static str> {
    let k = rid.checked_sub(id::FIRST)? as usize;
    NAMES.get(k).copied()
}
