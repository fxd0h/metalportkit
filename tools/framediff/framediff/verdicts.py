"""Classify shader-oracle results: does a program's output match a reference implementation?

Input rows `name<TAB>max_ulp[<TAB>exact]` where max_ulp is the largest error in units in the last place over the
program's outputs (a number, or `inf`), and `exact` is optional 1/0 saying the outputs are bit-identical (implied by
max_ulp == 0). Verdicts:
  MATCH      bit-exact
  APPROX     not exact, max_ulp <= approx_ulp, and the program is not temporal
  MISMATCH   everything else
A temporal program (matched by `temporal_re`, a regular expression over the name; none by default) must be bit-exact:
its error feeds back into the next frame, so a small error grows. A temporal program with any error is MISMATCH-TEMPORAL.
"""
import re

MATCH, APPROX, MISMATCH, MISMATCH_TEMPORAL = "MATCH", "APPROX", "MISMATCH", "MISMATCH-TEMPORAL"


def classify(max_ulp, exact=None, temporal=False, approx_ulp=2.0):
    is_exact = bool(exact) if exact is not None else max_ulp == 0
    if is_exact or max_ulp == 0:
        return MATCH
    if temporal:
        return MISMATCH_TEMPORAL
    return APPROX if max_ulp <= approx_ulp else MISMATCH


def parse_rows(lines):
    out = []
    for line in lines:
        f = line.rstrip("\n").split("\t")
        if len(f) < 2 or line.startswith("#"):
            continue
        ulp = float(f[1])
        exact = None
        if len(f) > 2:
            exact = {"0": False, "false": False, "no": False, "": False, "1": True, "true": True, "yes": True}.get(f[2].strip().lower())
            if exact is None:
                raise ValueError("%s: the third column says whether it is exact (1 or 0), not %r" % (f[0], f[2]))
        out.append((f[0], ulp, exact))
    return out


def classify_rows(rows, temporal_re=None, approx_ulp=2.0):
    rx = re.compile(temporal_re) if temporal_re else None
    return [(n, u, classify(u, e, bool(rx and rx.search(n)), approx_ulp)) for n, u, e in rows]


def summarize(results):
    c = {}
    for _, _, v in results:
        c[v] = c.get(v, 0) + 1
    return c
