//! The shared base of metalportkit (layer L0, std only). Four small modules, each with a second user already:
//! [`digest`] (the 128-bit content digest), [`env`] (prefixed settings lookup and env files), [`filehdr`] (magic and
//! version of binary and text formats) and [`exit`] (the exit codes of ARCHITECTURE.md 3.4).

pub mod digest;
pub mod env;
pub mod exit;
pub mod filehdr;
