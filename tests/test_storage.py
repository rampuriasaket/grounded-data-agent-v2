"""The app database: lossless storage, migrations, and first start."""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from app import bootstrap, catalog, connections, db, store

ROOT = Path(__file__).resolve().parent.parent


def _j(p):
    return json.loads(Path(p).read_text())


def test_unknown_attributes_and_odd_types_are_never_lost():
    t = {"name": "weird", "kind": "fact", "rows": 1234, "future_field": {"a": [1, 2]}, "desc": "d",
         "columns": [{"name": "c1", "type": "TEXT", "desc": "x", "synonyms": ["s"], "valueSyn": {"A": ["b"]}, "tag": "new", "weird_note": 5}, {"name": "c2"}],
         "filters": [{"id": "f1", "name": "n", "type": "mandatory", "sql": "x = 1", "aliases": [], "mystery": True}, {"name": "no id"}]}
    catalog.save_table({**t, "classification": "X", "ops": {"owner": "x"}, "columns": [{**t["columns"][0], "pii": True}, t["columns"][1]]})     # retired keys are dropped, the rest kept
    got = {k: v for k, v in catalog.load()["tables"]["weird"].items() if k not in ("id", "connection")}
    assert got == t and got["rows"] == 1234 and isinstance(got["rows"], int)
    catalog.save_part("joins", [{"id": "j", "from": "a", "to": "b", "conf": 1, "novel": "yes"}, {"id": "k", "conf": 0.5}])
    assert catalog.load()["joins"] == [{"id": "j", "from": "a", "to": "b", "conf": 1, "novel": "yes"}, {"id": "k", "conf": 0.5}]
    assert catalog.load()["joins"][0]["conf"] == 1 and isinstance(catalog.load()["joins"][0]["conf"], int)


def test_tables_have_stable_unique_ids_and_cascade_on_delete():
    cat = catalog.load()
    ids = [t["id"] for t in cat["tables"].values()]
    assert len(ids) == len(set(ids)) and all(i.startswith("tbl_") for i in ids)
    t = cat["tables"]["dim_customers"]
    catalog.save_table({k: v for k, v in t.items() if k != "id"})            # saving again keeps the id
    assert catalog.load()["tables"]["dim_customers"]["id"] == t["id"]
    v = catalog.fingerprint()
    catalog.delete_table("dim_customers")
    assert catalog.fingerprint() != v and "dim_customers" not in catalog.load()["tables"]
    with db.tx() as c:
        assert c.execute("SELECT COUNT(*) FROM catalog_columns WHERE table_id=?", (t["id"],)).fetchone()[0] == 0     # its columns and filters went with it
        assert c.execute("SELECT COUNT(*) FROM catalog_filters WHERE table_id=?", (t["id"],)).fetchone()[0] == 0


def test_every_retail_table_is_tagged_with_a_connection():
    cat = catalog.load()
    con = sqlite3.connect(bootstrap.RETAIL_DB)
    present = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    conns = {c["id"]: c for c in connections.list_connections()}
    for n, t in cat["tables"].items():
        if n in present:
            assert t.get("connection") in conns and conns[t["connection"]]["engine"] == "sqlite", n
    bootstrap.link_retail_connection()                                      # running it again changes nothing
    assert len(connections.list_connections()) == len(conns)


def test_an_old_database_is_upgraded_in_place(tmp_path, monkeypatch):
    """A database from before migrations: agents without a config column, chat history present. Migration adds what is missing and keeps the rows."""
    old = tmp_path / "old.db"
    con = sqlite3.connect(old)
    con.executescript("""
    CREATE TABLE agents(id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT, color TEXT, model TEXT, config_path TEXT NOT NULL, created_at REAL, updated_at REAL);
    CREATE TABLE chat_sessions(id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, title TEXT, created_at REAL, updated_at REAL);
    INSERT INTO agents VALUES('a1','Old agent','d','#fff','m','data/agents/a1/config.json',1,1);
    INSERT INTO chat_sessions VALUES('s1','a1','hello',1,1);
    """)
    con.commit()
    con.close()
    monkeypatch.setattr(db, "META_DB", old)
    assert db.migrate() == [1, 2, 3, 4, 5, 6, 7, 8] and db.migrate() == []            # applied once (Data Ops, the context graph pointer, domains, knowledge, incidents and setup drafts included), then nothing to do
    c = sqlite3.connect(old)
    assert c.execute("SELECT name FROM agents").fetchone()[0] == "Old agent" and c.execute("SELECT title FROM chat_sessions").fetchone()[0] == "hello"
    assert "config" in {r[1] for r in c.execute("PRAGMA table_info(agents)")} and c.execute("SELECT COUNT(*) FROM catalog_tables").fetchone()[0] == 0
    c.close()
    store_ids = store.list_agent_ids()
    assert store_ids == []                                                  # registered but not yet imported: not listed until its config exists


def test_a_brand_new_install_starts_with_the_sample_agents(tmp_path):
    """Run the real startup in a clean data folder: sample data, the shipped sample agents, catalog and Data Ops, and every table tagged with a connection."""
    env = {**os.environ, "GDA_DATA_DIR": str(tmp_path), "PYTHONPATH": str(ROOT)}
    code = ("import json; from app import bootstrap, store, catalog, connections, dataops, governance; r = bootstrap.run(); cat = catalog.load();"
            "cfg = catalog.effective_for('thanksgiving_sales'); from app.graph import KnowledgeGraph; kg = KnowledgeGraph(cfg);"
            "print(json.dumps({'agents': store.list_agent_ids(), 'tables': len(cat['tables']), 'tagged': sum(1 for t in cat['tables'].values() if t.get('connection')),"
            "'conns': [c['name'] for c in connections.list_connections()], 'report': r, 'as_of': dataops.as_of(),"
            "'refunds': governance.table_health(cfg, 'gold_refunds_mart')['status'], 'orders': governance.table_health(cfg, 'gold_orders_mart')['status'],"
            "'nodes': kg.G.number_of_nodes(), 'guards': [sorted((store.get_config(a).get('guard') or {})) for a in store.list_agent_ids()][:1]}))")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert out.returncode == 0, out.stderr[-800:]
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert res["agents"] == ["thanksgiving_sales", "store_ops", "customer_loyalty", "marketing_promotions", "test123"]       # the existing agents, as the sample setup
    assert res["tables"] == 11 and res["tagged"] == res["tables"] and res["conns"] == ["Demo retail (SQLite)"]
    assert res["refunds"] == "CRITICAL-INC" and res["orders"] == "HEALTHY" and res["as_of"].startswith("2026-12-14") and res["nodes"] > 60   # the sample incident is part of the demo
    assert "imported" not in res["report"] and res["report"]["sample_setup"]["agents"] == 5                                    # nothing to import; the bundle loaded
    assert not {"blockPii", "governanceMode", "requireGovernance"} & set(res["guards"][0])
    again = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=ROOT, timeout=120)
    again_res = json.loads(again.stdout.strip().splitlines()[-1])
    assert again_res["agents"] == res["agents"] and "sample_setup" not in again_res["report"]                                  # starting again loads nothing twice
