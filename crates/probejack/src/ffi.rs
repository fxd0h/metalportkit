//! C ABI. Header: `include/probejack.h`. Names are indexes from `pj_name`, cached by the header's macros.
use std::ffi::{c_char, c_int, CStr};

fn s<'a>(p: *const c_char) -> &'a str {
    if p.is_null() {
        return "";
    }
    // SAFETY: caller passes a NUL-terminated string.
    unsafe { CStr::from_ptr(p) }.to_str().unwrap_or("")
}

#[no_mangle]
pub extern "C" fn pj_init_from_env() -> u32 {
    crate::init_from_env()
}
#[no_mangle]
pub extern "C" fn pj_shutdown() {
    crate::shutdown()
}
#[no_mangle]
pub extern "C" fn pj_set_level(l: u32) {
    crate::set_level(l)
}
#[no_mangle]
pub extern "C" fn pj_name(kind: u8, name: *const c_char) -> u32 {
    crate::intern(kind, s(name))
}
#[no_mangle]
pub extern "C" fn pj_event(id: u32, a: u64, b: u64) {
    crate::event(id, a, b)
}
/// Register the schema of a typed event (`"name|field:type,..."`); the `PJ_RECORD` macro calls it once per call site.
#[no_mangle]
pub extern "C" fn pj_schema(id: u32, schema: *const c_char) {
    if crate::on(crate::level::EVENTS) {
        ringtrace::meta(&format!("schema.{id}"), s(schema));
    }
}
/// One typed event: `len` bytes (at most 128) packed in the schema's field order, no padding.
#[no_mangle]
pub extern "C" fn pj_record_bytes(id: u32, p: *const u8, len: usize) {
    if crate::on(crate::level::EVENTS) && !p.is_null() {
        // SAFETY: the caller passes a buffer of `len` readable bytes (a packed struct).
        let b = unsafe { std::slice::from_raw_parts(p, len.min(ringtrace::EVENT_MAX_BYTES)) };
        let _ = ringtrace::emit_bytes(id, b);
    }
}
#[no_mangle]
pub extern "C" fn pj_frame_begin(n: u64) {
    crate::frame_begin(n)
}
#[no_mangle]
pub extern "C" fn pj_frame_end(n: u64) {
    crate::frame_end(n)
}
#[no_mangle]
pub extern "C" fn pj_pass_i(begin: u32, idx: u32) {
    crate::__pass(begin != 0, idx)
}
#[no_mangle]
pub extern "C" fn pj_gpu_time_i(idx: u32, ns: u64) {
    crate::__gpu_time(idx, ns)
}
#[no_mangle]
pub extern "C" fn pj_digest_i(idx: u32, p: *const u8, len: usize) {
    if !p.is_null() {
        // SAFETY: caller guarantees p..p+len is readable.
        crate::__digest(idx, unsafe { std::slice::from_raw_parts(p, len) })
    }
}
#[no_mangle]
pub extern "C" fn pj_digest_value_i(idx: u32, v: u64) {
    crate::__digest_value(idx, v)
}
#[no_mangle]
pub extern "C" fn pj_counter_add_i(idx: u32, n: u64) {
    crate::__counter_add(idx, n)
}
#[no_mangle]
pub extern "C" fn pj_target_info(name: *const c_char, text: *const c_char) {
    crate::target_info(s(name), s(text))
}
#[no_mangle]
pub extern "C" fn pj_set_switch(name: *const c_char, value: *const c_char) {
    crate::set_switch(s(name), s(value))
}
#[no_mangle]
pub extern "C" fn pj_set_cache_key(key: *const c_char) {
    crate::set_cache_key(s(key))
}
#[no_mangle]
pub extern "C" fn pj_set_kv(k: *const c_char, v: *const c_char) {
    crate::set_kv(s(k), s(v))
}
#[no_mangle]
pub extern "C" fn pj_write_identity() {
    crate::write_identity();
}
/// Lane `a` of the shared 128-bit digest: the value of a `DIGEST` record.
#[no_mangle]
pub extern "C" fn pj_digest64(p: *const u8, len: usize) -> u64 {
    if p.is_null() {
        return 0;
    }
    // SAFETY: caller guarantees p..p+len is readable.
    mpk_base::digest::lane_a(unsafe { std::slice::from_raw_parts(p, len) })
}

#[no_mangle]
pub extern "C" fn pj_target(name: *const c_char, format: *const c_char, width: u32, height: u32, row_bytes: usize, data: *const u8) {
    if data.is_null() {
        return;
    }
    let (name, format) = (s(name), s(format));
    let idx = crate::intern(crate::kind::TARGET, name);
    // SAFETY: caller guarantees data..data+row_bytes*height is readable.
    let bytes = unsafe { std::slice::from_raw_parts(data, row_bytes.saturating_mul(height as usize)) };
    crate::__target(idx, name, format, width, height, row_bytes, bytes);
}

/// The C form of a capture sink: a table of functions, all optional. Strings are valid for the call only.
#[repr(C)]
pub struct PjSink {
    pub user: *mut std::ffi::c_void,
    pub frame_begin: Option<extern "C" fn(*mut std::ffi::c_void, u64)>,
    pub frame_end: Option<extern "C" fn(*mut std::ffi::c_void, u64)>,
    pub pass: Option<extern "C" fn(*mut std::ffi::c_void, c_int, *const c_char)>,
    pub gpu_time: Option<extern "C" fn(*mut std::ffi::c_void, *const c_char, u64)>,
    pub target: Option<extern "C" fn(*mut std::ffi::c_void, u64, *const c_char, *const c_char, u32, u32, usize, *const u8)>,
    pub finish: Option<extern "C" fn(*mut std::ffi::c_void)>,
}

struct CSink(PjSink);
// SAFETY: the registering code promises its callbacks and `user` pointer may be used from any thread.
unsafe impl Send for CSink {}
unsafe impl Sync for CSink {}

fn cs(x: &str) -> std::ffi::CString {
    std::ffi::CString::new(x.replace('\0', " ")).unwrap_or_default()
}

impl crate::capture::CaptureSink for CSink {
    fn frame_begin(&self, n: u64) {
        if let Some(f) = self.0.frame_begin {
            f(self.0.user, n)
        }
    }
    fn frame_end(&self, n: u64) {
        if let Some(f) = self.0.frame_end {
            f(self.0.user, n)
        }
    }
    fn pass(&self, begin: bool, name: &str) {
        if let Some(f) = self.0.pass {
            f(self.0.user, begin as c_int, cs(name).as_ptr())
        }
    }
    fn gpu_time(&self, pass: &str, ns: u64) {
        if let Some(f) = self.0.gpu_time {
            f(self.0.user, cs(pass).as_ptr(), ns)
        }
    }
    fn target(&self, t: &crate::capture::Target<'_>) {
        if let Some(f) = self.0.target {
            f(self.0.user, t.frame, cs(t.name).as_ptr(), cs(t.format).as_ptr(), t.width, t.height, t.row_bytes, t.data.as_ptr())
        }
    }
    fn finish(&self) {
        if let Some(f) = self.0.finish {
            f(self.0.user)
        }
    }
}

/// Register a capture sink (the table is copied). NULL removes the current sink. Returns 0.
#[no_mangle]
pub extern "C" fn pj_set_capture_sink(sink: *const PjSink) -> c_int {
    if sink.is_null() {
        crate::capture::clear_sink();
    } else {
        // SAFETY: caller passes a valid table.
        let t = unsafe { std::ptr::read(sink) };
        crate::capture::set_sink(Box::new(CSink(t)));
    }
    0
}

// ---- GPU hazard events (see `hz`) ----
#[no_mangle]
pub extern "C" fn pj_hz_cb_encode(cb: u64, queue: u64) {
    crate::hz::cb_encode(cb,queue)
}
#[no_mangle]
pub extern "C" fn pj_hz_cb_commit(cb: u64, queue: u64) {
    crate::hz::cb_commit(cb,queue)
}
#[no_mangle]
pub extern "C" fn pj_hz_cb_scheduled(cb: u64, queue: u64) {
    crate::hz::cb_scheduled(cb,queue)
}
#[no_mangle]
pub extern "C" fn pj_hz_cb_completed(cb: u64, queue: u64) {
    crate::hz::cb_completed(cb,queue)
}
#[no_mangle]
pub extern "C" fn pj_hz_barrier(cb: u64, scope: u64) {
    crate::hz::barrier(cb,scope)
}
#[no_mangle]
pub extern "C" fn pj_hz_fence_signal(cb: u64, fence: u64, value: u64, queue: u64) {
    crate::hz::fence_signal(cb,fence,value,queue)
}
#[no_mangle]
pub extern "C" fn pj_hz_fence_wait(cb: u64, fence: u64, value: u64, queue: u64) {
    crate::hz::fence_wait(cb,fence,value,queue)
}
#[no_mangle]
pub extern "C" fn pj_hz_event_signal(cb: u64, event: u64, value: u64, queue: u64) {
    crate::hz::event_signal(cb,event,value,queue)
}
#[no_mangle]
pub extern "C" fn pj_hz_event_wait(cb: u64, event: u64, value: u64, queue: u64) {
    crate::hz::event_wait(cb,event,value,queue)
}
#[no_mangle]
pub extern "C" fn pj_hz_residency_add(set: u64, res: u64) {
    crate::hz::residency_add(set,res)
}
#[no_mangle]
pub extern "C" fn pj_hz_residency_remove(set: u64, res: u64) {
    crate::hz::residency_remove(set,res)
}
#[no_mangle]
pub extern "C" fn pj_hz_residency_commit(set: u64, queue: u64) {
    crate::hz::residency_commit(set,queue)
}
#[no_mangle]
pub extern "C" fn pj_hz_residency_attach(set: u64, queue: u64) {
    crate::hz::residency_attach(set,queue)
}
#[no_mangle]
pub extern "C" fn pj_hz_residency_use(set: u64, cb: u64) {
    crate::hz::residency_use(set,cb)
}
#[no_mangle]
pub extern "C" fn pj_hz_table_bind(table: u64, cb: u64) {
    crate::hz::table_bind(table,cb)
}
#[no_mangle]
pub extern "C" fn pj_hz_table_update(table: u64, slot: u64, res: u64) {
    crate::hz::table_update(table,slot,res)
}
#[no_mangle]
pub extern "C" fn pj_hz_read(res: u64, cb: u64, program: u64, gen: u64) {
    crate::hz::read(res,cb,program,gen)
}
#[no_mangle]
pub extern "C" fn pj_hz_cpu_write(res: u64, gen: u64, off: u64, size: u64) {
    crate::hz::cpu_write(res,gen,off,size)
}
#[no_mangle]
pub extern "C" fn pj_hz_cpu_upload(res: u64, gen: u64, off: u64, size: u64) {
    crate::hz::cpu_upload(res,gen,off,size)
}
#[no_mangle]
pub extern "C" fn pj_hz_resource_create(res: u64, kind: u32, size: u64, resident: u32, replaces: u64) {
    use crate::hz::ResKind::*;
    let k = match kind {
        1 => Buffer,
        2 => Texture,
        3 => Heap,
        4 => AccelerationStructure,
        _ => Other,
    };
    crate::hz::resource_create(res, k, size, resident != 0, replaces)
}
/// `backing`: 0 unspecified, 1 shared (the GPU reads the CPU-written memory), 2 copied (the producer copies the source into its own GPU object).
#[no_mangle]
pub extern "C" fn pj_hz_resource_create_backed(res: u64, kind: u32, size: u64, resident: u32, replaces: u64, backing: u32) {
    use crate::hz::ResKind::*;
    let k = match kind {
        1 => Buffer,
        2 => Texture,
        3 => Heap,
        4 => AccelerationStructure,
        _ => Other,
    };
    let b = match backing {
        1 => crate::hz::Backing::Shared,
        2 => crate::hz::Backing::Copied,
        _ => crate::hz::Backing::Unspecified,
    };
    crate::hz::resource_create_backed(res, k, size, resident != 0, replaces, b)
}
/// `decision`: 0 uploaded, 1 skipped_unchanged, 2 kept_old_copy, 3 deferred.
#[no_mangle]
pub extern "C" fn pj_hz_upload_decided(res: u64, gen: u64, decision: u32) {
    use crate::hz::Decision::*;
    crate::hz::upload_decided(res, gen, match decision { 1 => SkippedUnchanged, 2 => KeptOldCopy, 3 => Deferred, _ => Uploaded })
}
#[no_mangle]
pub extern "C" fn pj_hz_resource_destroy(res: u64, reason: u32) {
    crate::hz::resource_destroy(res, if reason == 1 { crate::hz::Reason::Kept } else { crate::hz::Reason::Destroyed })
}
#[no_mangle]
pub extern "C" fn pj_hz_gpu_write(res: u64, cb: u64, how: u32, gen: u64) {
    use crate::hz::Write::*;
    crate::hz::gpu_write(res, cb, match how { 1 => Compute, 2 => Render, _ => Copy }, gen)
}
#[no_mangle]
pub extern "C" fn pj_hz_label(obj: u64, name: *const c_char) {
    crate::hz::label(obj, s(name))
}
#[no_mangle]
pub extern "C" fn pj_hz_submission_id() -> u64 {
    crate::hz::submission_id()
}
/// Per-kind counts into the trace meta and identity file (also done by `pj_shutdown`).
#[no_mangle]
pub extern "C" fn pj_hz_publish_coverage() {
    crate::hz::publish_coverage()
}
/// Fill `buf` (NUL-terminated, truncated to `cap`) with the probe-cost lines (one per line); returns the full length needed.
#[no_mangle]
pub extern "C" fn pj_hz_cost_lines(frames: u64, frame_ms: f64, buf: *mut c_char, cap: usize) -> usize {
    let text = crate::hz::cost_lines(frames, frame_ms, &[]).join("\n");
    if !buf.is_null() && cap > 0 {
        let n = text.len().min(cap - 1);
        // SAFETY: caller guarantees `buf` holds `cap` bytes.
        unsafe {
            std::ptr::copy_nonoverlapping(text.as_ptr(), buf as *mut u8, n);
            *buf.add(n) = 0;
        }
    }
    text.len()
}
#[no_mangle]
pub extern "C" fn pj_hz_set_sample(kind: *const c_char, n: u32) -> c_int {
    crate::hz::set_sample(s(kind), n) as c_int
}
