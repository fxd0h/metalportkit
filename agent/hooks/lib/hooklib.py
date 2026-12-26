"""Shared helpers for the metalportkit Claude Code hooks (Python 3 standard library only).

A PreToolUse hook receives JSON on stdin ({"tool_name": "Bash", "tool_input": {"command": "..."}, ...}).
  exit 0, no output          allow
  exit 2, message on stderr  block; the message goes back to the model
  exit 0 with a JSON line    {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask", ...}} asks the user
Config: JSON file $MPK_HOOKS_CONFIG, else ~/.metalportkit-agent/hooks.json (all keys optional). Environment variables
MPK_<KEY> (upper case) override string keys. See README.md for the keys.
"""
import json, os, re, shlex, sys

SEP = re.compile(r"\|\||&&|;|\||&|\n|\$\(|`|\(|\)")
WRAPPERS = {"sudo", "command", "exec", "nice", "nohup", "time", "env", "xargs", "taskpolicy", "builtin", "doas", "caffeinate"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}


def config_path():
    return os.environ.get("MPK_HOOKS_CONFIG") or os.path.expanduser("~/.metalportkit-agent/hooks.json")


def config():
    try:
        with open(config_path()) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def cfg(key, default=None):
    v = os.environ.get("MPK_" + key.upper())
    if v is not None:
        return v
    return config().get(key, default)


def read_command():
    try:
        d = json.load(sys.stdin)
    except ValueError:
        sys.exit(0)  # not our input: never break the session
    if d.get("tool_name") not in (None, "Bash"):
        sys.exit(0)
    return (d.get("tool_input") or {}).get("command", "") or ""


HEREDOC = re.compile(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?")
OPS = set(";&|()")


def _lines(command):
    """Command lines without here-document bodies (text, not commands)."""
    end = None
    for ln in command.split("\n"):
        if end is not None:
            if ln.strip() == end:
                end = None
            continue
        m = HEREDOC.search(ln)
        if m:
            end = m.group(1)
        yield ln


def _split_line(line):
    """Split one line into simple commands with a quote-aware tokenizer; fall back to a regex split."""
    try:
        lex = shlex.shlex(line, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        toks = list(lex)
    except ValueError:
        return [s.split() for s in re.split(r"\|\||&&|;|\||&|\$\(|`|\(|\)", line) if s.strip()]
    out, cur = [], []
    for t in toks:
        if t and set(t) <= OPS:
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        out.append(cur)
    return out


def segments(command, depth=0):
    """Yield the word list of every simple command in a shell line, looking inside `sh -c '...'` too."""
    for line in _lines(command):
        for words in _split_line(line):
            while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
                words = words[1:]
            if not words:
                continue
            yield words
            w = effective(words)                             # sudo bash -lc '...'
            i = next((k for k, x in enumerate(w) if k and re.match(r"^-[a-z]*c$", x)), 0) if w else 0
            if depth < 3 and i and os.path.basename(w[0]) in SHELLS and i + 1 < len(w):
                for x in segments(w[i + 1], depth + 1):
                    yield x


def effective(words):
    """Strip wrapper commands (sudo, nice -n 19, env X=1, xargs ...) and return the real command words."""
    i = 0
    while i < len(words) and os.path.basename(words[i]) in WRAPPERS:
        i += 1
        while i < len(words) and (words[i].startswith("-") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[i]) or
                                  (i > 0 and words[i - 1] in ("-n", "-u", "-g") and re.match(r"^[\w.-]+$", words[i]))):
            i += 1
    return words[i:]


def block(msg):
    sys.stderr.write(msg.rstrip() + "\n")
    sys.exit(2)


def ask(msg):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask", "permissionDecisionReason": msg}}))
    sys.exit(0)


def decide(mode, msg):
    (block if mode == "block" else ask)(msg)
