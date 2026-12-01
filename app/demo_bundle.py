"""The sample setup that ships with the app: a catalog, Data Ops, an ontology and agents, loaded on a brand-new install.

The bundle (app/seed/demo_bundle.json) is a snapshot of a working setup. Re-create it from any running instance with:
    GDA_DATA_DIR=<its data folder> python -m app.demo_bundle export [out.json]
Chats, feedback and connections are never part of it (a demo connection to the sample retail.db is added by app/bootstrap.py).
"""
import json
import sys
from pathlib import Path

from app import catalog, dataops, db, store

BUNDLE = Path(__file__).parent / "seed" / "demo_bundle.json"
RETIRED_GUARD = ("blockPii", "requireGovernance", "governanceMode")


def export_bundle(path: Path = BUNDLE) -> dict:
    cat = catalog.load()
    tables = [{k: v for k, v in t.items() if k not in ("id", "connection")} for t in cat["tables"].values()]
    jobs = [{k: v for k, v in j.items() if k in ("id", "name", "cron", "tz", "engine", "health", "note", "owner", "team", "channels", "instructions")} for j in dataops.list_jobs()]
    ops = {n: {"health": v["own_health"], "note": v["note"], "owner": v["owner"], "team": v["team"], "channels": v["channels"], "instructions": v["instructions"],
               "jobs": [j["id"] for j in v["jobs"]]} for n, v in cat["dataops"]["tables"].items()}
    agents = []
    for aid in store.list_agent_ids():
        cfg = store.raw_config(aid)
        cfg["guard"] = {k: v for k, v in (cfg.get("guard") or {}).items() if k not in RETIRED_GUARD}
        agents.append(cfg)
    bundle = {"version": 1, "as_of": db.meta_get("as_of") or "", "tables": tables, "joins": cat["joins"], "measures": cat["measures"],
              "glossary": cat["glossary"], "jobs": jobs, "table_dataops": ops, "agents": agents}
    Path(path).write_text(json.dumps(bundle, indent=1, ensure_ascii=False))
    return {k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in bundle.items() }


def load_bundle(path: Path = BUNDLE) -> dict:
    """Load the sample setup into an EMPTY app database (used on first start)."""
    b = json.loads(Path(path).read_text())
    n = {"tables": 0, "jobs": 0, "agents": 0}
    for t in b["tables"]:
        catalog.save_table(t)
        n["tables"] += 1
    for part in ("joins", "measures", "glossary"):
        catalog.save_part(part, b[part])
    for j in b["jobs"]:
        dataops.create_job({**{k: v for k, v in j.items() if k != "id"}, "source": "sample setup"}, job_id=j["id"])
        n["jobs"] += 1
    for name, o in b["table_dataops"].items():
        tid = catalog.table_id(name)
        if tid:
            dataops.update_table(tid, o, "sample setup")
    for cfg in b["agents"]:
        store.create_agent(cfg)
        n["agents"] += 1
    if b.get("as_of"):
        db.meta_set("as_of", b["as_of"])
    return n


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "export":
        print(export_bundle(Path(sys.argv[2]) if len(sys.argv) > 2 else BUNDLE))
    else:
        print(__doc__)
