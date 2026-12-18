//! A redundant-state filter for command encoders.
//!
//! Metal keeps every piece of encoder state (pipeline, cull mode, viewport, bound buffer at an index...) until it is set
//! again. A renderer that sets all of it before every draw sends the encoder the same values over and over. This filter
//! remembers what the encoder holds and says whether a new set call changes anything; a call that does not can be
//! skipped without changing what the GPU sees. Draws, dispatches, barriers and `endEncoding` are never filtered.
//!
//! [`Filter`] is plain Rust with no Metal types: ask it, then forward the call if it says so. With the `metal` feature
//! (macOS), [`RenderDedup`](crate::metal::RenderDedup) and [`ComputeDedup`](crate::metal::ComputeDedup) wrap real
//! encoders and do the asking for you.
//!
//! A filter belongs to one encoder: a new encoder starts with default state, so make a new filter (or call
//! [`Filter::reset`]). Buffers are identified by the address you pass (the object pointer), so keep the object alive
//! while it is bound; a buffer freed and a new one allocated at the same address would look unchanged.

use std::cell::Cell;

/// Binding indices tracked per stage (higher ones are always forwarded).
pub const SLOTS: usize = 32;
/// Inline bytes longer than this are always forwarded: comparing them would cost more than it saves.
pub const BYTES_MAX: usize = 256;
/// Stages with their own binding table.
pub const STAGES: usize = 3;

/// Fixed-function state classes.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(usize)]
pub enum Fixed {
    Cull = 0,
    Winding,
    FillMode,
    DepthClip,
    DepthBias,
    DepthStencil,
    StencilRef,
    BlendColor,
    Viewport,
    Scissor,
}
const FIXED: usize = 10;

/// Kinds of call counted by [`Counts`].
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(usize)]
pub enum Kind {
    Pipeline = 0,
    Fixed,
    Buffer,
    Bytes,
}

/// Per kind, `[forwarded, dropped]`.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Counts(pub [[u64; 2]; 4]);

impl Counts {
    pub fn forwarded(&self, k: Kind) -> u64 {
        self.0[k as usize][0]
    }
    pub fn dropped(&self, k: Kind) -> u64 {
        self.0[k as usize][1]
    }
    pub fn add(&mut self, o: &Counts) {
        for k in 0..4 {
            self.0[k][0] += o.0[k][0];
            self.0[k][1] += o.0[k][1];
        }
    }
}

#[derive(Clone, PartialEq)]
enum Bound {
    Unknown,
    Buffer(u64, u64),
    Bytes(Vec<u8>),
}

pub struct Filter {
    pso: Cell<Option<u64>>,
    fixed: [Cell<Option<[u64; 6]>>; FIXED],
    tables: [std::cell::RefCell<Vec<Bound>>; STAGES],
    counts: Cell<Counts>,
}

impl Default for Filter {
    fn default() -> Self {
        Self::new()
    }
}

impl Filter {
    pub fn new() -> Filter {
        Filter {
            pso: Cell::new(None),
            fixed: Default::default(),
            tables: std::array::from_fn(|_| std::cell::RefCell::new(vec![Bound::Unknown; SLOTS])),
            counts: Cell::new(Counts::default()),
        }
    }

    /// Forget everything (a new encoder). Counters are kept.
    pub fn reset(&self) {
        self.pso.set(None);
        for f in &self.fixed {
            f.set(None);
        }
        for t in &self.tables {
            t.borrow_mut().iter_mut().for_each(|b| *b = Bound::Unknown);
        }
    }

    pub fn counts(&self) -> Counts {
        self.counts.get()
    }

    fn note(&self, k: Kind, dropped: bool) -> bool {
        let mut c = self.counts.get();
        c.0[k as usize][dropped as usize] += 1;
        self.counts.set(c);
        dropped
    }

    /// Whether setting pipeline `id` (its object address) is redundant. Records it otherwise.
    pub fn pipeline(&self, id: u64) -> bool {
        let same = self.pso.replace(Some(id)) == Some(id);
        self.note(Kind::Pipeline, same)
    }

    /// Whether setting fixed-function state `which` to `value` is redundant. Pack the state into up to six words
    /// (floats as `to_bits`); the same packing must be used every time.
    pub fn fixed(&self, which: Fixed, value: [u64; 6]) -> bool {
        let same = self.fixed[which as usize].replace(Some(value)) == Some(value);
        self.note(Kind::Fixed, same)
    }

    /// Whether binding `buffer` (object address) at `offset` to `index` of `stage` is redundant. `buffer == 0` unbinds.
    pub fn buffer(&self, stage: usize, index: usize, buffer: u64, offset: u64) -> bool {
        let mut t = self.tables[stage].borrow_mut();
        let Some(s) = t.get_mut(index) else { return self.note(Kind::Buffer, false) };
        if buffer == 0 {
            *s = Bound::Unknown;
            return self.note(Kind::Buffer, false);
        }
        let same = matches!(s, Bound::Buffer(b, o) if *b == buffer && *o == offset);
        if !same {
            *s = Bound::Buffer(buffer, offset);
        }
        self.note(Kind::Buffer, same)
    }

    /// Whether the inline `bytes` are already bound at `index` of `stage`.
    pub fn bytes(&self, stage: usize, index: usize, bytes: &[u8]) -> bool {
        let mut t = self.tables[stage].borrow_mut();
        let Some(s) = t.get_mut(index) else { return self.note(Kind::Bytes, false) };
        if bytes.len() > BYTES_MAX {
            *s = Bound::Unknown;
            return self.note(Kind::Bytes, false);
        }
        if let Bound::Bytes(v) = s {
            if v.as_slice() == bytes {
                return self.note(Kind::Bytes, true);
            }
            v.clear();
            v.extend_from_slice(bytes);
        } else {
            *s = Bound::Bytes(bytes.to_vec());
        }
        self.note(Kind::Bytes, false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_same_pipeline_twice_is_dropped_a_different_one_is_not() {
        let f = Filter::new();
        assert!(!f.pipeline(1));
        assert!(f.pipeline(1));
        assert!(!f.pipeline(2));
        assert!(!f.pipeline(1));
        assert_eq!((f.counts().forwarded(Kind::Pipeline), f.counts().dropped(Kind::Pipeline)), (3, 1));
    }

    #[test]
    fn each_fixed_state_is_tracked_on_its_own() {
        let f = Filter::new();
        assert!(!f.fixed(Fixed::Cull, [1, 0, 0, 0, 0, 0]));
        assert!(!f.fixed(Fixed::Winding, [1, 0, 0, 0, 0, 0]), "same value, other state");
        assert!(f.fixed(Fixed::Cull, [1, 0, 0, 0, 0, 0]));
        assert!(!f.fixed(Fixed::Cull, [2, 0, 0, 0, 0, 0]));
        assert!(!f.fixed(Fixed::Viewport, [0, 0, 100, 100, 0, 1]));
        assert!(!f.fixed(Fixed::Viewport, [0, 0, 100, 50, 0, 1]), "one field changed");
        assert!(f.fixed(Fixed::Viewport, [0, 0, 100, 50, 0, 1]));
    }

    #[test]
    fn buffers_are_tracked_by_stage_index_address_and_offset() {
        let f = Filter::new();
        assert!(!f.buffer(0, 3, 0xA, 0));
        assert!(f.buffer(0, 3, 0xA, 0));
        assert!(!f.buffer(0, 3, 0xA, 16), "offset changed");
        assert!(!f.buffer(1, 3, 0xA, 16), "other stage");
        assert!(!f.buffer(0, 4, 0xA, 16), "other index");
        assert!(!f.buffer(0, 3, 0xB, 16), "other buffer");
        assert!(!f.buffer(0, 3, 0, 0), "unbind is forwarded");
        assert!(!f.buffer(0, 3, 0xB, 16), "and forgets what was there");
        assert!(!f.buffer(0, 99, 0xB, 0), "an index past the table is always forwarded");
        assert!(!f.buffer(0, 99, 0xB, 0));
    }

    #[test]
    fn inline_bytes_compare_by_content_and_long_ones_always_go_through() {
        let f = Filter::new();
        assert!(!f.bytes(2, 0, &[1, 2, 3, 4]));
        assert!(f.bytes(2, 0, &[1, 2, 3, 4]));
        assert!(!f.bytes(2, 0, &[1, 2, 3, 5]));
        assert!(f.bytes(2, 0, &[1, 2, 3, 5]));
        assert!(!f.buffer(2, 0, 7, 0), "a buffer replaces the bytes");
        assert!(!f.bytes(2, 0, &[1, 2, 3, 5]), "and the bytes are no longer remembered");
        let long = vec![9u8; BYTES_MAX + 1];
        assert!(!f.bytes(2, 1, &long));
        assert!(!f.bytes(2, 1, &long));
    }

    #[test]
    fn reset_forgets_state_and_keeps_counters() {
        let f = Filter::new();
        f.pipeline(1);
        f.reset();
        assert!(!f.pipeline(1));
        assert_eq!(f.counts().forwarded(Kind::Pipeline), 2);
    }
}
