"""Match an image against labelled reference images ("which view or scene is this?").

References are a directory with one sub-directory per label, holding example images of it: refs/<label>/*.png.
Method: each image becomes a 320 x 180 area-averaged thumbnail and three features: (a) the normalised correlation of
a square-root-lifted grey 32 x 18 version (layout), (b) the same for a 6 x 8 x 3 colour grid (colour layout), (c) the
agreement of a 127-bit difference hash. similarity = 0.4 a + 0.4 b + 0.2 c; distance = 1 - similarity. A label's distance
is 0.75 x its best example + 0.25 x its second best (k = 2: a label often has several camera views, so the second only
nudges). The answer is the nearest label when its distance is at most `threshold`, else NONE. Images with mean luma
below 1, or above `veil_luma` when set, are NONE (nothing to recognise).

The default threshold 0.35 is a starting value from one renderer's frames: `calibrate` measures it on yours (leave one
example out and classify it against the rest, for a sweep of thresholds).
"""
import os

import numpy as np

from .imgio import box_resize, load_image, to_rgb

from .consts import MATCH_K as K, MATCH_THRESH as THRESH  # noqa: E402,F401


def feats(a):
    im = box_resize(to_rgb(a), 180, 320)
    small = box_resize(im, 36, 64) / 255.0
    grey = np.sqrt(small.mean(-1))
    g = box_resize((grey * 255)[..., None], 18, 32)[..., 0]
    g = (g - g.mean()) / (g.std() + 1e-6) if g.std() > 1e-6 else np.zeros_like(g)
    c = np.sqrt(small).reshape(6, 6, 8, 8, 3).mean((1, 3)).reshape(-1)
    c = (c - c.mean()) / (c.std() + 1e-6) if c.std() > 1e-6 else np.zeros_like(c)
    luma = im.mean(-1)
    d = box_resize(luma[..., None], 8, 17)[..., 0]
    h = (d[:, 1:] > d[:, :-1]).ravel()
    return {"g": g.ravel(), "c": c, "h": h, "luma": float(luma.mean())}


def sim(f, r):
    a = float((f["g"] * r["g"]).mean())
    b = float((f["c"] * r["c"]).mean())
    h = 1 - 2 * float((f["h"] != r["h"]).mean())
    return 0.4 * a + 0.4 * b + 0.2 * h


def load_refs(root):
    refs = {}
    if not os.path.isdir(root):
        return refs
    for label in sorted(os.listdir(root)):
        d = os.path.join(root, label)
        if os.path.isdir(d):
            for fn in sorted(os.listdir(d)):
                if fn.lower().endswith((".png", ".ppm", ".pgm")):
                    refs.setdefault(label, []).append((fn, feats(load_image(os.path.join(d, fn)))))
    return refs


def classify(f, refs, thresh=THRESH, k=K, skip=None, veil_luma=None):
    """-> (label or NONE, distance, best label, second label, second distance). `skip(file)` leaves examples out."""
    ds = []
    for label, lst in refs.items():
        s = sorted(1 - sim(f, r) for fn, r in lst if not (skip and skip(label, fn)))[:k]
        if s:
            ds.append((float(s[0] if len(s) == 1 else 0.75 * s[0] + 0.25 * s[1]), label))
    ds.sort()
    if not ds:
        return ("NONE", 9.0, "-", "-", 9.0)
    best = ds[0]
    sec = ds[1] if len(ds) > 1 else (9.0, "-")
    if f["luma"] < 1.0 or (veil_luma is not None and f["luma"] >= veil_luma):
        return ("NONE", best[0], best[1], sec[1], sec[0])
    return ((best[1] if best[0] <= thresh else "NONE"), best[0], best[1], sec[1], sec[0])


def calibrate(refs, k=K, thresholds=(0.30, 0.34, 0.38, 0.42, 0.46, 0.50, 0.55, 0.60)):
    """Leave-one-out over the references. Returns [(threshold, correct, total)] and the per-example results."""
    res = []
    for label, lst in refs.items():
        for fn, f in lst:
            r = classify(f, refs, 9.0, k, skip=lambda lb, n, label=label, fn=fn: lb == label and n == fn)
            res.append((label, fn, r[2], r[1]))
    table = [(th, sum(1 for lb, fn, b, d in res if (b if d <= th else "NONE") == lb), len(res)) for th in thresholds]
    return table, res
