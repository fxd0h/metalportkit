#!/usr/bin/env python3
"""PreToolUse hook (Bash): refuse a loop that waits for something by looking for its name.
A `while`, `until` or `for` loop with `sleep` whose test looks at processes (pgrep, pidof, killall -0, ps with grep) finds its own command line,
or, when the name is written a little differently, nothing: then the next step starts beside the one it was to wait for. Refused, with the
way that knows the job: its id in the queue. Text in a here-document is not looked at. Config key: allow_waiting_loops (true turns it off)."""
import os, re, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import hooklib as h

LOOP = re.compile(r"\b(?:while|until|for)\b(.*?)\bdone\b", re.S)
LOOK = re.compile(r"\b(?:pgrep|pidof)\b|\bkillall\s+-0\b|\bps\s[^|;]*\|\s*(?:\w*grep|awk)\b")


def main():
    if str(h.cfg("allow_waiting_loops", False)).lower() in ("1", "true"):
        return
    text = "\n".join(h._lines(h.read_command()))
    for m in LOOP.finditer(text):
        if re.search(r"\bsleep\b", m.group(0)) and LOOK.search(m.group(0)):
            h.block("Refused: a loop that waits by looking for a process name. A name that does not match ends the wait at once, and two steps run at the same time. Instead:\n"
                    "  runkit start --after-ok JOBID -- NEXT STEP      the queue starts it when that job has ended well\n"
                    "  runkit wait --job JOBID | --pid N | --done FILE   to wait here")


if __name__ == "__main__":
    main()
