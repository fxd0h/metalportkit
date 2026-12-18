//! Magic and version of on-disk formats (ARCHITECTURE.md 3.5).
//!
//! Binary: 4 ASCII magic bytes then a `u32` version, little endian (8 bytes). Text and TSV: first line
//! `# <comp>.<kind> <N>`. Readers refuse an unknown major version (the tools exit with `exit::INPUT`).

use std::fmt;
use std::io::{self, Read, Write};

/// Size of the binary header in bytes.
pub const BINARY_LEN: usize = 8;

#[derive(Debug)]
pub enum HeaderError {
    Io(io::Error),
    /// The magic bytes differ (found, expected).
    BadMagic([u8; 4], [u8; 4]),
    /// The file's version is newer than the reader supports (found, supported).
    Unsupported(u32, u32),
    /// A text header line is missing or malformed.
    BadText(String),
}

impl fmt::Display for HeaderError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            HeaderError::Io(e) => write!(f, "{e}"),
            HeaderError::BadMagic(a, b) => write!(f, "bad magic {:?}, expected {:?}", String::from_utf8_lossy(a), String::from_utf8_lossy(b)),
            HeaderError::Unsupported(a, b) => write!(f, "format version {a} is newer than the supported {b}"),
            HeaderError::BadText(s) => write!(f, "bad header line {s:?}"),
        }
    }
}

impl std::error::Error for HeaderError {}

impl From<io::Error> for HeaderError {
    fn from(e: io::Error) -> Self {
        HeaderError::Io(e)
    }
}

pub fn encode(magic: [u8; 4], version: u32) -> [u8; BINARY_LEN] {
    let mut b = [0u8; BINARY_LEN];
    b[..4].copy_from_slice(&magic);
    b[4..].copy_from_slice(&version.to_le_bytes());
    b
}

pub fn write_header<W: Write>(w: &mut W, magic: [u8; 4], version: u32) -> io::Result<()> {
    w.write_all(&encode(magic, version))
}

/// Read and check a binary header; returns the file's version, which must be `<= supported`.
pub fn read_header<R: Read>(r: &mut R, magic: [u8; 4], supported: u32) -> Result<u32, HeaderError> {
    let mut b = [0u8; BINARY_LEN];
    r.read_exact(&mut b)?;
    check(&b, magic, supported)
}

/// Check a header already in memory.
pub fn check(bytes: &[u8], magic: [u8; 4], supported: u32) -> Result<u32, HeaderError> {
    if bytes.len() < BINARY_LEN {
        return Err(HeaderError::Io(io::ErrorKind::UnexpectedEof.into()));
    }
    let found: [u8; 4] = bytes[..4].try_into().unwrap();
    if found != magic {
        return Err(HeaderError::BadMagic(found, magic));
    }
    let v = u32::from_le_bytes(bytes[4..8].try_into().unwrap());
    if v > supported {
        return Err(HeaderError::Unsupported(v, supported));
    }
    Ok(v)
}

/// The first line of a text or TSV format, `# <comp>.<kind> <N>` (with the newline).
pub fn text_header(format: &str, version: u32) -> String {
    format!("# {format} {version}\n")
}

/// Parse a first line; returns the version when it names `format` and the version is `<= supported`.
pub fn check_text(line: &str, format: &str, supported: u32) -> Result<u32, HeaderError> {
    let bad = || HeaderError::BadText(line.trim_end().to_string());
    let rest = line.trim_end().strip_prefix("# ").ok_or_else(bad)?;
    let (name, ver) = rest.rsplit_once(' ').ok_or_else(bad)?;
    if name != format {
        return Err(bad());
    }
    let v: u32 = ver.parse().map_err(|_| bad())?;
    if v > supported {
        return Err(HeaderError::Unsupported(v, supported));
    }
    Ok(v)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn binary_round_trip() {
        let mut v = Vec::new();
        write_header(&mut v, *b"PJKD", 3).unwrap();
        assert_eq!(v, [b'P', b'J', b'K', b'D', 3, 0, 0, 0]);
        assert_eq!(read_header(&mut &v[..], *b"PJKD", 3).unwrap(), 3);
        assert!(matches!(read_header(&mut &v[..], *b"PJKD", 2), Err(HeaderError::Unsupported(3, 2))));
        assert!(matches!(read_header(&mut &v[..], *b"RTBK", 3), Err(HeaderError::BadMagic(..))));
        assert!(read_header(&mut &v[..5], *b"PJKD", 3).is_err());
    }

    #[test]
    fn text_round_trip() {
        let h = text_header("runkit.pending", 1);
        assert_eq!(h, "# runkit.pending 1\n");
        assert_eq!(check_text(&h, "runkit.pending", 1).unwrap(), 1);
        assert!(check_text(&h, "runkit.other", 1).is_err());
        assert!(check_text("# runkit.pending 2\n", "runkit.pending", 1).is_err());
        assert!(check_text("no header", "runkit.pending", 1).is_err());
    }
}
