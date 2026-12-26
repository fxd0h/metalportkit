//! The macOS calls the recorder needs. CoreFoundation, IOKit and libSystem are public and linked. What Apple does not
//! document (IOReport, resource coalitions, the responsible process, the settings of the power mode) is looked up at run
//! time with `dlsym`, and its absence is a reason in the table, not an error.
#![allow(non_camel_case_types)]

use std::ffi::{c_char, c_int, c_void, CString};

pub type CF = *const c_void;
pub type io_t = u32;

pub const UTF8: u32 = 0x0800_0100;
pub const SERVICE: &std::ffi::CStr = c"IOService";

#[link(name = "CoreFoundation", kind = "framework")]
extern "C" {
    pub fn CFRelease(x: CF);
    pub fn CFRetain(x: CF) -> CF;
    pub fn CFGetTypeID(x: CF) -> usize;
    pub fn CFStringGetTypeID() -> usize;
    pub fn CFNumberGetTypeID() -> usize;
    pub fn CFArrayGetTypeID() -> usize;
    pub fn CFDictionaryGetTypeID() -> usize;
    pub fn CFDataGetTypeID() -> usize;
    pub fn CFStringCreateWithCString(a: CF, s: *const c_char, enc: u32) -> CF;
    pub fn CFStringGetCString(s: CF, buf: *mut c_char, n: isize, enc: u32) -> u8;
    pub fn CFNumberGetValue(n: CF, kind: isize, out: *mut c_void) -> u8;
    pub fn CFArrayGetCount(a: CF) -> isize;
    pub fn CFArrayGetValueAtIndex(a: CF, i: isize) -> CF;
    pub fn CFArrayCreateMutable(a: CF, cap: isize, cb: *const c_void) -> CF;
    pub fn CFArrayAppendValue(a: CF, v: CF);
    pub static kCFTypeArrayCallBacks: c_void;
    pub fn CFDictionaryGetValue(d: CF, k: CF) -> CF;
    pub fn CFDictionarySetValue(d: CF, k: CF, v: CF);
    pub fn CFDictionaryCreateMutableCopy(a: CF, cap: isize, d: CF) -> CF;
    pub fn CFDataGetBytePtr(d: CF) -> *const u8;
    pub fn CFDataGetLength(d: CF) -> isize;
}

#[link(name = "IOKit", kind = "framework")]
extern "C" {
    pub fn IOServiceMatching(name: *const c_char) -> CF;
    pub fn IOServiceGetMatchingService(port: u32, m: CF) -> io_t;
    pub fn IOServiceGetMatchingServices(port: u32, m: CF, it: *mut io_t) -> c_int;
    pub fn IOIteratorNext(it: io_t) -> io_t;
    pub fn IOIteratorIsValid(it: io_t) -> c_int;
    pub fn IOObjectRelease(o: io_t) -> c_int;
    pub fn IORegistryEntryGetName(e: io_t, name: *mut c_char) -> c_int;
    pub fn IORegistryEntryFromPath(port: u32, path: *const c_char) -> io_t;
    pub fn IORegistryEntryGetChildIterator(e: io_t, plane: *const c_char, it: *mut io_t) -> c_int;
    pub fn IORegistryEntryCreateCFProperty(e: io_t, key: CF, a: CF, opt: u32) -> CF;
    pub fn IORegistryEntrySearchCFProperty(e: io_t, plane: *const c_char, key: CF, a: CF, opt: u32) -> CF;
    pub fn IOServiceOpen(s: io_t, task: u32, kind: u32, conn: *mut u32) -> c_int;
    pub fn IOConnectCallStructMethod(c: u32, sel: u32, i: *const c_void, il: usize, o: *mut c_void, ol: *mut usize) -> c_int;
    pub fn IOPSCopyPowerSourcesInfo() -> CF;
    pub fn IOPSGetProvidingPowerSourceType(info: CF) -> CF;
}

extern "C" {
    pub fn mach_host_self() -> u32;
    /// Numerator and denominator of ns in a tick.
    pub fn mach_timebase_info(out: *mut [u32; 2]) -> c_int;
    pub static mach_task_self_: u32;
    pub fn vm_deallocate(task: u32, addr: usize, n: usize) -> c_int;
    pub fn host_processor_info(host: u32, flavor: c_int, n: *mut u32, info: *mut *mut u32, cnt: *mut u32) -> c_int;
    pub fn host_statistics64(host: u32, flavor: c_int, out: *mut c_void, n: *mut u32) -> c_int;
    pub fn notify_register_check(name: *const c_char, tok: *mut c_int) -> u32;
    pub fn notify_get_state(tok: c_int, state: *mut u64) -> u32;
    pub fn pthread_set_qos_class_self_np(class: u32, prio: c_int) -> c_int;
}

/// A CoreFoundation object that is ours to release.
pub struct Own(pub CF);
impl Own {
    pub fn some(x: CF) -> Option<Own> {
        (!x.is_null()).then(|| Own(x)) // lazy: an Own of nothing must not be dropped
    }
}
impl Drop for Own {
    fn drop(&mut self) {
        unsafe { CFRelease(self.0) }
    }
}

pub fn cfstr(s: &str) -> Own {
    let c = CString::new(s).unwrap_or_default();
    Own(unsafe { CFStringCreateWithCString(std::ptr::null(), c.as_ptr(), UTF8) })
}

fn is(x: CF, kind: usize) -> bool {
    !x.is_null() && unsafe { CFGetTypeID(x) } == kind
}
pub fn is_array(x: CF) -> bool {
    is(x, unsafe { CFArrayGetTypeID() })
}
pub fn is_data(x: CF) -> bool {
    is(x, unsafe { CFDataGetTypeID() })
}

pub fn get(d: CF, key: &Own) -> CF {
    if !is(d, unsafe { CFDictionaryGetTypeID() }) {
        return std::ptr::null();
    }
    unsafe { CFDictionaryGetValue(d, key.0) }
}

pub fn int(x: CF) -> Option<i64> {
    let mut v = 0i64;
    (is(x, unsafe { CFNumberGetTypeID() }) && unsafe { CFNumberGetValue(x, 4, &mut v as *mut i64 as *mut c_void) } != 0).then_some(v)
}

/// The text of a CFString in a buffer of the caller.
pub fn text(x: CF, buf: &mut [u8]) -> Option<&str> {
    if !is(x, unsafe { CFStringGetTypeID() }) || unsafe { CFStringGetCString(x, buf.as_mut_ptr() as *mut c_char, buf.len() as isize, UTF8) } == 0 {
        return None;
    }
    std::ffi::CStr::from_bytes_until_nul(buf).ok()?.to_str().ok()
}

pub fn string(x: CF) -> String {
    let mut b = [0u8; 256];
    text(x, &mut b).unwrap_or("").to_string()
}

pub fn prop(e: io_t, key: &Own) -> Option<Own> {
    Own::some(unsafe { IORegistryEntryCreateCFProperty(e, key.0, std::ptr::null(), 0) })
}

/// Every service of a class; each is ours to release.
pub fn services(class: &std::ffi::CStr) -> Vec<io_t> {
    let mut it = 0;
    let mut v = Vec::new();
    unsafe {
        if IOServiceGetMatchingServices(0, IOServiceMatching(class.as_ptr()), &mut it) == 0 {
            loop {
                let o = IOIteratorNext(it);
                if o == 0 {
                    break;
                }
                v.push(o);
            }
            IOObjectRelease(it);
        }
    }
    v
}

/// A function that may not exist on this system. `T` must be a C function pointer type.
pub unsafe fn sym<T: Copy>(lib: *mut c_void, name: &std::ffi::CStr) -> Option<T> {
    assert_eq!(std::mem::size_of::<T>(), std::mem::size_of::<*mut c_void>());
    let p = libc::dlsym(lib, name.as_ptr());
    (!p.is_null()).then(|| std::mem::transmute_copy::<*mut c_void, T>(&p))
}
