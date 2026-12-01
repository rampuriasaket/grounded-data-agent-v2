"""One-time import of the old file-based state (JSON/YAML) into the app database, and a safe archive of the originals.

Old layout under a base folder (normally data/):
  catalog/tables/*.json, catalog/{joins,measures,glossary,jobs,settings}.json
  agents/<id>/config.json (+ corpus.json)        ontology.yaml + ontology.history/*.yaml
  platform/live_state.json, platform/connections.json

The old operations metadata, security levels and live feed are converted into the current Data Ops model (app/legacy.py). Everything else is
imported losslessly (see catalog._pack). The import is re-runnable. After a successful import of data/ the originals are MOVED (not deleted) to
data/_legacy_json/<timestamp>/ so nothing manages the app from files any more, and nothing is lost.
Manual use:  python -m app.importer [base-folder]
"""
import json
import shutil
import sys
import time
from pathlib import Path

from app import catalog, connections, db, legacy, store

PARTS = ("joins", "measures", "glossary")


def _json(p: Path):
    return json.loads(p.read_text())


def legacy_present(base: Path) -> bool:
    return any([(base / "catalog" / "tables").is_dir() and any((base / "catalog" / "tables").glob("*.json")),
                any((base / "agents").glob("*/config.json")) if (base / "agents").is_dir() else False,
                (base / "ontology.yaml").exists(), (base / "platform" / "live_state.json").exists(), (base / "platform" / "connections.json").exists()])


def import_legacy(base: Path) -> dict:
    base = Path(base)
    db.migrate()
    n = {"connections": 0, "tables": 0, "jobs": 0, "agents": 0, "corpus_entries": 0}
    cp = base / "platform" / "connections.json"
    if cp.exists():
        with db.tx() as c:
            for item in _json(cp):
                if not c.execute("SELECT 1 FROM connections WHERE id=? OR name=?", (item["id"], item["name"])).fetchone():
                    connections._insert_connection(c, item)
                    n["connections"] += 1
    tdir = base / "catalog" / "tables"
    existing = catalog.load()["tables"]
    with db.tx() as c:
        known_conns = {r["id"] for r in c.execute("SELECT id FROM connections")}
    old_tables = {}
    for p in sorted(tdir.glob("*.json")) if tdir.is_dir() else []:
        t = _json(p)
        prev = existing.get(t["name"])
        if prev and prev.get("connection") and t.get("connection") not in known_conns:
            t["connection"] = prev["connection"]       # a re-import must not wipe a connection the database already knows
        old_tables[t["name"]] = t
    jp, lp = base / "catalog" / "jobs.json", base / "platform" / "live_state.json"
    conv = legacy.apply(old_tables, _json(jp) if jp.exists() else [], _json(lp) if lp.exists() else None)
    n["tables"], n["jobs"] = conv["tables"], conv["jobs"]
    for part in PARTS:
        p = base / "catalog" / f"{part}.json"
        if p.exists():
            catalog.save_part(part, _json(p))
    cat = catalog.load()
    for p in sorted((base / "agents").glob("*/config.json")) if (base / "agents").is_dir() else []:
        raw = _json(p)
        cfg = raw
        with db.tx() as c:
            store._write_agent(c, {**cfg, "id": raw["id"]})
        n["agents"] += 1
        cp = p.parent / "corpus.json"
        if cp.exists():
            have = {e["id"] for e in __import__("app.corpus", fromlist=["load"]).load(raw["id"])}
            with db.tx() as c:
                for e in _json(cp):
                    if e["id"] not in have:
                        c.execute("INSERT INTO corpus_entries(id, agent_id, status, created_at, data) VALUES(?,?,?,?,?)", (e["id"], raw["id"], e.get("status"), e.get("created_at"), db.dumps(e)))
                        n["corpus_entries"] += 1
    return n


def archive_legacy(base: Path) -> Path:
    """Move the old files out of the way (kept, not deleted)."""
    from app.config import LEGACY_DIR
    base = Path(base)
    dest = LEGACY_DIR / time.strftime("%Y%m%d-%H%M%S")
    moves = [(base / "catalog", dest / "catalog"), (base / "ontology.yaml", dest / "ontology.yaml"), (base / "ontology.history", dest / "ontology.history"),
             (base / "platform" / "live_state.json", dest / "platform" / "live_state.json"), (base / "platform" / "connections.json", dest / "platform" / "connections.json")]
    for d in sorted((base / "agents").iterdir()) if (base / "agents").is_dir() else []:
        if d.is_dir():
            moves.append((d, dest / "agents" / d.name))
    for src, dst in moves:
        if src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
    if (base / "agents").is_dir() and not any((base / "agents").iterdir()):
        (base / "agents").rmdir()
    return dest


if __name__ == "__main__":
    from app.config import DATA_DIR
    print(import_legacy(Path(sys.argv[1]) if len(sys.argv) > 1 else DATA_DIR))
