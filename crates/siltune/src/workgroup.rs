//! Interval workgroups: tell the scheduler that a group of threads shares a repeating deadline (a frame),
//! so it can place them on fast cores and wake them together. The creator is looked up with `dlsym`;
//! if this macOS does not have it, [`Workgroup::new`] returns `None` and you run on QoS alone.
use std::ffi::{c_char, c_void};

type Wg = *mut c_void;
#[repr(C)]
#[derive(Clone, Copy, Default)]
struct JoinToken([u64; 5]);

unsafe extern "C" {
    fn os_workgroup_join(wg: Wg, token: *mut JoinToken) -> i32;
    fn os_workgroup_leave(wg: Wg, token: *mut JoinToken);
    fn os_workgroup_interval_start(wg: Wg, start: u64, deadline: u64, data: *mut c_void) -> i32;
    fn os_workgroup_interval_finish(wg: Wg, data: *mut c_void) -> i32;
}

/// The clock of the intervals: `mach_absolute_time` ticks.
const OS_CLOCK_MACH_ABSOLUTE_TIME: i32 = 32;

pub struct Workgroup {
    wg: Wg,
}
// SAFETY: an os_workgroup_t is a reference-counted object meant to be shared between threads.
unsafe impl Send for Workgroup {}
unsafe impl Sync for Workgroup {}

impl Workgroup {
    pub fn new(name: &str) -> Option<Workgroup> {
        let cname = std::ffi::CString::new(name).ok()?;
        // SAFETY: dlsym of a libsystem symbol; the call has the signature (name, clock, attr) of os_workgroup_interval_create.
        unsafe {
            let f = libc::dlsym(libc::RTLD_DEFAULT, c"os_workgroup_interval_create".as_ptr());
            if f.is_null() {
                return None;
            }
            let create: extern "C" fn(*const c_char, i32, *mut c_void) -> Wg = std::mem::transmute(f);
            let wg = create(cname.as_ptr(), OS_CLOCK_MACH_ABSOLUTE_TIME, std::ptr::null_mut());
            (!wg.is_null()).then_some(Workgroup { wg })
        }
    }

    /// The calling thread joins. It leaves when the guard is dropped, which must happen on the same thread
    /// and before the thread exits (a thread that exits while joined traps).
    pub fn join(&self) -> Result<Joined<'_>, i32> {
        let mut tok = JoinToken::default();
        // SAFETY: `wg` is live for `'_`; the token is kept for the leave.
        let rc = unsafe { os_workgroup_join(self.wg, &mut tok) };
        if rc == 0 { Ok(Joined { wg: self, tok, _not_send: std::marker::PhantomData }) } else { Err(rc) }
    }

    /// Mark the start of an interval of `period_ns` from now.
    pub fn start(&self, period_ns: u64) -> Result<(), i32> {
        let now = now_ticks();
        let rc = unsafe { os_workgroup_interval_start(self.wg, now, now + ns_to_ticks(period_ns), std::ptr::null_mut()) };
        if rc == 0 { Ok(()) } else { Err(rc) }
    }

    pub fn finish(&self) -> Result<(), i32> {
        let rc = unsafe { os_workgroup_interval_finish(self.wg, std::ptr::null_mut()) };
        if rc == 0 { Ok(()) } else { Err(rc) }
    }
}

pub struct Joined<'a> {
    wg: &'a Workgroup,
    tok: JoinToken,
    _not_send: std::marker::PhantomData<*const ()>,
}

impl Drop for Joined<'_> {
    fn drop(&mut self) {
        // SAFETY: the token comes from the matching join on this thread.
        unsafe { os_workgroup_leave(self.wg.wg, &mut self.tok) };
    }
}

#[allow(deprecated)]
pub fn now_ticks() -> u64 {
    // SAFETY: no arguments.
    unsafe { libc::mach_absolute_time() }
}

#[allow(deprecated)]
pub fn ns_to_ticks(ns: u64) -> u64 {
    let mut tb = libc::mach_timebase_info_data_t { numer: 0, denom: 0 };
    // SAFETY: out-pointer to the struct.
    unsafe { libc::mach_timebase_info(&mut tb) };
    (ns as u128 * tb.denom.max(1) as u128 / tb.numer.max(1) as u128) as u64
}
