//! Control block: a tiny shared-memory (or file) page that lets another process change the level of a running one.
//! The program creates it when `MPK_PROBEJACK_CTL` is set and polls it every 50 ms on a background thread (never on a
//! call site), so tools attach without relinking and without any cost on the hot path.
use std::sync::atomic::{AtomicU32, Ordering::*};

pub const MAGIC: u32 = 0x444B_4A50; // "PJKD"
const LEN: usize = 4096;

/// Word positions in the block.
#[derive(Clone, Copy)]
#[repr(usize)]
pub enum CtlWord {
    Magic = 0,
    Version = 1,
    /// Level in force (written by the program).
    Level = 2,
    /// Level a tool asks for.
    Want = 3,
    /// Tool bumps this after writing `Want`.
    ReqSeq = 4,
    /// Program copies `ReqSeq` here once it applied `Want`.
    AckSeq = 5,
    Pid = 6,
    /// Incremented every poll while the program is alive.
    Heartbeat = 7,
}

pub struct Ctl {
    base: *mut AtomicU32,
}
// SAFETY: the page is only touched through atomics.
unsafe impl Send for Ctl {}
unsafe impl Sync for Ctl {}

fn is_path(n: &str) -> bool {
    n.starts_with('/') || n.starts_with("./")
}

impl Ctl {
    /// Open (or, with `create`, make) the block `name`: a POSIX shm name (macOS: at most 31 characters) or a file path.
    pub fn open(name: &str, create: bool) -> std::io::Result<Ctl> {
        let fl = if create { libc::O_CREAT | libc::O_RDWR } else { libc::O_RDWR };
        let shm = if cfg!(target_os = "linux") { format!("/{name}") } else { name.to_string() };
        let c = std::ffi::CString::new(if is_path(name) { name.to_string() } else { shm }).map_err(|_| std::io::ErrorKind::InvalidInput)?;
        // SAFETY: valid C string; plain libc calls checked below.
        let fd = unsafe { if is_path(name) { libc::open(c.as_ptr(), fl, 0o600 as libc::c_uint) } else { libc::shm_open(c.as_ptr(), fl, 0o600 as libc::c_uint) } };
        if fd < 0 {
            return Err(std::io::Error::last_os_error());
        }
        // SAFETY: fd is valid.
        let r = unsafe {
            if create && libc::ftruncate(fd, LEN as libc::off_t) != 0 {
                let e = std::io::Error::last_os_error();
                libc::close(fd);
                return Err(e);
            }
            let p = libc::mmap(std::ptr::null_mut(), LEN, libc::PROT_READ | libc::PROT_WRITE, libc::MAP_SHARED, fd, 0);
            libc::close(fd);
            p
        };
        if r == libc::MAP_FAILED {
            return Err(std::io::Error::last_os_error());
        }
        let c = Ctl { base: r as *mut AtomicU32 };
        if create {
            c.set(CtlWord::Version, 1);
            c.set(CtlWord::Pid, std::process::id());
            c.set(CtlWord::Magic, MAGIC);
        } else if c.get(CtlWord::Magic) != MAGIC {
            return Err(std::io::Error::other("not a probejack control block"));
        }
        Ok(c)
    }
    pub fn get(&self, w: CtlWord) -> u32 {
        // SAFETY: index is inside the mapped page.
        unsafe { (*self.base.add(w as usize)).load(Acquire) }
    }
    pub fn set(&self, w: CtlWord, v: u32) {
        // SAFETY: as above.
        unsafe { (*self.base.add(w as usize)).store(v, Release) }
    }
    /// Tool side: ask the running program for `level`. Returns once it acknowledged or after `timeout_ms`.
    pub fn request(&self, level: u32, timeout_ms: u64) -> bool {
        self.set(CtlWord::Want, level);
        let seq = self.get(CtlWord::ReqSeq).wrapping_add(1);
        self.set(CtlWord::ReqSeq, seq);
        let t0 = std::time::Instant::now();
        while t0.elapsed().as_millis() < timeout_ms as u128 {
            if self.get(CtlWord::AckSeq) == seq {
                return true;
            }
            std::thread::sleep(std::time::Duration::from_millis(5));
        }
        false
    }
}

pub(crate) fn start_watcher(name: &str, initial: u32) {
    let c = match Ctl::open(name, true) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("probejack: control block {name}: {e}");
            return;
        }
    };
    c.set(CtlWord::Level, initial);
    c.set(CtlWord::Want, initial);
    let seq = c.get(CtlWord::ReqSeq);
    c.set(CtlWord::AckSeq, seq);
    let _ = std::thread::Builder::new().name("probejack-ctl".into()).spawn(move || {
        let mut hb = 0u32;
        while !crate::stopping() {
            std::thread::sleep(std::time::Duration::from_millis(50));
            hb = hb.wrapping_add(1);
            c.set(CtlWord::Heartbeat, hb);
            let req = c.get(CtlWord::ReqSeq);
            if req != c.get(CtlWord::AckSeq) {
                let mut l = c.get(CtlWord::Want) & crate::level::SETTABLE;
                if !ringtrace::enabled() {
                    l &= crate::level::COUNTERS;
                }
                crate::set_level(l);
                c.set(CtlWord::Level, l);
                c.set(CtlWord::AckSeq, req);
            }
        }
        c.set(CtlWord::Level, 0);
    });
}
