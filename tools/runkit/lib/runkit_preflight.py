"""What `runkit-experiment check` (and `run`, before its lock) can say from files alone, so that a start is not lost on it:
a setting given twice once the lists are joined, orders that wait longer than one order may or than the run lasts, and a data
disk that will not last the planned runs. Stdlib only.
"""
import json
import os
import re
import shutil

GB = 1024.0 ** 3
WAITS = r"^wait\s+seconds\s+([0-9]+(?:\.[0-9]+)?)$"      # ringctl's own wait; adapter key orders.waits for another sender
ROWS = "run-disk.jsonl"


def _env_lines(path):
    """(name, value, line number) of every assignment of an env file; read like runkit_switchreg.env_file."""
    with open(path, encoding="utf-8", errors="replace") as f:
        for n, ln in enumerate(f.read().splitlines(), 1):
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            if ln.startswith("export "):
                ln = ln[7:]
            if "=" in ln:
                k, v = ln.split("=", 1)
                yield k.strip(), v, n


def given_twice(env_file, arm):
    """[(name, why)] for every setting the arm's joined list holds twice: twice in the common env file, or there and in the
    arms table. Only one of the two would count, and the reader of either list believes it is theirs."""
    seen, out = {}, []
    for k, v, n in _env_lines(env_file) if env_file else []:
        where = "%s line %d" % (env_file, n)
        if k in seen:
            out.append((k, "given twice: %r (%s) and %r (%s)" % (seen[k][0], seen[k][1], v, where)))
        seen[k] = (v, where)
    for k, v in sorted(arm["env"].items()):
        if k in seen:
            out.append((k, "given twice: %r (%s) and %r (arms table, arm %s)" % (seen[k][0], seen[k][1], v, arm["label"])))
    return out


def orders(spec, window_s, max_run_s):
    """(faults, notes) of the adapter's orders file, by the waits its lines declare."""
    pat = re.compile(spec.get("waits") or WAITS)
    limit, total, faults, notes, unread = spec.get("order_s"), 0.0, [], [], 0
    try:
        with open(spec["file"], errors="replace") as f:
            text = f.read().splitlines()
    except OSError as x:
        return ["the orders file cannot be read: %s" % x], []
    for n, ln in enumerate(text, 1):
        ln = ln.split("#")[0].strip()
        if not ln:
            continue
        m = pat.search(ln)
        if not m:
            unread += ln.startswith("wait ")
            continue
        s = float(m.group(1))
        total += s
        if limit is not None and s > float(limit):
            faults.append("%s line %d: the order %r waits %g s, one order may take %g s (orders.order_s)" % (spec["file"], n, ln, s, limit))
    for name, have in (("the arm's window", window_s), ("max_run_s", max_run_s)):
        if total > float(have):
            faults.append("the waits of the orders in %s add up to %g s, %s is %g s: the run would be ended in the middle of them" % (spec["file"], total, name, have))
    if total and limit is None:
        notes.append("orders: how long one order may take is not given (orders.order_s): single waits are not checked")
    if unread:
        notes.append("orders: %d line(s) wait for something that is not in seconds: not counted in the sum" % unread)
    return faults, notes


# ---------------------------------------------------------------------------------------------- the disk
def wrote(home, key):
    """Bytes the last recorded run of this adapter wrote; None = not known."""
    got = None
    try:
        with open(os.path.join(home, ROWS)) as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                    if r["adapter"] == key and r["bytes"] > 0:
                        got = r["bytes"]
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    return got


def record(home, key, size):
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, ROWS), "a") as f:
        f.write(json.dumps({"adapter": key, "bytes": int(size)}) + "\n")


def _existing(path):
    path = os.path.abspath(os.path.expanduser(path))
    while not os.path.exists(path):
        path = os.path.dirname(path)
    return path


def row(disk, paths, n, per, used_bytes=0):
    """(lines, refusal or None) for a row of n runs. The rule is the one of the gate before every run: a run starts while the
    free space is not under the floor (and the experiment not over max_total_gb)."""
    floor, most = float(disk.get("min_free_gb") or 0), float(disk.get("max_total_gb") or 0)
    lines, bad, seen = [], [], set()
    one = "not known" if per is None else "%.2f GB" % (per / GB)
    for p in paths:
        p = _existing(p)
        dev = os.stat(p).st_dev
        if dev in seen:
            continue
        seen.add(dev)
        free = shutil.disk_usage(p).free / GB
        fit = None
        if floor and free < floor:
            fit = 0
        elif per is not None:
            fit = int((free - floor) / (per / GB)) + 1 if floor else int(free / (per / GB))
        if most and per is not None:
            left = most - used_bytes / GB
            total_fit = int(left / (per / GB)) + 1 if left >= 0 else 0
            fit = total_fit if fit is None else min(fit, total_fit)
        text = "disk %s: %.1f GB free, floor %g GB, one run wrote %s last; %s of %d runs fit" % (p, free, floor, one, "not known how many" if fit is None else min(fit, n), n)
        lines.append(text)
        if fit is not None and fit < n:
            bad.append(text)
    return lines, "; ".join(bad) or None
