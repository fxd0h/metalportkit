//! Apple Silicon tuning helpers. macOS only for the parts that talk to the system; the profile types, presets
//! and overrides compile everywhere so code that sizes pools from a [`Profile`] can be tested on any machine.
//!
//! * [`profile`]: what this Mac is (clusters, GPU cores, memory), read once; presets and overrides for what-if tests.
//! * [`qos`]: QoS classes for threads, and the real-time (time-constraint) policy.
//! * [`workgroup`]: interval workgroups, so the scheduler knows a set of threads shares a deadline.
//! * [`fanout`]: a small pool that spreads work over the fast cores at a chosen QoS.

#[cfg(target_os = "macos")]
mod sys;
pub mod profile;
pub use profile::{Level, Profile, Source};

#[cfg(target_os = "macos")]
pub mod fanout;
#[cfg(target_os = "macos")]
pub mod qos;
#[cfg(target_os = "macos")]
pub mod workgroup;
