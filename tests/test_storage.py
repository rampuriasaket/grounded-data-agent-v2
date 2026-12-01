"""The app database: lossless storage, the one-time import of the old files, migrations, and first start."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

from app import bootstrap, catalog, connections, corpus, dataops, db, importer, ontology, store

FIXTURE = Path(__file__).parent / "fixtures" / "legacy"
ROOT = Path(__file__).resolve().parent.parent


def _j(p):
    return json.loads(Path(p).read_text())


def test_database_holds_what_the_old_files_held():
    """Golden check: the old files (tests/fixtures/legacy) were imported; tables, columns, filters, joins, measures, glossary, agents and corpus read back equal,
    except the retired attributes (classification, per-table ops, column PII). The old ops metadata and live feed became declared Data Ops."""
    cat = catalog.load()
    for p in sorted((FIXTURE / "catalog" / "tables").glob("*.json")):
        old = _j(p)
        for k in ("dimensions", "classification", "ops", "connection"):
            old.pop(k, None)
        old.setdefault("filters", [])
        for c in old["columns"]:
            c.pop("pii", None)
        new = {k: v for k, v in cat["tables"][old["name"]].items() if k not in ("id", "connection")}
        assert new == old, p.name
    for part in ("joins", "measures", "glossary"):
        assert cat[part] == _j(FIXTURE / "catalog" / f"{part}.json"), part
    assert set(cat["tables"]) == {p.stem for p in (FIXTURE / "catalog" / "tables").glob("*.json")}
    for p in (FIXTURE / "agents").glob("*/config.json"):
        assert store.raw_config(p.parent.name) == _j(p), p.parent.name
    for p in (FIXTURE / "agents").glob("*/corpus.json"):
        assert corpus.load(p.parent.name) == _j(p)
    # old ops metadata -> Data Ops: owner/team, the Slack channel as a channel, notes as instructions, the job as a link
    jobs = {j["id"]: j for j in _j(FIXTURE / "catalog" / "jobs.json")}
    for p in (FIXTURE / "catalog" / "tables").glob("*.json"):
        t, o = _j(p), _j(p).get("ops") or {}
        v = cat["dataops"]["tables"][t["name"]]
        assert (v["owner"], v["team"]) == (o.get("owner", ""), o.get("team", "")) and v["channels"] == ([o["slack"]] if o.get("slack") else [])
        assert v["instructions"] == "\n".join(o.get("notes") or []) and [j["name"] for j in v["jobs"]] == ([jobs[o["job"]]["name"]] if o.get("job") else [])
    assert db.meta_get("as_of") == _j(FIXTURE / "platform" / "live_state.json")["as_of"]


def test_the_old_live_feed_became_declared_health():
    c = catalog.load()["dataops"]
    health = {j["name"]: (j["health"], j["note"]) for j in c["jobs"]}
    assert health["Hourly POS & Digital Refunds Ingestion"][0] == "CRITICAL-INC" and "INC-89211" in health["Hourly POS & Digital Refunds Ingestion"][1]    # open P1 incident
    assert health["Daily Ad Spend Ingestion"][0] == "DEGRADED-DQ" and "INC-89304" in health["Daily Ad Spend Ingestion"][1]                                  # an open P3 incident
    assert health["Daily Sales & Orders Mart Build"][0] == "HEALTHY" and c["tables"]["gold_refunds_mart"]["health"] == "CRITICAL-INC"                         # inherited from its job
    assert c["tables"]["gold_refunds_mart"]["own_health"] == "HEALTHY" and c["tables"]["gold_orders_mart"]["health"] == "HEALTHY"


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


def test_import_can_be_repeated_and_the_archive_moves_the_originals(tmp_path):
    base = tmp_path / "data"
    shutil.copytree(FIXTURE, base)
    strip = lambda cat: {**{k: v for k, v in cat.items() if k != "dataops"}, "dataops": {"jobs": [j["name"] for j in cat["dataops"]["jobs"]], "tables": {n: (v["health"], v["owner"], [j["name"] for j in v["jobs"]]) for n, v in cat["dataops"]["tables"].items()}}}   # noqa: E731
    before = strip(catalog.load())
    importer.import_legacy(base)                                            # a second import adds nothing new
    assert strip(catalog.load()) == before
    agents_before = store.list_agent_ids()
    importer.import_legacy(base)
    assert store.list_agent_ids() == agents_before
    from app import config
    config.LEGACY_DIR = tmp_path / "legacy"
    moved = importer.archive_legacy(base)
    assert not (base / "catalog").exists() and not (base / "ontology.yaml").exists() and not any((base / "agents").glob("*/config.json")) if (base / "agents").exists() else True
    assert (moved / "catalog" / "tables").is_dir() and (moved / "ontology.yaml").exists() and any((moved / "agents").glob("*/config.json"))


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
    assert db.migrate() == [1, 2, 3, 4, 5, 6] and db.migrate() == []            # applied once (Data Ops, the context graph pointer and the ontology labels, domains, knowledge, incidents and setup drafts included), then nothing to do
    c = sqlite3.connect(old)
    assert c.execute("SELECT name FROM agents").fetchone()[0] == "Old agent" and c.execute("SELECT title FROM chat_sessions").fetchone()[0] == "hello"
    assert "config" in {r[1] for r in c.execute("PRAGMA table_info(agents)")} and c.execute("SELECT COUNT(*) FROM catalog_tables").fetchone()[0] == 0
    c.close()
    store_ids = store.list_agent_ids()
    assert store_ids == []                                                  # registered but not yet imported: not listed until its config exists


def test_a_brand_new_install_starts_with_the_sample_agents(tmp_path):
    """Run the real startup in a clean data folder: sample data, the shipped sample agents, catalog and Data Ops, an ontology, and every table tagged with a connection."""
    env = {**os.environ, "GDA_DATA_DIR": str(tmp_path), "PYTHONPATH": str(ROOT)}
    code = ("import json; from app import bootstrap, store, catalog, ontology, connections, dataops, governance; r = bootstrap.run(); cat = catalog.load();"
            "cfg = catalog.effective_for('thanksgiving_sales'); from app.graph import KnowledgeGraph; kg = KnowledgeGraph(cfg);"
            "print(json.dumps({'agents': store.list_agent_ids(), 'tables': len(cat['tables']), 'tagged': sum(1 for t in cat['tables'].values() if t.get('connection')),"
            "'conns': [c['name'] for c in connections.list_connections()], 'onto': len(ontology.load()['classes']), 'report': r, 'as_of': dataops.as_of(),"
            "'refunds': governance.table_health(cfg, 'gold_refunds_mart')['status'], 'orders': governance.table_health(cfg, 'gold_orders_mart')['status'],"
            "'violations': kg.violations, 'guards': [sorted((store.get_config(a).get('guard') or {})) for a in store.list_agent_ids()][:1]}))")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert out.returncode == 0, out.stderr[-800:]
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert res["agents"] == ["thanksgiving_sales", "store_ops", "customer_loyalty", "marketing_promotions", "test123"]       # the existing agents, as the sample setup
    assert res["tables"] == 11 and res["tagged"] == res["tables"] and res["onto"] == 14 and res["conns"] == ["Demo retail (SQLite)"]
    assert res["refunds"] == "CRITICAL-INC" and res["orders"] == "HEALTHY" and res["as_of"].startswith("2026-12-14") and res["violations"] == []   # the sample incident is part of the demo
    assert "imported" not in res["report"] and res["report"]["sample_setup"]["agents"] == 5                                    # nothing to import; the bundle loaded
    assert not {"blockPii", "governanceMode", "requireGovernance"} & set(res["guards"][0])
    again = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=ROOT, timeout=120)
    again_res = json.loads(again.stdout.strip().splitlines()[-1])
    assert again_res["agents"] == res["agents"] and "sample_setup" not in again_res["report"]                                  # starting again loads nothing twice
