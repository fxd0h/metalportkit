#!/usr/bin/env python3
"""runkit-remote-guard: refuse to let a cleanup script delete on a network or remote mount.

  runkit-remote-guard [--allow-remote] PATH...        exit 0 when every PATH resolves onto a local filesystem; exit 77 and name
                                                      the offender (path, resolved path, mount point, fstype, source) otherwise
  runkit-remote-guard [--allow-remote] -- COMMAND...  same check on every existing path-looking argument of COMMAND (an argument
                                                      that exists on disk), then run COMMAND; use it as a prefix: `runkit-remote-guard -- rm -r DIR`
  runkit-remote-guard --selftest

PATH is resolved with realpath (symlinks followed: a local symlink onto an SMB share is remote) and matched to the longest
mount point of the mount table. Remote = fstype smbfs, nfs, afpfs, webdav, cifs, nfs4, sshfs/fuse.sshfs, 9p, ceph, glusterfs,
any fuse.* or macfuse, or a source of the form `//host/share`, `host:/path`, `user@host:`. A path that does not exist is checked through its
nearest existing parent. A local folder that HOLDS a remote mount is refused too: a recursive delete walks into it. In a COMMAND the value after
`=` (--target-directory=PATH) and the words of an argument with spaces (sh -c 'rm -r PATH') are looked at as well. On macOS the case of letters
and the /System/Volumes/Data prefix make no difference. Not seen: a path that the command itself puts together (a variable, a wildcard).
Unknown mount table => exit 78 (refuses rather than guesses). Mount table: `mount` (macOS/BSD: `src on dir (fstype, opts)`) or
/proc/mounts; override with MPK_RUNKIT_MOUNTS_FILE (same formats, used by the self test).
--allow-remote is the only bypass and is logged to stderr. Put the check first in every cleanup script."""
import os, re, shlex, subprocess, sys

REMOTE = {"smbfs", "nfs", "afpfs", "webdav", "cifs", "nfs4", "sshfs", "fuse.sshfs", "9p", "ceph", "glusterfs", "macfuse", "osxfuse", "davfs", "ftp"}


def mounts():
    f = os.environ.get("MPK_RUNKIT_MOUNTS_FILE")
    if f:
        text = open(f).read()
    elif os.path.exists("/proc/mounts"):
        text = open("/proc/mounts").read()
    else:
        text = subprocess.run(["/sbin/mount"], capture_output=True, text=True).stdout
    out = []
    for ln in text.splitlines():
        m = re.match(r"^(.*?) on (.*?) \((\w[\w.]*)[,)]", ln)           # macOS / BSD
        if m:
            out.append((m.group(2), m.group(3), m.group(1)))
            continue
        p = ln.split()                                                  # /proc/mounts: src dir fstype opts
        if len(p) >= 3 and p[1].startswith("/"):
            out.append((p[1].replace("\\040", " "), p[2], p[0]))
    return out


def nearest_existing(p):
    p = os.path.abspath(p)
    while not os.path.lexists(p) and p != "/":
        p = os.path.dirname(p)
    return p


def key(p):
    """A path as the file system compares it."""
    if sys.platform != "darwin":
        return p
    p = p.casefold()
    return p[len("/system/volumes/data"):] or "/" if (p + "/").startswith("/system/volumes/data/") else p


def is_remote(fs, src):
    return fs in REMOTE or fs.startswith("fuse.") or bool(re.match(r"^(//|[^/\s:]+:)", src))


def classify(path, table=None):
    """-> (resolved, mountpoint, fstype, source, is_remote). A local folder with a remote mount below it: that mount."""
    table = table if table is not None else mounts()
    if not table:
        raise SystemExit(78)
    real = os.path.realpath(nearest_existing(path))
    best = None
    here = key(real).rstrip("/") + "/"
    for mp, fs, src in table:
        if here.startswith(key(mp).rstrip("/") + "/"):
            if best is None or len(mp) > len(best[0]):
                best = (mp, fs, src)
    mp, fs, src = best if best else ("/", "?", "?")
    if not is_remote(fs, src):
        below = [m for m in table if (key(m[0]).rstrip("/") + "/").startswith(here) and is_remote(m[1], m[2])]
        if below:
            return (real,) + below[0] + (True,)
    return real, mp, fs, src, is_remote(fs, src)


def paths_in(args):
    """Whatever in the arguments of a command names something that exists."""
    out = []
    for a in args:
        words = [a]
        if re.search(r"\s", a):
            try:
                words += shlex.split(a.replace(";", " ").replace("&", " ").replace("|", " "))
            except ValueError:
                words += a.split()
        for w in words:
            out += [x for x in [w] + ([w.split("=", 1)[1]] if "=" in w else []) if x and os.path.lexists(os.path.expanduser(x))]
    return [os.path.expanduser(x) for x in dict.fromkeys(out)]


def check(paths, allow):
    bad = 0
    for p in paths:
        real, mp, fs, src, remote = classify(p)
        if remote:
            if allow:
                sys.stderr.write("runkit-remote-guard: --allow-remote: %s is on %s mount %s (%s)\n" % (real, fs, mp, src))
            else:
                sys.stderr.write("runkit-remote-guard: REFUSED %s -> %s is on a remote mount: %s on %s (%s); pass --allow-remote to override\n" % (p, real, src, mp, fs))
                bad += 1
    return 77 if bad else 0


def selftest():
    import tempfile
    t = tempfile.mkdtemp(prefix="remoteguard-selftest-", dir=os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "scratch"))
    t = os.path.realpath(t)
    smb = os.path.join(t, "share"); loc = os.path.join(t, "local")
    os.makedirs(smb); os.makedirs(loc)
    open(os.path.join(smb, "f"), "w").close()
    tab = os.path.join(t, "mounts")
    open(tab, "w").write("/dev/disk3s1 on / (apfs, local)\n//u@host/vol on %s (smbfs, nodev, nosuid)\nhost:/export on %s/nfs (nfs, nodev)\n" % (smb, t))
    os.environ["MPK_RUNKIT_MOUNTS_FILE"] = tab
    assert check([loc], False) == 0
    assert check([os.path.join(smb, "f")], False) == 77
    assert check([os.path.join(smb, "no", "such")], False) == 77          # nearest existing parent
    os.symlink(smb, os.path.join(loc, "link"))
    assert check([os.path.join(loc, "link", "f")], False) == 77            # symlink onto a share
    assert check([os.path.join(smb, "f")], True) == 0
    assert check([loc, os.path.join(smb, "f")], False) == 77               # one bad path refuses the batch
    os.makedirs(os.path.join(t, "nfs"))
    assert classify(os.path.join(t, "nfs"))[4]
    open(tab, "w").write("")
    try:
        classify(loc); assert False
    except SystemExit as e:
        assert e.code == 78
    open(tab, "w").write("/dev/disk3s1 on / (apfs, local)\n//u@host/vol on %s (smbfs)\n" % smb)
    marker = os.path.join(loc, "ran")
    assert main(["--", "touch", marker]) == 0 and os.path.exists(marker)   # wrapper runs the command when clean
    assert main(["--", "touch", os.path.join(smb, "f"), os.path.join(loc, "x")]) == 77 and not os.path.exists(os.path.join(loc, "x"))
    print("selftest ok")


def main(argv):
    i = argv.index("--") if "--" in argv else len(argv)
    argv, cmd = argv[:i], argv[i + 1:] if i < len(argv) else None         # the words after `--` belong to the command
    if "--selftest" in argv:
        selftest()
        return 0
    if (not argv and cmd is None) or "-h" in argv or "--help" in argv:
        print(__doc__)
        return 0
    allow = "--allow-remote" in argv
    argv = [a for a in argv if a != "--allow-remote"]
    if cmd is not None:
        if not cmd:
            return 2
        rc = check(paths_in(cmd[1:]) + argv, allow)
        if rc:
            return rc
        return subprocess.call(cmd)
    return check(argv, allow)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
