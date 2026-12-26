#!/usr/bin/env python3
"""crates-tree.py [ROOT]: names the sources of the Rust commands as git does, without git: the tree id of crates/ (the same as
`git rev-parse HEAD:crates` when nothing was edited), then the ids of Cargo.toml and Cargo.lock. install.sh takes prebuilt commands only when a
release recorded the same name. Files that no commit holds (build output, .DS_Store) are left out."""
import hashlib
import os
import stat
import sys

SKIP = {".DS_Store", "__pycache__", "target", "scratch"}


def oid(kind, data):
    return hashlib.sha1(b"%s %d\0" % (kind, len(data)) + data)


def tree(d):
    rows = []
    for n in os.listdir(d):
        p = os.path.join(d, n)
        m = os.lstat(p).st_mode
        if n in SKIP or n.endswith((".pyc", ".rtr.zst")):
            continue
        if stat.S_ISLNK(m):
            rows.append((n, b"120000", oid(b"blob", os.fsencode(os.readlink(p)))))
        elif stat.S_ISDIR(m):
            t = tree(p)
            if t:
                rows.append((n + "/", b"40000", t))
        else:
            with open(p, "rb") as f:
                rows.append((n, b"100755" if m & 0o100 else b"100644", oid(b"blob", f.read())))
    if not rows:
        return None                                               # git has no empty directories
    rows.sort(key=lambda r: os.fsencode(r[0]))
    return oid(b"tree", b"".join(m + b" " + os.fsencode(n.rstrip("/")) + b"\0" + h.digest() for n, m, h in rows))


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
    out = [tree(os.path.join(root, "crates")).hexdigest()]
    for n in ("Cargo.toml", "Cargo.lock"):
        with open(os.path.join(root, n), "rb") as f:
            out.append(oid(b"blob", f.read()).hexdigest()[:12])
    print("-".join(out))


if __name__ == "__main__":
    main()
