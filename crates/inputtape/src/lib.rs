//! Record and replay input state (gamepads, keyboard, mouse) in a small text format.
//!
//! The crate has no clock and no operating-system code. The host passes a [`Clock`] (its own frame
//! counter and a wall time in microseconds) with every call, so the same tape works in a real-time
//! application, a fixed-step simulator and a test.
//!
//! * [`Recorder`] writes a line only when a state changed.
//! * [`Tape`] is a parsed file; [`Tape::at`] answers "what was the input at this cursor" without any clock.
//! * [`Replayer`] keeps a phase and a start clock and turns a [`Clock`] into a cursor.
//! * [`cut`] and [`trim`] make a shorter tape from a longer one.
//!
//! Phases are named by the host (`"menu"`, `"level-1"`, whatever it needs). A phase starts when the host
//! calls [`Recorder::phase`]; the tape then also counts frames and microseconds since that marker, so
//! a replay can start at the same marker in a later run, even if getting there took a different time.

mod format;
mod replay;
mod tapeops;
mod types;

pub use format::{Line, ParseError};
pub use replay::{Align, Cursor, Replayer, Snapshot, Tape};
pub use tapeops::{cut, info, trim, CutError, CutSpec, Info};
pub use types::{Clock, KeyState, MouseState, PadState, Stamp};

mod recorder;
pub use recorder::{Config, Recorder};
