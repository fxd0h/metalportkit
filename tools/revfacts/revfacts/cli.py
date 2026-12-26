import argparse
import json
import os
import sys
from pathlib import Path

from . import rea
from .addr import format_addr, parse_range
from .db import Db, PromotionError, file_sha256


def _db(args) -> Db:
    path = args.db or os.environ.get("MPK_REVFACTS_DB")
    if not path:
        cands = sorted(Path(".").glob("*.revfacts.sqlite"))
        if len(cands) != 1:
            sys.exit("revfacts: give --db FILE (or set MPK_REVFACTS_DB); found %d *.revfacts.sqlite here" % len(cands))
        path = str(cands[0])
    return Db.open(path)


def _rng(r):
    return "" if r["addr_start"] is None else f" [{format_addr(r['addr_start'])}" + ("" if r["addr_end"] == r["addr_start"] else f"-{format_addr(r['addr_end'])}") + "]"


def _show(res: dict, db: Db):
    for r in res.get("symbols", []):
        print(f"symbol  {format_addr(r['address'])}  {r['kind']:<6} {r['name']}  {r['status']}" + (f"  ({r['role']})" if r["role"] else ""))
    for r in res.get("facts", []):
        n = len(db.provenance_of_fact(r["id"]))
        w = db.withdrawn(r["id"])
        print(("WITHDRAWN " if w else "fact    ") + f"{r['id']}  {r['status']}  [{r['scope']}] {r['statement']}{_rng(r)}  evidence:{n}")
        if w:
            print(f"        {w['date'][:10]}: {w['why']}. " + (f"NOW: {w['now']['id']} {w['now']['status']} {w['now']['statement']}" if w["now"] else "Nothing takes its place"))
    for r in res.get("negatives", []):
        print(f"NEGATIVE searched {r['searched']!r} in {r['scope']}{_rng(r)}: nothing found" + (f"  (limit: {r['coverage']})" if r["coverage"] else ""))
    for r in res.get("questions", []):
        print(f"question {r['id']} {r['status']}: {r['text']}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="revfacts", epilog="exit codes: 0 ok, 1 negative answer, 2 usage, 3 input error (missing or unreadable file, unknown store version), 4 REA missing (import-rea only)", description="Findings database for reverse engineering: one sqlite file per binary.")
    ap.add_argument("--db", help="database file (default: $MPK_REVFACTS_DB or the only *.revfacts.sqlite here)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="create a database for one binary")
    p.add_argument("path", help="where to write the .sqlite file")
    p.add_argument("--binary", help="the binary: its sha256 and file name are read")
    p.add_argument("--name"); p.add_argument("--sha256")

    p = sub.add_parser("add", help="add a symbol, fact or negative")
    ss = p.add_subparsers(dest="what", required=True)
    a = ss.add_parser("symbol"); a.add_argument("address"); a.add_argument("name"); a.add_argument("--kind", default="fn"); a.add_argument("--role", default=""); a.add_argument("--status", default="H", choices=["F", "H"])
    a.add_argument("--tool", default="by-hand"); a.add_argument("--call", default="")
    a = ss.add_parser("fact"); a.add_argument("--json", action="store_true"); a.add_argument("statement"); a.add_argument("--scope", default=""); a.add_argument("--addr", help="address or range: 0x10, 0x10-0x20, 0x10+16")
    a.add_argument("--tool", default="by-hand"); a.add_argument("--call", default=""); a.add_argument("--session", default=""); a.add_argument("--confidence", default="H", choices=["F", "H"])
    a = ss.add_parser("negative", help="searched X, here, found nothing"); a.add_argument("--json", action="store_true"); a.add_argument("searched"); a.add_argument("--scope", default="whole binary"); a.add_argument("--addr"); a.add_argument("--coverage", default="")
    a.add_argument("--tool", default="by-hand"); a.add_argument("--call", default="")

    p = sub.add_parser("evidence", help="attach another independent read to a fact"); p.add_argument("fact"); p.add_argument("--tool", required=True); p.add_argument("--call", required=True); p.add_argument("--session", default=""); p.add_argument("--addr")
    p = sub.add_parser("promote", help="H to F: needs two independent reads"); p.add_argument("fact"); p.add_argument("--force", action="store_true")
    p = sub.add_parser("demote"); p.add_argument("fact")

    p = sub.add_parser("q", help="search names, facts, negatives and questions for text; --at ADDR for an address"); p.add_argument("text", nargs="?"); p.add_argument("--at")
    p.add_argument("--json", action="store_true", help="one JSON object (symbols, facts, negatives, questions); with no text, everything")
    p.add_argument("--words", action="store_true", help="with --json: rows that hold every word of the text, else those that hold most (`match`: all, some, none)")
    p = sub.add_parser("withdraw", help="a fact no longer holds: say why, and what holds instead"); p.add_argument("fact"); p.add_argument("--why", required=True); p.add_argument("--by", help="id of the fact that takes its place")
    p = sub.add_parser("tried", help="was this tried before? facts, negatives, and the lines of notes that hold every word, the last word of each file first")
    p.add_argument("words", nargs="+"); p.add_argument("--notes", action="append", default=[], help="a text file or a folder of .md, .tsv and .txt (also MPK_REVFACTS_NOTES, separated by ':')")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("why", help="show the provenance of a fact"); p.add_argument("fact")
    sub.add_parser("stats")

    p = sub.add_parser("queue", help="question queue"); qs = p.add_subparsers(dest="qcmd", required=True)
    a = qs.add_parser("add"); a.add_argument("text"); qs.add_parser("list"); a = qs.add_parser("answer"); a.add_argument("id", type=int); a.add_argument("fact")

    p = sub.add_parser("import-tsv"); p.add_argument("table", choices=["symbols", "facts", "negatives"]); p.add_argument("file")
    p = sub.add_parser("export-tsv"); p.add_argument("table", choices=["symbols", "facts", "negatives"])

    p = sub.add_parser("import-rea", help="import an Evidence bundle written by REA (needs REA, see `rea-check`)")
    p.add_argument("bundle"); p.add_argument("--assume-rea", action="store_true", help="skip the REA availability check (the bundle was exported elsewhere)")
    p = sub.add_parser("sync-rea", help="push names, fact comments and bookmarks into a reverse-engineering project (delta-only, idempotent)")
    p.add_argument("--config", help="JSON file with any of: prefix, backend, project_dir, project, program, ghidra_home, workdir, marks, plan")
    p.add_argument("--prefix", help="name prefix (default mpk_)"); p.add_argument("--plan", help="use this plan JSON instead of building one from the database")
    p.add_argument("--backend", choices=["plan", "ghidra-headless"]); p.add_argument("--dry-run", action="store_true")
    for k in ("project-dir", "project", "program", "ghidra-home", "workdir"): p.add_argument("--" + k)
    sub.add_parser("rea-check", help="is REA available here?")

    args = ap.parse_args(argv)
    try:
        return _run(args)
    except (FileNotFoundError, FileExistsError) as e:
        print(f"revfacts: {e}", file=sys.stderr)
        sys.exit(3)
    except (ValueError, KeyError, PromotionError) as e:
        sys.exit(f"revfacts: {e}")


def _notes(paths, words):
    """[{file, last, line, earlier}]: per file the LAST line that holds every word, and how many earlier ones there are. A note grows at its
    end, so a correction stands below what it corrects: the last line is the one to read, and the others are never shown as the answer."""
    import datetime
    import re
    files = []
    for p in paths:
        p = Path(p).expanduser()
        if p.is_dir():
            files += [f for f in sorted(p.rglob("*")) if f.suffix in (".md", ".tsv", ".txt") and f.is_file()]
        elif p.is_file():
            files.append(p)
        else:
            raise FileNotFoundError(f"no such note: {p}")
    rx, out = [re.compile(re.escape(w), re.I) for w in words], []
    for f in files:
        hits = [(n, l.strip()) for n, l in enumerate(f.read_text(errors="replace").splitlines(), 1) if all(r.search(l) for r in rx)]
        if hits:
            out.append({"file": str(f), "line": hits[-1][0], "last": hits[-1][1][:600], "earlier": [n for n, _ in hits[:-1]][-20:], "changed": datetime.date.fromtimestamp(f.stat().st_mtime).isoformat()})
    return sorted(out, key=lambda x: x["changed"], reverse=True), len(files)


def _tried(args):
    words = [w for x in args.words for w in x.split()]
    paths = args.notes + [p for p in os.environ.get("MPK_REVFACTS_NOTES", "").split(":") if p]
    try:
        db = _db(args)
    except (SystemExit, FileNotFoundError):
        db = None                                              # notes alone are an answer too
    if db is None and not paths:
        raise ValueError("nothing to look in: give --db or --notes")
    res = db.find_words(" ".join(words))[0:2] if db else ({}, "none")
    facts = [dict(r) for r in res[0].get("facts", [])] if res[1] == "all" else []
    for r in facts:
        r["withdrawn"] = db.withdrawn(r["id"])
    neg = [dict(r) for r in res[0].get("negatives", [])] if res[1] == "all" else []
    notes, n = _notes(paths, words)
    out = {"format": "revfacts.tried", "version": 1, "words": words, "tried": bool(facts or neg or notes), "facts": facts, "negatives": neg, "notes": notes, "files_read": n, "store_read": db is not None}
    if args.json:
        print(json.dumps(out))
    else:
        if db:
            _show({"facts": facts, "negatives": neg}, db)
        for x in notes:
            print(f"note    {x['file']}:{x['line']} ({x['changed']}): {x['last'][:300]}" + (f"   [{len(x['earlier'])} earlier line(s) on it: {', '.join(map(str, x['earlier'][-6:]))}; the last one counts]" if x["earlier"] else ""))
        print(f"TRIED {'yes' if out['tried'] else 'no'} words={'+'.join(words)} facts={len(facts)} negatives={len(neg)} notes={len(notes)} of {n} files store={'read' if db else 'none'}")
    return 0 if out["tried"] else 1


def _run(args):
    if args.cmd == "init":
        if args.binary:
            name, sha = Path(args.binary).name, file_sha256(args.binary)
        elif args.name and args.sha256:
            name, sha = args.name, args.sha256
        else:
            raise ValueError("give --binary FILE, or --name and --sha256")
        db = Db.create(args.path, name, sha)
        print(f"created {args.path} for {db.binary_id}")
        return
    if args.cmd == "rea-check":
        d = rea.detect()
        print(json.dumps(d))
        return 0 if d["available"] else 1
    if args.cmd == "tried":
        return _tried(args)
    db = _db(args)
    c = args.cmd
    if c == "withdraw":
        db.withdraw(args.fact, args.why, args.by); print("withdrawn"); return
    if c == "sync-rea":
        print(_sync(db, args)); return
    if c == "add":
        if args.what == "symbol":
            pid = db.provenance(args.tool, args.call)
            print("changed" if db.add_symbol(args.address, args.name, args.kind, args.role, args.status, pid) else "unchanged")
        elif args.what == "fact":
            pid = db.provenance(args.tool, args.call, session=args.session, confidence=args.confidence)
            fid = db.add_fact(args.statement, args.scope, "F" if args.confidence == "F" else "H", parse_range(args.addr) if args.addr else None, pid)
            print(json.dumps({"id": fid}) if args.json else fid)
        else:
            pid = db.provenance(args.tool, args.call)
            new = db.add_negative(args.searched, args.scope, parse_range(args.addr) if args.addr else None, args.coverage, pid)
            print(json.dumps({"added": bool(new)}) if args.json else ("added" if new else "already there"))
    elif c == "evidence":
        pid = db.provenance(args.tool, args.call, parse_range(args.addr) if args.addr else None, args.session)
        db.add_evidence(args.fact, pid)
        print("ok")
    elif c == "promote":
        db.promote(args.fact, args.force); print("F")
    elif c == "demote":
        db.demote(args.fact); print("H")
    elif c == "q":
        if args.json:
            how = {}
            if args.words and args.text and not args.at:
                res, how["match"], how["words_not_found"] = db.find_words(args.text)
            else:
                res = db.at(args.at) if args.at else db.find(args.text or "")
            out = {k: [dict(r) for r in v] for k, v in res.items()}
            for r in out["facts"]:
                w = db.withdrawn(r["id"])
                if w:
                    r["withdrawn"] = w
            print(json.dumps(dict(out, **how)))
        elif args.at:
            _show(db.at(args.at), db)
        elif args.text:
            _show(db.find(args.text), db)
        else:
            raise ValueError("give text or --at ADDR")
    elif c == "why":
        for r in db.provenance_of_fact(args.fact):
            print(f"{r['date']}  {r['tool']}  {r['call']}  session={r['session']}  conf={r['confidence']}")
    elif c == "stats":
        for k, v in db.stats().items():
            print(f"{k}={v}")
    elif c == "queue":
        if args.qcmd == "add":
            print(db.ask(args.text))
        elif args.qcmd == "list":
            for r in db.questions():
                print(f"{r['id']}  {r['text']}")
        else:
            db.answer(args.id, args.fact); print("answered")
    elif c == "import-tsv":
        print(f"{db.import_tsv(args.file, args.table)} rows written")
    elif c == "export-tsv":
        sys.stdout.write(db.export_tsv(args.table))
    elif c == "import-rea":
        if not args.assume_rea and not rea.detect()["available"] and os.environ.get("MPK_REVFACTS_ASSUME_REA") != "1":
            print("revfacts: REA not found on this machine (see README, Dependencies). The bundle file can still be read with --assume-rea.", file=sys.stderr)
            sys.exit(4)
        print(json.dumps(rea.import_bundle(db, args.bundle)))


def _sync(db, a):
    from . import sync
    cfg = json.loads(Path(a.config).read_text()) if a.config else {}
    g = lambda k, d=None: getattr(a, k, None) or cfg.get(k) or d
    prefix = g("prefix", sync.PREFIX_DEFAULT)
    pf = g("plan")
    plan = json.loads(Path(pf).read_text()) if pf else sync.build_plan(db, prefix, [tuple(m) for m in cfg.get("marks", [])], legacy_prefixes=cfg.get("legacy_prefixes", []))
    if not pf:
        plan["prefix"] = prefix
    elif cfg.get("legacy_prefixes"):
        plan["legacy_prefixes"] = cfg["legacy_prefixes"]
    backend = g("backend", "plan")
    if backend == "plan":
        return json.dumps(plan)
    need = [k for k in ("project_dir", "project", "program", "ghidra_home") if not g(k)]
    if need:
        raise ValueError("ghidra-headless needs " + ", ".join(need))
    return sync.run_headless(plan, g("workdir", "rfsync-work"), g("project_dir"), g("project"), g("program"), g("ghidra_home"), a.dry_run)


if __name__ == "__main__":
    sys.exit(main())
