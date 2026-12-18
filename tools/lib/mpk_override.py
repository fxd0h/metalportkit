"""One-time override tokens for gates (fail closed: a refusal is lifted only by a token file, never by an env var).

A coordinator writes a token with the gate's `--grant` command; the first gate run whose refusal it matches consumes
it (moved to `used/`, never deleted) and logs OVERRIDE with the token id and the reason. Format: JSON
{"format": "mpk.override", "version": 1, "id", "check", "job", "bin", "reason", "by", "created", "expires", "uses"}.
`check` is a check name of the gate (or ALL); `job` and `bin` are fnmatch patterns ("*" = any); `uses` (default 1)
is how many gate runs it may lift. A token is a file, so it leaves a trace; it is not a secret and does not stop a
user who can write the directory: it stops silent, accidental and environment-inherited bypasses.
"""
import fnmatch, getpass, json, os, socket, time

FORMAT = "mpk.override"


def grant(directory, check, job, reason, bin_glob="*", ttl=3600, uses=1):
    if not reason or not reason.strip():
        raise ValueError("a token needs a reason")
    if uses < 1 or ttl < 1:
        raise ValueError("uses and ttl must be >= 1")
    os.makedirs(directory, exist_ok=True)
    now = int(time.time())
    tid = "%s-%d-%s" % (time.strftime("%Y%m%d%H%M%S", time.localtime(now)), os.getpid(), check.lower())
    tok = {"format": FORMAT, "version": 1, "id": tid, "check": check.upper(), "job": job or "*", "bin": bin_glob or "*",
           "reason": reason.strip(), "by": "%s@%s" % (getpass.getuser(), socket.gethostname()), "created": now,
           "expires": now + int(ttl), "uses": int(uses)}
    path = os.path.join(directory, tid + ".token")
    tmp = path + ".new"
    with open(tmp, "w") as f:
        json.dump(tok, f, sort_keys=True)
    os.replace(tmp, path)
    return path, tok


def _tokens(directory):
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    out = []
    for n in names:
        if not n.endswith(".token"):
            continue
        p = os.path.join(directory, n)
        try:
            with open(p) as f:
                t = json.load(f)
        except (OSError, ValueError):
            continue
        if t.get("format") == FORMAT and t.get("version") == 1:
            out.append((p, t))
    return out


def matches(tok, check, job, bins):
    if tok.get("check") not in (check.upper(), "ALL"):
        return False
    if not fnmatch.fnmatchcase(job or "", tok.get("job", "*")):
        return False
    pat = tok.get("bin", "*")
    if pat != "*" and not (bins and all(fnmatch.fnmatchcase(b, pat) for b in bins)):
        return False
    return True


def consume(directory, check, job, bins, now=None):
    """-> the token dict that lifts this refusal (one use spent), or None. Expired tokens are moved to used/ too."""
    now = int(time.time()) if now is None else now
    used = os.path.join(directory, "used")
    for p, t in _tokens(directory):
        if t.get("expires", 0) < now:
            os.makedirs(used, exist_ok=True)
            try:
                os.replace(p, os.path.join(used, os.path.basename(p) + ".expired"))
            except OSError:
                pass
            continue
        if not matches(t, check, job, bins):
            continue
        claim = p + ".claim.%d" % os.getpid()
        try:
            os.replace(p, claim)          # atomic: two gates never spend the same use
        except OSError:
            continue
        t["uses"] = int(t.get("uses", 1)) - 1
        t.setdefault("spent", []).append({"time": now, "check": check, "job": job, "bins": list(bins or [])})
        os.makedirs(used, exist_ok=True)
        if t["uses"] > 0:
            with open(claim, "w") as f:
                json.dump(t, f, sort_keys=True)
            os.replace(claim, p)
        else:
            with open(claim, "w") as f:
                json.dump(t, f, sort_keys=True)
            os.replace(claim, os.path.join(used, os.path.basename(p) + ".%d" % now))
        return t
    return None
