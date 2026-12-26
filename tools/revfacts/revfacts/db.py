"""One sqlite file per target binary."""
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Iterable, Optional

from .addr import Range, format_addr, parse_addr, parse_range

SCHEMA_VERSION = 1
STATUSES = ("F", "H")  # F = proven (two independent reads, or observed by a tool), H = hypothesis

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE provenance(
  id INTEGER PRIMARY KEY,
  tool TEXT NOT NULL,              -- 'rea:search_strings', 'ghidra', 'by-hand', ...
  call TEXT NOT NULL DEFAULT '',   -- the call or command, as text
  addr_start INTEGER, addr_end INTEGER,   -- range examined, if any
  session TEXT NOT NULL DEFAULT '',  -- a tool's own id for the result (an evidence id, a run id)
  evidence_file TEXT NOT NULL DEFAULT '',
  confidence TEXT NOT NULL DEFAULT 'H' CHECK (confidence IN ('F','H')),
  date TEXT NOT NULL,
  UNIQUE(tool, call, session, addr_start, addr_end)
);
CREATE TABLE symbol(
  id INTEGER PRIMARY KEY,
  address INTEGER NOT NULL,
  kind TEXT NOT NULL DEFAULT 'fn',   -- fn, data, string, vtable, ... (free text)
  name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'H' CHECK (status IN ('F','H')),
  provenance_id INTEGER REFERENCES provenance(id),
  date TEXT NOT NULL,
  UNIQUE(address, kind)
);
CREATE TABLE fact(
  id TEXT PRIMARY KEY,               -- sha1(scope + statement)[:12]
  scope TEXT NOT NULL DEFAULT '',    -- free-text area: 'loader', 'network', ...
  statement TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'H' CHECK (status IN ('F','H')),
  addr_start INTEGER, addr_end INTEGER,
  date TEXT NOT NULL
);
CREATE TABLE fact_evidence(           -- the reads that support a fact; two independent ones allow F
  fact_id TEXT NOT NULL REFERENCES fact(id),
  provenance_id INTEGER NOT NULL REFERENCES provenance(id),
  PRIMARY KEY(fact_id, provenance_id)
);
CREATE TABLE negative(                -- searched X, here, found nothing
  id INTEGER PRIMARY KEY,
  searched TEXT NOT NULL,
  scope TEXT NOT NULL DEFAULT 'whole binary',
  addr_start INTEGER, addr_end INTEGER,
  coverage TEXT NOT NULL DEFAULT '', -- what the search could not see (a tool's stated limits)
  provenance_id INTEGER REFERENCES provenance(id),
  date TEXT NOT NULL,
  UNIQUE(searched, scope, addr_start, addr_end)
);
CREATE TABLE question(
  id INTEGER PRIMARY KEY,
  text TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','answered')),
  answer_fact TEXT REFERENCES fact(id),
  asked TEXT NOT NULL, answered TEXT
);
CREATE INDEX symbol_name ON symbol(name);
CREATE INDEX fact_addr ON fact(addr_start, addr_end);
"""


def now() -> str:
    return time.strftime("%Y-%m-%d")


def file_sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class PromotionError(Exception):
    pass


class Db:
    def __init__(self, path):
        self.path = str(path)
        self.con = sqlite3.connect(self.path)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys=ON")

    # -- creation -------------------------------------------------------------------------------
    @classmethod
    def create(cls, path, name: str, sha256: str) -> "Db":
        if Path(path).exists():
            raise FileExistsError(path)
        sha256 = sha256.lower()
        if len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256):
            raise ValueError("binary id needs a 64-digit sha256")
        db = cls(path)
        db.con.executescript(SCHEMA)
        for k, v in (("format", "revfacts.store"), ("schema_version", str(SCHEMA_VERSION)), ("binary_name", name), ("binary_sha256", sha256)):
            db.con.execute("INSERT INTO meta VALUES(?,?)", (k, v))
        db.con.commit()
        return db

    @classmethod
    def open(cls, path) -> "Db":
        if not Path(path).exists():
            raise FileNotFoundError(path)
        db = cls(path)
        f = db.meta("format")
        if f is not None and f != "revfacts.store":
            raise RuntimeError(f"{path}: format {f!r} is not revfacts.store")
        v = db.meta("schema_version")
        if v != str(SCHEMA_VERSION):
            raise RuntimeError(f"{path}: schema version {v!r}, this revfacts reads {SCHEMA_VERSION}")
        return db

    def meta(self, key: str) -> Optional[str]:
        r = self.con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    @property
    def binary_id(self) -> str:
        return f"{self.meta('binary_name')}@{self.meta('binary_sha256')[:12]}"

    # -- writes ---------------------------------------------------------------------------------
    def provenance(self, tool: str, call: str = "", rng: Optional[Range] = None, session: str = "",
                   evidence_file: str = "", confidence: str = "H") -> int:
        a, b = (rng.start, rng.end) if rng else (None, None)
        row = self.con.execute(
            "SELECT id FROM provenance WHERE tool=? AND call=? AND session=? AND addr_start IS ? AND addr_end IS ?",
            (tool, call, session, a, b)).fetchone()
        if row:
            return row[0]
        cur = self.con.execute(
            "INSERT INTO provenance(tool,call,addr_start,addr_end,session,evidence_file,confidence,date) VALUES(?,?,?,?,?,?,?,?)",
            (tool, call, a, b, session, evidence_file, confidence, now()))
        return cur.lastrowid

    def add_symbol(self, address, name: str, kind: str = "fn", role: str = "", status: str = "H",
                   provenance_id: Optional[int] = None) -> bool:
        """Insert or update the symbol at (address, kind). Returns True if something changed."""
        a = parse_addr(address)
        _check_status(status)
        old = self.con.execute("SELECT name, role, status FROM symbol WHERE address=? AND kind=?", (a, kind)).fetchone()
        if old:
            new = (name, role or old["role"], status)
            if tuple(old) == new:
                return False
            self.con.execute("UPDATE symbol SET name=?, role=?, status=?, provenance_id=COALESCE(?, provenance_id), date=? WHERE address=? AND kind=?",
                             (*new, provenance_id, now(), a, kind))
        else:
            self.con.execute("INSERT INTO symbol(address,kind,name,role,status,provenance_id,date) VALUES(?,?,?,?,?,?,?)",
                             (a, kind, name, role, status, provenance_id, now()))
        self.con.commit()
        return True

    @staticmethod
    def fact_id(scope: str, statement: str) -> str:
        return hashlib.sha1(f"{scope}\n{statement}".encode()).hexdigest()[:12]

    def add_fact(self, statement: str, scope: str = "", status: str = "H", rng: Optional[Range] = None,
                 provenance_id: Optional[int] = None) -> str:
        _check_status(status)
        fid = self.fact_id(scope, statement)
        a, b = (rng.start, rng.end) if rng else (None, None)
        if self.con.execute("SELECT 1 FROM fact WHERE id=?", (fid,)).fetchone() is None:
            self.con.execute("INSERT INTO fact(id,scope,statement,status,addr_start,addr_end,date) VALUES(?,?,?,?,?,?,?)",
                             (fid, scope, statement, "H", a, b, now()))
            # F on creation only when the provenance itself is tool-observed (confidence F); otherwise the fact
            # starts as H and `promote` is the way to F.
            if status == "F" and provenance_id is not None and self._prov_conf(provenance_id) == "F":
                self.con.execute("UPDATE fact SET status='F' WHERE id=?", (fid,))
        if provenance_id is not None:
            self.con.execute("INSERT OR IGNORE INTO fact_evidence VALUES(?,?)", (fid, provenance_id))
        self.con.commit()
        return fid

    def _prov_conf(self, pid: int) -> str:
        return self.con.execute("SELECT confidence FROM provenance WHERE id=?", (pid,)).fetchone()[0]

    def add_evidence(self, fact_id: str, provenance_id: int) -> None:
        self._need_fact(fact_id)
        self.con.execute("INSERT OR IGNORE INTO fact_evidence VALUES(?,?)", (fact_id, provenance_id))
        self.con.commit()

    def promote(self, fact_id: str, force: bool = False) -> None:
        """H to F. Needs two independent reads: two evidence rows whose (tool, call) differ. `force` skips the check."""
        self._need_fact(fact_id)
        n = self.con.execute(
            "SELECT COUNT(DISTINCT p.tool || '|' || p.call) FROM fact_evidence e JOIN provenance p ON p.id=e.provenance_id WHERE e.fact_id=?",
            (fact_id,)).fetchone()[0]
        if n < 2 and not force:
            raise PromotionError(f"fact {fact_id} has {n} independent read(s); needs 2 (add evidence, or use --force)")
        self.con.execute("UPDATE fact SET status='F' WHERE id=?", (fact_id,))
        self.con.commit()

    def demote(self, fact_id: str) -> None:
        self._need_fact(fact_id)
        self.con.execute("UPDATE fact SET status='H' WHERE id=?", (fact_id,))
        self.con.commit()

    # A store made before this table has none: it is made at the first withdrawal, and its absence means that nothing was withdrawn.
    def withdraw(self, fact_id: str, why: str, by: Optional[str] = None) -> None:
        """The claim no longer holds; `by` = the fact that takes its place. It stays readable, but is never shown without this."""
        self._need_fact(fact_id)
        if by is not None:
            self._need_fact(by)
            seen = by
            while seen:                                    # a chain that comes back to itself would hide the valid one
                if seen == fact_id:
                    raise ValueError(f"{by} was itself replaced by {fact_id}")
                w = self.withdrawn(seen)
                seen = w["by_id"] if w else None
        self.con.execute("CREATE TABLE IF NOT EXISTS withdrawn(fact_id TEXT PRIMARY KEY REFERENCES fact(id), by_id TEXT REFERENCES fact(id), why TEXT NOT NULL, date TEXT NOT NULL)")
        self.con.execute("INSERT OR REPLACE INTO withdrawn VALUES(?,?,?,?)", (fact_id, by, why, now()))
        self.con.commit()

    def withdrawn(self, fact_id: str):
        """{by_id, why, date, now} or None; `now` = the statement that holds today, at the end of the chain."""
        if not self.con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='withdrawn'").fetchone():
            return None
        r = self.con.execute("SELECT * FROM withdrawn WHERE fact_id=?", (fact_id,)).fetchone()
        if r is None:
            return None
        out, at = {"by_id": r["by_id"], "why": r["why"], "date": r["date"], "now": None}, r["by_id"]
        while at:
            nxt = self.con.execute("SELECT by_id FROM withdrawn WHERE fact_id=?", (at,)).fetchone()
            if nxt is None:
                f = self.con.execute("SELECT id, statement, status, date FROM fact WHERE id=?", (at,)).fetchone()
                out["now"] = dict(f)
                break
            at = nxt["by_id"]
        return out

    def _need_fact(self, fid: str):
        if self.con.execute("SELECT 1 FROM fact WHERE id=?", (fid,)).fetchone() is None:
            raise KeyError(f"no fact {fid}")

    def add_negative(self, searched: str, scope: str = "whole binary", rng: Optional[Range] = None,
                     coverage: str = "", provenance_id: Optional[int] = None) -> bool:
        a, b = (rng.start, rng.end) if rng else (None, None)
        if self.con.execute("SELECT 1 FROM negative WHERE searched=? AND scope=? AND addr_start IS ? AND addr_end IS ?", (searched, scope, a, b)).fetchone():
            return False
        self.con.execute("INSERT INTO negative(searched,scope,addr_start,addr_end,coverage,provenance_id,date) VALUES(?,?,?,?,?,?,?)",
                         (searched, scope, a, b, coverage, provenance_id, now()))
        self.con.commit()
        return True

    # -- questions ------------------------------------------------------------------------------
    def ask(self, text: str) -> int:
        self.con.execute("INSERT OR IGNORE INTO question(text, asked) VALUES(?,?)", (text, now()))
        self.con.commit()
        return self.con.execute("SELECT id FROM question WHERE text=?", (text,)).fetchone()[0]

    def answer(self, qid: int, fact_id: str) -> None:
        self._need_fact(fact_id)
        n = self.con.execute("UPDATE question SET status='answered', answer_fact=?, answered=? WHERE id=?", (fact_id, now(), qid)).rowcount
        if not n:
            raise KeyError(f"no question {qid}")
        self.con.commit()

    def questions(self, status: Optional[str] = "open"):
        q = "SELECT * FROM question" + (" WHERE status=?" if status else "") + " ORDER BY id"
        return self.con.execute(q, (status,) if status else ()).fetchall()

    # -- queries --------------------------------------------------------------------------------
    def find(self, text: str):
        """Case-insensitive substring search over symbol names/roles, fact statements/scopes, negatives and questions."""
        like = f"%{text.lower()}%"
        c = self.con
        return {
            "symbols": c.execute("SELECT * FROM symbol WHERE lower(name) LIKE ? OR lower(role) LIKE ? ORDER BY address", (like, like)).fetchall(),
            "facts": c.execute("SELECT * FROM fact WHERE lower(statement) LIKE ? OR lower(scope) LIKE ? ORDER BY scope, id", (like, like)).fetchall(),
            "negatives": c.execute("SELECT * FROM negative WHERE lower(searched) LIKE ? OR lower(scope) LIKE ? ORDER BY id", (like, like)).fetchall(),
            "questions": c.execute("SELECT * FROM question WHERE lower(text) LIKE ? ORDER BY id", (like,)).fetchall(),
        }

    def find_words(self, text: str):
        """find() for a question in words: rows that hold every word; with none, the rows that hold most of them.
        Returns (result as of find(), "all" | "some" | "none", the words found nowhere)."""
        words = list(dict.fromkeys(w for w in re.split(r"[^0-9A-Za-z_:.$-]+", text) if len(w.strip(".:-")) > 1)) or [text]
        hits, absent = {}, []
        for w in words:
            before = sum(n for _, n in hits.values())
            for kind, rows in self.find(w.strip(".:-")).items():
                for r in rows:
                    k = (kind, tuple(r))
                    hits[k] = (r, hits[k][1] + 1 if k in hits else 1)
            if sum(n for _, n in hits.values()) == before:
                absent.append(w)
        best = max((n for _, n in hits.values()), default=0)
        out = {"symbols": [], "facts": [], "negatives": [], "questions": []}
        for (kind, _), (r, n) in hits.items():
            if n == best:
                out[kind].append(r)
        return out, "none" if not best else "all" if best == len(words) else "some", absent

    def at(self, address):
        """Everything that mentions this address: symbols at it, facts and negatives whose range covers it."""
        a = parse_addr(address)
        c = self.con
        return {
            "symbols": c.execute("SELECT * FROM symbol WHERE address=?", (a,)).fetchall(),
            "facts": c.execute("SELECT * FROM fact WHERE addr_start<=? AND addr_end>=?", (a, a)).fetchall(),
            "negatives": c.execute("SELECT * FROM negative WHERE addr_start<=? AND addr_end>=?", (a, a)).fetchall(),
        }

    def provenance_of_fact(self, fact_id: str):
        return self.con.execute("SELECT p.* FROM fact_evidence e JOIN provenance p ON p.id=e.provenance_id WHERE e.fact_id=? ORDER BY p.id", (fact_id,)).fetchall()

    def stats(self) -> dict:
        c = self.con
        one = lambda q: c.execute(q).fetchone()[0]
        return {
            "binary": self.binary_id,
            "symbols": one("SELECT COUNT(*) FROM symbol"),
            "facts": one("SELECT COUNT(*) FROM fact"),
            "facts_proven": one("SELECT COUNT(*) FROM fact WHERE status='F'"),
            "negatives": one("SELECT COUNT(*) FROM negative"),
            "provenance": one("SELECT COUNT(*) FROM provenance"),
            "questions_open": one("SELECT COUNT(*) FROM question WHERE status='open'"),
        }

    # -- TSV ------------------------------------------------------------------------------------
    def import_tsv(self, path, table: str) -> int:
        """Header line names the columns. symbols: address,name[,kind,role,status]; facts: statement[,scope,status,addr];
        negatives: searched[,scope,addr,coverage]. Returns rows written."""
        import csv
        n = 0
        with open(path, newline="") as f:
            rd = csv.DictReader(f, delimiter="\t")
            pid = self.provenance("tsv-import", Path(path).name, evidence_file=Path(path).name)
            for row in rd:
                row = {k: (v or "").strip() for k, v in row.items() if k}
                if table == "symbols":
                    n += self.add_symbol(row["address"], row["name"], row.get("kind") or "fn", row.get("role", ""), row.get("status") or "H", pid)
                elif table == "facts":
                    rng = parse_range(row["addr"]) if row.get("addr") else None
                    before = self.con.total_changes
                    self.add_fact(row["statement"], row.get("scope", ""), row.get("status") or "H", rng, pid)
                    n += self.con.total_changes > before
                elif table == "negatives":
                    rng = parse_range(row["addr"]) if row.get("addr") else None
                    n += self.add_negative(row["searched"], row.get("scope") or "whole binary", rng, row.get("coverage", ""), pid)
                else:
                    raise ValueError("table must be symbols, facts or negatives")
        return n

    def export_tsv(self, table: str) -> str:
        cols = {
            "symbols": ("address", "name", "kind", "role", "status"),
            "facts": ("id", "scope", "statement", "status", "addr"),
            "negatives": ("searched", "scope", "addr", "coverage"),
        }[table]
        out = ["\t".join(cols)]
        if table == "symbols":
            for r in self.con.execute("SELECT * FROM symbol ORDER BY address, kind"):
                out.append("\t".join([format_addr(r["address"]), r["name"], r["kind"], r["role"], r["status"]]))
        elif table == "facts":
            for r in self.con.execute("SELECT * FROM fact ORDER BY scope, id"):
                out.append("\t".join([r["id"], r["scope"], r["statement"].replace("\t", " ").replace("\n", " "), r["status"], _rng(r)]))
        else:
            for r in self.con.execute("SELECT * FROM negative ORDER BY id"):
                out.append("\t".join([r["searched"], r["scope"], _rng(r), r["coverage"].replace("\t", " ").replace("\n", " ")]))
        return "\n".join(out) + "\n"


def _rng(r) -> str:
    return "" if r["addr_start"] is None else str(Range(r["addr_start"], r["addr_end"]))


def _check_status(s: str):
    if s not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}")
