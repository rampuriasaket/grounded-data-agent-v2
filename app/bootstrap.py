"""Startup: bring the app database up to date and make sure a fresh install has something to show.

1. Apply migrations (app/db.py).
2. First start after the move to the database: import the old JSON/YAML state from data/ once, then archive the originals.
3. Default ontology; sample retail data and the shipped sample setup (agents, catalog, Data Ops) on a brand-new install.
4. Give every catalog table that lives in the sample retail.db a connection (the tag shown in the Catalog list).
"""
import sqlite3
import time
import uuid
from pathlib import Path

from app import catalog, connections, db, demo_bundle, importer, store
from app.config import DATA_DIR, RETAIL_DB


def relocate_sample_connections() -> None:
    """A checked-in app database carries the path of the machine it was saved on. A SQLite connection whose file is missing but is
    named retail.db is re-pointed at this install's data/retail.db."""
    if not RETAIL_DB.exists():
        return
    with db.tx() as c:
        for r in c.execute("SELECT id, path FROM connections WHERE engine='sqlite'").fetchall():
            p = r["path"] or ""
            if p and Path(p).name == "retail.db" and not Path(p).expanduser().exists():
                c.execute("UPDATE connections SET path=? WHERE id=?", (str(RETAIL_DB), r["id"]))


def link_retail_connection() -> None:
    """Catalog tables that exist in data/retail.db but have no connection get one: the connection that points at that file, or a new
    'Demo retail (SQLite)' connection if there is none."""
    if not RETAIL_DB.exists():
        return
    con = sqlite3.connect(f"file:{RETAIL_DB}?mode=ro", uri=True)
    try:
        names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
    finally:
        con.close()
    with db.tx() as c:
        loose = [r["name"] for r in c.execute("SELECT name FROM catalog_tables WHERE connection_id IS NULL") if r["name"] in names]
        if not loose:
            return
        cid = next((r["id"] for r in c.execute("SELECT id, path FROM connections WHERE engine='sqlite'")
                    if r["path"] and Path(r["path"]).expanduser().resolve() == RETAIL_DB.resolve()), None)
        if not cid:
            taken = {r["name"].lower() for r in c.execute("SELECT name FROM connections")}
            name = next(n for n in ["Demo retail (SQLite)"] + [f"Demo retail (SQLite) {i}" for i in range(2, 50)] if n.lower() not in taken)
            cid = "c_" + uuid.uuid4().hex[:6]
            connections._insert_connection(c, {"id": cid, "name": name, "engine": "sqlite", "path": str(RETAIL_DB), "host": "", "port": 5432, "database": "", "user": "",
                                              "sslmode": "prefer", "password_enc": "", "created_at": time.time()})
        c.execute(f"UPDATE catalog_tables SET connection_id=? WHERE connection_id IS NULL AND name IN ({','.join('?' * len(loose))})", (cid, *loose))
        db.bump(c, "catalog_version")


def run() -> dict:
    report: dict = {"migrations": db.migrate()}
    if db.meta_get("legacy_imported") is None:
        if importer.legacy_present(DATA_DIR):
            report["imported"] = importer.import_legacy(DATA_DIR)
            report["archived_to"] = str(importer.archive_legacy(DATA_DIR))
        db.meta_set("legacy_imported", str(time.time()))
    if not RETAIL_DB.exists():
        from app.seed import generate_retail_data
        generate_retail_data.main()
    if not store.list_agent_ids() and not catalog.exists():
        report["sample_setup"] = demo_bundle.load_bundle()       # a brand-new install starts with the shipped sample agents and catalog
    relocate_sample_connections()
    link_retail_connection()
    return report
