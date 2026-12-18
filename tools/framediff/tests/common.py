"""Helpers for the tests: synthetic runs written the way docs/framediff/FORMAT.md says."""
import json
import os
import shutil
import sys

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))  # tools/framediff
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "..", "lib"))

from mpk_digest import digest128  # noqa: E402,F401


def workdir(name):
    """A fresh directory under $MPK_TEST_DIR (default <repo>/target/mpk-test), never a system temp folder."""
    base = os.environ.get("MPK_TEST_DIR") or os.path.join(ROOT, "..", "..", "target", "mpk-test")
    d = os.path.join(base, "framediff-pytest-%d" % os.getpid(), name)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    return d


def scene(w=96, h=54, seed=1, patch=None):
    """A textured RGBA8 scene (h, w, 4) uint8; `patch=(y0, y1, x0, x1, dr)` shifts red in a region."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w]
    a = np.stack([60 + 90 * (xx / w), 50 + 80 * (yy / h), 40 + 0 * xx, 255 + 0 * xx], 2).astype(np.float32)
    a[..., :3] += rng.normal(0, 6, (h, w, 3))
    if patch:
        y0, y1, x0, x1, dr = patch
        a[y0:y1, x0:x1, 0] += dr
    return np.clip(a, 0, 255).astype(np.uint8)


def write_run(path, frames, producer="test", meta=None):
    """frames: list of dicts {passes: [{name, gpu_ms, program, verdict, targets: [(name, rgba8 array)], buffers: [(name, offset, bytes)]}]}"""
    os.makedirs(os.path.join(path, "frames"))
    os.makedirs(os.path.join(path, "images"))
    for n, fr in enumerate(frames):
        passes = []
        for i, p in enumerate(fr["passes"]):
            targets = []
            for tname, arr in p.get("targets", []):
                fn = "images/%06d-%02d-%s.raw" % (n, i, tname)
                arr = np.ascontiguousarray(arr)
                with open(os.path.join(path, fn), "wb") as fh:
                    fh.write(arr.tobytes())
                h, w = arr.shape[:2]
                targets.append(dict(name=tname, format="rgba8", width=w, height=h, row_bytes=w * 4, file=fn, digest=digest128(arr.tobytes())))
            bufs = [dict(name=b, offset=o, length=len(d), digest=digest128(d)) for b, o, d in p.get("buffers", [])]
            d = dict(name=p["name"], index=i, targets=targets, buffers=bufs)
            for k in ("gpu_ms", "program", "verdict"):
                if k in p:
                    d[k] = p[k]
            passes.append(d)
        with open(os.path.join(path, "frames", "%06d.json" % n), "w") as fh:
            json.dump(dict(frame=n, passes=passes), fh)
    with open(os.path.join(path, "framediff.json"), "w") as fh:
        json.dump(dict(format="framediff", version=1, producer=producer, frames=len(frames), meta=meta or {}), fh)
    return path
