//! Records one texture through framediff-metal (macOS only; elsewhere this example does nothing).
#[cfg(target_os = "macos")]
mod macos;

#[cfg(target_os = "macos")]
fn main() {
    macos::main()
}

#[cfg(not(target_os = "macos"))]
fn main() {
    eprintln!("sample: needs macOS and Metal");
}
