#!/usr/bin/env python3
"""PreToolUse hook (Bash): refuse a heavy job while the timing lock is held.
A heavy job matches `heavy_pattern` (regex: builds, tests, big copies, compression). Commands that already go through
`runkit-heavy` are allowed (that wrapper waits for measured runs itself). The lock counts as held when
`timing_check_cmd` (default `labfarm timing status`) exits non-zero, or a live pid is in batch-hold
of runkit's state directory ($MPK_RUNKIT_HOME, else $MPK_HOME/runkit and the older ~/.runkit).
If the check command is missing, the hook allows the command (nothing to read). Config keys: heavy_pattern, timing_check_cmd."""
import os, re, shlex, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import hooklib as h

DEFAULT = r"^(cargo|make|cmake|ninja|xcodebuild|swift|go|npm|pytest|rsync|zstd|xz|tar|cp|ditto)(\s|$)"


def held():
    env = os.environ
    homes = [env["MPK_RUNKIT_HOME"]] if env.get("MPK_RUNKIT_HOME") else [os.path.join(env.get("MPK_HOME") or "~/.metalportkit", "runkit"), "~/.runkit"]
    for d in homes:
        hf = os.path.join(os.path.expanduser(d), "batch-hold")
        try:
            pid = int(open(hf).read().split()[0])
            os.kill(pid, 0)
            return "batch hold %s is held by pid %d" % (hf, pid)
        except (OSError, ValueError, IndexError):
            pass
    chk = h.cfg("timing_check_cmd", "labfarm timing status")
    try:
        p = subprocess.run(shlex.split(chk) if isinstance(chk, str) else chk, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = (p.stdout + p.stderr).strip()
    if p.returncode == 0:
        return None
    # the default tool says "held by pid N" when held; any other failure (no config) means "cannot tell": allow
    if "held" in out or h.cfg("timing_check_cmd") is not None:
        return out or "timing check exited %d" % p.returncode
    return None


def main():
    cmd = h.read_command()
    pat = re.compile(h.cfg("heavy_pattern", DEFAULT))
    for words in h.segments(cmd):
        w = h.effective(words)
        if not w or os.path.basename(w[0]) == "runkit-heavy":
            continue
        if pat.search(" ".join([os.path.basename(w[0])] + w[1:])):
            r = held()
            if r:
                h.block("Refused: a measured run holds the timing lock (%s). Queue the job instead:\n  runkit-heavy -- %s\n"
                        "or wait until the lock is free." % (r, " ".join(shlex.quote(x) for x in w)))
    sys.exit(0)


if __name__ == "__main__":
    main()
