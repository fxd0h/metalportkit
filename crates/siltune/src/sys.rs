//! Thin system readers: sysctl and the IOKit GPU core count.
use std::ffi::{c_char, c_void, CString};

pub fn sysctl_int(name: &str) -> Option<i64> {
    let c = CString::new(name).ok()?;
    let mut buf = [0u8; 8];
    let mut len = buf.len();
    // SAFETY: out buffer and its length; the kernel writes at most `len` bytes.
    let rc = unsafe { libc::sysctlbyname(c.as_ptr(), buf.as_mut_ptr().cast(), &mut len, std::ptr::null_mut(), 0) };
    if rc != 0 {
        return None;
    }
    match len {
        4 => Some(i32::from_ne_bytes(buf[..4].try_into().ok()?) as i64),
        8 => Some(i64::from_ne_bytes(buf)),
        _ => None,
    }
}

pub fn sysctl_string(name: &str) -> Option<String> {
    let c = CString::new(name).ok()?;
    let mut len = 0usize;
    // SAFETY: first call only asks for the size.
    if unsafe { libc::sysctlbyname(c.as_ptr(), std::ptr::null_mut(), &mut len, std::ptr::null_mut(), 0) } != 0 || len == 0 {
        return None;
    }
    let mut buf = vec![0u8; len];
    // SAFETY: buffer of the size the kernel asked for.
    if unsafe { libc::sysctlbyname(c.as_ptr(), buf.as_mut_ptr().cast(), &mut len, std::ptr::null_mut(), 0) } != 0 {
        return None;
    }
    buf.truncate(len);
    while buf.last() == Some(&0) {
        buf.pop();
    }
    String::from_utf8(buf).ok()
}

#[link(name = "IOKit", kind = "framework")]
unsafe extern "C" {
    fn IOServiceMatching(name: *const c_char) -> *mut c_void;
    fn IOServiceGetMatchingService(main_port: u32, matching: *mut c_void) -> u32;
    fn IORegistryEntryCreateCFProperty(entry: u32, key: *const c_void, alloc: *const c_void, options: u32) -> *const c_void;
    fn IOObjectRelease(obj: u32) -> i32;
}
#[link(name = "CoreFoundation", kind = "framework")]
unsafe extern "C" {
    fn CFStringCreateWithCString(alloc: *const c_void, s: *const c_char, enc: u32) -> *const c_void;
    fn CFNumberGetValue(n: *const c_void, kind: i32, out: *mut c_void) -> u8;
    fn CFGetTypeID(cf: *const c_void) -> usize;
    fn CFNumberGetTypeID() -> usize;
    fn CFRelease(cf: *const c_void);
}

/// GPU core count from the `gpu-core-count` property of the `AGXAccelerator` service.
pub fn gpu_core_count() -> Option<u32> {
    const UTF8: u32 = 0x0800_0100;
    const SINT64: i32 = 4;
    // SAFETY: standard IOKit/CoreFoundation calls; every object created is released; the matching dictionary is consumed by the call.
    unsafe {
        let svc = IOServiceGetMatchingService(0, IOServiceMatching(c"AGXAccelerator".as_ptr()));
        if svc == 0 {
            return None;
        }
        let key = CFStringCreateWithCString(std::ptr::null(), c"gpu-core-count".as_ptr(), UTF8);
        let prop = IORegistryEntryCreateCFProperty(svc, key, std::ptr::null(), 0);
        CFRelease(key);
        IOObjectRelease(svc);
        if prop.is_null() {
            return None;
        }
        let mut v = 0i64;
        let ok = CFGetTypeID(prop) == CFNumberGetTypeID() && CFNumberGetValue(prop, SINT64, (&mut v as *mut i64).cast()) != 0;
        CFRelease(prop);
        ok.then_some(v as u32)
    }
}
