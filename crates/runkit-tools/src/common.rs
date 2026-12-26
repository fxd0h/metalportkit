//! Columns that both systems fill the same way.

use crate::cols::*;
use crate::procs::grew;
use std::ffi::CStr;

pub fn disk_cols(c: &mut Cols, name: &str, kind: &str) -> usize {
    let note = if kind.is_empty() { String::new() } else { format!("connected by {kind}") };
    let i = c.add(Group::Disk, format!("disk.{name}.read_mbs"), "MB/s", 2, note);
    c.add(Group::Disk, format!("disk.{name}.write_mbs"), "MB/s", 2, "");
    c.add(Group::Disk, format!("disk.{name}.read_ops"), "1/s", 0, "");
    c.add(Group::Disk, format!("disk.{name}.write_ops"), "1/s", 0, "");
    #[cfg(target_os = "macos")]
    c.add(Group::Disk, format!("disk.{name}.op_time_pct"), "%", 1, "time of all operations over the time that passed: operations that overlap add up, so it can pass 100");
    #[cfg(not(target_os = "macos"))]
    c.add(Group::Disk, format!("disk.{name}.busy_pct"), "%", 1, "time with at least one operation under way");
    i
}

/// `now`: bytes read, bytes written, reads, writes, time (read), time (write), the times in ns.
pub fn put_disk(col: usize, before: &[u64; 6], now: &[u64; 6], dt: Option<f64>, v: &mut [Val]) {
    let Some(dt) = dt else { return };
    let rate = |i: usize| grew(before[i], now[i]).map(|d| d as f64 / dt);
    v[col] = Val::from(rate(0).map(|x| x / 1e6));
    v[col + 1] = Val::from(rate(1).map(|x| x / 1e6));
    v[col + 2] = Val::from(rate(2));
    v[col + 3] = Val::from(rate(3));
    v[col + 4] = Val::from(rate(4).zip(rate(5)).map(|(a, b)| (a + b) / 1e7));
}

/// Free, file cache, compressed, swap used, swap in, swap out, pressure: seven columns in this order.
pub fn mem_cols(c: &mut Cols) -> usize {
    let i = c.add(Group::Mem, "mem.free_mb", "MB", 0, "unused pages; the file cache is not in it");
    c.low_is_bad(i);
    c.add(Group::Mem, "mem.file_cache_mb", "MB", 0, "pages that hold files");
    c.add(Group::Mem, "mem.compressed_mb", "MB", 0, "memory that the compressor takes");
    c.add(Group::Mem, "mem.swap_used_mb", "MB", 0, "");
    c.add(Group::Mem, "mem.swap_in_mbs", "MB/s", 2, "");
    c.add(Group::Mem, "mem.swap_out_mbs", "MB/s", 2, "");
    c.add(Group::Mem, "mem.pressure", "", 0, "normal, warning or critical");
    i
}

pub fn space_cols(c: &mut Cols) -> usize {
    let i = c.add(Group::Space, "space.system_free_gb", "GB", 1, "free space of the system disk");
    let j = c.add(Group::Space, "space.out_free_gb", "GB", 1, "free space where the recording is written");
    c.low_is_bad(i);
    c.low_is_bad(j);
    i
}

pub fn read_space(out: &CStr, col: usize, system: &CStr, v: &mut [Val]) {
    for (k, p) in [system, out].into_iter().enumerate() {
        let mut s: libc::statvfs = unsafe { std::mem::zeroed() };
        let ok = !p.is_empty() && unsafe { libc::statvfs(p.as_ptr(), &mut s) } == 0;
        #[allow(clippy::unnecessary_cast)]
        let free = s.f_bavail as f64 * s.f_frsize as f64 / 1e9;
        v[col + k] = Val::from(ok.then_some(free));
    }
}
