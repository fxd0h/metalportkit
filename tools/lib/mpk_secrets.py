"""What a secret variable is called and how its value is kept out of what is written (shared by runkit and labfarm).
A variable is secret by its NAME: TOKEN, SECRET, PASSWORD, PASSWD, API_KEY, ACCESS_KEY, PRIVATE_KEY, CREDENTIAL, followed
by the end, "_", a digit or a plural "S" (so MONKEY, KEYBOARD and TOKENIZERS_PARALLELISM stay), or a name (shell
pattern) from extra()."""
import fnmatch, os, re

LEFT_OUT = "MPK_RUNKIT_LEFT_OUT"        # in the environment file: the names that were not written, comma separated
MARK = "<left-out>"
WORDS = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|CREDENTIAL)S?(?=$|_|\d)", re.I)
ASSIGN = re.compile(r"""(?<![A-Za-z0-9_])([A-Za-z_]\w*)=("[^"]*"|'[^']*'|[^\s;&|()<>]+)""")


def extra():
    """The names the user adds; runkit replaces this with one that also reads its config file."""
    return [x for x in re.split(r"[\s,:]+", os.environ.get("MPK_RUNKIT_JOBS_PRIVATE_NAMES", "")) if x]


def is_secret(name):
    return name != LEFT_OUT and bool(WORDS.search(name) or any(fnmatch.fnmatchcase(name.upper(), p.upper()) for p in extra()))


def split_env(env):
    """-> (what may be written, the names left out)."""
    left = sorted(set(k for k in env if is_secret(k)) | set(x for x in str(env.get(LEFT_OUT) or "").split(",") if x))
    keep = dict((k, v) for k, v in env.items() if not is_secret(k) and k != LEFT_OUT)
    if left:
        keep[LEFT_OUT] = ",".join(left)
    return keep, left


def redact(text):
    """The text with every `SECRET_NAME=value` without its value. `$VAR` is not a value."""
    def one(m):
        v = m.group(2).strip("\"'")
        return m.group(0) if not is_secret(m.group(1)) or not v or v.startswith("$") or MARK in v else "%s=%s" % (m.group(1), MARK)
    return ASSIGN.sub(one, text)


def redact_argv(argv):
    out = []
    for a in argv:
        name, eq, value = str(a).partition("=")
        if eq and re.fullmatch(r"[A-Za-z_]\w*", name) and is_secret(name) and value and not value.startswith("$"):
            out.append("%s=%s" % (name, MARK))
        else:
            out.append(redact(str(a)))
    return out


def restore(argv, env):
    """-> (the command with the left-out values taken from `env`, the names `env` does not have)."""
    missing = []

    def one(m):
        if m.group(1) in env:
            return "%s=%s" % (m.group(1), env[m.group(1)])
        missing.append(m.group(1))
        return m.group(0)
    return [re.sub(r"([A-Za-z_]\w*)=" + re.escape(MARK), one, a) for a in argv], sorted(set(missing))
