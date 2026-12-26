"""Picture sanity: is this image obviously broken?

Per image, measured on an analysis copy (default 960 x 540, area averaged):
  mean / median luma, share of near-black pixels, share of saturated white pixels, share of magenta pixels (the colour
  many engines show for a missing shader or texture), and the share of flat mid-tone 16 x 16 blocks (a surface drawn
  with no texture detail). Letterbox rows (rows whose brightest pixel is below 8) are ignored for the last four.
Verdicts, first match wins: BLACK, WHITE-FLASH, MAGENTA, UNTEXTURED, else OK. With a base image of the same name,
DIFFERS-FROM-BASE lists the 64 px tiles whose mean absolute RGB difference is above `tile_mad` (needs `tiles_min` of
them), or says "misaligned" when more than `misaligned` of all tiles differ (the two images are probably of different
views, so the tile list means little). When the base shows the same BLACK / WHITE-FLASH / ... verdict, the image is OK:
a fade the base also has is not a regression.
Run verdict over several images: a defect counts when it is on at least half of them (all of them when there are one or
two); an isolated defect is listed as OK(1/4 WHITE-FLASH) because a fade or flash can be real.

THRESHOLDS ARE STARTING VALUES. They were set by looking at a few dozen frames of one renderer and are not validated
anywhere else. UNTEXTURED in particular has no real positive example behind it; the tests use a synthetic one. Set your own
with `--set name=value` after looking at your frames.
"""
import os

import numpy as np

from .imgio import box_resize, load_image, to_rgb
from .signature import contact_sheet

DEFAULTS = dict(
    black_mean=3.0,    # mean luma below this = BLACK
    black_frac=0.97,   # or this share of pixels below luma 8
    white_frac=0.80,   # share of pixels with min(R,G,B) >= 250
    white_mean=240.0,
    mag_frac=0.01,     # share of magenta pixels
    flat_frac=0.85,    # share of flat mid-tone 16x16 blocks
    tile=64,           # tile edge in pixels of a 1920 x 1080 image (scaled with the image)
    tile_mad=30.0,     # mean abs RGB diff (0..255) for a tile to count as differing
    tiles_min=3,       # differing tiles needed
    misaligned=0.60,   # more than this share of tiles differing = views not aligned
    width=960,
    height=540,
)


def analysis(a, t):
    return box_resize(to_rgb(a), int(t["height"]), int(t["width"]))


def stats(a, t=DEFAULTS):
    a = analysis(a, t)
    W = a.shape[1]
    L = a.mean(2)
    keep = L.max(1) > 8
    if keep.sum() < 16:
        keep = np.ones(L.shape[0], bool)
    a2, L2 = a[keep], L[keep]
    r, g, b = a2[..., 0], a2[..., 1], a2[..., 2]
    h = (L2.shape[0] // 16) * 16
    w = (W // 16) * 16
    bl = L2[:h, :w].reshape(h // 16, 16, w // 16, 16).transpose(0, 2, 1, 3).reshape(-1, 256) if h and w else np.zeros((0, 256))
    flat = float(((bl.std(1) < 1.0) & (bl.mean(1) > 8) & (bl.mean(1) < 245)).mean()) if len(bl) else 0.0
    return dict(
        mean=float(L.mean()), med=float(np.median(L)), blk=float((L < 8).mean()),
        wht=float((a2.min(2) >= 250).mean()),
        mag=float(((r > 140) & (b > 140) & (g < 0.5 * np.minimum(r, b))).mean()),
        flat=flat,
    )


def shot_verdict(s, t=DEFAULTS):
    if s["mean"] < t["black_mean"] or s["blk"] >= t["black_frac"]:
        return "BLACK"
    if s["wht"] >= t["white_frac"] or s["mean"] >= t["white_mean"]:
        return "WHITE-FLASH"
    if s["mag"] >= t["mag_frac"]:
        return "MAGENTA"
    if s["flat"] >= t["flat_frac"]:
        return "UNTEXTURED"
    return "OK"


def tile_diff(a, b, t=DEFAULTS):
    """([(score, tx, ty)...] best first, share of tiles at or above tile_mad)."""
    x, y = analysis(a, t), analysis(b, t)
    te = max(1, int(t["tile"] * x.shape[1] / 1920))
    d = np.abs(x - y).mean(2)
    nh, nw = d.shape[0] // te, d.shape[1] // te
    d = d[: nh * te, : nw * te].reshape(nh, te, nw, te).mean((1, 3))
    tiles = sorted(((float(d[j, i]), i, j) for j in range(nh) for i in range(nw)), reverse=True)
    return tiles, sum(1 for s, _, _ in tiles if s >= t["tile_mad"]) / float(len(tiles))


def tiles_beyond(a, bases, t=DEFAULTS):
    """Like tile_diff against several pictures of the unchanged program: a tile counts by its distance to the nearest of them, and
    only when that is more than they differ there among themselves."""
    if len(bases) == 1:
        return tile_diff(a, bases[0], t)
    near, noise = {}, {}
    for b in bases:
        for s, i, j in tile_diff(a, b, t)[0]:
            near[(i, j)] = min(s, near.get((i, j), s))
    for n, b in enumerate(bases):
        for c in bases[n + 1:]:
            for s, i, j in tile_diff(b, c, t)[0]:
                noise[(i, j)] = max(s, noise.get((i, j), s))
    tiles = sorted(((s if s > noise[k] else 0.0, k[0], k[1]) for k, s in near.items()), reverse=True)
    return tiles, sum(1 for s, _, _ in tiles if s >= t["tile_mad"]) / float(len(tiles))


def check_image(a, base=None, t=DEFAULTS, sheet=None):
    """Returns (verdict string, stats dict). `base`: one picture, or a list of pictures of the unchanged program. `sheet`: path for a contact
    sheet when it differs from the base. With a base the stats hold `mad`, the mean absolute RGB difference to the nearest one."""
    s = stats(a, t)
    v = shot_verdict(s, t)
    if base is not None:
        bases = base if isinstance(base, list) else [base]
        x = analysis(a, t)
        s["mad"], n = min((float(np.abs(x - analysis(b, t)).mean()), i) for i, b in enumerate(bases))
        base = bases[n]
        if v == "OK":
            tiles, share = tiles_beyond(a, bases, t)
            bad = [x for x in tiles if x[0] >= t["tile_mad"]]
            if len(bad) >= t["tiles_min"]:
                v = "DIFFERS-FROM-BASE(misaligned? %d%% tiles)" % int(share * 100) if share > t["misaligned"] else "DIFFERS-FROM-BASE(%s)" % ";".join("%d,%d" % (i, j) for _, i, j in bad[:6])
                if sheet:
                    contact_sheet(base, a, sheet)
        elif shot_verdict(stats(base, t), t) == v:
            v = "OK"
    return v, s


def run_verdict(verdicts):
    if not verdicts:
        return "NOSHOTS"
    n = len(verdicts)
    cnt = {}
    for v in verdicts:
        k = v.split("(")[0]
        cnt[k] = cnt.get(k, 0) + 1
    bad = {k: c for k, c in cnt.items() if k != "OK"}
    if not bad:
        return "OK"
    k, c = max(bad.items(), key=lambda kv: kv[1])
    need = n if n <= 2 else (n + 1) // 2
    if c >= need:
        return k if c == n else "%s(%d/%d)" % (k, c, n)
    return "OK(%s)" % ",".join("%d/%d %s" % (c, n, k) for k, c in sorted(bad.items()))


def image_files(path):
    if os.path.isfile(path):
        return [path]
    out = []
    for root, _, fs in os.walk(path):
        out += [os.path.join(root, f) for f in fs if f.lower().endswith((".png", ".ppm", ".pgm"))]
    return sorted(out)


def load(path):
    return load_image(path)
