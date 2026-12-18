"""Push a revfacts database (or a plan file) into a reverse-engineering project: names, comments, bookmarks.

Generic: nothing here knows the target. The name prefix is a setting (default PREFIX_DEFAULT); a project config
(a JSON file given with --config) can set it and the other options.

Two steps:
  1. build_plan(): symbols -> names (prefix + name), facts -> comments tagged "[rf <id>] <text>", marks -> bookmarks.
     A plan can also be written by another producer (JSON, same shape) and passed with --plan.
  2. a backend applies it, delta-only and idempotent:
       plan             print/write the plan JSON; delta() against a dump of what the project has, for clients that
                        apply it themselves (for instance REA MCP set_addresses_names / set_comment).
       ghidra-headless  run RfSync.java with Ghidra's analyzeHeadless on a saved project (persists; the project must be idle).
Names that the project already has and that are neither default, nor start with the prefix, nor with a legacy prefix (an old prefix you are migrating away from; those are renamed) are conflicts: kept, and listed."""
import json
import re
import subprocess
from pathlib import Path
from typing import Optional

from .addr import format_addr

PREFIX_DEFAULT = "mpk_"
COMMENT_MAX = 200
HERE = Path(__file__).resolve().parent


def safe_name(prefix: str, name: str) -> str:
    return prefix + re.sub(r"[^A-Za-z0-9_]", "_", name)


def tag(fact_id: str) -> str:
    return f"[rf {fact_id}]"


def build_plan(db, prefix: str = PREFIX_DEFAULT, marks=(), comment_max: int = COMMENT_MAX, legacy_prefixes=()) -> dict:
    """marks: iterable of (address, label). Symbols with an empty name are skipped."""
    names = {}
    for r in db.con.execute("SELECT address, name FROM symbol WHERE name != '' ORDER BY address, id"):
        names[format_addr(r["address"])] = safe_name(prefix, r["name"])
    comments = []
    for r in db.con.execute("SELECT id, statement, addr_start FROM fact WHERE addr_start IS NOT NULL ORDER BY id"):
        comments.append({"tag": tag(r["id"]), "address": format_addr(r["addr_start"]), "text": r["statement"][:comment_max]})
    return {"prefix": prefix, "names": names, "comments": comments,
            "marks": [{"address": a, "label": l} for a, l in marks], "legacy_prefixes": list(legacy_prefixes)}


def delta(plan: dict, current: dict) -> dict:
    """current = {"names": {addr: name}, "comments": {addr: text}, "marks": {addr: label}} as the project holds them.
    Returns only what must be written, plus conflicts. Running it again after applying gives an empty delta."""
    prefix = plan["prefix"]
    ours = (prefix, *plan.get("legacy_prefixes", []))
    cn, cc, cm = current.get("names", {}), current.get("comments", {}), current.get("marks", {})
    out = {"names": {}, "comments": [], "marks": [], "conflicts": []}
    for a, n in plan["names"].items():
        have = cn.get(a)
        if have == n:
            continue
        if have and not have.startswith(ours) and not re.match(r"^(FUN|DAT|LAB|SUB|PTR|UNK|EXT|thunk_FUN|switchD|caseD)_", have):
            out["conflicts"].append({"address": a, "have": have, "want": n})
        else:
            out["names"][a] = n
    for c in plan["comments"]:
        if c["tag"] not in cc.get(c["address"], ""):
            out["comments"].append(c)
    for m in plan["marks"]:
        if cm.get(m["address"]) != m["label"]:
            out["marks"].append(m)
    return out


def write_tsvs(plan: dict, d: Path) -> dict:
    d.mkdir(parents=True, exist_ok=True)
    cl = lambda s: str(s).replace("\t", " ").replace("\n", " ")
    p = {"names": d / "names.tsv", "comments": d / "comments.tsv", "marks": d / "marks.tsv", "conflicts": d / "conflicts.tsv"}
    p["names"].write_text("".join(f"{a}\t{cl(n)}\n" for a, n in plan["names"].items()))
    p["comments"].write_text("".join(f"{c['tag']}\t{c['address']}\t{cl(c['text'])}\n" for c in plan["comments"]))
    p["marks"].write_text("".join(f"{m['address']}\t{cl(m['label'])}\n" for m in plan["marks"]))
    return p


def headless_command(plan: dict, files: dict, project_dir, project, program, ghidra_home, dry_run: bool) -> list:
    return [str(Path(ghidra_home) / "support" / "analyzeHeadless"), str(project_dir), project, "-process", program, "-noanalysis",
            "-scriptPath", str(HERE), "-postScript", "RfSync.java", str(files["names"]), str(files["comments"]), str(files["marks"]),
            str(files["conflicts"]), plan["prefix"], "1" if dry_run else "0", ",".join(plan.get("legacy_prefixes", []))]


def run_headless(plan: dict, workdir, project_dir, project, program, ghidra_home, dry_run=False, env=None) -> str:
    files = write_tsvs(plan, Path(workdir))
    cmd = headless_command(plan, files, project_dir, project, program, ghidra_home, dry_run)
    r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    lines = [l for l in (r.stdout + r.stderr).splitlines() if "RFSYNC" in l or "ERROR" in l]
    if r.returncode != 0 or not any("RFSYNC" in l for l in lines):
        raise RuntimeError("headless sync failed: " + " | ".join(lines[-3:] or [r.stderr[-300:]]))
    return "\n".join(lines)
