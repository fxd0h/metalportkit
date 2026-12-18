#!/usr/bin/env python3
"""PreToolUse hook (Bash): block commands that delete files and say where to move them instead.
Blocks: rm, rmdir, unlink, shred, srm (also behind sudo, env, xargs, sh -c), `find ... -delete`, `find ... -exec rm`,
`git clean -f`. Config: discard_dir (suggested folder, default ~/discard)."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import hooklib as h

DELETERS = {"rm", "rmdir", "unlink", "shred", "srm"}


def why(words):
    w = h.effective(words)
    if not w:
        return None
    c = os.path.basename(w[0])
    if c in DELETERS:
        return c
    if c == "find" and ("-delete" in w or any(w[i] in ("-exec", "-execdir") and i + 1 < len(w) and os.path.basename(w[i + 1]) in DELETERS
                                              for i in range(len(w)))):
        return "find with delete"
    if c == "git" and "clean" in w and any(x.startswith("-") and "f" in x for x in w[w.index("clean"):]):
        return "git clean -f"
    return None


def main():
    cmd = h.read_command()
    for words in h.segments(cmd):
        r = why(words)
        if r:
            d = h.cfg("discard_dir", "~/discard")
            h.block("Blocked (%s): this setup never deletes. Move the files to a discard folder instead, e.g.\n"
                    "  mkdir -p %s/$(date +%%Y%%m%%d) && mv <paths> %s/$(date +%%Y%%m%%d)/\n"
                    "A human empties the discard folder." % (r, d, d))


if __name__ == "__main__":
    main()
