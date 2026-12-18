//! Game input on macOS, in three parts that can be used apart.
//!
//! * [`family`]: which kind of controller is this (from the two strings Apple reports), what each button is called on it,
//!   and the glyph to draw for it ([`glyph`]).
//! * [`virtual_pad`]: keyboard and mouse as a virtual gamepad. Pure and deterministic: the host feeds events and a time step,
//!   `State::step` returns the pad. Remapping and a small text settings file ([`virtual_pad::Config::to_text`]).
//! * [`gc`] (feature `gamecontroller`, macOS only): a wrapper over Apple's GameController framework that lists controllers,
//!   tells which one was used last and reads its state.

pub mod family;
pub mod glyph;
pub mod virtual_pad;

#[cfg(all(target_os = "macos", feature = "gamecontroller"))]
pub mod gc;

pub use family::{classify, Family};
pub use virtual_pad::{Config, Input, Pad, State, Target};
