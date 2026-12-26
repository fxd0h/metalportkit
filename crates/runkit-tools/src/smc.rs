//! Read-only access to the System Management Controller: fans, the power of the whole machine, temperatures. Apple does not
//! document it; the layout of the call is known from many open tools. Only the two reading commands and the list of keys
//! are here: there is no code that writes a key.

use crate::ffi_mac::*;
use std::ffi::c_void;

const READ: u8 = 5;
const KEY_AT: u8 = 8;
const KEY_INFO: u8 = 9;

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct Call {
    key: u32,
    vers: [u8; 6],
    limits: [u32; 4],
    size: u32,
    kind: u32,
    attr: u8,
    pad: [u8; 3],
    result: u8,
    status: u8,
    cmd: u8,
    arg: u32,
    bytes: [u8; 32],
}

pub struct Smc {
    conn: u32,
}

/// A key whose size and type were asked once.
#[derive(Clone, Copy)]
pub struct Key {
    key: u32,
    size: u32,
    kind: u32,
}

pub fn code(s: &str) -> u32 {
    s.bytes().take(4).fold(0, |a, b| a << 8 | b as u32)
}
pub fn key_name(k: u32) -> String {
    k.to_be_bytes().iter().map(|&b| b as char).collect()
}

/// The number in the bytes of a value, by its SMC type. Only the types the recorder reads.
pub fn decode(kind: u32, size: u32, b: &[u8; 32]) -> Option<f64> {
    match (&kind.to_be_bytes(), size) {
        (b"flt ", 4) => Some(f32::from_le_bytes([b[0], b[1], b[2], b[3]]) as f64),
        (b"ui8 ", 1) => Some(b[0] as f64),
        (b"ui16", 2) => Some(u16::from_be_bytes([b[0], b[1]]) as f64),
        (b"ui32", 4) => Some(u32::from_be_bytes([b[0], b[1], b[2], b[3]]) as f64),
        _ => None,
    }
    .filter(|x| x.is_finite())
}

impl Smc {
    pub fn open() -> Result<Smc, String> {
        if std::mem::size_of::<Call>() != 80 {
            return Err("the SMC call has another layout here".into());
        }
        let mut conn = 0;
        unsafe {
            let s = IOServiceGetMatchingService(0, IOServiceMatching(c"AppleSMC".as_ptr()));
            if s == 0 || crate::absent("smc") {
                return Err("this machine shows no AppleSMC service".into());
            }
            let r = IOServiceOpen(s, mach_task_self_, 0, &mut conn);
            IOObjectRelease(s);
            if r != 0 {
                return Err(format!("the system refused to open AppleSMC ({r:#x})"));
            }
        }
        Ok(Smc { conn })
    }
    fn call(&self, i: Call) -> Option<Call> {
        let mut o = Call::default();
        let mut n = 80usize;
        let r = unsafe { IOConnectCallStructMethod(self.conn, 2, &i as *const Call as *const c_void, 80, &mut o as *mut Call as *mut c_void, &mut n) };
        (r == 0 && o.result == 0).then_some(o)
    }
    pub fn key(&self, name: &str) -> Option<Key> {
        self.key_of(code(name))
    }
    fn key_of(&self, key: u32) -> Option<Key> {
        let o = self.call(Call { key, cmd: KEY_INFO, ..Default::default() })?;
        Some(Key { key, size: o.size, kind: o.kind })
    }
    pub fn read(&self, k: Key) -> Option<f64> {
        let o = self.call(Call { key: k.key, size: k.size, cmd: READ, ..Default::default() })?;
        decode(k.kind, k.size, &o.bytes)
    }
    fn at(&self, i: u32) -> Option<u32> {
        self.call(Call { cmd: KEY_AT, arg: i, ..Default::default() }).map(|o| o.key)
    }
    /// All keys that begin with `prefix`. The list is sorted, so the first is found by halving, not by reading thousands.
    pub fn keys(&self, prefix: &str) -> Vec<(String, Key)> {
        let mut v = Vec::new();
        let Some(n) = self.key("#KEY").and_then(|k| self.read(k)) else { return v };
        let (mut lo, mut hi) = (0u32, n as u32);
        let first = code(prefix) << (8 * (4 - prefix.len()));
        while lo < hi {
            let mid = (lo + hi) / 2;
            match self.at(mid) {
                Some(k) if k < first => lo = mid + 1,
                Some(_) => hi = mid,
                None => return v,
            }
        }
        for i in lo..n as u32 {
            let Some(k) = self.at(i) else { break };
            let name = key_name(k);
            if !name.starts_with(prefix) {
                break;
            }
            if let Some(k) = self.key_of(k) {
                v.push((name, k));
            }
        }
        v
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn values_by_type_and_an_unknown_type_is_no_value() {
        let mut b = [0u8; 32];
        b[..4].copy_from_slice(&2317.0f32.to_le_bytes());
        assert_eq!(decode(code("flt "), 4, &b), Some(2317.0));
        b[..4].copy_from_slice(&f32::NAN.to_le_bytes());
        assert_eq!(decode(code("flt "), 4, &b), None);
        b[..4].copy_from_slice(&[0, 0, 0x0e, 0x1d]);
        assert_eq!(decode(code("ui32"), 4, &b), Some(3613.0));
        assert_eq!(decode(code("ch8*"), 4, &b), None);
        assert_eq!(key_name(code("F0Ac")), "F0Ac");
    }
}
