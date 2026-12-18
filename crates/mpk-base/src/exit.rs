//! Exit codes shared by every tool (ARCHITECTURE.md 3.4). Python twin: `tools/lib/mpk_exit.py`.

/// Success; positive verdict (pass, same, clean).
pub const OK: i32 = 0;
/// The tool worked and the answer is negative (fail, different, contended, lost, stale).
pub const NEGATIVE: i32 = 1;
/// Usage or configuration error.
pub const USAGE: i32 = 2;
/// Input error: missing file, bad magic, unsupported format version.
pub const INPUT: i32 = 3;
/// Environment error: missing optional dependency, host unreachable, permission.
pub const ENVIRONMENT: i32 = 4;
/// Busy, gave up waiting: retry later.
pub const BUSY: i32 = 75;
/// Refused by a gate or policy.
pub const REFUSED: i32 = 78;
/// The wrapped command hit its time limit.
pub const TIMEOUT: i32 = 124;
/// The wrapper itself failed.
pub const WRAPPER_FAILED: i32 = 125;
/// `128 + N`: the wrapped command died of signal `N`.
pub const fn signal(n: i32) -> i32 {
    128 + n
}

#[cfg(test)]
mod tests {
    #[test]
    fn signal_codes() {
        assert_eq!(super::signal(9), 137);
    }
}
