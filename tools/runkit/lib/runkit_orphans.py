"""runkit orphans: waiting loops that nothing will ever end.

  runkit orphans [--older-than MINUTES] [--json]
A shell asleep (a `sleep` under it) in a loop on a file, older than MINUTES (default 30), whose file has not changed for that long
or is not there: pid, age, file, the first words of the command. It names them and never ends anything. A loop whose file cannot
be told (a variable, no file in its text) is listed as `not checked`.
Exit 0 none, 1 some, 2 none found but some loop could not be checked, or the processes could not be read."""
import json
import os
import re
import subprocess
import sys
import time

SHELLS = ("sh", "bash", "zsh", "dash", "ksh")
LOOP = re.compile(r"(^|[;&|({\n]|\s)(while|until|for)\s")
SYSTEM = ("/bin/", "/sbin/", "/usr/", "/dev/", "/System/", "/opt/")
TEST_FLAGS = ("-f", "-e", "-s", "-d", "-r")


def age_s(etime):
    """ps etime: [[dd-]hh:]mm:ss"""
    days, _, rest = etime.rpartition("-")
    s = 0
    for x in rest.split(":"):
        s = s * 60 + int(x)
    return s + int(days or 0) * 86400


def processes():
    out = subprocess.run(["ps", "axww", "-o", "pid=,ppid=,etime=,command="], capture_output=True, text=True, errors="replace", check=True).stdout
    got = []
    for ln in out.splitlines():
        w = ln.split(None, 3)
        if len(w) == 4:
            got.append((int(w[0]), int(w[1]), age_s(w[2]), w[3]))
    if not got:
        raise OSError("ps listed no process")
    return got


def cwd_of(pid):
    try:
        return os.readlink("/proc/%d/cwd" % pid)          # Linux; macOS has no /proc
    except OSError:
        pass
    try:
        out = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return next((ln[1:] for ln in out.splitlines() if ln.startswith("n")), None)


def loop_text(command, cwd):
    """(the text of the loop, the script it was read from or None); (None, None) = this shell runs no loop we can see."""
    w = command.split()
    if not w or os.path.basename(w[0]).lstrip("-") not in SHELLS:
        return None, None
    i = 1
    while i < len(w) and w[i].startswith("-"):
        if re.match(r"^-[a-z]*c$", w[i]):
            return command.split(None, i + 1)[-1], None
        i += 1
    if i >= len(w):
        return None, None
    path = os.path.join(cwd or "/nowhere", w[i])
    try:
        with open(path, errors="replace") as f:
            return f.read(65536) + "\n" + " ".join(w[i + 1:]), path
    except OSError:
        return None, None


def files_of(text, cwd, script):
    """The files the loop looks at: words of its text that are files now, and what it tests for even when it is not there."""
    words = [x for x in re.split(r"[\s;|&()<>'\"`{}\[\]=]+", text) if x]
    out = []
    for i, x in enumerate(words):
        if "$" in x or "*" in x or x.startswith("-"):
            continue
        tested = i > 0 and words[i - 1] in TEST_FLAGS
        if not tested and "/" not in x and "." not in x:
            continue
        p = x if os.path.isabs(x) else os.path.join(cwd, x) if cwd else None
        if p is None or p.startswith(SYSTEM) or p == script:
            continue
        if (os.path.isfile(p) or (tested and not os.path.exists(p))) and p not in out:
            out.append(p)
    return out


def look(older_s, procs=None, now=None):
    """(orphans, not checked)."""
    procs = processes() if procs is None else procs
    now = time.time() if now is None else now
    asleep = {ppid for _, ppid, _, c in procs if os.path.basename(c.split()[0]) == "sleep"}
    found, unknown = [], []
    for pid, _, age, command in procs:
        if pid not in asleep or age < older_s or pid == os.getpid():
            continue
        first = command.split()
        if not first or os.path.basename(first[0]).lstrip("-") not in SHELLS:
            continue
        cwd = cwd_of(pid)
        text, script = loop_text(command, cwd)
        if text is None or not LOOP.search(text) or "sleep" not in text:
            continue
        row = {"pid": pid, "age_s": age, "command": " ".join(command.split()[:12])[:160]}
        files = files_of(text, cwd, script)
        if not files:
            unknown.append(row)
            continue
        still = []
        for p in files:
            try:
                still.append((now - os.path.getmtime(p), p))
            except FileNotFoundError:
                still.append((None, p))
            except OSError:
                still.append((0, p))
        if all(s is None or s >= older_s for s, _ in still):
            s, p = min(still, key=lambda x: float("inf") if x[0] is None else x[0])
            found.append(dict(row, file=p, unchanged_s=None if s is None else int(s)))
    return found, unknown


def main(a):
    minutes, as_json = 30.0, "--json" in a
    a = [x for x in a if x != "--json"]
    if a in (["-h"], ["--help"]):
        print(__doc__)
        return 0
    try:
        if a:
            if len(a) != 2 or a[0] != "--older-than":
                raise ValueError
            minutes = float(a[1])
    except ValueError:
        sys.stderr.write(__doc__ + "\n")
        return 2
    try:
        found, unknown = look(minutes * 60)
    except (OSError, ValueError, subprocess.SubprocessError) as x:
        sys.stderr.write("runkit orphans: the processes cannot be read: %s\n" % x)
        return 2
    if as_json:
        print(json.dumps({"format": "runkit.orphans", "version": 1, "orphans": found, "not_checked": unknown}))
    else:
        for r in found:
            print("ORPHAN pid=%d age=%dm file=%s %s: %s" % (r["pid"], r["age_s"] // 60, r["file"],
                  "not there" if r["unchanged_s"] is None else "unchanged %dm" % (r["unchanged_s"] // 60), r["command"]))
        for r in unknown:
            print("NOT CHECKED pid=%d age=%dm its file cannot be told: %s" % (r["pid"], r["age_s"] // 60, r["command"]))
        print("ORPHANS %d, not checked %d (waiting loops older than %g min; nothing was ended)" % (len(found), len(unknown), minutes))
    return 1 if found else 2 if unknown else 0
