"""Read a framediff run (docs/framediff/FORMAT.md). numpy is imported only when pixels are read."""
import glob
import json
import os

BPP = {"r8": 1, "rg8": 2, "rgba8": 4, "bgra8": 4, "r16f": 2, "rgba16f": 8, "r32f": 4, "rgba32f": 16}
CHANNELS = {"r8": 1, "rg8": 2, "rgba8": 4, "bgra8": 4, "r16f": 1, "rgba16f": 4, "r32f": 1, "rgba32f": 4}
DTYPE = {"r8": "u1", "rg8": "u1", "rgba8": "u1", "bgra8": "u1", "r16f": "<f2", "rgba16f": "<f2", "r32f": "<f4", "rgba32f": "<f4"}


class Target:
    def __init__(self, run, d):
        self.run, self.name, self.format = run, d["name"], d["format"]
        self.width, self.height, self.row_bytes = d["width"], d["height"], d["row_bytes"]
        self.file, self.digest = d["file"], d.get("digest")

    def pixels(self):
        """(h, w, channels) float32 on a 0..255 scale: 8-bit values as they are, float formats clamped to 0..1 and
        scaled by 255. bgra8 is returned as RGBA."""
        import numpy as np  # lazy: `info`, `times` and `gate` work without it

        raw = np.fromfile(os.path.join(self.run.dir, self.file), np.uint8)
        bpp = BPP[self.format]
        rows = raw[: self.row_bytes * self.height].reshape(self.height, self.row_bytes)[:, : self.width * bpp]
        ch = CHANNELS[self.format]
        a = np.ascontiguousarray(rows).view(DTYPE[self.format]).reshape(self.height, self.width, ch)
        if self.format == "bgra8":
            a = a[..., [2, 1, 0, 3]]
        a = a.astype(np.float32)
        if DTYPE[self.format] != "u1":
            a = np.clip(np.nan_to_num(a), 0.0, 1.0) * 255.0
        return a


class Pass:
    def __init__(self, run, frame, d):
        self.frame, self.name, self.index = frame, d["name"], d.get("index", 0)
        self.gpu_ms, self.program, self.verdict = d.get("gpu_ms"), d.get("program"), d.get("verdict")
        self.targets = [Target(run, t) for t in d.get("targets", [])]
        self.buffers = d.get("buffers", [])


class Frame:
    def __init__(self, run, d):
        self.number, self.label = d["frame"], d.get("label")
        self.passes = [Pass(run, self.number, p) for p in d.get("passes", [])]


class Run:
    def __init__(self, path):
        self.dir = path
        p = os.path.join(path, "framediff.json")
        if not os.path.isfile(p):
            raise ValueError("%s: not a framediff run (no framediff.json)" % path)
        with open(p) as fh:
            self.header = json.load(fh)
        if self.header.get("format") != "framediff" or self.header.get("version") not in (1, 2, 3):
            raise ValueError("%s: unsupported format %r version %r" % (path, self.header.get("format"), self.header.get("version")))
        self.meta = self.header.get("meta", {})
        self.frames = []
        for f in sorted(glob.glob(os.path.join(path, "frames", "*.json"))):
            with open(f) as fh:
                self.frames.append(Frame(self, json.load(fh)))

    def passes(self):
        for f in self.frames:
            for p in f.passes:
                yield f, p


def pass_keys(frame):
    """Unique key per pass of a frame: the name, or name#index when a name repeats."""
    seen = {}
    for p in frame.passes:
        seen[p.name] = seen.get(p.name, 0) + 1
    return [(p, p.name if seen[p.name] == 1 else "%s#%d" % (p.name, p.index)) for p in frame.passes]
