"""Turn runs into the files runkit-compare reads.

signatures.tsv   key<TAB>v1,v2,...        one row per target:  f<frame>/<pass>/<target>
digests.tsv      key<TAB>digest           one row per target and per buffer range: f<frame>/<pass>/<target>
                                          and f<frame>/<pass>/<buffer>@<offset>+<length>
times.tsv        key<TAB>ms               one row per pass with a gpu_ms: f<frame>/<pass>
Frames are matched between runs by number; a pass whose name repeats in a frame is keyed name#index.
"""
import os

from .run import Run, pass_keys


def rows(run, grid=(8, 8), only_frames=None, want_sigs=True):
    sigs, digs, times = {}, {}, {}
    if want_sigs:
        from .signature import sig_text, signature  # lazy: numpy is needed only for signatures
    for fr in run.frames:
        if only_frames is not None and fr.number not in only_frames:
            continue
        for p, k in pass_keys(fr):
            base = "f%d/%s" % (fr.number, k)
            if p.gpu_ms is not None:
                times[base] = p.gpu_ms
            for t in p.targets:
                key = "%s/%s" % (base, t.name)
                if want_sigs:
                    sigs[key] = sig_text(signature(t.pixels(), *grid))
                if t.digest:
                    digs[key] = t.digest
            for b in p.buffers:
                digs["%s/%s@%d+%d" % (base, b["name"], b["offset"], b["length"])] = b["digest"]
    return sigs, digs, times


def write(run_dir, out_dir, grid=(8, 8), only_frames=None):
    """Writes the three files for the run in `run_dir` into `out_dir` (made if missing). Returns the paths."""
    run = Run(run_dir)
    os.makedirs(out_dir, exist_ok=True)
    sigs, digs, times = rows(run, grid, only_frames)
    paths = {}
    for name, d in (("signatures.tsv", sigs), ("digests.tsv", digs), ("times.tsv", times)):
        p = os.path.join(out_dir, name)
        with open(p, "w") as f:
            f.write("".join("%s\t%s\n" % kv for kv in sorted(d.items())))
        paths[name] = p
    return paths
