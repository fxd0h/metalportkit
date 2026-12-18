//! # metalbits
//!
//! Small building blocks for Metal renderers written in Rust. Each piece is independent and has a small API.
//!
//! - [`deps`]: which passes of a frame must wait for which, from the memory ranges and resources each one reads and
//!   writes (hazards, transitively reduced), plus a checker for the waits you actually encoded. Pure Rust.
//! - [`clock`] and [`retire`]: an epoch clock that says when the GPU has finished everything that could read a
//!   resource, and a retire queue that frees resources only after that, children before parents. Pure Rust; with the
//!   `metal` feature, [`metal::track`] ties a command buffer to the clock.
//! - [`encdedup`]: a filter that drops encoder `set*` calls that would not change anything. With the `metal` feature,
//!   [`metal::RenderDedup`] and [`metal::ComputeDedup`] wrap real encoders.
//!
//! Everything except the `metal` module compiles and tests on any platform.

pub mod clock;
pub mod deps;
pub mod encdedup;
pub mod retire;

#[cfg(all(feature = "metal", target_os = "macos"))]
pub mod metal;
