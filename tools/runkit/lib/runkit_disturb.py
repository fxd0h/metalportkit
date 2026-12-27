"""What a recording says that its own measuring changed: one line of the log (or a comment of a table) with

  disturbs=WHAT[:COST][,WHAT[:COST]...]      for example: timer on disturbs=order,cost:4%

written by the timer or probe when it is switched on. WHAT: `order` (the work runs in another order, or no longer side by side), `cost` (it takes longer,
by COST), or a word of its own. `disturbs=none`: it was looked at and changes nothing. Stdlib only."""
import re

SAID = re.compile(r"\bdisturbs=([\w:.,%+-]+)")


def said(lines):
    """{what: cost or ""} of all such lines; None when there is no such line at all."""
    out, any_ = {}, False
    for l in lines:
        for m in SAID.findall(l) if "disturbs=" in l else ():
            any_ = True
            for x in m.split(","):
                k, _, cost = x.partition(":")
                if k and k not in ("none", "nothing"):
                    out[k] = cost or out.get(k, "")
    return out if any_ else None


def of(path):
    with open(path, errors="replace") as f:
        return said(f)


def key(d):
    """The part that must be alike in two recordings that are compared ("" = nothing is disturbed, or nothing said)."""
    return ",".join(sorted(d or ()))


def text(d):
    return ", ".join(k + (" (%s)" % c if c else "") for k, c in sorted((d or {}).items()))


def unlike(a, b, names=("the one side", "the other")):
    """Why two groups of recordings [dict or None] must not be compared, or ""."""
    ka, kb = ({key(x) for x in g} for g in (a, b))
    if len(ka | kb) <= 1:
        return ""
    side = lambda g: " / ".join(sorted({text(x) or "nothing" for x in g}))
    return "the measuring itself changed what it measured, and not alike: %s: %s; %s: %s" % (names[0], side(a), names[1], side(b))
