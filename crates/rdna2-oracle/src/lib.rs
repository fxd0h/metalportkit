//! A reference interpreter of GFX10 (RDNA2) machine code with the hardware's semantics: the
//! oracle a shader translation is checked against.
//!
//! It executes the instruction stream `rdna2_decode` decodes (its
//! decoder and operand fields) as the GPU does: waves of 64 (or
//! the program's 32) lanes, per-lane VGPRs, shared SGPRs, EXEC/VCC/SCC, the MODE register,
//! LDS shared by a group's waves, barriers, and memory through a host-given [`Memory`]. Each
//! opcode family names its source (see [`float`]); where a translator's lowering may read the
//! ISA differently the code says FINDING.
//!
//! Results derived from approximate operations (the transcendental unit) are marked
//! (`approximate` in [`Store`]): a translation may differ there within a tolerance; every
//! other result must match bit for bit.
//!
//! Correctness over speed: one lane at a time, no caching. See README.md for coverage and limitations.

pub mod bc;
mod bc_tables;
#[cfg(test)]
mod bc_tests;
pub mod compare;
pub mod exec;
pub mod float;
pub mod group;
pub mod image;
pub mod interval;
pub mod mem;
pub mod memory;
mod settings;
pub mod valu;
pub mod wave;

pub use exec::{CODE_BASE, Program, Stop};
/// The text an unsupported stop starts with when the shader reads a descriptor the extractor left
/// empty: an input gap, not a feature of the shader the oracle lacks.
pub const NULL_DESCRIPTOR: &str = "null descriptor";
/// The verdict word of an `Unsupported` stop: HARNESS (the oracle's inputs are
/// incomplete) for a null descriptor, UNSUPPORTED (an instruction or format it cannot run) otherwise.
pub fn unsupported_verdict(what: &str) -> &'static str {
    if what.starts_with(NULL_DESCRIPTOR) { "HARNESS" } else { "UNSUPPORTED" }
}
pub use float::{Mode, set_bias, take_near, take_near_dw};
pub use group::{Dispatch, Limits, Outcome, Ran, Schedule, first_difference, races, run};
pub use image::{Images, set_f16_unrounded, LinearImages, NoImages, Tsharp};
pub use memory::{FlatMemory, Memory, Store, StoreKind, StoreLog};

/// The flat address space's LDS and scratch apertures (`src_shared_base` and
/// `src_private_base` read their high dwords). The values are the hardware's choice; these
/// are fixed and outside any memory a test maps.
pub const APERTURE_SHARED: u64 = 0x0001_0000_0000_0000 - 0x2_0000_0000;
pub const APERTURE_PRIVATE: u64 = 0x0001_0000_0000_0000 - 0x1_0000_0000;

#[cfg(test)]
mod tests;
