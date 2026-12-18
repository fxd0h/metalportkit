//! # framediff
//!
//! Record what a renderer produced, per frame and per pass, in an open on-disk format that the `framediff` command
//! line tools compare between runs: render targets (raw pixels with a format), buffer range digests, per-pass GPU
//! times, an optional shader program id and an optional oracle verdict. The format is in `docs/framediff/FORMAT.md`.
//!
//! ```no_run
//! use framediff::{Run, Format};
//! let mut run = Run::create("out/run-a", "my-engine 1.0").unwrap();
//! run.meta("scene", "demo");
//! for n in 0..3 {
//!     let mut frame = run.frame(n).unwrap();
//!     let mut pass = frame.pass("shadow");
//!     pass.gpu_ms(0.42);
//!     pass.target("depth", Format::R32F, 4, 4, 16, &[0u8; 64]).unwrap();
//!     pass.buffer("constants", 0, &[1, 2, 3, 4]);
//!     pass.end();
//!     frame.finish().unwrap();
//! }
//! run.finish().unwrap();
//! ```
//!
//! This crate records. It does not capture a command stream or replay one (that is specific to a graphics API and to
//! the program), and it does not compare (the Python tools do). Its only dependency is `mpk-base` (the digest). With
//! the `probejack` feature it can also be the capture sink of a `probejack` program: see [`probejack_sink`].
//!
//! A C ABI over the same API is in [`ffi`] and `include/framediff.h`.

pub use mpk_base::digest;
pub mod ffi;
pub mod json;
#[cfg(feature = "probejack")]
pub mod probejack_sink;
mod writer;

pub use digest::{digest, Digest, Hasher};
pub use writer::{Format, FrameWriter, PassWriter, Run};
