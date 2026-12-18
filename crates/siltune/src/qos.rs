//! QoS classes and the real-time policy for the calling thread.
use std::io;
use std::thread::{Builder, JoinHandle};

/// The macOS QoS classes, highest first.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Class {
    UserInteractive,
    UserInitiated,
    Default,
    Utility,
    Background,
}

impl Class {
    fn raw(self) -> libc::qos_class_t {
        match self {
            Class::UserInteractive => libc::qos_class_t::QOS_CLASS_USER_INTERACTIVE,
            Class::UserInitiated => libc::qos_class_t::QOS_CLASS_USER_INITIATED,
            Class::Default => libc::qos_class_t::QOS_CLASS_DEFAULT,
            Class::Utility => libc::qos_class_t::QOS_CLASS_UTILITY,
            Class::Background => libc::qos_class_t::QOS_CLASS_BACKGROUND,
        }
    }
    fn from_raw(c: libc::qos_class_t) -> Option<Class> {
        Some(match c {
            libc::qos_class_t::QOS_CLASS_USER_INTERACTIVE => Class::UserInteractive,
            libc::qos_class_t::QOS_CLASS_USER_INITIATED => Class::UserInitiated,
            libc::qos_class_t::QOS_CLASS_DEFAULT => Class::Default,
            libc::qos_class_t::QOS_CLASS_UTILITY => Class::Utility,
            libc::qos_class_t::QOS_CLASS_BACKGROUND => Class::Background,
            _ => return None,
        })
    }
}

/// Set the calling thread's QoS class. `relative` is 0 down to -15 (lower is less important inside the class).
pub fn set(class: Class, relative: i32) -> io::Result<()> {
    // SAFETY: affects only the calling thread.
    let rc = unsafe { libc::pthread_set_qos_class_self_np(class.raw(), relative) };
    if rc == 0 { Ok(()) } else { Err(io::Error::from_raw_os_error(rc)) }
}

/// The calling thread's QoS class and relative priority.
pub fn get() -> (Option<Class>, i32) {
    let mut c = libc::qos_class_t::QOS_CLASS_UNSPECIFIED;
    let mut rel = 0;
    // SAFETY: two out-pointers.
    unsafe { libc::pthread_get_qos_class_np(libc::pthread_self(), &mut c, &mut rel) };
    (Class::from_raw(c), rel)
}

/// Spawn a named thread that sets its QoS before running `f`.
pub fn spawn<F, T>(name: &str, class: Class, relative: i32, f: F) -> io::Result<JoinHandle<T>>
where
    F: FnOnce() -> T + Send + 'static,
    T: Send + 'static,
{
    Builder::new().name(name.into()).spawn(move || {
        let _ = set(class, relative);
        f()
    })
}

/// Real-time (time-constraint) scheduling for the calling thread, for work that must finish inside a period
/// (audio, a frame deadline). All values are in nanoseconds: the thread asks to run for `computation_ns`
/// within every `period_ns`, never later than `constraint_ns` after it becomes runnable.
/// If `preemptible` is false the work may not be interrupted inside its computation time.
#[allow(deprecated)]
pub fn set_realtime(period_ns: u64, computation_ns: u64, constraint_ns: u64, preemptible: bool) -> io::Result<()> {
    #[repr(C)]
    struct TimeConstraint {
        period: u32,
        computation: u32,
        constraint: u32,
        preemptible: i32,
    }
    #[repr(C)]
    struct Timebase {
        numer: u32,
        denom: u32,
    }
    unsafe extern "C" {
        fn mach_timebase_info(info: *mut Timebase) -> i32;
        fn pthread_mach_thread_np(t: libc::pthread_t) -> u32;
        fn thread_policy_set(thread: u32, flavor: u32, info: *const i32, count: u32) -> i32;
    }
    const THREAD_TIME_CONSTRAINT_POLICY: u32 = 2;
    let mut tb = Timebase { numer: 0, denom: 0 };
    // SAFETY: out-pointer to a struct of two u32.
    unsafe { mach_timebase_info(&mut tb) };
    let ticks = |ns: u64| (ns as u128 * tb.denom.max(1) as u128 / tb.numer.max(1) as u128).min(u32::MAX as u128) as u32;
    let p = TimeConstraint { period: ticks(period_ns), computation: ticks(computation_ns), constraint: ticks(constraint_ns), preemptible: i32::from(preemptible) };
    // SAFETY: the struct is four 32-bit integers, which is the layout of thread_time_constraint_policy_data_t (count 4).
    let rc = unsafe { thread_policy_set(pthread_mach_thread_np(libc::pthread_self()), THREAD_TIME_CONSTRAINT_POLICY, (&p as *const TimeConstraint).cast(), 4) };
    if rc == 0 { Ok(()) } else { Err(io::Error::other(format!("thread_policy_set returned {rc}"))) }
}
