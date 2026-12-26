//! ringtrace-collect: drains the shared-memory rings of a running program, compresses with zstd and writes large
//! sequential chunks to `<out>` (usually `*.rtr.zst`).
//!
//! The file is a series of zstd frames (any `zstd -d` reads it). The decoded stream is a series of blocks:
//!   u32 'RTBK' | u32 kind (0 header text, 1 data, 2 footer text, 3 meta text) | u32 ring | u32 n | u64 base_ts | u64 0
//!   data payload (n records of 32 bytes, the ts word replaced by the delta from the previous record of the ring,
//!   first = 0, absolute value in base_ts), laid out by `layout=` in the header text:
//!     cols   four u64 columns: ts delta, id|ring<<32|weight<<48, a, b
//!     planes 32 byte-planes (plane j = byte j of every record)
//!     rows   records as they are
//! Record (32 B, little endian): ts u64 | id u32 | ring u16 | weight u16 | a u64 | b u64.
use ringtrace as rt;
use std::io::Write;
use std::sync::mpsc::sync_channel;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const BLOCK_MAGIC: u32 = 0x4b425452; // "RTBK"

/// SIGTERM / SIGINT: finish like a closed run (drain, footer, flush) instead of dying with buffered data.
static STOP: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
extern "C" fn on_stop(_: libc::c_int) {
    STOP.store(true, std::sync::atomic::Ordering::Relaxed);
}

/// The process that created the object is gone (signal 0 only probes the pid).
fn pid_gone(pid: u32) -> bool {
    // SAFETY: signal 0 sends nothing.
    (unsafe { libc::kill(pid as libc::pid_t, 0) }) != 0 && std::io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH)
}

struct Args {
    shm: String,
    out: String,
    level: i32,
    threads: usize,
    interval_ms: u64,
    block_recs: usize,
    qos: String,
    hold: bool,
    idle_secs: u64,
    next_secs: u64,
    refuse_internal: bool,
    wait_secs: u64,
    layout: String,
    wait_dir: bool,
    max_bytes: u64,
    flush_ms: u64,
    stale_secs: u64,
}

const USAGE: &str = "usage: ringtrace-collect --shm NAME --out FILE.rtr.zst [--level 1] [--threads 1] [--interval-ms 2]
       [--layout planes|cols|rows] [--block-recs 32768] [--max-bytes 34359738368] [--wait-secs 600] [--wait-dir]
       [--flush-ms 1000] (write to the file at least this often, so a live reader sees data) [--stale-secs 60]
       [--qos background|utility|default] (macOS) [--refuse-internal] (macOS: refuse to write to the boot disk) [--hold] [--next-secs N] (when the producer ends, wait N s for the next one under this name and go on with it) [--idle-secs N] (end after N s with no record; 30 when the producer pid is not on this host)";

fn parse() -> Args {
    let mut a = Args { shm: String::new(), out: String::new(), level: 1, threads: 1, interval_ms: 2, block_recs: 32768, qos: "default".into(), hold: false, idle_secs: 0, next_secs: 0, flush_ms: 1000, stale_secs: 60, refuse_internal: false, wait_secs: 600, layout: "planes".into(), wait_dir: false, max_bytes: 32 << 30 };
    let v: Vec<String> = std::env::args().skip(1).collect();
    let mut i = 0;
    while i < v.len() {
        let nxt = v.get(i + 1).cloned().unwrap_or_default();
        let flag = matches!(v[i].as_str(), "--hold" | "--refuse-internal" | "--wait-dir");
        match v[i].as_str() {
            "--shm" => a.shm = nxt,
            "--out" => a.out = nxt,
            "--level" => a.level = nxt.parse().unwrap_or(1),
            "--threads" => a.threads = nxt.parse().unwrap_or(1),
            "--interval-ms" => a.interval_ms = nxt.parse().unwrap_or(2),
            "--block-recs" => a.block_recs = nxt.parse().unwrap_or(32768),
            "--qos" => a.qos = nxt,
            "--hold" => a.hold = true,
                "--idle-secs" => a.idle_secs = nxt.parse().unwrap_or(0),
            "--next-secs" => a.next_secs = nxt.parse().unwrap_or(0),
            "--refuse-internal" => a.refuse_internal = true,
            "--wait-secs" => a.wait_secs = nxt.parse().unwrap_or(600),
            "--layout" => a.layout = nxt,
            "--wait-dir" => a.wait_dir = true,
            "--max-bytes" => a.max_bytes = nxt.parse().unwrap_or(32 << 30),
            "--flush-ms" => a.flush_ms = nxt.parse().unwrap_or(1000),
            "--stale-secs" => a.stale_secs = nxt.parse().unwrap_or(60),
            "-h" | "--help" => {
                println!("{USAGE}");
                std::process::exit(0);
            }
            x => {
                eprintln!("ringtrace-collect: unknown arg {x}\n{USAGE}");
                std::process::exit(2);
            }
        }
        i += if flag { 1 } else { 2 };
    }
    if a.shm.is_empty() || a.out.is_empty() || !matches!(a.layout.as_str(), "cols" | "planes" | "rows") {
        eprintln!("ringtrace-collect: --shm and --out are required, layout must be cols|planes|rows\n{USAGE}");
        std::process::exit(2);
    }
    a
}

/// Lower the collector's scheduling class so it does not compete with the traced program (macOS only).
fn set_qos(q: &str) {
    #[cfg(target_os = "macos")]
    {
        let c = match q {
            "background" => libc::qos_class_t::QOS_CLASS_BACKGROUND,
            "utility" => libc::qos_class_t::QOS_CLASS_UTILITY,
            _ => return,
        };
        // SAFETY: plain libc call on the calling thread.
        unsafe { libc::pthread_set_qos_class_self_np(c, 0) };
    }
    #[cfg(not(target_os = "macos"))]
    let _ = q;
}

/// The nearest existing ancestor of `path`'s directory (the output directory may not exist yet: a failed `statfs`
/// there must not read as "internal").
fn existing_dir(path: &str) -> std::path::PathBuf {
    let p = std::path::Path::new(path);
    let abs = if p.is_absolute() { p.to_path_buf() } else { std::env::current_dir().unwrap_or_default().join(p) };
    let mut d = abs.parent().map(|x| x.to_path_buf()).unwrap_or_else(|| std::path::PathBuf::from("/"));
    while !d.exists() {
        if !d.pop() {
            return std::path::PathBuf::from("/");
        }
    }
    d.canonicalize().unwrap_or(d)
}

/// `Some(internal)` from `diskutil info -plist` text: the `<key>Internal</key>` flag (not the bus: an external disk on PCIe is external).
fn plist_internal(plist: &str) -> Option<bool> {
    let rest = &plist[plist.find("<key>Internal</key>")? + "<key>Internal</key>".len()..];
    let tag = rest.trim_start();
    if tag.starts_with("<true/>") {
        Some(true)
    } else if tag.starts_with("<false/>") {
        Some(false)
    } else {
        None
    }
}

/// Internal = the boot volume (mount point "/" or the system volume group), else the disk's `Internal` flag from diskutil.
/// A volume diskutil cannot describe counts as not internal (the boot volume was handled by its mount point).
fn is_internal(mount_point: &str, diskutil_plist: Option<&str>) -> bool {
    if mount_point == "/" || mount_point.starts_with("/System/Volumes") {
        return true;
    }
    diskutil_plist.and_then(plist_internal).unwrap_or(false)
}

/// True when `path`'s directory is on an internal disk (macOS; elsewhere always false).
#[cfg(target_os = "macos")]
fn on_internal(path: &str) -> bool {
    let dir = existing_dir(path);
    let Ok(c) = std::ffi::CString::new(dir.to_string_lossy().as_bytes()) else { return true };
    // SAFETY: zeroed statfs is a valid out struct.
    let mut s: libc::statfs = unsafe { std::mem::zeroed() };
    // SAFETY: valid C string and out struct.
    if unsafe { libc::statfs(c.as_ptr(), &mut s) } != 0 {
        return true;
    }
    // SAFETY: f_mntonname is NUL-terminated.
    let mnt = unsafe { std::ffi::CStr::from_ptr(s.f_mntonname.as_ptr()) }.to_string_lossy().to_string();
    if mnt == "/" || mnt.starts_with("/System/Volumes") {
        return true;
    }
    let out = std::process::Command::new("/usr/sbin/diskutil").args(["info", "-plist", &mnt]).output().ok().filter(|o| o.status.success());
    is_internal(&mnt, out.as_ref().map(|o| String::from_utf8_lossy(&o.stdout)).as_deref())
}
#[cfg(not(target_os = "macos"))]
fn on_internal(_path: &str) -> bool {
    false
}

#[cfg(test)]
mod tests {
    use super::*;
    const EXTERNAL_PCIE: &str = "<dict><key>BusProtocol</key><string>PCI-Express</string>\n\t<key>Internal</key>\n\t<false/>\n</dict>";
    const INTERNAL_FABRIC: &str = "<dict><key>BusProtocol</key><string>Apple Fabric</string>\n\t<key>Internal</key>\n\t<true/>\n</dict>";

    #[test]
    fn external_pcie_is_not_internal() {
        assert!(!is_internal("/Volumes/Scratch", Some(EXTERNAL_PCIE)));
    }
    #[test]
    fn internal_flag_and_boot_volume() {
        assert!(is_internal("/Volumes/Other", Some(INTERNAL_FABRIC)));
        assert!(is_internal("/", None));
        assert!(is_internal("/System/Volumes/Data", Some(EXTERNAL_PCIE)));
    }
    #[test]
    fn unknown_diskutil_output_is_not_internal() {
        assert!(!is_internal("/Volumes/x", None));
        assert!(!is_internal("/Volumes/x", Some("<dict></dict>")));
        assert_eq!(plist_internal("<key>Internal</key>\n<integer>1</integer>"), None);
    }
    #[test]
    fn missing_output_dir_uses_nearest_existing_ancestor() {
        let here = std::env::current_dir().unwrap().canonicalize().unwrap();
        assert_eq!(existing_dir("definitely-missing-dir-xyz/a/b/out.rtr.zst"), here);
        assert!(existing_dir("out.rtr.zst").exists());
    }
    #[cfg(target_os = "macos")]
    #[test]
    fn boot_volume_is_internal() {
        assert!(on_internal("/x.rtr.zst"));
    }
    #[test]
    fn layouts_encode_the_same_records() {
        let mut raw = Vec::new();
        for i in 0..5u64 {
            for w in [1000 + i * 10, 7 | (1u64 << 32) | (3u64 << 48), i, !i] {
                raw.extend_from_slice(&w.to_le_bytes());
            }
        }
        let (base, rows) = encode_data(&raw, "rows");
        assert_eq!(base, 1000);
        assert_eq!(u64::from_le_bytes(rows[32..40].try_into().unwrap()), 10); // delta
        let (_, cols) = encode_data(&raw, "cols");
        assert_eq!(u64::from_le_bytes(cols[8..16].try_into().unwrap()), 10);
        assert_eq!(u64::from_le_bytes(cols[5 * 8 * 3 + 8..5 * 8 * 3 + 16].try_into().unwrap()), !1u64);
        let (_, planes) = encode_data(&raw, "planes");
        assert_eq!(planes.len(), raw.len());
        assert_eq!(planes[1 * 5 + 2], rows[2 * 32 + 1]); // byte 1 of record 2
    }
}

fn block(kind: u32, ring: u32, n: u32, base: u64, payload: &[u8]) -> Vec<u8> {
    let mut v = Vec::with_capacity(32 + payload.len());
    v.extend_from_slice(&BLOCK_MAGIC.to_le_bytes());
    v.extend_from_slice(&kind.to_le_bytes());
    v.extend_from_slice(&ring.to_le_bytes());
    v.extend_from_slice(&n.to_le_bytes());
    v.extend_from_slice(&base.to_le_bytes());
    v.extend_from_slice(&0u64.to_le_bytes());
    v.extend_from_slice(payload);
    v
}

/// ts -> delta from the previous record; then a layout (see the file header).
fn encode_data(raw: &[u8], layout: &str) -> (u64, Vec<u8>) {
    let n = raw.len() / rt::REC;
    let w = |c: &[u8], i: usize| u64::from_le_bytes(c[i * 8..i * 8 + 8].try_into().unwrap());
    let base = w(raw, 0);
    let mut prev = base;
    match layout {
        "cols" => {
            let mut out = vec![0u8; raw.len()];
            let (c0, rest) = out.split_at_mut(n * 8);
            let (c1, rest) = rest.split_at_mut(n * 8);
            let (c2, c3) = rest.split_at_mut(n * 8);
            for (r, rec) in raw.chunks_exact(rt::REC).enumerate() {
                let t = w(rec, 0);
                c0[r * 8..r * 8 + 8].copy_from_slice(&t.wrapping_sub(prev).to_le_bytes());
                prev = t;
                c1[r * 8..r * 8 + 8].copy_from_slice(&rec[8..16]);
                c2[r * 8..r * 8 + 8].copy_from_slice(&rec[16..24]);
                c3[r * 8..r * 8 + 8].copy_from_slice(&rec[24..32]);
            }
            (base, out)
        }
        _ => {
            let mut cur = raw.to_vec();
            for r in 0..n {
                let o = r * rt::REC;
                let t = w(&cur[o..], 0);
                cur[o..o + 8].copy_from_slice(&t.wrapping_sub(prev).to_le_bytes());
                prev = t;
            }
            if layout == "rows" {
                return (base, cur);
            }
            let mut out = vec![0u8; cur.len()];
            for r in 0..n {
                for j in 0..rt::REC {
                    out[j * n + r] = cur[r * rt::REC + j];
                }
            }
            (base, out)
        }
    }
}

struct Sink {
    file: std::fs::File,
    buf: Vec<u8>,
    hold: bool,
    written: u64,
    writes: u64,
    max_bytes: u64,
    dropped_bytes: u64,
}
impl Sink {
    fn push(&mut self, frame: &[u8]) {
        // Size cap: a runaway trace must never fill the disk. Past it, frames are counted and discarded.
        if self.written + self.buf.len() as u64 + frame.len() as u64 > self.max_bytes {
            self.dropped_bytes += frame.len() as u64;
            return;
        }
        self.buf.extend_from_slice(frame);
        if !self.hold && self.buf.len() >= 8 << 20 {
            self.flush();
        }
    }
    fn flush(&mut self) {
        if self.buf.is_empty() {
            return;
        }
        self.file.write_all(&self.buf).expect("write trace");
        self.written += self.buf.len() as u64;
        self.writes += 1;
        self.buf.clear();
    }
}

fn cpu_s() -> f64 {
    // SAFETY: zeroed rusage is a valid out struct.
    let mut r: libc::rusage = unsafe { std::mem::zeroed() };
    // SAFETY: out struct valid.
    unsafe { libc::getrusage(libc::RUSAGE_SELF, &mut r) };
    let t = |x: libc::timeval| x.tv_sec as f64 + x.tv_usec as f64 * 1e-6;
    t(r.ru_utime) + t(r.ru_stime)
}

/// The footer of one producer: (text, records, drops).
fn footer(map: &rt::Map, counted: &[u64]) -> (String, u64, u64) {
    use std::sync::atomic::Ordering::*;
    let mut ft = String::new();
    let (mut total, mut drops) = (0u64, 0u64);
    for (r, n) in counted.iter().enumerate().take(map.rings()) {
        let c = map.ctl(r);
        let d = c.drops.load(Relaxed);
        ft += &format!("ring={r} os_tid={} events={n} drops={d}\n", c.os_tid.load(Relaxed));
        total += n;
        drops += d;
    }
    let (lost, reused) = (map.header().lost_no_ring.load(Relaxed), map.header().reused.load(Relaxed));
    drops += lost; // an event whose thread got no ring is a drop too
    ft += &format!("ring_reuses={reused}\nlost_no_ring={lost}\ntotal_events={total}\ntotal_drops={drops}\n");
    (ft, total, drops)
}

fn main() {
    use std::sync::atomic::Ordering::*;
    let a = parse();
    if a.refuse_internal && on_internal(&a.out) {
        eprintln!("ringtrace-collect: refusing to write traces to the boot disk ({}); drop --refuse-internal to allow it", a.out);
        std::process::exit(78);
    }
    set_qos(&a.qos);
    // SAFETY: the handler only stores to an atomic.
    unsafe {
        libc::signal(libc::SIGTERM, on_stop as extern "C" fn(libc::c_int) as libc::sighandler_t);
        libc::signal(libc::SIGINT, on_stop as extern "C" fn(libc::c_int) as libc::sighandler_t);
    }
    let t_wait = Instant::now();
    let mut map = loop {
        match rt::attach(&a.shm) {
            Ok(m) => break m,
            Err(_) if STOP.load(Relaxed) => std::process::exit(130),
            Err(_) if t_wait.elapsed().as_secs() < a.wait_secs => std::thread::sleep(Duration::from_millis(20)),
            Err(e) => {
                eprintln!("ringtrace-collect: cannot attach {}: {e}", a.shm);
                std::process::exit(1);
            }
        }
    };
    if a.wait_dir {
        let dir = std::path::Path::new(&a.out).parent().map(|p| p.to_path_buf()).unwrap_or_default();
        while !dir.as_os_str().is_empty() && !dir.is_dir() && t_wait.elapsed().as_secs() < a.wait_secs && !STOP.load(Relaxed) {
            std::thread::sleep(Duration::from_millis(50));
        }
    }
    let file = std::fs::File::create(&a.out).expect("create output");
    let sink = Arc::new(Mutex::new(Sink { file, buf: Vec::with_capacity(9 << 20), hold: a.hold, written: 0, writes: 0, max_bytes: a.max_bytes, dropped_bytes: 0 }));
    let raw_total = Arc::new(std::sync::atomic::AtomicU64::new(0));
    let (ret_tx, ret_rx) = std::sync::mpsc::channel::<Vec<u8>>();
    let (tx, rx) = sync_channel::<(u32, u32, Vec<u8>)>(512); // (kind, ring, raw bytes)
    let rx = Arc::new(Mutex::new(rx));
    let mut workers = vec![];
    for _ in 0..a.threads.max(1) {
        let (rx, sink, raw_total, level, qos, layout, ret_tx) = (rx.clone(), sink.clone(), raw_total.clone(), a.level, a.qos.clone(), a.layout.clone(), ret_tx.clone());
        workers.push(std::thread::spawn(move || {
            set_qos(&qos);
            let mut c = zstd::bulk::Compressor::new(level).unwrap();
            loop {
                let b = { rx.lock().unwrap().recv() };
                let Ok((kind, ring, raw)) = b else { break };
                let b = if kind == 1 {
                    let (base, enc) = encode_data(&raw, &layout);
                    let n = (raw.len() / rt::REC) as u32;
                    let mut raw = raw;
                    raw.clear();
                    let _ = ret_tx.send(raw);
                    block(1, ring, n, base, &enc)
                } else {
                    block(kind, ring, 0, 0, &raw)
                };
                raw_total.fetch_add(b.len() as u64, Relaxed);
                let f = c.compress(&b).unwrap();
                sink.lock().unwrap().push(&f);
            }
        }));
    }
    // The header block is written once the producer is known for sure (its first ring, or the end): an object made by a
    // short-lived process that never produced (a helper sharing the environment) is replaced or taken over by the real
    // producer, and the header must carry that one's pid and clock base.
    let header = |map: &rt::Map| {
        let h = map.header();
        let wall_ns = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos();
        let mut hdr = format!(
            "ringtrace=1\nfreq={}\nstart_ticks={}\npid={}\nshm={}\ncap_log2={}\nrec=32\nwall_ns_at_attach={}\nlevel={}\nlayout={}\n",
            h.freq, h.start_ticks, h.pid, a.shm, h.cap_log2, wall_ns, a.level, a.layout
        );
        hdr += &map.meta();
        hdr.into_bytes()
    };
    let mut hdr_sent = false;
    let mut stale_since: Option<Instant> = None;
    let mut last_write = Instant::now();

    let mut pend: Vec<Vec<u8>> = (0..rt::MAX_RINGS).map(|_| Vec::new()).collect();
    let mut counted = vec![0u64; rt::MAX_RINGS];
    let mut before = (0u64, 0u64); // records and drops of the producers before this one (--next-secs)
    let blk_bytes = a.block_recs * rt::REC;
    let cpu0 = cpu_s();
    let mut t_first: Option<Instant> = None;
    let mut t_last = Instant::now();
    let mut last_flush = Instant::now();
    let mut still: Vec<(u64, Instant)> = vec![(0, Instant::now()); rt::MAX_RINGS];
    let mut blocks = 0u64;
    let mut max_gap = Duration::ZERO;
    let mut last_pass = Instant::now();
    // Raw buffers come back from the workers: a fresh 3 MiB allocation costs page faults on every block.
    let cap = blk_bytes + (1 << 16) * rt::REC;
    let mut fresh = move || ret_rx.try_recv().unwrap_or_else(|_| Vec::with_capacity(cap));
    let mut emit_block = |ring: usize, raw: &mut Vec<u8>, tx: &std::sync::mpsc::SyncSender<(u32, u32, Vec<u8>)>, fresh: &mut dyn FnMut() -> Vec<u8>| {
        if raw.is_empty() {
            return;
        }
        let full = std::mem::replace(raw, fresh());
        tx.send((1, ring as u32, full)).unwrap();
        blocks += 1;
    };
    let mut pid_usable = !pid_gone(map.header().pid);
    if !pid_usable {
        eprintln!("ringtrace-collect: producer pid {} is not a process of this host (yet): a foreign producer ends after {} s with no record",
                  map.header().pid, if a.idle_secs > 0 { a.idle_secs } else { 30 });
    }
    loop {
        max_gap = max_gap.max(last_pass.elapsed());
        last_pass = Instant::now();
        // Closed by the producer, or the producer process is gone (killed): drain what is left, then finish.
        // A producer whose pid is not a process of this host (it was gone at attach: a Windows build under Wine
        // writes its own pid) cannot be probed: it ends when no ring has moved for --idle-secs (30 s by default
        // then), or when it closes the rings.
        let nrings = map.rings();
        // The creator exited without producing anything (a helper that shared the environment): the real producer
        // takes the object over (same object, new pid) or makes a new one under the same name (re-attach).
        if nrings == 0 && !rt::closed(&map) && !STOP.load(Relaxed) && pid_gone(map.header().pid) {
            if let Ok(m) = rt::attach(&a.shm) {
                if m.header().pid != map.header().pid || m.header().start_ticks != map.header().start_ticks {
                    std::mem::replace(&mut map, m).unmap();
                    pid_usable = !pid_gone(map.header().pid);
                    stale_since = None;
                    continue;
                }
                m.unmap();
            }
            // Only a creator that was seen alive is given up on: one that was never here may be a foreign producer.
            if pid_usable {
                if stale_since.get_or_insert_with(Instant::now).elapsed().as_secs() < a.stale_secs {
                    std::thread::sleep(Duration::from_millis(20));
                    continue;
                }
            }
        }
        let gone = pid_usable && pid_gone(map.header().pid);
        let idle_secs = if a.idle_secs > 0 { a.idle_secs } else if pid_usable { 0 } else { 30 };
        let idle = idle_secs > 0 && nrings > 0 && still.iter().take(nrings).all(|(_, t)| t.elapsed() >= Duration::from_secs(idle_secs));
        let was_closed = rt::closed(&map) || gone || idle || STOP.load(Relaxed);
        if !hdr_sent && (nrings > 0 || was_closed) {
            tx.send((0, 0, header(&map))).unwrap();
            hdr_sent = true;
        }
        let mut any = false;
        for r in 0..nrings {
            let prov = map.ctl(r).prov.load(Relaxed);
            if prov != still[r].0 {
                still[r] = (prov, Instant::now());
            }
            // A ring that has not moved for 20 ms (or the whole run is closed) is read up to the provisional head.
            let quiet = was_closed || still[r].1.elapsed() >= Duration::from_millis(20);
            if pend[r].capacity() == 0 {
                pend[r] = fresh();
            }
            let mut n = rt::drain(&map, r, &mut pend[r], 1 << 16, false);
            if n == 0 && quiet {
                n = rt::drain(&map, r, &mut pend[r], 1 << 16, true);
            }
            if n > 0 {
                any = true;
                counted[r] += n;
                t_first.get_or_insert_with(Instant::now);
                t_last = Instant::now();
            }
            if pend[r].len() >= blk_bytes {
                emit_block(r, &mut pend[r], &tx, &mut fresh);
            }
        }
        if last_flush.elapsed() > Duration::from_millis(100) {
            for r in 0..nrings {
                emit_block(r, &mut pend[r], &tx, &mut fresh);
            }
            last_flush = Instant::now();
        }
        // Live readers: the file gets what has been compressed at least every --flush-ms (0 = only every 8 MiB).
        if a.flush_ms > 0 && last_write.elapsed() >= Duration::from_millis(a.flush_ms) {
            let mut s = sink.lock().unwrap();
            if !s.hold {
                s.flush();
            }
            last_write = Instant::now();
        }
        if was_closed && !any {
            // --next-secs: this producer has ended; the program meant may be the next one that opens a ring under this name
            // (a start-up helper with the same environment comes first). Its records follow in the same file, behind a header
            // of its own. Without the option the first producer that wrote is the only one.
            if a.next_secs > 0 && !STOP.load(Relaxed) {
                let was = (map.header().pid, map.header().start_ticks);
                let t = Instant::now();
                let next = loop {
                    match rt::attach(&a.shm) {
                        Ok(m) if m.header().pid != was.0 || m.header().start_ticks != was.1 => break Some(m),
                        Ok(m) => m.unmap(),
                        Err(_) => {}
                    }
                    if STOP.load(Relaxed) || t.elapsed().as_secs() >= a.next_secs {
                        break None;
                    }
                    std::thread::sleep(Duration::from_millis(20));
                };
                if let Some(m) = next {
                    for (r, p) in pend.iter_mut().enumerate() {
                        emit_block(r, p, &tx, &mut fresh);
                    }
                    let (foot, n, d) = footer(&map, &counted);
                    before = (before.0 + n, before.1 + d);
                    eprintln!("ringtrace-collect: producer pid {} ended after {n} records, pid {} is the next one", was.0, m.header().pid);
                    tx.send((2, 0, foot.into_bytes())).unwrap();
                    tx.send((3, 0, map.meta().into_bytes())).unwrap();
                    std::mem::replace(&mut map, m).unmap();
                    pid_usable = !pid_gone(map.header().pid);
                    stale_since = None;
                    hdr_sent = false;
                    counted.fill(0);
                    still.fill((0, Instant::now()));
                    max_gap = Duration::ZERO;
                    last_pass = Instant::now();
                    continue;
                }
            }
            break;
        }
        if !any {
            std::thread::sleep(Duration::from_millis(a.interval_ms));
        }
    }
    if !hdr_sent {
        tx.send((0, 0, header(&map))).unwrap();
    }
    for r in 0..rt::MAX_RINGS {
        emit_block(r, &mut pend[r], &tx, &mut fresh);
    }
    let active = t_first.map(|t| t_last.duration_since(t).as_secs_f64()).unwrap_or(0.0);
    let (ft, last, last_drops) = footer(&map, &counted);
    let (total, drops) = (before.0 + last, before.1 + last_drops);
    tx.send((2, 0, ft.into_bytes())).unwrap();
    // The meta text again: the producer may have added lines after we attached.
    tx.send((3, 0, map.meta().into_bytes())).unwrap();
    drop(tx);
    for w in workers {
        w.join().unwrap();
    }
    rt::unlink(&a.shm);
    let cpu = cpu_s() - cpu0;
    sink.lock().unwrap().flush();
    let s = sink.lock().unwrap();
    println!(
        "events={total} drops={drops} blocks={blocks} raw_bytes={} out_bytes={} bytes_per_Mevent={:.0} active_s={active:.3} max_pass_gap_ms={:.1} cpu_s={cpu:.3} cpu_pct_of_core={:.1} writes={} level={} threads={} layout={} cap_dropped_bytes={}",
        raw_total.load(Relaxed),
        s.written,
        if total > 0 { s.written as f64 / total as f64 * 1e6 } else { 0.0 },
        max_gap.as_secs_f64() * 1e3,
        if active > 0.0 { cpu / active * 100.0 } else { 0.0 },
        s.writes,
        a.level,
        a.threads,
        a.layout,
        s.dropped_bytes
    );
}
