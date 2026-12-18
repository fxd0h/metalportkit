//! Cheap timestamps. On aarch64 this is the virtual counter (`cntvct_el0`, 24 MHz on Apple Silicon),
//! on x86_64 the TSC, elsewhere `CLOCK_MONOTONIC` in nanoseconds. Only aarch64/macOS is tested.

/// Read the tick counter. A few tenths of a nanosecond on aarch64.
#[inline(always)]
pub fn ticks() -> u64 {
    #[cfg(target_arch = "aarch64")]
    {
        let v: u64;
        // SAFETY: reading the virtual counter has no side effects and is allowed at EL0.
        unsafe { std::arch::asm!("mrs {}, cntvct_el0", out(reg) v, options(nomem, nostack, preserves_flags)) };
        v
    }
    #[cfg(target_arch = "x86_64")]
    {
        // SAFETY: rdtsc is always available on x86_64.
        unsafe { core::arch::x86_64::_rdtsc() }
    }
    #[cfg(not(any(target_arch = "aarch64", target_arch = "x86_64")))]
    {
        let mut ts = libc::timespec { tv_sec: 0, tv_nsec: 0 };
        // SAFETY: valid out pointer.
        unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) };
        ts.tv_sec as u64 * 1_000_000_000 + ts.tv_nsec as u64
    }
}

/// Ticks per second of [`ticks`].
pub fn tick_freq() -> u64 {
    #[cfg(target_arch = "aarch64")]
    {
        let v: u64;
        // SAFETY: reading the counter frequency register is allowed at EL0.
        unsafe { std::arch::asm!("mrs {}, cntfrq_el0", out(reg) v, options(nomem, nostack, preserves_flags)) };
        v
    }
    #[cfg(target_arch = "x86_64")]
    {
        use std::sync::OnceLock;
        static F: OnceLock<u64> = OnceLock::new();
        *F.get_or_init(|| {
            let (t0, c0) = (std::time::Instant::now(), ticks());
            std::thread::sleep(std::time::Duration::from_millis(20));
            let (dt, dc) = (t0.elapsed().as_secs_f64(), ticks() - c0);
            (dc as f64 / dt) as u64
        })
    }
    #[cfg(not(any(target_arch = "aarch64", target_arch = "x86_64")))]
    {
        1_000_000_000
    }
}

/// OS thread id, for the per-ring metadata only (cold path).
pub(crate) fn os_tid() -> u64 {
    #[cfg(target_os = "macos")]
    {
        let mut tid = 0u64;
        // SAFETY: out pointer valid.
        unsafe { libc::pthread_threadid_np(0, &mut tid) };
        tid
    }
    #[cfg(target_os = "linux")]
    {
        // SAFETY: plain syscall.
        unsafe { libc::syscall(libc::SYS_gettid) as u64 }
    }
    #[cfg(not(any(target_os = "macos", target_os = "linux")))]
    {
        0
    }
}
