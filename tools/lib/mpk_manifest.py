"""Artefact manifests: what a build produced, with digests, so a copy is proven before anything launches it.

Format `labfarm.manifest` version 1 (JSON): {"format", "version", "build", "host", "job", "created", "root",
"files": [{"path": relative path, "size": bytes, "sha256": hex}], "verified": null | {"host", "time", "root"}}.
`make` hashes files under a root; `verify` re-hashes them under another root and lists every difference (missing,
size, digest, extra manifest problems). Stdlib only.
"""
import hashlib, json, os, socket, time

FORMAT = "labfarm.manifest"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def make(root, rels, build, job="", host=None):
    files = []
    for rel in rels:
        p = os.path.join(root, rel)
        if os.path.isdir(p):
            for d, _, names in os.walk(p):
                for n in sorted(names):
                    full = os.path.join(d, n)
                    files.append(os.path.relpath(full, root))
        else:
            files.append(rel)
    out = []
    for rel in sorted(set(files)):
        p = os.path.join(root, rel)
        out.append({"path": rel, "size": os.path.getsize(p), "sha256": sha256(p)})
    if not out:
        raise ValueError("no files: a manifest of nothing proves nothing")
    return {"format": FORMAT, "version": 1, "build": build, "host": host or socket.gethostname(), "job": job,
            "created": int(time.time()), "root": os.path.abspath(root), "files": out, "verified": None}


def from_lines(text, build, job, host, root):
    """Manifest from `sha256 size path` lines (what a remote shell prints)."""
    out = []
    for l in text.splitlines():
        p = l.split(None, 2)
        if len(p) != 3:
            continue
        out.append({"path": p[2], "size": int(p[1]), "sha256": p[0].lower()})
    if not out:
        raise ValueError("no files listed by the build host")
    return {"format": FORMAT, "version": 1, "build": build, "host": host, "job": job, "created": int(time.time()),
            "root": root, "files": sorted(out, key=lambda x: x["path"]), "verified": None}


def load(path):
    with open(path) as f:
        m = json.load(f)
    if m.get("format") != FORMAT or m.get("version") != 1:
        raise ValueError("%s is not a %s version 1 file" % (path, FORMAT))
    if not m.get("files"):
        raise ValueError("%s lists no files" % path)
    return m


def save(path, m):
    tmp = path + ".new.%d" % os.getpid()
    with open(tmp, "w") as f:
        json.dump(m, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


def verify(m, root):
    """-> list of problems (empty = every file is there with the same size and sha256)."""
    bad = []
    for e in m.get("files", []):
        p = os.path.join(root, e["path"])
        if not os.path.isfile(p):
            bad.append("missing %s" % e["path"])
            continue
        if os.path.getsize(p) != e["size"]:
            bad.append("size %s: %d != %d" % (e["path"], os.path.getsize(p), e["size"]))
            continue
        d = sha256(p)
        if d != e["sha256"]:
            bad.append("sha256 %s: %s != %s" % (e["path"], d[:16], e["sha256"][:16]))
    if not m.get("files"):
        bad.append("manifest lists no files")
    return bad


def covers(m, root, path):
    """Whether `path` (absolute) is one of the manifest's files under `root`."""
    rel = os.path.relpath(os.path.realpath(path), os.path.realpath(root))
    return any(e["path"] == rel for e in m.get("files", []))
