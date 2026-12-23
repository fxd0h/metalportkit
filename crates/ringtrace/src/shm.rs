//! The shared mapping both sides use: a header, then `MAX_RINGS` rings of (control block + records).
//!
//! ```text
//! offset 0                Header (128-byte aligned, 128 bytes)
//! offset 128..HDR         meta text, "key=value\n" lines appended by the producer
//! offset HDR + i*stride   ring i: RingCtl (3 x 128 B lines: head+prov | tail | drops+meta), then 2^cap_log2 records
//! ```
//! Apple Silicon cache lines are 128 B, so the head, the tail and the drop counter each sit on their own line.

use std::io;
use std::sync::atomic::{AtomicU32, AtomicU64, Ordering::*};

/// "RINGTRC1"
pub const MAGIC: u64 = 0x5249_4e47_5452_4331;
/// Bytes per record: `ts u64 | id u32 | ring u16 | weight u16 | a u64 | b u64`, little endian.
pub const REC: usize = 32;
pub const MAX_RINGS: usize = 128;
/// Size of header plus meta text area.
pub const HDR: usize = 8192;
pub(crate) const HDR_STRUCT: usize = 128;
pub(crate) const CTL: usize = 384;
/// Records between release stores of the head (power of two).
pub const PUB: u64 = 64;
pub(crate) const ST_READY: u32 = 1;
pub(crate) const ST_CLOSED: u32 = 2;
/// One producer is taking over (or replacing) an object whose creator is gone: the others wait.
const ST_CLAIMED: u32 = 3;

#[repr(C, align(128))]
pub struct Header {
    pub magic: u64,
    pub version: u32,
    pub max_rings: u32,
    pub cap_log2: u32,
    pub rec_size: u32,
    pub ring_stride: u64,
    pub freq: u64,
    pub start_ticks: u64,
    pub pid: u32,
    pub state: AtomicU32,
    pub next_ring: AtomicU32,
    /// Bytes of meta text published (release store after the bytes are written).
    pub meta_len: AtomicU32,
    /// Events lost because the calling thread got no ring (all `MAX_RINGS` rings owned by live threads).
    pub lost_no_ring: AtomicU64,
    /// Times a retired thread's ring was handed to a new thread.
    pub reused: AtomicU64,
}

#[repr(C, align(128))]
pub struct RingCtl {
    /// Published head: a release store every `PUB` records (a release store costs ~75 ns on Apple Silicon).
    pub head: AtomicU64,
    /// Provisional head: relaxed store on every record. The collector trusts it only once the ring has stood still.
    pub prov: AtomicU64,
    _p0: [u8; 112],
    pub tail: AtomicU64,
    _p1: [u8; 120],
    pub drops: AtomicU64,
    pub os_tid: AtomicU64,
    /// 0 free, 1 active, 2 retired (a new thread may claim it), 3 being claimed
    pub state: AtomicU32,
    _p2: [u8; 100],
}

const _: () = assert!(std::mem::size_of::<Header>() == HDR_STRUCT);
const _: () = assert!(std::mem::size_of::<RingCtl>() == CTL);

pub struct Map {
    pub base: *mut u8,
    pub len: usize,
}
// SAFETY: the mapping is shared memory accessed through atomics and the per-ring SPSC discipline.
unsafe impl Send for Map {}
unsafe impl Sync for Map {}

impl Map {
    /// Gives the mapping back. A `Map` is not unmapped when it is dropped (a producer keeps its own for good), so whoever
    /// attaches again and again calls this. Nothing may use `base` afterwards.
    pub fn unmap(self) {
        // SAFETY: a live mapping of `len` bytes, and `self` is gone after this.
        unsafe { libc::munmap(self.base as *mut libc::c_void, self.len) };
    }
    pub fn header(&self) -> &Header {
        // SAFETY: base is a live mapping of at least HDR bytes laid out as Header.
        unsafe { &*(self.base as *const Header) }
    }
    pub fn ctl(&self, i: usize) -> &RingCtl {
        let h = self.header();
        // SAFETY: callers keep i < max_rings; the offset is inside the mapping.
        unsafe { &*(self.base.add(HDR + i * h.ring_stride as usize) as *const RingCtl) }
    }
    pub fn data(&self, i: usize) -> *mut u8 {
        let h = self.header();
        // SAFETY: as above.
        unsafe { self.base.add(HDR + i * h.ring_stride as usize + CTL) }
    }
    /// The meta text published so far.
    pub fn meta(&self) -> String {
        let n = (self.header().meta_len.load(Acquire) as usize).min(HDR - HDR_STRUCT);
        // SAFETY: bytes [HDR_STRUCT, HDR_STRUCT+n) were written before the release store of meta_len.
        let s = unsafe { std::slice::from_raw_parts(self.base.add(HDR_STRUCT), n) };
        String::from_utf8_lossy(s).into_owned()
    }
    /// Number of rings handed out so far.
    pub fn rings(&self) -> usize {
        (self.header().next_ring.load(Acquire) as usize).min(MAX_RINGS)
    }
}

fn map_fd(fd: libc::c_int, len: usize) -> io::Result<*mut u8> {
    // SAFETY: fd is valid; len is the object size.
    let p = unsafe { libc::mmap(std::ptr::null_mut(), len, libc::PROT_READ | libc::PROT_WRITE, libc::MAP_SHARED, fd, 0) };
    if p == libc::MAP_FAILED { Err(io::Error::last_os_error()) } else { Ok(p as *mut u8) }
}

/// A name that starts with `/` or `./` is a file path (mmap of a regular file); anything else is a POSIX shm name
/// (short, no slash; macOS allows 31 characters).
fn is_path(name: &str) -> bool {
    name.starts_with('/') || name.starts_with("./")
}

fn shm_name(name: &str) -> String {
    if cfg!(target_os = "linux") { format!("/{name}") } else { name.to_string() }
}

fn open_obj(name: &str, create: bool) -> io::Result<libc::c_int> {
    let fl = if create { libc::O_CREAT | libc::O_RDWR } else { libc::O_RDWR };
    let fd = if is_path(name) {
        let c = std::ffi::CString::new(name).map_err(|_| io::ErrorKind::InvalidInput)?;
        // SAFETY: valid C string.
        unsafe { libc::open(c.as_ptr(), fl, 0o600 as libc::c_uint) }
    } else {
        let c = std::ffi::CString::new(shm_name(name)).map_err(|_| io::ErrorKind::InvalidInput)?;
        // SAFETY: valid C string.
        unsafe { libc::shm_open(c.as_ptr(), fl, 0o600 as libc::c_uint) }
    };
    if fd < 0 { Err(io::Error::last_os_error()) } else { Ok(fd) }
}

/// Remove the named shared-memory object (a no-op for file paths).
pub fn unlink(name: &str) {
    if !is_path(name) {
        if let Ok(c) = std::ffi::CString::new(shm_name(name)) {
            // SAFETY: valid C string.
            unsafe { libc::shm_unlink(c.as_ptr()) };
        }
    }
}

pub fn total_len(cap_log2: u32) -> usize {
    HDR + MAX_RINGS * (CTL + (REC << cap_log2))
}

/// Whether `pid` names no live process.
fn pid_dead(pid: u32) -> bool {
    // SAFETY: signal 0 sends nothing.
    pid != 0 && unsafe { libc::kill(pid as libc::pid_t, 0) } != 0 && io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH)
}

/// Take the right to act on a stale object last seen in `state` with creator `owner`. True for one caller only: the swap of
/// `state` shuts out whoever is there at the same moment, the second look at `pid` whoever comes after the winner is done.
fn claim(h: &Header, state: u32, owner: u32) -> bool {
    if h.state.compare_exchange(state, ST_CLAIMED, AcqRel, Acquire).is_err() {
        return false;
    }
    // SAFETY: volatile, a field another process may have written before we held the claim.
    if unsafe { std::ptr::read_volatile(&h.pid) } != owner {
        h.state.store(state, Release);
        return false;
    }
    true
}

/// What `create` does about an object whose creator is gone, so that only ONE of the producers that start at the same moment
/// acts on it: the right to act is taken by a compare-and-swap of `state`, and the others wait until it is done. Then they
/// use the winner's object like any second producer. A claimer that dies in between is not waited for longer than a second.
fn take_over_stale(name: &str, cap_log2: u32) -> Option<()> {
    for _ in 0..1000 {
        let old = attach(name).ok()?;
        let h = old.header();
        let state = h.state.load(Acquire);
        if state == ST_CLAIMED {
            old.unmap();
            std::thread::sleep(std::time::Duration::from_millis(1));
            continue;
        }
        let owner = h.pid;
        if owner == std::process::id() || !pid_dead(owner) {
            old.unmap();
            return None;
        }
        if !claim(h, state, owner) {
            old.unmap();
            continue;
        }
        if h.next_ring.load(Acquire) == 0 && h.cap_log2 == cap_log2 && old.len >= total_len(cap_log2) {
            // SAFETY: nobody produces into it (its creator is gone, no ring registered) and we hold the claim.
            unsafe {
                let hp = old.base as *mut Header;
                (*hp).start_ticks = crate::clock::ticks();
                (*hp).pid = std::process::id();
                (*hp).meta_len.store(0, Release);
                (*hp).state.store(ST_READY, Release);
            }
        } else {
            unlink(name); // the state stays claimed: whoever still looks at this object waits and then sees the new one
        }
        old.unmap();
        return Some(());
    }
    unlink(name);
    None
}

/// Create the object (or reuse an uninitialised one) and write the header.
///
/// An object left by a process that is gone is not reused as is: if it never produced (no ring registered: a
/// short-lived helper that shared the environment) this process takes it over (its pid, clock base and an empty meta
/// area, so an attached collector keeps following it); if it holds a dead run's rings it is unlinked and made afresh.
pub fn create(name: &str, cap_log2: u32) -> io::Result<Map> {
    take_over_stale(name, cap_log2);
    let len = total_len(cap_log2);
    let fd = open_obj(name, true)?;
    // SAFETY: zeroed stat is a valid out struct.
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    // SAFETY: fd valid.
    unsafe { libc::fstat(fd, &mut st) };
    // On macOS ftruncate of a shm object works once: only for a fresh object.
    // SAFETY: fd valid.
    if st.st_size == 0 && unsafe { libc::ftruncate(fd, len as libc::off_t) } != 0 {
        let e = io::Error::last_os_error();
        // SAFETY: fd and st valid.
        if unsafe { libc::fstat(fd, &mut st) } == 0 && st.st_size as usize >= len {
            // another producer sized it between our two calls
        } else {
        // SAFETY: fd valid.
        unsafe { libc::close(fd) };
        return Err(e);
        }
    }
    let base = map_fd(fd, len);
    // SAFETY: fd valid; the mapping keeps the object alive.
    unsafe { libc::close(fd) };
    let m = Map { base: base?, len };
    // SAFETY: fresh zero-filled memory; one initialiser.
    unsafe {
        let h = m.base as *mut Header;
        if (*h).magic != MAGIC {
            (*h).version = 1;
            (*h).max_rings = MAX_RINGS as u32;
            (*h).cap_log2 = cap_log2;
            (*h).rec_size = REC as u32;
            (*h).ring_stride = (CTL + (REC << cap_log2)) as u64;
            (*h).freq = crate::clock::tick_freq();
            (*h).start_ticks = crate::clock::ticks();
            (*h).pid = std::process::id();
            (*h).magic = MAGIC;
            (*h).state.store(ST_READY, Release);
        }
    }
    Ok(m)
}

/// Attach to an existing object (collector side). Waiting for it to appear is the caller's business.
pub fn attach(name: &str) -> io::Result<Map> {
    let fd = open_obj(name, false)?;
    // SAFETY: zeroed stat is a valid out struct.
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    // SAFETY: fd valid.
    unsafe { libc::fstat(fd, &mut st) };
    let len = st.st_size as usize;
    if len < HDR {
        // SAFETY: fd valid.
        unsafe { libc::close(fd) };
        return Err(io::Error::other("shared memory too small"));
    }
    let base = map_fd(fd, len);
    // SAFETY: fd valid.
    unsafe { libc::close(fd) };
    let m = Map { base: base?, len };
    if m.header().magic != MAGIC {
        return Err(io::Error::other("bad magic"));
    }
    Ok(m)
}

/// Has the producer called `shutdown`?
pub fn closed(m: &Map) -> bool {
    m.header().state.load(Acquire) == ST_CLOSED
}

/// Consumer side of one ring: copy out what is available, release the space. Returns the number of records.
///
/// With `quiet` the ring has not moved for a while (its store buffers are long drained), so the provisional head
/// is trusted instead of the published one: that picks up the last records after a thread stops, without making
/// the producer pay for a release store on every record.
pub fn drain(m: &Map, i: usize, out: &mut Vec<u8>, max_recs: u64, quiet: bool) -> u64 {
    let h = m.header();
    let c = m.ctl(i);
    let cap = 1u64 << h.cap_log2;
    let tail = c.tail.load(Relaxed);
    let head = if quiet {
        let p = c.prov.load(Relaxed);
        std::sync::atomic::fence(Acquire);
        p
    } else {
        c.head.load(Acquire)
    };
    if head < tail {
        return 0; // corrupt or reused memory: never read a negative amount
    }
    let n = (head - tail).min(max_recs);
    if n == 0 {
        return 0;
    }
    let data = m.data(i);
    let s = (tail & (cap - 1)) as usize;
    let first = (n as usize).min(cap as usize - s);
    // SAFETY: records [tail, head) were published by the producer and are not rewritten until the tail passes them.
    unsafe {
        out.extend_from_slice(std::slice::from_raw_parts(data.add(s * REC), first * REC));
        if first < n as usize {
            out.extend_from_slice(std::slice::from_raw_parts(data, (n as usize - first) * REC));
        }
    }
    c.tail.store(tail + n, Release);
    n
}

/// Split one 32-byte record into `(ts, id, ring, weight, a, b)`.
pub fn decode(rec: &[u8]) -> (u64, u32, u16, u16, u64, u64) {
    let w = |o: usize| u64::from_le_bytes(rec[o..o + 8].try_into().unwrap());
    let w1 = w(8);
    (w(0), w1 as u32, (w1 >> 32) as u16, (w1 >> 48) as u16, w(16), w(24))
}

#[cfg(test)]
mod claim_tests {
    use super::*;

    #[test]
    fn one_of_many_takes_a_stale_object() {
        for _ in 0..200 {
            // SAFETY: all-zero bytes are a valid Header.
            let mut h: Box<Header> = Box::new(unsafe { std::mem::zeroed() });
            h.pid = 7;
            h.state.store(ST_READY, Release);
            let go = std::sync::Barrier::new(4);
            let won: usize = std::thread::scope(|sc| {
                let all: Vec<_> = (0..4).map(|_| sc.spawn(|| { go.wait(); claim(&h, ST_READY, 7) as usize })).collect();
                all.into_iter().map(|t| t.join().unwrap()).sum()
            });
            assert_eq!(won, 1);
        }
    }

    #[test]
    fn a_late_claim_leaves_the_new_owner_alone() {
        // SAFETY: as above.
        let mut h: Box<Header> = Box::new(unsafe { std::mem::zeroed() });
        h.pid = 8; // taken over since the caller read pid 7
        h.state.store(ST_READY, Release);
        assert!(!claim(&h, ST_READY, 7));
        assert_eq!(h.state.load(Acquire), ST_READY);
    }
}
