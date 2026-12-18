"""Generic address format: hex with 0x, or decimal; ranges as A-B (inclusive), A..B, or A+LEN.
Stored as integers; printed as 0x<hex>. An address means a virtual address or file offset of the target:
the database does not interpret it, it only stores and compares."""
import re
from typing import NamedTuple

_NUM = r"(?:0[xX][0-9a-fA-F_]+|[0-9]+)"
_RANGE = re.compile(rf"^\s*({_NUM})\s*(?:(-|\.\.|\+)\s*({_NUM}))?\s*$")


class Range(NamedTuple):
    start: int
    end: int  # inclusive

    def __contains__(self, a):
        return self.start <= a <= self.end

    def __str__(self):
        return format_addr(self.start) if self.start == self.end else f"{format_addr(self.start)}-{format_addr(self.end)}"


def parse_addr(text) -> int:
    t = str(text).strip().replace("_", "")
    if not re.fullmatch(_NUM.replace("_", ""), t):
        raise ValueError(f"not an address: {text!r}")
    return int(t, 16) if t[:2].lower() == "0x" else int(t)


def format_addr(a: int) -> str:
    return f"0x{a:x}"


def parse_range(text) -> Range:
    m = _RANGE.match(str(text).replace("_", ""))
    if not m:
        raise ValueError(f"not an address or range: {text!r}")
    a = parse_addr(m.group(1))
    if m.group(2) is None:
        return Range(a, a)
    b = parse_addr(m.group(3))
    end = a + b - 1 if m.group(2) == "+" else b
    if end < a or (m.group(2) == "+" and b == 0):
        raise ValueError(f"empty or reversed range: {text!r}")
    return Range(a, end)
