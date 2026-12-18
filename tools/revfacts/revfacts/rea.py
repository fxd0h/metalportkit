"""REA (https://github.com/morluto/rea) integration. REA is an external tool and not part of revfacts: this module only
detects it and reads the Evidence bundle files that its `export_evidence_bundle` tool writes. Nothing of REA is copied here."""
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from .addr import parse_range
from .db import Db

SEARCH_OPS = ("search_strings", "search_procedures", "search_bytes")


def detect() -> dict:
    """Is REA available on this machine? Looks, in order, at: MPK_REVFACTS_REA=1 (you say so), a `rea` command on PATH,
    an MCP server whose name, command or arguments mention rea in ~/.claude.json, ./.mcp.json or ~/.codex/config.toml.
    Returns {"available": bool, "how": str, "version": str|None}."""
    if os.environ.get("MPK_REVFACTS_REA") == "1":
        return {"available": True, "how": "MPK_REVFACTS_REA=1", "version": None}
    exe = shutil.which("rea")
    if exe:
        try:
            v = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10).stdout.strip() or None
        except Exception:
            v = None
        return {"available": True, "how": f"command {exe}", "version": v}
    for path in (Path.home() / ".claude.json", Path(".mcp.json")):
        try:
            hit = _mcp_mentions_rea(json.loads(path.read_text()))
        except Exception:
            hit = None
        if hit:
            return {"available": True, "how": f"MCP server {hit!r} in {path}", "version": None}
    cfg = Path.home() / ".codex" / "config.toml"
    try:
        if "rea" in "".join(l for l in cfg.read_text().splitlines() if l.startswith("[mcp_servers")).lower():
            return {"available": True, "how": f"MCP server in {cfg}", "version": None}
    except Exception:
        pass
    return {"available": False, "how": "not found", "version": None}


def _mcp_mentions_rea(node, key=None) -> Optional[str]:
    if isinstance(node, dict):
        servers = node.get("mcpServers")
        if isinstance(servers, dict):
            for name, spec in servers.items():
                blob = json.dumps(spec).lower()
                if name.lower().startswith("rea") or "rea-agents" in blob or "rea-mcp" in blob:
                    return name
        for k, v in node.items():
            r = _mcp_mentions_rea(v, k)
            if r:
                return r
    elif isinstance(node, list):
        for v in node:
            r = _mcp_mentions_rea(v)
            if r:
                return r
    return None


def import_bundle(db: Db, path, sha256: Optional[str] = None) -> dict:
    """Read an Evidence bundle written by REA's export_evidence_bundle and add what it states to `db`.

    Only records whose subject is this database's binary (sha256) are read, so a bundle that holds several targets
    cannot mix them. What is taken:
      * search_procedures / search_strings results: one symbol per match (status F: a tool observed it);
      * a search that returned nothing: one negative row, with the tool's own statement of what the search cannot see;
    Every row gets a provenance row (tool, parameters, evidence id, provider version). Other operations are counted and skipped.
    Re-importing the same bundle changes nothing."""
    want = (sha256 or db.meta("binary_sha256")).lower()
    bundle = json.loads(Path(path).read_text())
    if bundle.get("evidence_format") != 2:
        raise ValueError(f"evidence_format {bundle.get('evidence_format')!r} not supported (this importer reads 2)")
    stats = {"records_total": 0, "records_for_binary": 0, "symbols": 0, "negatives": 0, "skipped": {}}
    fname = Path(path).name
    for rec in bundle.get("records", []):
        stats["records_total"] += 1
        ident = rec.get("subject", {}).get("identity", {})
        if (ident.get("sha256") or "").lower() != want:
            continue
        stats["records_for_binary"] += 1
        op = rec.get("operation", "")
        prov = rec.get("provider", {})
        provider = f"{prov.get('id', '?')} {prov.get('version') or ''}".strip()
        conf = "F" if rec.get("confidence") == "observed" else "H"
        res = rec.get("normalized_result")
        if op in ("search_procedures", "search_strings") and isinstance(res, list):
            call = json.dumps({"operation": op, "parameters": rec.get("parameters", {}), "provider": provider}, sort_keys=True)
            pid = db.provenance(f"rea:{op}", call, session=rec.get("evidence_id", ""), evidence_file=fname, confidence=conf)
            if not res:
                stats["negatives"] += _negative(db, op, rec.get("parameters", {}), rec.get("limitations"), pid)
                continue
            for m in res:
                if "address" not in m or "value" not in m:
                    continue
                kind = "string" if op == "search_strings" else "fn"
                stats["symbols"] += db.add_symbol(m["address"], m["value"], kind, "", conf, pid)
        elif op == "inspect_analysis_view" and isinstance(res, dict) and res.get("parent_operation") in SEARCH_OPS \
                and res.get("summary", {}).get("row_count") == 0:
            params = res.get("source_parameters", {})
            call = json.dumps({"operation": res["parent_operation"], "parameters": params, "provider": provider, "via": op}, sort_keys=True)
            pid = db.provenance(f"rea:{res['parent_operation']}", call, session=rec.get("evidence_id", ""), evidence_file=fname, confidence=conf)
            stats["negatives"] += _negative(db, res["parent_operation"], params, rec.get("limitations"), pid)
        else:
            stats["skipped"][op] = stats["skipped"].get(op, 0) + 1
    return stats


def _negative(db: Db, op: str, params: dict, limitations, pid: int) -> int:
    pattern = params.get("pattern", json.dumps(params, sort_keys=True))
    mode = params.get("mode", "literal")
    # The first limitation that talks about empty results is the tool's own statement of what "nothing found" means.
    note = next((l for l in (limitations or []) if "empty" in l.lower() or "absen" in l.lower()), "")
    return int(db.add_negative(f"{op} {mode}: {pattern}", "whole binary", None, note, pid))
