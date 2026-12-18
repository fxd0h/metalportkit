"""Deprecated settings names, read only here (ARCHITECTURE.md 3.2). Removed in the next minor release.

Tools call `legacy_env()` first thing: every variable `<LEGACY>_<KEY>` in the environment (LEGACY = one of
LEGACY_PREFIXES) is copied to `MPK_<LEGACY>_<KEY>` unless that one is already set, with one warning on stderr per
process tree. `with_legacy_aliases(env)` does the reverse for environments a tool hands to user commands, so
scripts that read the old names keep working for one release."""
import os, sys

LEGACY_PREFIXES = ("RUNKIT", "LABFARM", "RINGTRACE", "PROBEJACK")
_WARNED = "MPK_COMPAT_WARNED"


def legacy_env(environ=None):
    env = os.environ if environ is None else environ
    moved = []
    for k in list(env):
        if k.split("_", 1)[0] in LEGACY_PREFIXES and "_" in k and ("MPK_" + k) not in env:
            env["MPK_" + k] = env[k]
            moved.append(k)
    if moved and env.get(_WARNED) != "1":
        env[_WARNED] = "1"
        prog = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else "metalportkit"
        print("%s: deprecated variable name(s) %s: use the MPK_ form (old names are removed in the next release)"
              % (prog, ",".join(sorted(moved)[:6])), file=sys.stderr)
    return moved


def with_legacy_aliases(env):
    """Return a copy of `env` where each MPK_<LEGACY>_<KEY> also appears as <LEGACY>_<KEY> (if not set)."""
    out = dict(env)
    for k, v in env.items():
        if k.startswith("MPK_") and k[4:].split("_", 1)[0] in LEGACY_PREFIXES:
            out.setdefault(k[4:], v)
    return out
