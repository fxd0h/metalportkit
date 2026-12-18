//! C ABI. See `include/framediff.h` for the documented interface.
//!
//! Handles are owned pointers. Rules: one open frame per run, one open pass per frame, and a run must outlive its frames
//! (end the pass, finish the frame, then finish the run). Every function that can fail returns 0 or a negative number and
//! sets a thread-local message readable with `fd_last_error`. NULL handles and NULL names return -1.

use crate::writer::{Format, FrameWriter, PassWriter, Run};
use crate::digest::{Digest, Hasher};
use std::cell::RefCell;
use std::ffi::{c_char, c_int, c_void, CStr, CString};

thread_local! {
    static LAST: RefCell<CString> = RefCell::new(CString::default());
}

fn fail(msg: impl std::fmt::Display) -> c_int {
    LAST.with(|l| *l.borrow_mut() = CString::new(msg.to_string().replace('\0', " ")).unwrap_or_default());
    -1
}

unsafe fn s<'a>(p: *const c_char) -> Result<&'a str, c_int> {
    if p.is_null() {
        return Err(fail("NULL string"));
    }
    unsafe { CStr::from_ptr(p) }.to_str().map_err(|_| fail("string is not UTF-8"))
}

pub struct FdRun(Run);
pub struct FdFrame(FrameWriter<'static>);
pub struct FdPass(PassWriter<'static, 'static>);

/// The message of the last failure on this thread (valid until the next failure on it).
#[no_mangle]
pub extern "C" fn fd_last_error() -> *const c_char {
    LAST.with(|l| l.borrow().as_ptr())
}

/// # Safety
/// `dir` and `producer` are NUL-terminated strings.
#[no_mangle]
pub unsafe extern "C" fn fd_run_create(dir: *const c_char, producer: *const c_char) -> *mut FdRun {
    let (d, p) = match (unsafe { s(dir) }, unsafe { s(producer) }) {
        (Ok(d), Ok(p)) => (d, p),
        _ => return std::ptr::null_mut(),
    };
    match Run::create(d, p) {
        Ok(r) => Box::into_raw(Box::new(FdRun(r))),
        Err(e) => {
            fail(e);
            std::ptr::null_mut()
        }
    }
}

/// # Safety
/// `run` is a live handle; strings are NUL-terminated.
#[no_mangle]
pub unsafe extern "C" fn fd_run_meta(run: *mut FdRun, key: *const c_char, value: *const c_char) -> c_int {
    let Some(r) = (unsafe { run.as_mut() }) else { return fail("NULL run") };
    match (unsafe { s(key) }, unsafe { s(value) }) {
        (Ok(k), Ok(v)) => {
            r.0.meta(k, v);
            0
        }
        _ => -1,
    }
}

/// Writes `framediff.json` and frees the run.
/// # Safety
/// `run` is a handle from `fd_run_create`, not used again.
#[no_mangle]
pub unsafe extern "C" fn fd_run_finish(run: *mut FdRun) -> c_int {
    if run.is_null() {
        return fail("NULL run");
    }
    match unsafe { Box::from_raw(run) }.0.finish() {
        Ok(()) => 0,
        Err(e) => fail(e),
    }
}

/// # Safety
/// `run` is a live handle that outlives the frame.
#[no_mangle]
pub unsafe extern "C" fn fd_frame_begin(run: *mut FdRun, number: u64) -> *mut FdFrame {
    let Some(r) = (unsafe { run.as_mut() }) else {
        fail("NULL run");
        return std::ptr::null_mut();
    };
    // SAFETY: the documented rule that the run outlives its frame; the frame only reborrows it.
    let run_static: &'static mut Run = unsafe { &mut *(&mut r.0 as *mut Run) };
    match run_static.frame(number) {
        Ok(f) => Box::into_raw(Box::new(FdFrame(f))),
        Err(e) => {
            fail(e);
            std::ptr::null_mut()
        }
    }
}

/// # Safety
/// `frame` is live; `label` is a NUL-terminated string.
#[no_mangle]
pub unsafe extern "C" fn fd_frame_label(frame: *mut FdFrame, label: *const c_char) -> c_int {
    let Some(f) = (unsafe { frame.as_mut() }) else { return fail("NULL frame") };
    match unsafe { s(label) } {
        Ok(l) => {
            f.0.label(l);
            0
        }
        Err(e) => e,
    }
}

/// Writes the frame file and frees the frame.
/// # Safety
/// `frame` is a handle from `fd_frame_begin` with no open pass, not used again.
#[no_mangle]
pub unsafe extern "C" fn fd_frame_finish(frame: *mut FdFrame) -> c_int {
    if frame.is_null() {
        return fail("NULL frame");
    }
    match unsafe { Box::from_raw(frame) }.0.finish() {
        Ok(()) => 0,
        Err(e) => fail(e),
    }
}

/// # Safety
/// `frame` is live and outlives the pass; `name` is a NUL-terminated string.
#[no_mangle]
pub unsafe extern "C" fn fd_pass_begin(frame: *mut FdFrame, name: *const c_char) -> *mut FdPass {
    let Some(f) = (unsafe { frame.as_mut() }) else {
        fail("NULL frame");
        return std::ptr::null_mut();
    };
    let Ok(n) = (unsafe { s(name) }) else { return std::ptr::null_mut() };
    // SAFETY: the documented rule that the frame outlives its pass.
    let frame_static: &'static mut FrameWriter<'static> = unsafe { &mut *(&mut f.0 as *mut FrameWriter<'static>) };
    Box::into_raw(Box::new(FdPass(frame_static.pass(n))))
}

macro_rules! pass {
    ($p:ident) => {
        match unsafe { $p.as_mut() } {
            Some(p) => p,
            None => return fail("NULL pass"),
        }
    };
}

/// # Safety
/// `pass` is live.
#[no_mangle]
pub unsafe extern "C" fn fd_pass_gpu_ms(pass: *mut FdPass, ms: f64) -> c_int {
    pass!(pass).0.gpu_ms(ms);
    0
}

/// # Safety
/// `pass` is live; `id` is a NUL-terminated string.
#[no_mangle]
pub unsafe extern "C" fn fd_pass_program(pass: *mut FdPass, id: *const c_char) -> c_int {
    let p = pass!(pass);
    match unsafe { s(id) } {
        Ok(v) => {
            p.0.program(v);
            0
        }
        Err(e) => e,
    }
}

/// # Safety
/// `pass` is live; `verdict` is a NUL-terminated string.
#[no_mangle]
pub unsafe extern "C" fn fd_pass_verdict(pass: *mut FdPass, verdict: *const c_char) -> c_int {
    let p = pass!(pass);
    match unsafe { s(verdict) } {
        Ok(v) => {
            p.0.verdict(v);
            0
        }
        Err(e) => e,
    }
}

/// `format` is one of the `FD_FORMAT_*` values of the header.
/// # Safety
/// `pass` is live; `data` points at `row_bytes * height` readable bytes.
#[no_mangle]
pub unsafe extern "C" fn fd_pass_target(pass: *mut FdPass, name: *const c_char, format: u32, width: u32, height: u32, row_bytes: usize, data: *const c_void) -> c_int {
    let p = pass!(pass);
    let Ok(n) = (unsafe { s(name) }) else { return -1 };
    let Some(fmt) = Format::from_u32(format) else { return fail("unknown format") };
    if data.is_null() {
        return fail("NULL data");
    }
    // SAFETY: the caller promises `row_bytes * height` readable bytes.
    let bytes = unsafe { std::slice::from_raw_parts(data as *const u8, row_bytes * height as usize) };
    match p.0.target(n, fmt, width, height, row_bytes, bytes) {
        Ok(()) => 0,
        Err(e) => fail(e),
    }
}

/// # Safety
/// `pass` is live; `data` points at `len` readable bytes.
#[no_mangle]
pub unsafe extern "C" fn fd_pass_buffer(pass: *mut FdPass, name: *const c_char, offset: u64, data: *const c_void, len: usize) -> c_int {
    let p = pass!(pass);
    let Ok(n) = (unsafe { s(name) }) else { return -1 };
    if data.is_null() && len > 0 {
        return fail("NULL data");
    }
    // SAFETY: as documented.
    let bytes = if len == 0 { &[][..] } else { unsafe { std::slice::from_raw_parts(data as *const u8, len) } };
    p.0.buffer(n, offset, bytes);
    0
}

/// A range whose digest the caller computed (32 hex characters, see `fd_digest_hex`).
/// # Safety
/// `pass` is live; strings are NUL-terminated.
#[no_mangle]
pub unsafe extern "C" fn fd_pass_buffer_digest(pass: *mut FdPass, name: *const c_char, offset: u64, length: u64, digest_hex: *const c_char) -> c_int {
    let p = pass!(pass);
    let (Ok(n), Ok(h)) = (unsafe { s(name) }, unsafe { s(digest_hex) }) else { return -1 };
    let Some(d) = Digest::parse(h) else { return fail("digest must be 32 hex characters") };
    p.0.buffer_digest(n, offset, length, d);
    0
}

/// Ends the pass and frees it.
/// # Safety
/// `pass` is a handle from `fd_pass_begin`, not used again.
#[no_mangle]
pub unsafe extern "C" fn fd_pass_end(pass: *mut FdPass) -> c_int {
    if pass.is_null() {
        return fail("NULL pass");
    }
    unsafe { Box::from_raw(pass) }.0.end();
    0
}

/// 128-bit digest of `len` bytes as 32 hex characters plus NUL into `out` (at least 33 bytes).
/// # Safety
/// `data` has `len` readable bytes; `out` has 33 writable bytes.
#[no_mangle]
pub unsafe extern "C" fn fd_digest_hex(data: *const c_void, len: usize, out: *mut c_char) -> c_int {
    if out.is_null() || (data.is_null() && len > 0) {
        return fail("NULL argument");
    }
    let bytes = if len == 0 { &[][..] } else { unsafe { std::slice::from_raw_parts(data as *const u8, len) } };
    let mut h = Hasher::new();
    h.update(bytes);
    let hex = h.finish().hex();
    unsafe {
        std::ptr::copy_nonoverlapping(hex.as_ptr(), out as *mut u8, 32);
        *out.add(32) = 0;
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::CString;

    #[test]
    fn the_c_api_writes_a_run_the_rust_api_would_write() {
        let out = format!("{}/../../target/test-runs/ffi-run-{}", env!("CARGO_MANIFEST_DIR"), std::process::id());
        let (d, p) = (CString::new(out.clone()).unwrap(), CString::new("c-test").unwrap());
        unsafe {
            let run = fd_run_create(d.as_ptr(), p.as_ptr());
            assert!(!run.is_null());
            let f = fd_frame_begin(run, 7);
            let name = CString::new("pass-a").unwrap();
            let pass = fd_pass_begin(f, name.as_ptr());
            assert_eq!(fd_pass_gpu_ms(pass, 1.5), 0);
            let px = [255u8; 4 * 2 * 2];
            let t = CString::new("color").unwrap();
            assert_eq!(fd_pass_target(pass, t.as_ptr(), 2, 2, 2, 8, px.as_ptr().cast()), 0);
            assert_eq!(fd_pass_target(pass, t.as_ptr(), 2, 2, 2, 4, px.as_ptr().cast()), -1, "row_bytes below width * bpp");
            assert!(!CStr::from_ptr(fd_last_error()).to_bytes().is_empty());
            let b = CString::new("buf").unwrap();
            assert_eq!(fd_pass_buffer(pass, b.as_ptr(), 16, [1u8, 2, 3].as_ptr().cast(), 3), 0);
            assert_eq!(fd_pass_end(pass), 0);
            assert_eq!(fd_frame_finish(f), 0);
            assert_eq!(fd_run_finish(run), 0);
        }
        let frame = std::fs::read_to_string(format!("{out}/frames/000007.json")).unwrap();
        assert!(frame.contains("\"gpu_ms\":1.5") && frame.contains("\"format\":\"rgba8\"") && frame.contains("\"offset\":16"), "{frame}");
        assert!(std::fs::read_to_string(format!("{out}/framediff.json")).unwrap().contains("\"frames\":1"));
    }
}

/// Register framediff as the capture sink of a `probejack` program when `MPK_PROBEJACK_CAPTURE` names a directory
/// (frames in `MPK_PROBEJACK_CAPTURE_FRAMES`). Returns 0 installed, 1 not requested (variable unset), -1 failure
/// (`fd_last_error`). Needs the `probejack` feature of the crate this library was built from. Call after `pj_init_from_env`.
#[cfg(feature = "probejack")]
#[no_mangle]
pub extern "C" fn fd_install_probejack_sink() -> c_int {
    match crate::probejack_sink::install() {
        Ok(true) => 0,
        Ok(false) => 1,
        Err(e) => fail(e),
    }
}
