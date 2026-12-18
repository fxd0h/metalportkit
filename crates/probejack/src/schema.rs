//! Decode the records this layer writes. A reader (framediff, a converter, a test) takes `(id, a, b)` from a
//! ringtrace record and gets a [`Rec`]. Names arrive as ringtrace `STR` records: see [`NameAsm`].

use crate::id;

/// One decoded record. Indexes refer to the name tables of the matching kind (`kind::PASS`, `kind::TARGET`, ...).
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Rec {
    FrameBegin { frame: u64 },
    FrameEnd { frame: u64 },
    PassBegin { pass: u32, frame: u64 },
    PassEnd { pass: u32, frame: u64 },
    GpuTime { pass: u32, ns: u64 },
    Digest { target: u32, frame: u32, digest: u64 },
    Counter { index: u32, value: u64 },
    /// Application event: `id >= id::USER_MIN`.
    User { id: u32, a: u64, b: u64 },
}

/// `None` for ids that are not ours (name records, ringtrace internals, unknown ids).
pub fn decode_record(rid: u32, a: u64, b: u64) -> Option<Rec> {
    Some(match rid {
        id::FRAME_BEGIN => Rec::FrameBegin { frame: a },
        id::FRAME_END => Rec::FrameEnd { frame: a },
        id::PASS_BEGIN => Rec::PassBegin { pass: a as u32, frame: b },
        id::PASS_END => Rec::PassEnd { pass: a as u32, frame: b },
        id::GPU_TIME => Rec::GpuTime { pass: a as u32, ns: b },
        id::DIGEST => Rec::Digest { target: a as u32, frame: (a >> 32) as u32, digest: b },
        id::COUNTER => Rec::Counter { index: a as u32, value: b },
        x if x >= id::USER_MIN => Rec::User { id: x, a, b },
        _ => return None,
    })
}

/// Reassembles names from ringtrace `STR` records (`a = kind<<56 | index<<32 | chunk<<8 | chunks`, `b` = 8 bytes).
/// Feed every `STR` record in order; completed names come out of [`NameAsm::push`].
#[derive(Default)]
pub struct NameAsm {
    part: std::collections::HashMap<(u8, u32), Vec<u8>>,
}

impl NameAsm {
    /// Returns `(kind, index, text)` when the last chunk of a name arrives.
    pub fn push(&mut self, a: u64, b: u64) -> Option<(u8, u32, String)> {
        let kind = (a >> 56) as u8;
        let index = ((a >> 32) & 0xFF_FFFF) as u32;
        let chunk = ((a >> 8) & 0xFF_FFFF) as usize;
        let chunks = (a & 0xFF) as usize;
        let buf = self.part.entry((kind, index)).or_default();
        if chunk == 0 {
            buf.clear();
        }
        buf.extend_from_slice(&b.to_le_bytes());
        if chunk + 1 == chunks {
            let mut v = self.part.remove(&(kind, index)).unwrap_or_default();
            while v.last() == Some(&0) {
                v.pop();
            }
            return Some((kind, index, String::from_utf8_lossy(&v).into_owned()));
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn decode_all_kinds() {
        assert_eq!(decode_record(id::PASS_BEGIN, 3, 9), Some(Rec::PassBegin { pass: 3, frame: 9 }));
        assert_eq!(decode_record(id::DIGEST, (7u64 << 32) | 2, 55), Some(Rec::Digest { target: 2, frame: 7, digest: 55 }));
        assert_eq!(decode_record(0x1234, 1, 2), Some(Rec::User { id: 0x1234, a: 1, b: 2 }));
        assert_eq!(decode_record(ringtrace::id::STR, 0, 0), None);
    }
}
