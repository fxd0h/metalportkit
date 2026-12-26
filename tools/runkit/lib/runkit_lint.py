"""runkit doctor --scripts: find shell code whose wait can never end because it matches its own command line.

Why this exists. `while pgrep -f X; do sleep 5; done` waits for "some process whose command line contains X", not for the
process you meant. The loop's own shell (procps pgrep excludes only itself, so `bash -c '... X ...'`, `ssh host '... X ...'`
and a script named after X match), a launcher or wrapper (`nohup`, `ssh`, a supervisor whose arguments carry X) and an
unrelated job with X in its arguments all keep it true, so the loop never ends or ends at the wrong time. macOS pgrep
skips its ancestors, which hides the problem there and shows it on Linux and through wrappers. The same holds for
`ps | grep X | grep -v grep` loops written without the bracket trick. `runkit wait --pid|--done|--job` names the
process, file or job, has no pattern, and cannot match itself.

It also finds what a stock Mac cannot parse: bash 3.2 ends `$( )` at the first unbalanced `)` of a case pattern (RK005),
and `bash -n` does not report it.

Rules (suppress one line with a trailing `# runkit-lint: ok`):
  RK001 error  pgrep/pkill with -f (also -fl, -af, --full) inside a while/until/for loop
  RK002 error  pgrep/pkill with -f inside the quoted argument of `sh -c`, `bash -c`, `ssh HOST ...`, `nohup`, `eval`:
               that process's own command line contains the pattern
  RK003 warn   `ps ... | grep PATTERN` inside a loop, where PATTERN is not written as [p]attern
  RK005 error  `case` inside `$( )` with a pattern not written as `(pattern)`
  RK006 error  `find /` (without -maxdepth 0..2)
  RK007 error  lsof with neither -p nor a time limit in front of it (`timeout N lsof ...`)
  RK008 error  a wrapper (nice, env, nohup, timeout, lockf, runkit run --) in front of $* or $@ in an ssh command: the
               remote shell splits the text again, so only its first simple command runs under the wrapper
  RK010 warn   a bare `pgrep NAME` (no -f) as a guard (it refuses, signals or waits on the answer): it asks for a program's name, not for what it does, so a guard
               made of it fires for every use of that program (a build, a version query). `runkit running --name NAME --args RE`
  RK009 error  `CHECK | tail; echo $?`: the code is that of tail (head, tee, cat, sed, awk, ...), not of CHECK. Also `if CHECK | tail`;
               `CHECK | tail && NEXT` is a warning. Not after `set -o pipefail`, nor with PIPESTATUS. Use `runkit run --tail N -- CHECK`
"""
import os, re, sys

PGREP = re.compile(r"(?<![\w-])(?:pgrep|pkill)\b(?=[^;&|)\n]*?\s(?:-[A-Za-z]*f[A-Za-z]*|--full)(?:\s|$))")
OPEN = re.compile(r"(?:^|[;&|({]|\bthen\b|\bdo\b|\belse\b)\s*(?:while|until|for)\b")
CLOSE = re.compile(r"(?:^|[;&|)]|\bdo\b)\s*done\b")
INLINE = re.compile(r"""(?:\b(?:ba|z|da|k)?sh\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*c\b|\bssh\b|\bnohup\b|\beval\b)[^\n]*?(['"])(?P<body>.*?)\1""")
PSGREP = re.compile(r"\bps\b[^|;\n]*\|\s*grep\s+(?:-\S+\s+)*(?P<pat>[^\s|;)]+)")
SKIP_DIRS = {".git", "node_modules", "target", "scratch", "__pycache__", ".venv", "venv", "build"}
EXTS = (".sh", ".bash", ".zsh", ".ksh", ".command")


# RK006, RK007: what a process stuck in the kernel turns into a wait with no end.
COMMAND = r"(?:^|[;&|({`]|\$\(|\b(?:then|do|else|if|while|until|sudo|exec|nohup)\b|!)\s*(?:/[\w./-]*/)?"
FINDROOT = re.compile(COMMAND + r"""find\s+(?:-[HLPXEsx]+\s+)*(["']?)/\1(?=\s|$|[;|&)])(?![^;|&]*-maxdepth\s+[012]\b)""")
LSOF = re.compile(COMMAND + r"lsof\b(?P<args>[^;|&)`]*)")


# RK004: a pgrep -f used as a yes/no "is it running" test (if / ! / && / || / >/dev/null), not a pid listing piped on.
LIVENESS = re.compile(r"(\bif\s+!?\s*|\bwhile\s+!?\s*|\buntil\s+!?\s*|!\s*|&&\s*|\|\|\s*|\{\s*)$")
LIVENESS_AFTER = re.compile(r"^[^|]*?(&&|\|\||;\s*then|\}\s*)")


# RK010: the same question by name alone. Asking for children, a session or a pid file (-P, -g, -s, -F) is another question.
BARE = re.compile(r"(?<![\w-])pgrep\b(?P<args>[^;&|)\n]*)")


HOLDS = re.compile(r"\b(?:exit|return|kill|pkill|killall)\b|^\s*(?:while|until)\b")      # what makes a test a guard: it refuses, holds or waits


def by_name_only(l, lb, after):
    for m in BARE.finditer(l):
        args = m.group("args")
        if lb[m.start():m.start() + 5] != "pgrep" or re.search(r"(^|\s)(-[A-Za-z]*[fPgsF][A-Za-z0-9]*|--full)(\s|=|$)", args):
            continue
        asks = LIVENESS.search(l[:m.start()]) or LIVENESS_AFTER.match(l[m.end():]) or re.search(r">\s*/dev/null|(^|\s)-[A-Za-z]*q\b", args)
        # `if ...; then` alone on its line: what it does stands in the next ones
        if asks and (HOLDS.search(l) or (re.search(r"\bthen\s*$", l) and any(HOLDS.search(x) for x in after))):
            return True
    return False


# RK008: `ssh HOST "... nice $*"` hands the remote shell plain text: what follows the first `;` or `&&` of $* runs outside
# the wrapper (and outside a lock that wraps it). Only a wrapper directly in front of the arguments is flagged; a remote
# command that is the arguments alone (`ssh HOST "$*"`) is meant to be shell text.
SSH = re.compile(r"""(?:^|[;&|(){]|\bthen\b|\bdo\b|\belse\b)\s*(?:exec\s+)?(?:"?/[\w./-]*/)?ssh\b""")
WRAPPED = re.compile(r"""(?<![\w-])(?:nice(?:\s+-n\s*\d+)?|nohup|env(?:\s+[A-Za-z_]\w*=[^\s;&|]*)*|timeout\s+\d+[smhd]?"""
                     r"""|lockf(?:\s+-\w+(?:\s+\d+)?)*\s+[^\s;&|]+|runkit\s+run\b[^;&|\n]*?\s--)\s+(?:\\?")?(?<!\\)\$(?:[*@]|\{[*@]\})""")


# RK009: the exit code of a pipe is that of its last command. grep and test are left out: their code is often what is asked for.
FILTER = r"(?:tail|head|tee|cat|sed|awk|cut|sort|uniq|tr|wc|column|less)"
LASTPIPE = re.compile(r"(?<![|>])\|&?\s*" + FILTER + r"\b(?P<rest>[^|;&]*(?:[0-9]?>&[0-9][^|;&]*)*)(?P<end>$|;|&&|\|\||\)\s*;?|\})")
MAKES_TEXT = re.compile(r"^\s*(?:\w+=)?(?:\$\(|\()?\s*(?:echo|printf|cat|ls|ps|sed|awk|sort|true)\b")
STATUS = re.compile(r"\$\?|\$\{\?\}")


def piped_status(text):
    """-> [(line, severity)] where the code of a filter is taken for the code of the command before it."""
    out, waits = [], 0
    for n, raw in enumerate(text.splitlines(), 1):
        if re.search(r"\bset\s+-\w*o?\s*pipefail|\bset\s+-[A-Za-z]*o\s+pipefail|setopt\s+pipe_?fail", raw, re.I):
            return out
        l = strip_comment(raw)
        if not l.strip():
            continue
        if "runkit-lint: ok" in raw or re.search(r"pipestatus", raw, re.I):
            waits = 0
            continue
        inner = INLINE.search(l)
        for t in [l] + ([inner.group("body")] if inner else []):
            b = blank_quotes(t)
            s = STATUS.search(t)
            if waits == n - 1 and waits and s and not re.search(r"[;|&]", b[:s.start()]):
                out.append((n, "error"))
                break
            hit = None
            for m in LASTPIPE.finditer(b):
                start = max([b.rfind(x, 0, m.start()) for x in (";", "&&", "||", "{", "then ", "do ")] + [-1])
                first = b[max(start, 0):m.start()].lstrip(";&|{ ")
                if MAKES_TEXT.search(re.sub(r"^(?:if|while|until|then|do|!)\s+", "", first)):
                    continue
                if re.search(r"""^\|&?\s*awk\b[^'"]*(?:'[^']*'[^'"]*)*?'[^']*\bexit\b""", t[m.start():]):      # an awk that is the check itself
                    continue
                after = STATUS.search(t, m.end())
                if m.group("end") in ("&&", "||"):
                    hit = hit or "warn"
                elif after and not LASTPIPE.search(b, m.end(), after.start()) and not re.search(r"[;&|]", b[m.end():after.start()].strip()):
                    hit = "error"
                elif re.match(r"(?:if|while|until)\b", first.strip()) and m.group("end").startswith(";"):
                    hit = "error"
                elif m.group("end") == "" and t is l:
                    waits = n
            if hit:
                out.append((n, hit))
                break
    return out


def unquoted_remote(text):
    """-> line numbers of ssh commands with a wrapper in front of the local $* or $@."""
    found, cmd, first = [], [], 0
    for n, raw in enumerate(text.splitlines() + [""], 1):
        if not cmd and raw.lstrip().startswith("#"):
            continue
        first = first or n
        cmd.append(raw)
        if raw.endswith("\\"):
            continue
        whole, at = " ".join(x[:-1] if x.endswith("\\") else x for x in cmd), first
        ok, cmd, first = any("runkit-lint: ok" in x for x in cmd), [], 0
        if ok or "ssh" not in whole:
            continue
        for m in SSH.finditer(blank_quotes(whole.replace('\\"', "__").replace("\\'", "__"))):
            # walk the ssh command to its end, noting what sits inside '...' (there $@ is the remote shell's own)
            q, i, single = None, m.end(), set()
            while i < len(whole):
                c = whole[i]
                if c == "\\" and q != "'":
                    i += 2
                    continue
                if q:
                    if q == "'":
                        single.add(i)
                    if c == q:
                        q = None
                elif c in "'\"":
                    q = c
                elif c in ";|&\n":
                    break
                i += 1
            if any(w.end() - 1 not in single for w in WRAPPED.finditer(whole, m.end(), i)):
                found.append(at)
                break
    return found


def is_shell(path):
    if path.endswith(EXTS):
        return True
    if os.path.splitext(path)[1]:
        return False
    try:
        with open(path, "rb") as f:
            head = f.readline(200)
    except OSError:
        return False
    return head.startswith(b"#!") and re.search(rb"\b(ba|z|da|k)?sh\b", head) is not None


def files(root):
    if os.path.isfile(root):
        yield root
        return
    for d, dirs, fs in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
        for fn in sorted(fs):
            p = os.path.join(d, fn)
            if os.path.getsize(p) < 2000000 and is_shell(p):
                yield p


def strip_comment(l):
    out, q = [], None
    for i, c in enumerate(l):
        if q:
            if c == q:
                q = None
        elif c in "'\"":
            q = c
        elif c == "#" and (i == 0 or l[i - 1] in " \t;"):
            break
        out.append(c)
    return "".join(out)


def blank_quotes(l):
    """The line with the inside of '...' and "..." replaced by spaces (a `while` in a perl one-liner is not a loop)."""
    out, q = [], None
    for c in l:
        if q:
            out.append(" ")
            if c == q:
                q = None
                out[-1] = c
        else:
            out.append(c)
            if c in "'\"":
                q = c
    return "".join(out)


def case_in_substitution(text):
    """-> line numbers of case patterns without a leading "(" inside $( ) (bash 3.2 takes their ")" for the end of $( )."""
    found, i, n = [], 0, len(text)
    stack = []          # "sub" = inside $( ), "(" = a plain parenthesis, "dq" = inside "..."
    cases = []          # open case statements: [depth of stack, state] with state "word" | "pat" | "body"
    heredocs, start = [], True          # start: the next word is at command position
    word = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
    while i < n:
        c, top = text[i], stack[-1] if stack else ""
        if c == "\\":
            i += 2
            continue
        if text.startswith("$((", i):
            j = text.find("))", i + 3)
            i = n if j < 0 else j + 2
            start = False
            continue
        if text.startswith("$(", i):
            stack.append("sub")
            i, start = i + 2, True
            continue
        if top == "dq":
            if c == '"':
                stack.pop()
            i += 1
            continue
        if c == "\n":
            i, start = i + 1, True
            while heredocs:
                end = heredocs.pop(0)
                m = re.compile(r"^\t*%s$" % re.escape(end), re.M).search(text, i)
                i = n if not m else m.end() + 1
            continue
        case = cases[-1] if cases and cases[-1][0] == len(stack) else None
        if c == "#" and (i == 0 or text[i - 1] in " \t\n;("):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if case and case[1] == "pat" and not c.isspace() and not re.match(r"esac\b", text[i:]):
            if "sub" in stack and c != "(":
                found.append(text.count("\n", 0, i) + 1)
            depth, q = 0, ""
            i += c == "("
            while i < n and (q or depth or text[i] != ")"):       # the pattern, to its ")"
                d = text[i]
                if q:
                    q = "" if d == q else q
                elif d in "'\"":
                    q = d
                elif d == "(":
                    depth += 1
                elif d == ")":
                    depth -= 1
                i += 1
            case[1], i, start = "body", i + 1, True
            continue
        if c == "'":
            j = text.find("'", i + 1)
            i, start = n if j < 0 else j + 1, False
            continue
        if c == '"':
            stack.append("dq")
            i, start = i + 1, False
            continue
        if text.startswith("<<", i) and not text.startswith("<<<", i):
            m = re.compile(r"<<-?[ \t]*\\?['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?").match(text, i)
            if m:
                heredocs.append(m.group(1))
                i = m.end()
                continue
        if case and case[1] == "body" and (text.startswith(";;", i) or text.startswith(";&", i)):
            case[1] = "pat"
            i += 3 if text.startswith(";;&", i) else 2
            continue
        if c == "(":
            stack.append("(")
            i, start = i + 1, True
            continue
        if c == ")":
            if stack:
                stack.pop()
            i, start = i + 1, False
            continue
        if c in ";|&{}":
            i, start = i + 1, True
            continue
        m = word.match(text, i)
        if m and (i == 0 or text[i - 1] not in "$-./=_"):
            w = m.group(0)
            if case and case[1] == "word" and w == "in":
                case[1] = "pat"
            elif w == "esac" and case:
                cases.pop()
            elif w == "case" and start:
                cases.append([len(stack), "word"])
            start = w in ("then", "do", "else", "if", "elif", "while", "until", "time")
            i = m.end()
            continue
        if not c.isspace():
            start = False
        i += 1
    return found


def lint_text(text):
    """-> list of (line_no, severity, rule, message)."""
    found, depth = [], 0
    for n, raw in enumerate(text.splitlines(), 1):
        if "runkit-lint: ok" in raw:
            continue
        l = strip_comment(raw)
        if not l.strip():
            continue
        lb = blank_quotes(l)
        opens = len(OPEN.findall(lb))
        closes = len(CLOSE.findall(lb))
        pm = PGREP.search(l)
        # a loop only counts when it opens before the pgrep on the line (`pgrep ... | while read` is not in the loop)
        inloop = depth + len(OPEN.findall(lb[:pm.start()] if pm else lb)) > 0
        if pm:
            m = INLINE.search(l)
            if m and PGREP.search(m.group("body")):
                found.append((n, "error", "RK002", "pgrep -f inside `sh -c`/ssh/nohup/eval text: that process's own command "
                              "line contains the pattern, so it matches itself. Use `runkit wait --pid/--done/--job`."))
            elif inloop:
                found.append((n, "error", "RK001", "pgrep -f in a loop: if this script runs from a command line that contains "
                              "the pattern (bash -c, ssh, a script named after it) the loop never ends. Use `runkit wait`."))
            elif lb[pm.start():pm.start() + 5] == "pgrep" and (LIVENESS.search(l[:pm.start()]) or LIVENESS_AFTER.match(l[pm.end():]) or re.search(r">\s*/dev/null|\s-q\b", l[pm.end():].split("|")[0])):
                found.append((n, "error", "RK004", "pgrep -f as an 'is it running' test: it matches ANY process whose command line "
                              "contains the text, including an agent's or a user's shell that only mentions it, so the test says "
                              "'running' when nothing runs. Use `runkit running --name N [--args RE]` (the name of its file)."))
        if by_name_only(l, lb, [strip_comment(x) for x in text.splitlines()[n:n + 2]]):
            found.append((n, "warn", "RK010", "`pgrep NAME` as a guard asks for a program's name, not for what it does, so it fires for every use "
                          "of that program. Say what it must be doing: `runkit running --name NAME --args RE`."))
        inner = INLINE.search(l)
        finds = [m for m in FINDROOT.finditer(l) if lb[l.index("find", m.start()):][:4] == "find"]     # not quoted text
        if finds or (inner and FINDROOT.search(inner.group("body"))):
            found.append((n, "error", "RK006", "`find /` walks every disk of the machine and can hang on one of them: "
                          "name the directories to search."))
        for where in (lb, inner.group("body") if inner else ""):
            if any(not re.search(r"(?:^|\s)-[A-Za-z]*p", m.group("args")) for m in LSOF.finditer(where)):
                found.append((n, "error", "RK007", "lsof with neither -p nor a time limit never returns while a process "
                              "is stuck in the kernel: `lsof -p PID`, or `timeout 10 lsof ...` and read a timeout as "
                              "'could not tell'."))
                break
        if depth + opens > 0:
            m = PSGREP.search(l)
            if m and not re.match(r"\[.\]", m.group("pat").strip("'\"")) and "grep -v grep" not in l:
                found.append((n, "warn", "RK003", "`ps | grep %s` in a loop matches the grep itself; use [x]pattern or "
                              "`runkit wait`." % m.group("pat")))
        depth = max(0, depth + opens - closes)
    lines = text.splitlines()
    for n in case_in_substitution(text):
        if "runkit-lint: ok" not in lines[n - 1]:
            found.append((n, "error", "RK005", "`case` inside $( ) with a pattern written without its opening \"(\": bash 3.2 "
                          "(the /bin/bash of a Mac) ends the $( ) at that \")\", and `bash -n` does not say so. Write (pattern)."))
    for n in unquoted_remote(text):
        found.append((n, "error", "RK008", "a wrapper in front of $*/$@ in an ssh command: the remote shell splits the text "
                      "again, so whatever follows the first `;` or `&&` runs outside it. Send one quoted word (`printf %q`, "
                      "or the script on stdin)."))
    for n, sev in piped_status(text):
        found.append((n, sev, "RK009", "the exit code of a pipe is that of its last command, not of the check in front of it. Use "
                      "`runkit run --tail N -- CHECK`, `set -o pipefail` or ${PIPESTATUS[0]}."))
    return sorted(found)


def run(roots, strict=False):
    nf = ne = nw = 0
    for root in roots:
        if not os.path.exists(root):
            sys.stderr.write("runkit doctor: no such path: %s\n" % root)
            return 3
        for p in files(root):
            nf += 1
            try:
                text = open(p, errors="replace").read()
            except OSError:
                continue
            for n, sev, rule, msg in lint_text(text):
                if strict and sev == "warn":
                    sev = "error"
                print("%s:%d: %s %s %s" % (p, n, sev.upper(), rule, msg))
                if sev == "error":
                    ne += 1
                else:
                    nw += 1
    print("DOCTOR scripts verdict=%s files=%d errors=%d warnings=%d" % ("FAIL" if ne else "CLEAN", nf, ne, nw))
    return 1 if ne else 0
