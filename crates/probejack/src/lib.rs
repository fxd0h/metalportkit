//! probejack: one thin connection layer between a program (game, engine, emulator, port) and the tools that look at it.
//!
//! The program links this once and places call sites. Each call site costs one relaxed load of [`pj_level`] when its
//! category is off (the arguments are not evaluated). When on, the call becomes a 32-byte record in a
//! [ringtrace](https://github.com/fxd0h/ringtrace) ring, drained by a separate collector process.
//!
//! Categories (bits of the level word): [`level::EVENTS`], [`level::FRAMES`] (frame, pass and GPU time records),
//! [`level::DIGESTS`] (buffer and target digests), [`level::COUNTERS`] and [`level::HAZARDS`] (GPU hazard events, module [`hz`]). Run identity (binary SHA-1, switches,
//! cache key) is written once at init and at shutdown. The record layout is in `docs/schema.md`; [`schema`] decodes it.
//!
//! ```no_run
//! use probejack::{pj_counter, pj_digest, pj_event, pj_gpu_time, pj_pass_begin, pj_pass_end};
//! probejack::init_from_env();                    // MPK_PROBEJACK_LEVEL=all MPK_PROBEJACK_SHM=run1 MPK_PROBEJACK_OUT=/path/out
//! probejack::set_cache_key("abc123");
//! probejack::frame_begin(1);
//! pj_pass_begin!("shadow");
//! pj_event!(0x1000, 3, 4);
//! pj_counter!("draws", 12);
//! pj_pass_end!("shadow");
//! pj_gpu_time!("shadow", 812_000);               // nanoseconds, measured by the program's own GPU timer
//! pj_digest!("shadow.depth", &[1u8, 2, 3][..]);  // the expression runs only when digests are on
//! probejack::frame_end(1);
//! probejack::shutdown();
//! ```

pub mod capture;
mod compat;
mod ctl;
mod ffi;
mod hash;
pub mod hz;
mod ident;
mod names;
pub mod schema;

pub use ctl::{Ctl, CtlWord};
#[doc(hidden)]
pub use ringtrace as __ringtrace;
pub use ringtrace::Addr;
pub use hash::{sha1_file, Sha1};
pub use ident::{set_cache_key, set_kv, set_switch, write_identity};
pub use names::{intern, name_of};

pub(crate) use compat::setting;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering::Relaxed};

/// Bits of the level word.
pub mod level {
    pub const EVENTS: u32 = 1;
    pub const FRAMES: u32 = 2;
    pub const DIGESTS: u32 = 4;
    pub const COUNTERS: u32 = 8;
    /// The ring categories above that `all` switches on.
    pub const ALL: u32 = 15;
    /// GPU hazard events (`probejack::hz`). Not part of `all` (they are many and a port places them on purpose): name it,
    /// `MPK_PROBEJACK_LEVEL=hazards` or `all,hazards`.
    pub const HAZARDS: u32 = 32;
    /// Every category the environment or the control block can switch on.
    pub const SETTABLE: u32 = ALL | HAZARDS;
    /// Set while a capture sink is registered (`capture::set_sink`); never set by the environment.
    pub const CAPTURE: u32 = 16;
}

/// Record ids written by this layer (a ringtrace record's `id`). Application events must use `>= USER_MIN`.
pub mod id {
    pub const FRAME_BEGIN: u32 = 0x0200;
    /// Frame end is ringtrace's own `FRAME` record (id 2), which also publishes the thread's ring.
    pub const FRAME_END: u32 = ringtrace::id::FRAME;
    pub const PASS_BEGIN: u32 = 0x0201;
    pub const PASS_END: u32 = 0x0202;
    pub const GPU_TIME: u32 = 0x0203;
    pub const DIGEST: u32 = 0x0204;
    pub const COUNTER: u32 = 0x0205;
    pub const USER_MIN: u32 = 0x1000;
}

/// Name tables: the `kind` of a name sent with `emit_str`.
pub mod kind {
    pub const EVENT: u8 = 0;
    pub const PASS: u8 = 1;
    pub const TARGET: u8 = 2;
    pub const COUNTER: u8 = 3;
    /// Free text about a target (for example `1920x1080 rgba16f`), indexed like `TARGET`.
    pub const TARGET_INFO: u8 = 4;
    /// Labels of hazard-event objects (resources, queues, programs), see `hz::label`.
    pub const LABEL: u8 = 5;
}

/// The level word. C code reads it as `extern uint32_t pj_level` (see `include/probejack.h`).
#[no_mangle]
#[allow(non_upper_case_globals)]
pub static pj_level: AtomicU32 = AtomicU32::new(0);

static CUR_FRAME: AtomicU64 = AtomicU64::new(0);
static COUNTERS: [AtomicU64; MAX_COUNTERS] = [const { AtomicU64::new(0) }; MAX_COUNTERS];
/// Highest counter index + 1 seen so far.
static NCOUNTERS: AtomicU32 = AtomicU32::new(0);
static STOP: AtomicBool = AtomicBool::new(false);
pub(crate) const MAX_COUNTERS: usize = 256;

/// The current level word. One relaxed load.
#[inline(always)]
pub fn level() -> u32 {
    pj_level.load(Relaxed)
}

/// Is any bit of `bits` on? One relaxed load.
#[inline(always)]
pub fn on(bits: u32) -> bool {
    pj_level.load(Relaxed) & bits != 0
}

/// Change the level at run time (what the control block does when a tool asks).
pub fn set_level(l: u32) {
    let keep = pj_level.load(Relaxed) & level::CAPTURE;
    pj_level.store((l & level::SETTABLE) | keep, Relaxed);
}

#[doc(hidden)]
pub mod __private {
    pub use std::sync::atomic::{AtomicU32, Ordering};
}

#[inline(always)]
fn rec(id: u32, a: u64, b: u64) {
    if ringtrace::enabled() {
        ringtrace::emit(id, a, b);
    }
}

/// Record an application event. Prefer [`pj_event!`], which also skips evaluating the arguments when off.
#[inline(always)]
pub fn event(id: u32, a: u64, b: u64) {
    if on(level::EVENTS) {
        rec(id, a, b);
    }
}

/// Start of frame `n`: remembers the number for digests.
#[inline]
pub fn frame_begin(n: u64) {
    if on(level::FRAMES | level::DIGESTS | level::COUNTERS | level::CAPTURE) {
        CUR_FRAME.store(n, Relaxed);
        if on(level::FRAMES) {
            rec(id::FRAME_BEGIN, n, 0);
        }
        if on(level::CAPTURE) {
            capture::frame_begin(n);
        }
    }
}

/// End of frame `n` on this thread: flushes the counters, writes ringtrace's frame mark and publishes the ring.
#[inline]
pub fn frame_end(n: u64) {
    if on(level::FRAMES | level::COUNTERS | level::CAPTURE) {
        frame_end_slow(n);
    }
}

#[cold]
#[inline(never)]
fn frame_end_slow(n: u64) {
    if on(level::COUNTERS) {
        let k = (NCOUNTERS.load(Relaxed) as usize).min(MAX_COUNTERS);
        for (i, c) in COUNTERS.iter().enumerate().take(k) {
            rec(id::COUNTER, i as u64, c.load(Relaxed));
        }
    }
    if on(level::FRAMES | level::COUNTERS) {
        ringtrace::frame_mark(n);
    }
    if on(level::CAPTURE) {
        capture::frame_end(n);
    }
}

#[doc(hidden)]
#[inline(always)]
pub fn __pass(begin: bool, idx: u32) {
    let l = level();
    if l & level::FRAMES != 0 {
        rec(if begin { id::PASS_BEGIN } else { id::PASS_END }, idx as u64, CUR_FRAME.load(Relaxed));
    }
    if l & level::CAPTURE != 0 {
        capture::pass(begin, idx);
    }
}

#[doc(hidden)]
#[inline(always)]
pub fn __gpu_time(idx: u32, ns: u64) {
    let l = level();
    if l & level::FRAMES != 0 {
        rec(id::GPU_TIME, idx as u64, ns);
    }
    if l & level::CAPTURE != 0 {
        capture::gpu_time(idx, ns);
    }
}

#[doc(hidden)]
#[inline(always)]
pub fn __digest(idx: u32, data: &[u8]) {
    rec(id::DIGEST, (CUR_FRAME.load(Relaxed) << 32) | idx as u64, mpk_base::digest::lane_a(data));
}

/// Record a digest you computed yourself (for example on the GPU).
#[doc(hidden)]
#[inline(always)]
pub fn __digest_value(idx: u32, value: u64) {
    rec(id::DIGEST, (CUR_FRAME.load(Relaxed) << 32) | idx as u64, value);
}

#[doc(hidden)]
#[inline(always)]
pub fn __counter_add(idx: u32, n: u64) {
    if let Some(c) = COUNTERS.get(idx as usize) {
        c.fetch_add(n, Relaxed);
    }
}

/// A target (image or buffer) the program produced: its digest goes to the ring when digests are on, and the whole
/// image goes to the registered capture sink when there is one. Prefer [`pj_target!`], which evaluates its arguments
/// only when one of the two is on. `format` is a name such as `rgba8` or `r16f`.
#[doc(hidden)]
pub fn __target(idx: u32, name: &str, format: &str, width: u32, height: u32, row_bytes: usize, data: &[u8]) {
    let l = level();
    if l & level::DIGESTS != 0 {
        rec(id::DIGEST, (CUR_FRAME.load(Relaxed) << 32) | idx as u64, mpk_base::digest::lane_a(data));
    }
    if l & level::CAPTURE != 0 {
        capture::target(&capture::Target { frame: CUR_FRAME.load(Relaxed), name, format, width, height, row_bytes, data });
    }
}

/// Current value of a counter by name (0 when unknown).
pub fn counter_value(name: &str) -> u64 {
    names::find(kind::COUNTER, name).and_then(|i| COUNTERS.get(i as usize)).map_or(0, |c| c.load(Relaxed))
}

pub(crate) fn counters_snapshot() -> Vec<(String, u64)> {
    let k = (NCOUNTERS.load(Relaxed) as usize).min(MAX_COUNTERS);
    (0..k).filter_map(|i| names::name_of(kind::COUNTER, i as u32).map(|n| (n, COUNTERS[i].load(Relaxed)))).collect()
}

pub(crate) fn note_counter(idx: u32) {
    NCOUNTERS.fetch_max(idx + 1, Relaxed);
}

/// Describe a target for the reader, for example `target_info("gbuf.albedo", "1920x1080 rgba8")`. Cold path.
pub fn target_info(name: &str, text: &str) {
    if on(level::FRAMES | level::DIGESTS) {
        let i = intern(kind::TARGET, name);
        ringtrace::emit_str(kind::TARGET_INFO, i, text);
    }
}

/// `pj_event!(ID, a, b)`: one application event. `ID >= id::USER_MIN`. Arguments are evaluated only when events are on.
#[macro_export]
macro_rules! pj_event {
    ($id:expr, $a:expr, $b:expr) => {
        if $crate::on($crate::level::EVENTS) {
            $crate::event(($id) as u32, ($a) as u64, ($b) as u64);
        }
    };
}

/// `pj_record!(ID, "name", field: type = value, ...)`: one application event with named, typed fields (integers,
/// `f32`/`f64`, `bool`, [`ringtrace::Addr`]) that `ringtrace-query.py` and the MCP tool `ringtrace.query` filter and
/// group by name. Same encoding as [`ringtrace::event!`] (up to 128 bytes, schema written once per call site). Gated by
/// the events category; when off it is one relaxed load and the values are not evaluated. `ID >= id::USER_MIN`.
#[macro_export]
macro_rules! pj_record {
    ($id:expr, $name:literal $(, $f:ident : $t:ty = $v:expr)* $(,)?) => {
        if $crate::on($crate::level::EVENTS) {
            $crate::__ringtrace::event!($id, $name $(, $f : $t = $v)*);
        }
    };
}

/// Intern a name once per call site and cache its index.
#[doc(hidden)]
#[macro_export]
macro_rules! __pj_idx {
    ($kind:expr, $name:expr) => {{
        static C: $crate::__private::AtomicU32 = $crate::__private::AtomicU32::new(0);
        let c = C.load($crate::__private::Ordering::Relaxed);
        if c != 0 {
            c - 1
        } else {
            let i = $crate::intern($kind, $name);
            C.store(i + 1, $crate::__private::Ordering::Relaxed);
            i
        }
    }};
}

/// `pj_pass_begin!("name")`: a named pass starts (current frame). One relaxed load when frames are off.
#[macro_export]
macro_rules! pj_pass_begin {
    ($name:expr) => {
        if $crate::on($crate::level::FRAMES | $crate::level::CAPTURE) {
            $crate::__pass(true, $crate::__pj_idx!($crate::kind::PASS, $name));
        }
    };
}

/// `pj_pass_end!("name")`.
#[macro_export]
macro_rules! pj_pass_end {
    ($name:expr) => {
        if $crate::on($crate::level::FRAMES | $crate::level::CAPTURE) {
            $crate::__pass(false, $crate::__pj_idx!($crate::kind::PASS, $name));
        }
    };
}

/// `pj_gpu_time!("pass", nanoseconds)`: GPU time of a pass, measured by the program's own timer.
#[macro_export]
macro_rules! pj_gpu_time {
    ($name:expr, $ns:expr) => {
        if $crate::on($crate::level::FRAMES | $crate::level::CAPTURE) {
            $crate::__gpu_time($crate::__pj_idx!($crate::kind::PASS, $name), ($ns) as u64);
        }
    };
}

/// `pj_digest!("target", bytes)`: digest of a buffer or a read-back target (`&[u8]`). `bytes` is evaluated and
/// hashed only when digests are on, so a read-back inside the argument costs nothing when off.
#[macro_export]
macro_rules! pj_digest {
    ($name:expr, $bytes:expr) => {
        if $crate::on($crate::level::DIGESTS) {
            $crate::__digest($crate::__pj_idx!($crate::kind::TARGET, $name), $bytes);
        }
    };
}

/// `pj_target!("name", "rgba8", width, height, row_bytes, bytes)`: the one call that makes an output capturable.
/// Records the digest of `bytes` (when digests are on) and hands the image to the capture sink (when one is
/// registered). Nothing is evaluated when both are off.
#[macro_export]
macro_rules! pj_target {
    ($name:expr, $fmt:expr, $w:expr, $h:expr, $row_bytes:expr, $bytes:expr) => {
        if $crate::on($crate::level::DIGESTS | $crate::level::CAPTURE) {
            let __name: &str = $name;
            $crate::__target($crate::__pj_idx!($crate::kind::TARGET, __name), __name, $fmt, ($w) as u32, ($h) as u32, ($row_bytes) as usize, $bytes);
        }
    };
}

/// `pj_digest_value!("target", u64)`: the same record with a digest the program computed (for example on the GPU).
#[macro_export]
macro_rules! pj_digest_value {
    ($name:expr, $v:expr) => {
        if $crate::on($crate::level::DIGESTS) {
            $crate::__digest_value($crate::__pj_idx!($crate::kind::TARGET, $name), ($v) as u64);
        }
    };
}

/// `pj_counter!("name", n)`: add `n` to a named counter (one relaxed `fetch_add` when on). Values are written at
/// every `frame_end` and in the identity file at shutdown.
#[macro_export]
macro_rules! pj_counter {
    ($name:expr, $n:expr) => {
        if $crate::on($crate::level::COUNTERS) {
            $crate::__counter_add($crate::__pj_idx!($crate::kind::COUNTER, $name), ($n) as u64);
        }
    };
}

// ---- init -------------------------------------------------------------------------------------------------------

/// `off`/`0`/empty -> 0, `1`/`on`/`all` -> ALL, or a comma list of `events,frames,digests,counters,hazards`.
pub fn parse_level(s: &str) -> u32 {
    let mut l = 0;
    for t in s.split(',').map(|t| t.trim().to_ascii_lowercase()) {
        l |= match t.as_str() {
            "1" | "on" | "all" => level::ALL,
            "events" => level::EVENTS,
            "frames" => level::FRAMES,
            "digests" => level::DIGESTS,
            "counters" => level::COUNTERS,
            "hazards" => level::HAZARDS,
            _ => 0,
        };
    }
    l
}

/// Start from the environment (or the file named by `MPK_PROBEJACK_ENV_FILE`). Returns the level now in force (0 = off).
///
/// | variable | meaning |
/// |---|---|
/// | `MPK_PROBEJACK_LEVEL` | `off`, `all` or a list of `events,frames,digests,counters,hazards` (`all` does not include `hazards`). Unset with a SHM or OUT given means `all`. |
/// | `MPK_PROBEJACK_SHM` | ringtrace name (POSIX shm name, or a path starting with `/` or `./`) |
/// | `MPK_PROBEJACK_CAP_LOG2` | ring size per thread, default 18 (8 MiB) |
/// | `MPK_PROBEJACK_OUT` | directory for `identity-<pid>.json` |
/// | `MPK_PROBEJACK_CTL` | control block name: lets `probejack-ctl` change the level of the running process |
/// | `MPK_PROBEJACK_SWITCH_PREFIX` | comma list of environment-name prefixes recorded as switches |
/// | `MPK_PROBEJACK_HZ_SAMPLE` | hazard sampling, `read=8,cpu_write=2`: one in N written, the rest counted exactly |
/// | `MPK_PROBEJACK_IDENT_HASH` | `0` skips the SHA-1 of the binary |
///
/// Calling it twice does nothing the second time.
pub fn init_from_env() -> u32 {
    use std::sync::Once;
    static ONCE: Once = Once::new();
    ONCE.call_once(|| {
        let shm = setting("SHM").filter(|s| s != "0");
        let out = setting("OUT");
        let ctl = setting("CTL");
        let mut l = match setting("LEVEL") {
            Some(s) => parse_level(&s),
            None if shm.is_some() || out.is_some() => level::ALL,
            None => 0,
        };
        if let Some(name) = &shm {
            let cap = setting("CAP_LOG2").and_then(|v| v.parse().ok()).unwrap_or(18);
            if let Err(e) = ringtrace::init(name, cap) {
                eprintln!("probejack: cannot open ring {name}: {e}");
            }
        }
        if !ringtrace::enabled() {
            // Events, frames and digests have nowhere to go; counters and identity still work.
            l &= level::COUNTERS;
        }
        // Nothing below runs for a program with everything off: no hashing of the binary, no files.
        if l != 0 || ctl.is_some() || setting("IDENT").is_some_and(|v| v == "1") {
            ident::init(out.as_deref());
            ident::write_identity();
        }
        if let Some(name) = ctl {
            ctl::start_watcher(&name, l);
        }
        if let Some(spec) = setting("HZ_SAMPLE") {
            hz::set_sample_spec(&spec);
        }
        set_level(l);
    });
    level()
}

/// Names this moment of the run: meta `pj.mark.<name>=<ticks>`, which `runkit-hazards probejack --opt window=A:B --opt window_from=<name>`
/// counts reads from (a run's world entry, a scene start). Cold path.
pub fn mark(name: &str) {
    ringtrace::meta(&format!("pj.mark.{name}"), &ringtrace::ticks().to_string());
}

/// Turn everything off, write the final identity (counters, drops), close the ring so the collector finishes.
pub fn shutdown() {
    let was = level();
    hz::publish_coverage();
    set_level(0);
    STOP.store(true, Relaxed);
    if was != 0 || ident::is_open() {
        ident::write_final(ringtrace::drops_total());
    }
    capture::finish();
    ringtrace::shutdown();
}

pub(crate) fn stopping() -> bool {
    STOP.load(Relaxed)
}

/// Load-time init for programs that link the shared library: no init call needed in the program.
#[cfg(feature = "autoinit")]
#[used]
#[cfg_attr(target_os = "macos", link_section = "__DATA,__mod_init_func")]
#[cfg_attr(all(unix, not(target_os = "macos")), link_section = ".init_array")]
static AUTOINIT: extern "C" fn() = {
    extern "C" fn f() {
        init_from_env();
    }
    f
};
