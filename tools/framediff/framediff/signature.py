"""Cell-grid signatures of images, distance between them, difference heatmaps and contact sheets.

A signature is the mean of each cell of a rows x cols grid, per colour channel (R, G, B; one channel for single
channel images), rounded to 0..255 on the 0..255 scale of `Target.pixels()`. Two signatures are as far apart as their
largest difference of any one value. This is coarse on purpose: it survives the small run-to-run noise of a GPU
(atomics, scheduling) and still moves when a region changes colour. The grid size is your choice; the default is 8x8.
"""
import numpy as np

from .imgio import box_resize, to_rgb, write_png

# A starting value for "visible", on the 0..255 scale. It comes from one pair of repeated runs of one renderer, where the
# cells differed by up to 8.5; measure your own with repeated runs of unchanged code before you rely on it.
from .consts import VISIBLE  # noqa: E402,F401


def signature(a, rows=8, cols=8):
    """(rows*cols*channels,) uint8 vector of cell means. `a` is (h, w, c) on a 0..255 scale."""
    a = np.asarray(a, np.float32)
    if a.shape[2] > 3:
        a = a[..., :3]
    cells = box_resize(a, rows, cols)
    return np.clip(np.rint(cells), 0, 255).astype(np.uint8).reshape(-1)


def sig_text(sig):
    return ",".join(str(int(v)) for v in sig)


def distance(a, b):
    """Largest absolute difference of one value, or None when the shapes differ."""
    if a.shape != b.shape:
        return None
    return int(np.abs(a.astype(np.int16) - b.astype(np.int16)).max()) if a.size else 0


def diff_map(a, b):
    """(h, w) float32 per-pixel largest channel difference of two images of the same size."""
    return np.abs(to_rgb(a) - to_rgb(b)).max(axis=2)


def heat_rgb(d, gain=4.0):
    """Maps a difference map (0..255) to RGB: black, red, yellow, white as the difference grows (times `gain`)."""
    t = np.clip(d * gain / 255.0, 0.0, 1.0)
    r = np.clip(t * 3.0, 0, 1)
    g = np.clip(t * 3.0 - 1.0, 0, 1)
    b = np.clip(t * 3.0 - 2.0, 0, 1)
    return (np.stack([r, g, b], axis=2) * 255).astype(np.uint8)


def contact_sheet(a, b, out, gain=4.0, max_width=640):
    """Writes a PNG with A, B and the heatmap side by side (downscaled to at most `max_width` per panel). Returns the
    largest per-pixel difference."""
    ra, rb = to_rgb(a), to_rgb(b)
    if ra.shape != rb.shape:
        raise ValueError("images differ in size: %s vs %s" % (ra.shape, rb.shape))
    d = diff_map(ra, rb)
    h, w = d.shape
    if w > max_width:
        nh, nw = max(1, round(h * max_width / w)), max_width
        ra, rb = box_resize(ra, nh, nw), box_resize(rb, nh, nw)
        hm = heat_rgb(box_resize(d[..., None], nh, nw)[..., 0], gain)
    else:
        hm = heat_rgb(d, gain)
    sep = np.full((hm.shape[0], 4, 3), 40, np.uint8)
    sheet = np.concatenate([np.clip(ra, 0, 255).astype(np.uint8), sep, np.clip(rb, 0, 255).astype(np.uint8), sep, hm], axis=1)
    write_png(out, sheet)
    return float(d.max())
