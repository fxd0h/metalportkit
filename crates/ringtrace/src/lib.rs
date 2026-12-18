//! ringtrace: very-high-rate binary event tracing with a producer path of about 2 ns.
//!
//! Each thread owns a single-producer / single-consumer ring of 32-byte records in POSIX shared memory (or an
//! mmap'd file). Recording an event reads the tick counter, stores 32 bytes and does a relaxed store of the head;
//! every 64th event also does one release store. No lock, no syscall, no wait: a full ring drops the event and
//! counts it. A separate process (`ringtrace-collect`) drains the rings, compresses with zstd and writes large
//! sequential chunks, so the traced program never touches the disk.
//!
//! With tracing off a [`trace!`] costs one relaxed load of a static and does not evaluate its arguments.
//!
//! ```no_run
//! use ringtrace::{id, trace};
//! const MY_EVENT: u32 = id::USER + 1;
//! if ringtrace::init_from_env() { // MPK_RINGTRACE_SHM=<name>
//!     ringtrace::meta("names", "513:MY_EVENT");
//! }
//! trace!(MY_EVENT, 42, 7);
//! // hot site: record about one call in 64, each record weighted by the calls it stands for
//! ringtrace::trace_sampled!(MY_EVENT, 1, 0, 64);
//! // typed fields, decoded by name by ringtrace-query.py (schema written once per call site)
//! ringtrace::event!(MY_EVENT + 1, "lookup", key: u32 = 7u32, x: f32 = 1.5f32, ret: i32 = -1i32);
//! ringtrace::frame_mark(1);
//! ringtrace::shutdown();
//! ```

mod clock;
mod compat;
mod event;
mod producer;
mod shm;

pub use clock::{tick_freq, ticks};
pub use producer::{
    drops_total, emit, emit_bytes, EMIT_DROPPED, EMIT_NO_RING, EMIT_OK, emit_str, emit_try, emit_w, enabled, frame_mark, init, init_from_env, init_from_env_prefix, map, meta, retire_current, shutdown, Sampler,
};
pub use event::{Addr, Field, Schema, EVENT_MAX_BYTES};
pub use shm::{attach, closed, create, decode, drain, total_len, unlink, Header, Map, RingCtl, HDR, MAGIC, MAX_RINGS, PUB, REC};

/// Reserved event ids. Ids from [`USER`](id::USER) up belong to the application.
pub mod id {
    /// A name for a number, sent once (cold path): see [`emit_str`](crate::emit_str).
    pub const STR: u32 = 0x0001;
    /// End of a frame: `a` = frame number. See [`frame_mark`](crate::frame_mark).
    pub const FRAME: u32 = 0x0002;
    /// Continuation of a typed event (`event!`): the next 16 bytes of the record before it on the same ring.
    pub const CONT: u32 = 0x0003;
    /// First id free for the application.
    pub const USER: u32 = 0x0100;
}

/// `trace!(ID, a, b)`: record one event when tracing is on. When it is off this is one relaxed load and the
/// arguments are not evaluated.
#[macro_export]
macro_rules! trace {
    ($id:expr, $a:expr, $b:expr) => {
        if $crate::enabled() {
            $crate::emit(($id) as u32, ($a) as u64, ($b) as u64);
        }
    };
}

/// `trace_sampled!(ID, a, b, EVERY)`: for a hot site. Records about one call in `EVERY` (random gap, mean `EVERY`,
/// at most 32768) and stores the gap as the record's weight, so a reader can recover the call count. `a` and `b`
/// are evaluated only for the calls that are recorded. Each expansion has its own per-thread countdown.
#[macro_export]
macro_rules! trace_sampled {
    ($id:expr, $a:expr, $b:expr, $every:expr) => {
        if $crate::enabled() {
            thread_local! { static S: $crate::Sampler = const { $crate::Sampler::new() }; }
            if let Some(w) = S.with(|s| s.tick($every)) {
                $crate::emit_w(($id) as u32, ($a) as u64, ($b) as u64, w);
            }
        }
    };
}
