#!/usr/bin/env python3
"""PreToolUse hook (Bash): refuse `find` over a whole disk or a whole home: `/`, `~`, `/Users`, `/Users/NAME`, `/home`, `/Volumes`.
Such a search runs for minutes, loads every disk under whatever else runs, and can hang on a volume that does not answer. `-maxdepth 2` or less passes,
as does any folder below those. `cd` in the same command counts (`cd ~ && find .`). Text in a here-document is not looked at.
Config keys: refuse_wide_search (for dispatch.py), search_roots (list of folders the refusal names), allow_wide_search (true turns it off)."""
import os, re, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import hooklib as h

WIDE = re.compile(r"^(/|/Users|/home|/Volumes|/System/Volumes(/Data)?|/(System/Volumes/Data/)?(Users|home)/[^/]+|/root)$")


def where(path, cwd):
    """The folder a word of the command means."""
    home = os.path.expanduser("~")
    path = re.sub(r"^(~(?=/|$)|\$HOME\b|\$\{HOME\})", lambda m: home, path)
    path = re.sub(r"(/\*)+/?$", "/", path)                  # `find /Users/NAME/*` names everything in it
    p = os.path.normpath(os.path.join(cwd, path))
    return "/" + p.lstrip("/")


def searches(command, cwd, depth=0):
    """The wide folders that a `find` of this command line walks."""
    for words in h.segments(command):
        w = h.effective(words)
        if w and os.path.basename(w[0]) in ("timeout", "gtimeout"):
            w = h.effective(w[next((i for i, x in enumerate(w[1:], 1) if re.match(r"^\d+(\.\d+)?[smhd]?$", x)), 0) + 1:])
        if depth < 3:
            for x in w:
                for inner in re.findall(r"(?:\$\(|`)([^()`]*)", x):
                    yield from searches(inner, cwd, depth + 1)
        if not w:
            continue
        name = os.path.basename(w[0])
        if name == "cd":
            cwd = where(w[1] if len(w) > 1 else "~", cwd)
            continue
        if name not in ("find", "gfind"):
            continue
        rest = w[1:]
        while rest and re.match(r"^-[HLPEXdsx]+$", rest[0]):
            rest = rest[1:]
        paths = []
        while rest and not rest[0].startswith("-") and rest[0] not in ("(", "!", ")") and not re.match(r"^\d*>", rest[0]):
            paths.append(rest[0])
            rest = rest[1:]
        if any(x == "-maxdepth" and i + 1 < len(rest) and rest[i + 1] in ("0", "1", "2") for i, x in enumerate(rest)):
            continue
        for x in paths or ["."]:
            if WIDE.match(where(x, cwd)) or where(x, cwd) == where("~", cwd):       # a home need not lie below /Users or /home
                yield where(x, cwd)


def main():
    if str(h.cfg("allow_wide_search", False)).lower() in ("1", "true"):
        return
    got = sorted(set(searches(h.read_command(), os.getcwd())))
    if not got:
        return
    roots = h.cfg("search_roots") or []
    roots = roots.split(os.pathsep) if isinstance(roots, str) else roots
    h.block("Refused: `find` over %s walks a whole disk or home: minutes of load on every disk, and it can hang on a volume that does not answer. Instead:\n"
            "  find %s -name NAME          the folders the thing can be in\n"
            "  find_fact / revfacts find   what was already found and where it lies\n"
            "  -maxdepth 2                 when only the top levels are wanted" % (", ".join(got), " ".join(map(str, roots)) or "FOLDER..."))


if __name__ == "__main__":
    main()
