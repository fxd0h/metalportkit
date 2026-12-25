"""runkit-fingerprint source: a key over source files that a changed comment or blank line does not move.

For a cache that is built from sources (translated code, compiled shaders): the key changes with the code and with every string, not
with what is said about it. Rust, C, C++, Objective-C, Metal, shell and Python are read; any other file counts whole. So does a file that
this reader is not sure about (a string that does not end, a shell construct it does not follow, __LINE__ or line!()): a key that
moves too often costs time, one that stays when the code changed gives a wrong result. Rust doc comments (///, //!) are part of
the program, a macro can read them; --drop-docs takes them out too. Python docstrings are strings and stay."""
import hashlib, os, re

LANG = {".rs": "rust", ".c": "c", ".h": "c", ".cc": "c", ".cpp": "c", ".hpp": "c", ".m": "c", ".mm": "c", ".metal": "c", ".sh": "sh", ".bash": "sh", ".zsh": "sh", ".py": "py"}
SKIP = (".git", "target", "node_modules", "__pycache__")
KEPT = "\x00"          # stands before each line end inside a string: such a line is no blank line, and its spaces count


class Unsure(Exception):
    pass


def to(s, end, i, escapes=True):
    """The place after the next `end` from i on."""
    while i < len(s):
        if escapes and s[i] == "\\":
            i += 2
        elif s.startswith(end, i):
            return i + len(end)
        else:
            i += 1
    raise Unsure("no end of a string")


def rust(s, i, docs):
    """-> (kind, end) of what starts at i: kind is `comment`, `text` (kept as it is) or None."""
    two = s[i:i + 2]
    if two == "//":
        e = s.find("\n", i)
        doc = s.startswith("//!", i) or (s.startswith("///", i) and not s.startswith("////", i))
        return "text" if doc and docs else "comment", len(s) if e < 0 else e
    if two == "/*":
        doc = s.startswith("/*!", i) or (s.startswith("/**", i) and s[i + 3:i + 4] not in ("*", "/"))
        depth, j = 1, i + 2
        while depth:
            m = re.compile(r"/\*|\*/").search(s, j)
            if not m:
                raise Unsure("no end of a comment")
            depth, j = depth + (1 if m.group() == "/*" else -1), m.end()
        return "text" if doc and docs else "comment", j
    if s[i] in "rbc" and not re.match(r"\w", s[i - 1:i] or " "):
        m = re.compile(r'(?:b|c)?r(#*)"').match(s, i)
        if m:
            return "text", to(s, '"' + m.group(1), m.end(), False)
    if s[i] == '"':
        return "text", to(s, '"', i + 1)
    if s[i] == "'":
        if s[i + 1:i + 2] == "\\":
            return "text", to(s, "'", i + 1)
        if s[i + 2:i + 3] == "'":
            return "text", i + 3
    return None, i + 1                     # a lifetime is code


def c(s, i, docs):
    if s.startswith("//", i):
        e = re.compile(r"(?:\\\r?\n|[^\n])*").match(s, i).end()       # a backslash carries the comment on to the next line
        return "comment", e
    if s.startswith("/*", i):
        return "comment", to(s, "*/", i + 2, False)
    word = re.match(r"\w", s[i - 1:i] or " ")
    if s[i] == "R" or s[i] in "uUL":
        m = None if word else re.compile(r'(?:u8|u|U|L)?R"([^()\\\s]{0,16})\(').match(s, i)
        if m:
            return "text", to(s, ")" + m.group(1) + '"', m.end(), False)
    if s[i] == '"' or (s[i] == "'" and not re.search(r"(?:^|[^\w'])\d[\w']*$", s[max(0, i - 40):i])):      # 1'000 is a number
        e = to(s, s[i], i + 1)
        if re.search(r"(?<!\\)\n", s[i:e].replace("\\\r\n", "")):
            raise Unsure("a string over a line end")
        return "text", e
    return None, i + 1


def py(s, i, docs):
    if s[i] == "#":
        e = s.find("\n", i)
        return "comment", len(s) if e < 0 else e
    if s[i] in "\"'":
        q = s[i] * 3 if s.startswith(s[i] * 3, i) else s[i]
        e = to(s, q, i + len(q))
        prefix = re.search(r"(?:^|\W)([A-Za-z]{0,2})$", s[max(0, i - 3):i])
        if prefix and re.search("[fFtT]", prefix.group(1)):
            body = re.sub(r"\{\{|\}\}", "", s[i:e])
            if body.count("{") != body.count("}"):
                raise Unsure("a quote inside the braces of an f-string")
        if len(q) == 1 and re.search(r"(?<!\\)\n", s[i:e].replace("\\\\", "").replace("\\\r\n", "")):
            raise Unsure("a string over a line end")
        return "text", e
    return None, i + 1


def dquoted(s, i):
    """The end of a shell string "..." that starts at i, with the commands inside it."""
    i += 1
    while i < len(s):
        if s[i] == "\\":
            i += 2
        elif s[i] == '"':
            return i + 1
        elif s.startswith("${", i):
            i = braces(s, i)
        elif s.startswith("$(", i):
            i = command(s, i + 2)
        elif s[i] == "`":
            i = to(s, "`", i + 1)
        else:
            i += 1
    raise Unsure("no end of a string")


def braces(s, i):
    i += 2
    while i < len(s):
        if s[i] == "\\":
            i += 2
        elif s[i] == "}":
            return i + 1
        elif s[i] == '"':
            i = dquoted(s, i)
        elif s[i] == "'":
            raise Unsure("a quote inside ${}")
        elif s.startswith("${", i):
            i = braces(s, i)
        elif s.startswith("$(", i):
            i = command(s, i + 2)
        else:
            i += 1
    raise Unsure("no end of ${")


def command(s, i):
    depth = 1
    while i < len(s):
        if s[i] == "\\":
            i += 2
            continue
        if s.startswith("<<", i) or (s[i] == "#" and s[i - 1] in " \t\n;(") or re.compile(r"\bcase\b").match(s, i):
            raise Unsure("a here-document, a comment or a case inside a string")
        if s[i] == '"':
            i = dquoted(s, i)
        elif s[i] == "'":
            i = to(s, "'", i + 1, False)
        elif s.startswith("${", i):
            i = braces(s, i)
        else:
            depth += {"(": 1, ")": -1}.get(s[i], 0)
            i += 1
            if not depth:
                return i
    raise Unsure("no end of $(")


HERE = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([A-Za-z_][\w.\-]*))")


def sh(s, i, docs):
    if s[i] == "\\":
        return None, i + 2
    if s[i] == "#" and (i == 0 or s[i - 1] in " \t\n;&|()"):
        e = s.find("\n", i)
        return "comment", len(s) if e < 0 else e
    if s[i] == '"':
        return "text", dquoted(s, i)
    if s[i] == "'":
        return "text", to(s, "'", i + 1, s[i - 1:i] == "$")
    if s.startswith("${", i):
        return "text", braces(s, i)
    return None, i + 1


def code(text, lang, docs=True):
    """The text without comments and blank lines. Raises Unsure when it cannot be told what is a comment."""
    if KEPT in text or re.search(r"\b__LINE__\b|\b(?:line|column)!\s*[(\[{]", text):
        raise Unsure("line numbers are part of it")
    step, out, i, wait = {"rust": rust, "c": c, "py": py, "sh": sh}[lang], [], 0, []
    if lang in ("py", "sh"):               # `#!` and the coding line are read by others
        m = re.match(r"#![^\n]*(?:\n|$)", text)
        i = m.end() if m else 0
        m = re.compile(r"[ \t]*#[^\n]*coding[:=][^\n]*(?:\n|$)").match(text, i) if lang == "py" else None
        i = m.end() if m else i
        out.append(text[:i])
    keep = lambda t: out.append(t.replace("\n", KEPT + "\n"))
    while i < len(text):
        if lang == "sh" and text.startswith("<<", i) and not text.startswith("<<<", i) and (i == 0 or text[i - 1] != "<"):
            m = HERE.match(text, i)
            if not m:
                raise Unsure("a here-document")
            wait.append((bool(m.group(1)), m.group(2) or m.group(3) or m.group(4)))
            out.append(m.group())
            i = m.end()
            continue
        if wait and text[i] == "\n":       # the bodies follow this line, word for word
            i += 1
            out.append("\n")
            for tabs, word in wait:
                while True:
                    if i >= len(text):
                        raise Unsure("no end of a here-document")
                    e = text.find("\n", i)
                    e = len(text) if e < 0 else e
                    line = text[i:e]
                    i = e + 1
                    keep(line + "\n")
                    if (line.lstrip("\t") if tabs else line) == word:
                        break
            wait = []
            continue
        kind, e = step(text, i, docs)
        if kind == "text":
            keep(text[i:e])
        elif kind is None:
            out.append(text[i:e])
        else:
            out.append(" ")
        i = e
    if wait:
        raise Unsure("no end of a here-document")
    lines, held = [], False                # held: the line before ended inside a string, so this one starts in it
    for l in "".join(out).split("\n"):
        inside = l.endswith(KEPT)
        l = l if inside else l.rstrip()
        if l or held:
            lines.append(l)
        held = inside
    return "\n".join(lines)


def files_of(paths, exts=()):
    """[(name in the key, path)], sorted; a folder's files are named from the folder on."""
    out = []
    for p in paths:
        if os.path.isdir(p):
            for r, ds, fs in os.walk(p, onerror=fail):
                ds[:] = [d for d in ds if d not in SKIP]
                out += [(os.path.relpath(os.path.join(r, f), p), os.path.join(r, f)) for f in fs if not exts or f.endswith(tuple(exts))]
        else:
            out.append((os.path.basename(p), p))
    return sorted(out)


def fail(e):
    raise e


def digest(path, docs=True):
    """-> (sha256 of the file's code, `` or why it counts whole)."""
    with open(path, "rb") as f:
        raw = f.read()
    lang, why = LANG.get(os.path.splitext(path)[1]), "no language this reads"
    if lang is None and re.match(rb"#![^\n]*\b(?:ba|z|da)?sh\b", raw):
        lang = "sh"
    elif lang is None and re.match(rb"#![^\n]*\bpython", raw):
        lang = "py"
    if lang:
        try:
            return hashlib.sha256(b"code\0" + code(raw.decode("utf8"), lang, docs).encode("utf8")).hexdigest(), ""
        except (Unsure, UnicodeDecodeError) as e:
            why = str(e)
    return hashlib.sha256(b"whole\0" + raw).hexdigest(), why


def cmd(o):
    """-> exit status. o: paths, ext, drop_docs, list."""
    import sys
    try:
        found = files_of(o.paths, [x for x in (o.ext or "").split(",") if x])
        rows = [(name, *digest(p, not o.drop_docs)) for name, p in found]
    except OSError as e:
        sys.stderr.write("runkit-fingerprint source: %s\n" % e)
        return 3
    if not rows:
        sys.stderr.write("runkit-fingerprint source: no file in %s\n" % " ".join(o.paths))
        return 3
    if o.list:
        for name, d, why in rows:
            print("%s\t%s\t%s" % (d[:16], name, "whole: " + why if why else "code"))
    key = hashlib.sha256("".join("%s\0%s\n" % (n, d) for n, d, _ in rows).encode("utf8", "surrogateescape")).hexdigest()[:16]
    print("%s\tfiles=%d whole=%d" % (key, len(rows), sum(bool(w) for _, _, w in rows)))
    return 0
