"""Change one entry of a JSON settings file and leave every other byte as it is: order, comments, spacing. Stdlib only, Python >= 3.9.

  d = Doc(text, comments=True)      ValueError when the text is not JSON (comments=True also takes // and /* */ comments and trailing commas)
  d.get(path, default)              path: keys and list indexes
  d.set(path, value)                replace a value, or add the member (and the objects above it that are missing) at the end
  d.append(path, value)             add an item at the end of a list (made when missing)
  d.remove(path)                    take a member or an item out
  d.text                            the text now
An empty text counts as {}."""
import json
import re

WS = " \t\r\n\ufeff"
SCALAR = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null")


class Node:
    __slots__ = ("start", "end", "value", "kids")       # kids: [(key or index, start of the key, Node)]; None for a scalar

    def __init__(self, start):
        self.start, self.end, self.value, self.kids = start, start, None, None


class Doc:
    def __init__(self, text, comments=False):
        self.comments = comments
        self.text = text if text.strip(WS) else "{}\n"
        self._parse()

    # ---- reading
    def _bad(self, i, what):
        raise ValueError("line %d: %s" % (self.text.count("\n", 0, i) + 1, what))

    def _skip(self, i):
        t = self.text
        while i < len(t):
            if t[i] in WS:
                i += 1
            elif self.comments and t.startswith("//", i):
                n = t.find("\n", i)
                i = len(t) if n < 0 else n
            elif self.comments and t.startswith("/*", i):
                n = t.find("*/", i + 2)
                if n < 0:
                    self._bad(i, "a comment without its end")
                i = n + 2
            else:
                break
        return i

    def _parse(self):
        self.root = self._node(self._skip(0))
        i = self._skip(self.root.end)
        if i != len(self.text):
            self._bad(i, "text after the end of the document")

    def _string(self, i):
        try:
            return json.decoder.scanstring(self.text, i + 1, True)
        except ValueError as e:
            self._bad(i, "bad string (%s)" % e)

    def _node(self, i):
        t, n = self.text, Node(i)
        c = t[i:i + 1]
        if c == '"':
            n.value, n.end = self._string(i)
        elif c in ("{", "["):
            obj, close = c == "{", "}" if c == "{" else "]"
            n.kids, n.value, i = [], {} if obj else [], self._skip(i + 1)
            while t[i:i + 1] != close:
                at = i
                if obj:
                    if t[i:i + 1] != '"':
                        self._bad(i, "a key in double quotes is expected")
                    key, i = self._string(i)
                    i = self._skip(i)
                    if t[i:i + 1] != ":":
                        self._bad(i, "`:` is expected")
                    i = self._skip(i + 1)
                else:
                    key = len(n.kids)
                kid = self._node(i)
                n.kids.append((key, at, kid))
                if obj:
                    n.value[key] = kid.value
                else:
                    n.value.append(kid.value)
                i = self._skip(kid.end)
                if t[i:i + 1] == ",":
                    i = self._skip(i + 1)
                    if t[i:i + 1] == close and not self.comments:
                        self._bad(i, "a comma before the end")
                elif t[i:i + 1] != close:
                    self._bad(i, "`,` or `%s` is expected" % close)
            n.end = i + 1
        else:
            m = SCALAR.match(t, i)
            if not m:
                self._bad(i, "a value is expected")
            n.value, n.end = json.loads(m.group()), m.end()
        return n

    def _find(self, path):
        n = self.root
        for p in path:
            n = next((k for key, _, k in reversed(n.kids or []) if key == p), None)
            if n is None:
                return None
        return n

    def get(self, path, default=None):
        n = self._find(path)
        return default if n is None else n.value

    def has(self, path):
        return self._find(path) is not None

    # ---- writing
    def _line_indent(self, i):
        s = self.text.rfind("\n", 0, i) + 1
        return re.match(r"[ \t]*", self.text[s:]).group()

    def _unit(self):
        for n in (self.root,):
            for _, at, _k in n.kids or []:
                w = self._line_indent(at)
                if w:
                    return w
        return "  "

    def _dump(self, value, indent, flat):
        if flat:
            return json.dumps(value, ensure_ascii=False)
        return json.dumps(value, ensure_ascii=False, indent=self._unit()).replace("\n", "\n" + indent)

    def _put(self, edits):
        """edits: [(start, end, new text)] that do not overlap."""
        for a, b, s in sorted(edits, reverse=True):
            self.text = self.text[:a] + s + self.text[b:]
        self._parse()

    def _add(self, n, key, value):
        t = self.text
        name = "" if key is None else json.dumps(key, ensure_ascii=False) + ": "
        flat = bool(n.kids) and "\n" not in t[n.start:n.end]
        if not n.kids:
            base = self._line_indent(n.start)
            inner = base + self._unit()
            if t[n.start + 1:n.end - 1].strip(WS):                # only a comment inside: keep it
                at = n.end - 1
                while t[at - 1] in " \t":
                    at -= 1
                lead = "" if t[at - 1] == "\n" else "\n"
                return self._put([(at, n.end - 1, lead + inner + name + self._dump(value, inner, False) + "\n" + base)])
            return self._put([(n.start + 1, n.end - 1, "\n" + inner + name + self._dump(value, inner, False) + "\n" + base)])
        _, first, _k = n.kids[-1]
        last = n.kids[-1][2]
        indent = self._line_indent(first)
        comma = self._skip(last.end)
        trailing = t[comma:comma + 1] == ","
        after = comma + 1 if trailing else last.end
        m = re.compile(r"[ \t]*(?://[^\n]*|/\*[^\n]*?\*/[ \t]*(?=\r?\n))").match(t, after) if self.comments else None
        at = m.end() if m else after                              # behind a comment that belongs to the last line
        body = name + self._dump(value, indent, flat)
        new = " " + body if flat else "\n" + indent + body
        if trailing:
            return self._put([(at, at, new + ",")])
        return self._put([(last.end, last.end, "," + ("" if m else new))] + ([(at, at, new)] if m else []))

    def set(self, path, value):
        n = self._find(path)
        if n is not None:
            if n.value != value:
                flat = n.kids is not None and "\n" not in self.text[n.start:n.end] and bool(n.kids)
                self._put([(n.start, n.end, self._dump(value, self._line_indent(n.start), flat))])
            return
        for i in range(len(path) - 1, -1, -1):                    # the deepest object that is there
            p = self._find(path[:i])
            if p is not None:
                break
        if not isinstance(p.value, dict):
            raise ValueError("%s is not an object" % (".".join(map(str, path[:i])) or "the document"))
        for k in reversed(path[i + 1:]):
            value = {k: value}
        self._add(p, path[i], value)

    def append(self, path, value):
        n = self._find(path)
        if n is None:
            return self.set(path, [value])
        if not isinstance(n.value, list):
            raise ValueError("%s is not a list" % ".".join(map(str, path)))
        self._add(n, None, value)

    def remove(self, path):
        n, parent = self._find(path), self._find(path[:-1])
        if n is None:
            return
        t = self.text
        k = next(i for i, (_, _, kid) in enumerate(parent.kids) if kid is n)
        at = parent.kids[k][1]
        if len(parent.kids) == 1 and not t[parent.start + 1:at].strip(WS):
            after = self._skip(n.end)
            after = after + 1 if t[after:after + 1] == "," else n.end
            if not t[after:parent.end - 1].strip(WS):
                return self._put([(parent.start + 1, parent.end - 1, "")])
        comma = self._skip(n.end)
        edits, end = [], n.end
        if t[comma:comma + 1] == ",":
            if t[n.end:comma].strip(WS):
                edits.append((comma, comma + 1, ""))
            else:
                end = comma + 1
        elif k:                                                   # the last one: the comma before it goes too
            before = self._skip(parent.kids[k - 1][2].end)
            edits.append((before, before + 1, ""))
        start = at
        while start and t[start - 1] in " \t":
            start -= 1
        if start and t[start - 1] == "\n":                        # a line of its own: the whole line goes
            start -= 1
            if start and t[start - 1] == "\r":
                start -= 1
        else:
            start = at
            while k + 1 < len(parent.kids) and t[end:end + 1] == " ":
                end += 1
            while k + 1 == len(parent.kids) and t[start - 1] == " ":
                start -= 1
        self._put(edits + [(start, end, "")])
