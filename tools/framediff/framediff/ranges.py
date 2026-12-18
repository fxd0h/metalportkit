"""Compare the buffer range digests of two runs, keeping three kinds of result apart.

differing  the range is in both runs and its digest differs
missing    the range is in the reference run and not in the other (not compared: nothing to compare)
new        the range is in the other run only
Ranges are matched by frame, pass, buffer name, offset and length. Whether a difference is noise is not decided here:
export the runs and let runkit-compare judge it against repeated runs of the unchanged program.
"""
from .export import rows
from .run import Run


def compare(ref_dir, other_dir):
    _, a, _ = rows(Run(ref_dir), want_sigs=False)
    _, b, _ = rows(Run(other_dir), want_sigs=False)
    a = {k: v for k, v in a.items() if "@" in k}
    b = {k: v for k, v in b.items() if "@" in k}
    return dict(
        total=len(a),
        differing=sorted(k for k in a if k in b and a[k] != b[k]),
        missing=sorted(k for k in a if k not in b),
        new=sorted(k for k in b if k not in a),
    )
