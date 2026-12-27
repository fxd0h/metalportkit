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
WRAPPERS = {"sudo", "command", "exec", "nice", "nohup", "time", "env", "xargs", "taskpolicy", "builtin", "doas", "caffeinate", "timeout", "gtimeout",
            "stdbuf", "setsid", "chronic", "ionice", "arch"}
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}


def config_path():
    return os.environ.get("MPK_HOOKS_CONFIG") or os.path.expanduser("~/.metalportkit-agent/hooks.json")


def load():
    """-> (settings, why): why is None, or says why the file that is there cannot be used. No file = no settings."""
    p = config_path()
    try:
        with open(p) as f:
            d = json.load(f)
    except (FileNotFoundError, NotADirectoryError):
        return {}, None
    except ValueError as e:
        return {}, "%s is not JSON (%s)" % (p, e)
    except OSError as e:
        return {}, "%s cannot be read (%s)" % (p, e)
    return (d, None) if isinstance(d, dict) else ({}, "%s holds no JSON object" % p)


BROKEN = """The settings of the metalportkit guards are broken: %s. Which guards should look at this command is not known, so no shell command passes.
Mend the file (it is JSON) with your editing tool, or put MPK_ASKED=1 in front of the one shell command that mends it."""


def config():
    d, why = load()
    if why:                             # a broken file must not turn the guards off in silence
        block(BROKEN % why)
    return d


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
KEYWORDS = {"if", "then", "elif", "else", "do", "while", "until", "{", "!", "time", "coproc"}     # a command follows each of them


def _tokens(line):
    lex = shlex.shlex(line, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


def _heredoc(line):
    """The word that ends a here-document begun on this line, or None. `<<` inside quotes begins none."""
    m = HEREDOC.search(line)
    if not m:
        return None
    try:
        t = _tokens(line)
    except ValueError:
        return m.group(1)               # a quote that goes on in the next line: "$(cat <<'EOF'
    return next((t[i + 1].lstrip("-") for i in range(len(t) - 1) if t[i] == "<<"), None)


def _reads_commands(line):
    """Does a shell on this line take its commands from the here-document?"""
    for words in _split_line(line):
        w = effective(words)
        if w and os.path.basename(w[0]) in SHELLS:
            args = w[1:next((i for i, x in enumerate(w) if x.startswith("<")), len(w))]
            if not any(re.match(r"^-[a-z]*c$", x) or not x.startswith("-") for x in args):
                return True
    return False


def _lines(command):
    """Command lines without here-document bodies (text, not commands), unless a shell reads the body."""
    end, text = None, False
    for ln in command.replace("\\\n", " ").split("\n"):
        if end is not None:
            if ln.strip() == end:
                end = None
                continue
            if text:
                continue
            yield ln
            continue
        end = _heredoc(ln)
        text = end is not None and not _reads_commands(ln)
        yield ln


def _inner(line):
    """The commands of $(...) and `...` inside double quotes: a tokenizer sees them as text, the shell runs them."""
    out, i, dq = [], 0, False
    while i < len(line):
        c = line[i]
        if c == "\\":
            i += 2
            continue
        if c == "'" and not dq:
            k = line.find("'", i + 1)
            i = len(line) if k < 0 else k + 1
            continue
        if c == '"':
            dq = not dq
        elif dq and line.startswith("$(", i) and not line.startswith("$((", i):
            deep, k = 1, i + 2
            while k < len(line) and deep:
                deep += {"(": 1, ")": -1}.get(line[k], 0)
                k += 1
            out.append(line[i + 2:k - 1 if not deep else k])
            i = k
            continue
        elif dq and c == "`":
            k = line.find("`", i + 1)
            k = len(line) if k < 0 else k
            out.append(line[i + 1:k])
            i = k
        i += 1
    return out


def _split_line(line):
    """Split one line into simple commands with a quote-aware tokenizer; fall back to a regex split."""
    try:
        toks = _tokens(line)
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


class Cmd(list):
    """The words of one simple command. env: what the shell line sets for it, {name: value, or None = taken away}."""
    env = {}


class Shell:
    """What a shell line has set so far."""

    def __init__(self, env=None):
        self.env, self.plain, self.all = dict(env or {}), {}, False

    def value(self, text):
        look = lambda m: str((self.plain.get(m.group(1)) or self.env.get(m.group(1), os.environ.get(m.group(1)))) or "")
        return re.sub(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", look, text)

    def set(self, word, export=False):
        k, eq, v = word.partition("=")
        if eq:
            v = self.value(v)
        elif k in self.plain:
            v = self.plain[k]
        else:
            return
        if export or self.all or self.env.get(k) is not None or k in os.environ and k not in self.env:
            self.env[k] = v
        else:
            self.plain[k] = v

    def run(self, words):
        """A command that changes the shell itself."""
        c, args = words[0], [w for w in words[1:] if ASSIGN.match(w) or re.match(r"^[A-Za-z_]\w*$", w)]
        if c == "export" or c in ("declare", "typeset") and any(re.match(r"^-\w*x", w) for w in words[1:]):
            for w in args:
                self.set(w, True)
        elif c == "unset":
            for w in args:
                self.env[w] = None
                self.plain.pop(w, None)
        elif c == "set" and len(words) > 1 and re.match(r"^[-+]\w*a", words[1]):
            self.all = words[1][0] == "-"


def _env_words(words, sh, env):
    """What `env A=1 -u B` in front of the real command changes."""
    i = next((k for k, w in enumerate(words) if os.path.basename(w) == "env"), None)
    for k in range(i + 1, len(words)) if i is not None else ():
        w = words[k]
        if ASSIGN.match(w):
            env[w.partition("=")[0]] = sh.value(w.partition("=")[2])
        elif words[k - 1] == "-u" or w.startswith("--unset="):
            env[w.rpartition("=")[2]] = None
        elif w in ("-i", "-", "--ignore-environment"):
            env.clear()
            env.update((n, None) for n in os.environ if n not in ("PATH", "HOME"))


def _look(words, depth, sh):
    pre = []
    while words and (words[0] in KEYWORDS or ASSIGN.match(words[0])):
        if ASSIGN.match(words[0]):
            pre.append(words[0])
        words = words[1:]
    if not words:
        for a in pre:
            sh.set(a)
        return
    words = Cmd(words)
    words.env = dict(sh.env, **{a.partition("=")[0]: sh.value(a.partition("=")[2]) for a in pre})
    _env_words(words[:len(words) - len(effective(words))], sh, words.env)
    sh.run(words)
    yield words
    w = effective(words)                             # sudo bash -lc '...'
    if not w or depth >= 3:
        return
    c = os.path.basename(w[0])
    if c == "eval":
        for x in segments(" ".join(w[1:]), depth + 1, words.env):
            yield x
    i = next((k for k, x in enumerate(w) if k and re.match(r"^-[a-z]*c$", x)), 0)
    if i and c in SHELLS and i + 1 < len(w):
        for x in segments(w[i + 1], depth + 1, words.env):
            yield x
    if c == "find":
        for k, x in enumerate(w):
            if x in ("-exec", "-execdir", "-ok", "-okdir"):
                for y in _look(w[k + 1:], depth + 1, Shell(words.env)):
                    yield y


def segments(command, depth=0, env=None):
    """Yield the words (Cmd) of every simple command in a shell line, looking inside `sh -c '...'`, eval, find -exec and "$(...)" too."""
    sh = Shell(env)
    for line in _lines(command):
        for words in _split_line(line):
            for x in _look(words, depth, sh):
                yield x
        for c in _inner(line) if depth < 3 else ():
            for x in segments(c, depth + 1, sh.env):
                yield x


def effective(words):
    """Strip shell keywords and wrapper commands (then, sudo, nice -n 19, env X=1, timeout 5, xargs ...): the real command words."""
    i = 0
    while i < len(words) and (words[i] in KEYWORDS or os.path.basename(words[i]) in WRAPPERS):
        limit = os.path.basename(words[i]) in ("timeout", "gtimeout")
        i += 1
        while i < len(words) and (words[i].startswith("-") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[i]) or
                                  (i > 0 and words[i - 1] in ("-n", "-u", "-g") + (("-k", "-s") if limit else ()) and re.match(r"^[\w.-]+$", words[i]))):
            i += 1
        if limit:                       # its first plain word is the time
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
