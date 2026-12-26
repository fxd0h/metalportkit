//! One sleep per sample, that a signal or the end of a process cuts short.

#[derive(Debug, PartialEq, Clone, Copy)]
pub enum Woke {
    Time,
    /// SIGTERM, SIGINT or SIGHUP.
    Stop(i32),
    /// The watched process ended.
    Gone,
}

const STOP: [i32; 3] = [libc::SIGTERM, libc::SIGINT, libc::SIGHUP];

#[cfg(target_os = "macos")]
pub struct Waiter {
    kq: i32,
    gone: bool,
}

#[cfg(target_os = "macos")]
impl Waiter {
    /// Make it after the command was started: the command must not inherit what is set here.
    pub fn new(pid: Option<i32>) -> Waiter {
        unsafe {
            let kq = libc::kqueue();
            let ev = |id: usize, filter: i16, fflags: u32| libc::kevent { ident: id, filter, flags: libc::EV_ADD, fflags, data: 0, udata: std::ptr::null_mut() };
            let add = |e: libc::kevent| libc::kevent(kq, &e, 1, std::ptr::null_mut(), 0, std::ptr::null()) == 0;
            for s in STOP {
                libc::signal(s, libc::SIG_IGN);
                add(ev(s as usize, libc::EVFILT_SIGNAL, 0));
            }
            // a process that is gone already cannot be added
            let gone = pid.is_some_and(|p| !add(ev(p as usize, libc::EVFILT_PROC, libc::NOTE_EXIT)));
            Waiter { kq, gone }
        }
    }
    pub fn wait(&mut self, ns: u64) -> Woke {
        if self.gone {
            return Woke::Gone;
        }
        unsafe {
            let t = libc::timespec { tv_sec: (ns / 1_000_000_000) as i64, tv_nsec: (ns % 1_000_000_000) as i64 };
            let mut e: libc::kevent = std::mem::zeroed();
            if libc::kevent(self.kq, std::ptr::null(), 0, &mut e, 1, &t) < 1 {
                return Woke::Time;
            }
            if e.filter == libc::EVFILT_SIGNAL {
                return Woke::Stop(e.ident as i32);
            }
        }
        self.gone = true;
        Woke::Gone
    }
}

#[cfg(target_os = "linux")]
pub struct Waiter {
    set: libc::sigset_t,
    pid: Option<i32>,
}

#[cfg(target_os = "linux")]
impl Waiter {
    pub fn new(pid: Option<i32>) -> Waiter {
        unsafe {
            let mut set = std::mem::zeroed();
            libc::sigemptyset(&mut set);
            for s in STOP {
                libc::sigaddset(&mut set, s);
            }
            libc::sigaddset(&mut set, libc::SIGCHLD);
            libc::sigprocmask(libc::SIG_BLOCK, &set, std::ptr::null_mut());
            Waiter { set, pid }
        }
    }
    /// Ended, or ended and not yet waited for by its parent.
    fn gone(&self) -> bool {
        let Some(p) = self.pid else { return false };
        unsafe {
            let mut i: libc::siginfo_t = std::mem::zeroed();
            if libc::waitid(libc::P_PID, p as u32, &mut i, libc::WEXITED | libc::WNOHANG | libc::WNOWAIT) == 0 {
                return i.si_pid() == p;
            }
            libc::kill(p, 0) != 0 && *libc::__errno_location() == libc::ESRCH
        }
    }
    pub fn wait(&mut self, ns: u64) -> Woke {
        if self.gone() {
            return Woke::Gone;
        }
        let t = libc::timespec { tv_sec: (ns / 1_000_000_000) as _, tv_nsec: (ns % 1_000_000_000) as _ };
        let s = unsafe { libc::sigtimedwait(&self.set, std::ptr::null_mut(), &t) };
        if STOP.contains(&s) {
            return Woke::Stop(s);
        }
        if self.gone() {
            Woke::Gone
        } else {
            Woke::Time
        }
    }
}
