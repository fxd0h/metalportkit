"""runkit_machine: what the other runkit commands ask of the recorder `runkit-machine`. It names programs; the commands that ask do
the judging.

users(window_s)      the programs on GPU, CPU and disks over window_s seconds, or None with the reason
said(rows, key)      "Browser (gpu-process) 31 %, ..." for a message
Without the recorder's binary, or where it gives nothing, the answer is a reason and the caller goes on as before."""
import json, os, subprocess

BIN = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "bin", "runkit-machine")


def users(window_s=1.0):
    """(the sample, "") or (None, why)."""
    try:
        p = subprocess.run([BIN, "sample", "--window", str(window_s), "--json"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, errors="replace", timeout=window_s + 20)
        d = json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return None, str(e)[:200]
    if not isinstance(d, dict) or d.get("format") != "runkit.machine-sample":
        return None, (p.stderr.strip() or "no answer from runkit-machine")[:200]
    return d, ""


def called(u):
    n, o = u.get("name") or "a process without a name", u.get("owner") or ""
    return "%s (%s)" % (o, n) if o and o != n else n


def together(rows, key):
    """[(share, program)], the shares of processes of one program added up, the largest first."""
    d = {}
    for u in rows:
        d[called(u)] = d.get(called(u), 0.0) + float(u.get(key) or 0)
    return sorted(((v, k) for k, v in d.items()), reverse=True)


def said(rows, key, n=3):
    return ", ".join("%s %.0f %%" % (k, v) for v, k in together(rows, key)[:n] if v >= 0.5)
