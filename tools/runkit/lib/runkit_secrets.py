"""No secret value in runkit's files: tools/lib/mpk_secrets.py, with the names of [jobs] private_names added.

The job itself gets the values; what is written keeps the names only: the environment file lists them in LEFT_OUT, and
`NAME=value` in a recorded command line reads `NAME=<left-out>`. A relaunch takes them from the caller's environment."""
import os, re, sys

sys.path.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "lib"))
import mpk_secrets  # noqa: E402
import runkit_config as cfg  # noqa: E402
from mpk_secrets import LEFT_OUT, MARK, is_secret, redact, redact_argv, restore, split_env  # noqa: E402,F401


def extra():
    v = cfg.get("jobs", "private_names", [])
    return [x for x in (re.split(r"[\s,:]+", v) if isinstance(v, str) else map(str, v)) if x]


mpk_secrets.extra = extra
