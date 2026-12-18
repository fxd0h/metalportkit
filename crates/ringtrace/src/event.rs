//! Typed events: one call site records named, typed fields (integers, floats, addresses) as one event of up to
//! 128 bytes, and writes its schema once into the trace's meta text, so a reader decodes the fields by name with no
//! hand packing and no id table. See [`event!`](crate::event).
//!
//! Wire format: the fields are packed in order, little-endian, no padding. The first 16 bytes go in the head record
//! (`id` = the event id, `a`, `b`), each further 16 bytes in a [`id::CONT`](crate::id::CONT) record whose weight is
//! its index (1, 2, ...). The records of one event are written all or none, adjacent in the thread's ring. The
//! schema is the meta line `schema.<id>=<name>|<field>:<type>,...`; types: `u8 u16 u32 u64 i8 i16 i32 i64 f32 f64
//! bool addr` (`addr` is a u64 printed in hex; `usize`/`isize` are written as `u64`/`i64`).

use std::sync::atomic::{AtomicBool, Ordering::Relaxed};

/// Largest typed event: 8 records.
pub const EVENT_MAX_BYTES: usize = 128;

/// A value a typed event can carry. Implemented for the fixed-size integers, floats, `bool`, `usize`/`isize` and
/// [`Addr`].
pub trait Field: Copy {
    /// Bytes on the wire.
    const SIZE: usize;
    /// Writes the value little-endian into `out[..SIZE]`.
    fn put(self, out: &mut [u8]);
}

macro_rules! num_field {
    ($($t:ty),*) => {$(
        impl Field for $t {
            const SIZE: usize = std::mem::size_of::<$t>();
            #[inline(always)]
            fn put(self, out: &mut [u8]) {
                out[..Self::SIZE].copy_from_slice(&self.to_le_bytes());
            }
        }
    )*};
}
num_field!(u8, u16, u32, u64, i8, i16, i32, i64, f32, f64);

impl Field for usize {
    const SIZE: usize = 8;
    #[inline(always)]
    fn put(self, out: &mut [u8]) {
        (self as u64).put(out)
    }
}
impl Field for isize {
    const SIZE: usize = 8;
    #[inline(always)]
    fn put(self, out: &mut [u8]) {
        (self as i64).put(out)
    }
}
impl Field for bool {
    const SIZE: usize = 1;
    #[inline(always)]
    fn put(self, out: &mut [u8]) {
        out[0] = self as u8;
    }
}

/// An address (a caller, a return address, a guest pointer): 8 bytes, shown in hex by the readers.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Addr(pub u64);
impl Field for Addr {
    const SIZE: usize = 8;
    #[inline(always)]
    fn put(self, out: &mut [u8]) {
        self.0.put(out)
    }
}
impl From<u64> for Addr {
    fn from(v: u64) -> Self {
        Addr(v)
    }
}
impl From<u32> for Addr {
    fn from(v: u32) -> Self {
        Addr(v as u64)
    }
}
impl From<usize> for Addr {
    fn from(v: usize) -> Self {
        Addr(v as u64)
    }
}
impl<T> From<*const T> for Addr {
    fn from(v: *const T) -> Self {
        Addr(v as usize as u64)
    }
}
impl<T> From<*mut T> for Addr {
    fn from(v: *mut T) -> Self {
        Addr(v as usize as u64)
    }
}

/// Per-call-site flag: the schema line goes into the meta text once. Used by [`event!`](crate::event).
pub struct Schema(AtomicBool);

impl Schema {
    pub const fn new() -> Self {
        Schema(AtomicBool::new(false))
    }
    /// Writes `schema.<id>=<text>` the first time (cold). A race between two threads writes the same line twice,
    /// which the readers accept.
    #[inline(always)]
    pub fn register(&self, id: u32, text: &str) {
        if !self.0.load(Relaxed) {
            self.write(id, text);
        }
    }
    #[cold]
    #[inline(never)]
    fn write(&self, id: u32, text: &str) {
        if crate::meta(&format!("schema.{id}"), &normalise(text)) {
            self.0.store(true, Relaxed);
        }
    }
}

impl Default for Schema {
    fn default() -> Self {
        Self::new()
    }
}

/// `name|f:ty,...` as written by the macro (`stringify!` of the types, possibly paths and spaces) -> canonical types.
fn normalise(text: &str) -> String {
    let Some((name, fields)) = text.split_once('|') else { return text.to_string() };
    let f: Vec<String> = fields
        .split(',')
        .filter(|s| !s.trim().is_empty())
        .map(|s| {
            let (n, t) = s.split_once(':').unwrap_or((s, "u64"));
            let t: String = t.chars().filter(|c| !c.is_whitespace()).collect();
            let t = t.rsplit("::").next().unwrap_or(&t).to_ascii_lowercase();
            let t = match t.as_str() {
                "usize" => "u64",
                "isize" => "i64",
                x => x,
            };
            format!("{}:{t}", n.trim())
        })
        .collect();
    format!("{}|{}", name.trim(), f.join(","))
}

/// Record one typed event with named fields: `event!(ID, "name", field: type = value, ...)`.
///
/// ```no_run
/// use ringtrace::{event, Addr};
/// const LOOKUP_CALL: u32 = 0x1400;
/// # let (obj, x, y, z, ret, ra, frame) = (1u32, 0.0f32, 0.0f32, 0.0f32, 0u32, 0u64, 0u64);
/// event!(LOOKUP_CALL, "lookup_call", obj: u32 = obj, x: f32 = x, y: f32 = y, z: f32 = z,
///        ret: u32 = ret, caller: Addr = ra, frame: u64 = frame);
/// ```
///
/// - Tracing off: one relaxed load; the values are not evaluated.
/// - Tracing on: the values are converted with `Into` (a `u32` fits a `u64` field, a `u64` or pointer an `Addr`),
///   packed, and written as `ceil(bytes / 16)` records, all or none (a full ring drops the whole event and counts
///   one drop per record). About 3 ns per record.
/// - The first call of each call site also writes the schema into the meta text; `ringtrace-query.py` and the MCP
///   tool `ringtrace.query` decode the fields by name from it.
/// - At most [`EVENT_MAX_BYTES`](crate::EVENT_MAX_BYTES) bytes (checked at compile time). The id must be `>=`
///   [`id::USER`](crate::id::USER) (`0x1000` and up when the program also uses probejack).
#[macro_export]
macro_rules! event {
    ($id:expr, $name:literal $(, $f:ident : $t:ty = $v:expr)* $(,)?) => {
        if $crate::enabled() {
            const __RT_SIZE: usize = 0 $(+ <$t as $crate::Field>::SIZE)*;
            const _: () = assert!(__RT_SIZE <= $crate::EVENT_MAX_BYTES, "ringtrace::event!: more than 128 bytes of fields");
            static __RT_SCHEMA: $crate::Schema = $crate::Schema::new();
            let __rt_id: u32 = ($id) as u32;
            __RT_SCHEMA.register(__rt_id, concat!($name, "|" $(, stringify!($f), ":", stringify!($t), ",")*));
            let mut __rt_buf = [0u8; $crate::EVENT_MAX_BYTES];
            #[allow(unused_mut, unused_variables)]
            let mut __rt_off = 0usize;
            $(
                let __rt_v: $t = ::core::convert::Into::into($v);
                $crate::Field::put(__rt_v, &mut __rt_buf[__rt_off..]);
                __rt_off += <$t as $crate::Field>::SIZE;
            )*
            let _ = $crate::emit_bytes(__rt_id, &__rt_buf[..__RT_SIZE]);
        }
    };
}

/// `declare_event!(ID, "name", field: type, ...)`: write the schema of an event now (call it once after `init`), so
/// `ringtrace-query.py --describe` lists the event with `events=0` when the probe never fired: silence becomes a
/// visible result instead of a missing line. The fields must match the [`event!`](crate::event) call sites.
#[macro_export]
macro_rules! declare_event {
    ($id:expr, $name:literal $(, $f:ident : $t:ty)* $(,)?) => {
        if $crate::enabled() {
            $(let _ = <$t as $crate::Field>::SIZE;)*
            $crate::Schema::new().register(($id) as u32, concat!($name, "|" $(, stringify!($f), ":", stringify!($t), ",")*));
        }
    };
}

#[cfg(test)]
mod tests {
    use super::normalise;
    #[test]
    fn schema_text_is_canonical() {
        assert_eq!(normalise("w|a:u32,b:ringtrace :: Addr,c:usize,d:f32,"), "w|a:u32,b:addr,c:u64,d:f32");
        assert_eq!(normalise("empty|"), "empty|");
    }
}
