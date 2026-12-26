"""What install.sh wrote about this installation: PREFIX/share/metalportkit/install.env, KEY=VALUE lines. Stdlib only, Python >= 3.9.

The installed commands get the PATH they need from their wrappers. A program that a coding agent starts (MCP server, hooks) has no
wrapper: it calls use_path() first. path_first holds a private Python (set only when the machine had none), path_last a private zstd."""
import os
import sys


def values(venv=None):
    """The lines of install.env beside the venv this Python runs in; {} when it is not the private venv."""
    venv = venv or (sys.prefix if sys.prefix != sys.base_prefix else "")
    out = {}
    try:
        with open(os.path.join(os.path.dirname(venv), "install.env"), encoding="utf-8") as f:
            for line in f:
                k, eq, v = line.rstrip("\n").partition("=")
                if eq:
                    out[k] = v
    except OSError:
        pass
    return out


def use_path(venv=None):
    v = values(venv)
    old = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    first = [d for d in [v.get("path_first")] if d and d not in old]
    last = [d for d in [v.get("prefix") and os.path.join(v["prefix"], "bin"), v.get("path_last")] if d and d not in old]
    os.environ["PATH"] = os.pathsep.join(first + old + last)
    return v
