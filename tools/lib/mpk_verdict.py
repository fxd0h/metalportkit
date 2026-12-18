"""The one PASS / FAIL / VOID verdict of every judging tool (ARCHITECTURE.md 3.4). Stdlib only, Python >= 3.9.

PASS  the tool worked and the answer is positive                       exit 0
FAIL  the tool worked and the answer is negative                       exit 1
VOID  the run proves nothing: n below the minimum, n = 0, a missing    exit 3
      input, a contended or otherwise invalid measurement
A VOID is never a PASS: a caller that wants "not failed" must still treat VOID as "not proven".
Summary line: `<TOOL> verdict=PASS|FAIL|VOID n=N key=value ...` (n is always printed).

Selftests: `skip(name, why)` counts as a failure when MPK_TEST_REQUIRE=1 (CI), else prints `skip`.
"""
import os
import sys

PASS, FAIL, VOID = "PASS", "FAIL", "VOID"
EXIT = {PASS: 0, FAIL: 1, VOID: 3}


def worst(words):
    """VOID beats FAIL beats PASS; no words at all is VOID (nothing was judged)."""
    words = list(words)
    if not words or VOID in words:
        return VOID
    return FAIL if FAIL in words else PASS


def need(n, minimum):
    """VOID when n < max(1, minimum), else None (go on judging)."""
    return VOID if n < max(1, minimum) else None


def line(tool, word, n, **kv):
    if word not in EXIT:
        raise ValueError("verdict must be PASS, FAIL or VOID, not %r" % word)
    extra = "".join(" %s=%s" % (k, str(v).replace(" ", "_")) for k, v in kv.items())
    return "%s verdict=%s n=%d%s" % (tool.upper(), word, n, extra)


def finish(tool, word, n, **kv):
    """Print the summary line on stdout and return the exit code."""
    print(line(tool, word, n, **kv))
    return EXIT[word]


def required():
    return os.environ.get("MPK_TEST_REQUIRE", "") not in ("", "0")


def skip(name, why, out=sys.stdout):
    """A test that could not run. Under MPK_TEST_REQUIRE=1 it is a failure (returns False)."""
    if required():
        out.write("FAIL %s: skipped (%s) and MPK_TEST_REQUIRE=1\n" % (name, why))
        return False
    out.write("skip %s: %s\n" % (name, why))
    return True
