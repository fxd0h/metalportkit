#!/usr/bin/env python3
"""PreToolUse hook (Bash): warn when a command runs, or is sent, to a machine whose role forbids that kind of job.
Config (hooks.json):
  local_roles: ["timing"]                        roles of the machine this session runs on (or env MPK_LOCAL_ROLES=a,b)
  hosts: {"buildbox": ["build"], "lab": ["analysis"]}   roles of the machines you reach with ssh, scp, rsync, labfarm run
  classes: {"build": regex, "analysis": regex, "timing": regex}   what a job of each class looks like (defaults below)
  forbid: {"timing": ["build", "analysis"], "analysis": ["timing"], "build": ["timing"]}   role -> job classes not allowed
  role_mode: "ask" (default, asks the user) or "block"
A command with no host runs locally, so the local roles apply."""
import os, re, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import hooklib as h

CLASSES = {
    "build": r"^(cargo|make|cmake|ninja|xcodebuild|swift|go|npm|pytest)\b|\bcargo (build|test)\b",
    "analysis": r"ringtrace-read|framediff|\bzstd?(cat)? -d|\bzstdcat\b|\banaly[sz]e|\boracle\b|decode",
    "timing": r"(^|[\s/])(bench|run-bench|measured-run)(\.sh)?(\s|$)|runkit-(compare|speed-gate)",
}
FORBID = {"timing": ["build", "analysis"], "analysis": ["timing"], "build": ["timing"]}


# Options whose value is the next word (or the rest of the same word), by command.
VALUES = {"ssh": "BbcDEeFIiJLlmOoPpQRSWw", "scp": "cDFiJloPSX", "mosh": "p", "rsync": "efTBM"}
LONG = {"labfarm": ("--src", "--name", "--kind", "--jobs", "--wait", "--poll", "--pull"), "mosh": ("--ssh", "--port", "--server", "--client", "--predict", "--family")}


def plain(c, words):
    """Positions of the words that are neither options nor values of options, up to and with the first after `--`."""
    i, short, long = 0, VALUES.get(c, ""), LONG.get(c, ())
    while i < len(words):
        w = words[i]
        if w == "--":
            i += 1
            while i < len(words):
                yield i
                i += 1
            return
        if w.startswith("--") and len(w) > 2:
            i += 2 if w in long else 1
        elif w.startswith("-") and len(w) > 1:
            k = next((n for n, x in enumerate(w[1:], 1) if x in short), 0)
            i += 2 if k and k == len(w) - 1 else 1
        else:
            yield i
            i += 1


def host_name(x):
    x = re.sub(r"^ssh://", "", x).split("/")[0].split("@")[-1]
    return x.split(":")[0]


def target(words):
    """-> (host, the words that run there); host None = this machine."""
    w = h.effective(words)
    if not w:
        return None, []
    c = os.path.basename(w[0])
    if c in ("ssh", "mosh"):
        p = next(plain(c, w[1:]), None)
        if p is None:
            return None, []
        rest = w[p + 2:]                    # ssh takes options behind the host too, up to the command
        q = next(plain(c, rest), None)
        return host_name(w[p + 1]), rest[q:] if q is not None else []
    if c == "labfarm" and len(w) > 2 and w[1] == "run":
        end = w.index("--") if "--" in w else len(w)
        p = next(plain(c, w[2:end]), None)
        return (w[p + 2] if p is not None else None), w[end + 1:]
    if c in ("scp", "rsync"):
        for p in plain(c, w[1:]):
            x = w[p + 1]
            if ":" in x and not x.startswith(("/", "http")):
                return host_name(x), []
    return None, []


def main():
    cmd = h.read_command()
    hosts = h.config().get("hosts", {})
    local = os.environ.get("MPK_LOCAL_ROLES")
    local = [r for r in local.split(",") if r] if local else h.config().get("local_roles", [])
    classes = dict(CLASSES, **h.config().get("classes", {}))
    forbid = dict(FORBID, **h.config().get("forbid", {}))
    msgs = []
    for words in h.segments(cmd):
        host, there = target(words)
        roles = hosts.get(host, []) if host else local
        text = " ".join(words)
        look = [text] + [" ".join(h.effective(x)) for x in h.segments(" ".join(there))]      # what the other machine runs, each command of it
        for cls, rx in classes.items():
            if any(re.search(rx, x) for x in look) and any(cls in forbid.get(r, []) for r in roles):
                bad = [r for r in roles if cls in forbid.get(r, [])]
                msgs.append("'%s' looks like a %s job, but %s has role %s, which does not take %s jobs." %
                            (text[:80], cls, host or "this machine", "/".join(bad), cls))
    if msgs:
        h.decide(h.cfg("role_mode", "ask"), "Machine role check: " + " ".join(msgs) + " Pick a machine with the right role (labfarm pick KIND) or confirm.")
    sys.exit(0)


if __name__ == "__main__":
    main()
