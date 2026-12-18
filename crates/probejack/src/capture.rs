//! The capture sink registry (ARCHITECTURE.md 2.1). A program calls `pj_target!` once per output it wants captured;
//! what happens to the pixels is decided by whichever crate registered a [`CaptureSink`]: `probejack` itself stores no
//! payload and knows no such crate (`framediff` with its `probejack` feature is the one that registers). Frame numbers
//! and pass names come from the same calls the program already makes (`frame_begin`, `pj_pass_begin!`, `pj_gpu_time!`),
//! so a ring trace and a capture run line up. With no sink, `pj_target!` records only the digest.

use std::sync::{Arc, RwLock};

/// An image or buffer handed to the sink. `data` holds at least `row_bytes * height` bytes.
pub struct Target<'a> {
    pub frame: u64,
    pub name: &'a str,
    /// A format name such as `rgba8`, `bgra8`, `r16f`, `rgba16f`, `r32f`, `rgba32f`, `r8`, `rg8`.
    pub format: &'a str,
    pub width: u32,
    pub height: u32,
    pub row_bytes: usize,
    pub data: &'a [u8],
}

/// Receives what the program reports while the capture bit of the level word is set. All methods have empty defaults.
pub trait CaptureSink: Send + Sync {
    fn frame_begin(&self, _frame: u64) {}
    fn frame_end(&self, _frame: u64) {}
    fn pass(&self, _begin: bool, _name: &str) {}
    fn gpu_time(&self, _pass: &str, _ns: u64) {}
    fn target(&self, _t: &Target<'_>) {}
    /// Called by `probejack::shutdown`: flush and close.
    fn finish(&self) {}
}

static SINK: RwLock<Option<Arc<dyn CaptureSink>>> = RwLock::new(None);

/// Register the sink and switch the capture bit of the level word on. Replaces a previous sink (which is finished).
pub fn set_sink(sink: Box<dyn CaptureSink>) {
    let old = SINK.write().unwrap_or_else(|e| e.into_inner()).replace(Arc::from(sink));
    if let Some(o) = old {
        o.finish();
    }
    crate::pj_level.fetch_or(crate::level::CAPTURE, std::sync::atomic::Ordering::Relaxed);
}

/// Remove the sink (finishing it) and switch the capture bit off.
pub fn clear_sink() {
    crate::pj_level.fetch_and(!crate::level::CAPTURE, std::sync::atomic::Ordering::Relaxed);
    if let Some(o) = SINK.write().unwrap_or_else(|e| e.into_inner()).take() {
        o.finish();
    }
}

/// Is a sink registered?
pub fn has_sink() -> bool {
    SINK.read().unwrap_or_else(|e| e.into_inner()).is_some()
}

#[inline]
fn with<F: FnOnce(&dyn CaptureSink)>(f: F) {
    let s = SINK.read().unwrap_or_else(|e| e.into_inner()).clone();
    if let Some(s) = s {
        f(&*s);
    }
}

pub(crate) fn frame_begin(n: u64) {
    with(|s| s.frame_begin(n));
}
pub(crate) fn frame_end(n: u64) {
    with(|s| s.frame_end(n));
}
pub(crate) fn pass(begin: bool, idx: u32) {
    if let Some(name) = crate::name_of(crate::kind::PASS, idx) {
        with(|s| s.pass(begin, &name));
    }
}
pub(crate) fn gpu_time(idx: u32, ns: u64) {
    if let Some(name) = crate::name_of(crate::kind::PASS, idx) {
        with(|s| s.gpu_time(&name, ns));
    }
}
pub(crate) fn target(t: &Target<'_>) {
    with(|s| s.target(t));
}
pub(crate) fn finish() {
    with(|s| s.finish());
}
