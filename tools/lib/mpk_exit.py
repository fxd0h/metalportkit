"""Exit codes shared by every tool (ARCHITECTURE.md 3.4). Rust twin: `mpk-base::exit`."""
OK = 0
NEGATIVE = 1      # the tool worked and the answer is negative (fail, different, contended, lost, stale)
USAGE = 2         # usage or configuration error
INPUT = 3         # missing file, bad magic, unsupported format version
ENVIRONMENT = 4   # missing optional dependency, host unreachable, permission
BUSY = 75         # busy, gave up waiting: retry later
REFUSED = 78      # refused by a gate or policy
TIMEOUT = 124     # the wrapped command hit its time limit
WRAPPER_FAILED = 125


def signal(n):
    """128 + N: the wrapped command died of signal N."""
    return 128 + n
