"""Domains, knowledge items, incidents, grain and table lineage: from the catalog into the context graph, at every maturity level, and through the API."""
import json

import pytest
from fastapi.testclient import TestClient

from app import catalog, cgstore, db, maturity, store
from app.graph import KnowledgeGraph
from app.main import app
from app.ontology import CLS, REL

client = TestClient(app)
ADMIN = {"X-Admin": "1"}
AGENT = "thanksgiving_sales"


def canon(kg):
    nodes = {n: (d["cls"], d["label"], d["sub"], json.dumps(d["props"], sort_keys=True, default=str)) for n, d in kg.G.nodes(data=True)}
    edges = sorted((f, t, d["rel"], d["label"], json.dumps({k: v for k, v in d.items() if k not in ("rel", "label")}, sort_keys=True, default=str)) for f, t, d in kg.G.edges(data=True))
    return nodes, edges


def other_table():
    """A catalog table the thanksgiving agent does not select."""
    return next(t for t in catalog.load()["tables"] if t not in store.get_config(AGENT)["tables"])


def seed():
    cat = catalog.load()
    orders, refunds = cat["tables"]["gold_orders_mart"], cat["tables"]["gold_refunds_mart"]
    jobs = cat["dataops"]["tables"]["gold_orders_mart"]["jobs"]
    job = next(j for j in cat["dataops"]["jobs"] if j["id"] in {x["id"] if isinstance(x, dict) else x for x in jobs})      # a job that builds the orders table
    catalog.save_part("domains", [{"id": "dom_sales", "name": "Sales", "description": "Revenue and orders."}, {"id": "dom_unused", "name": "Unused"}])
    catalog.save_table({**orders, "kind": "view", "defining_sql": "SELECT * FROM x", "grain": ["order_id"], "domains": ["dom_sales"], "built_from": ["gold_refunds_mart", "nope"]})
    catalog.save_part("knowledge", [{"id": "k1", "title": "Orders runbook", "kind": "runbook", "store": "Confluence", "url": "https://example.com/rb", "tables": ["gold_orders_mart"], "jobs": [job["id"]],
                                     "metrics": [cat["measures"][0]["name"]]}, {"id": "k2", "title": "Elsewhere", "kind": "document", "url": "https://example.com/x", "tables": [other_table()]}])
    catalog.save_part("incidents", [{"id": "i1", "title": "Late load", "severity": "high", "status": "open", "started_at": "2026-11-20", "summary": "Delayed.", "team": "Data Platform",
                                     "tables": ["gold_orders_mart"], "jobs": [job["id"]]}])
    return orders, refunds, job


def test_catalog_keeps_the_new_lists_and_the_table_fields():
    seed()
    cat = catalog.load()
    t = cat["tables"]["gold_orders_mart"]
    assert t["kind"] == "view" and t["grain"] == ["order_id"] and t["domains"] == ["dom_sales"] and t["defining_sql"].startswith("SELECT")
    assert [d["name"] for d in cat["domains"]] == ["Sales", "Unused"] and cat["knowledge"][0]["tables"] == ["gold_orders_mart"] and cat["incidents"][0]["severity"] == "high"


def test_the_graph_gets_grain_lineage_domains_knowledge_and_incidents():
    orders, refunds, job = seed()
    kg, _ = cgstore.load(AGENT) if cgstore.ensure(AGENT) else None
    G = kg.G
    edges = {(G.nodes[f]["label"], d["rel"], G.nodes[t]["label"]) for f, t, d in G.edges(data=True)}
    assert ("gold_orders_mart", REL.GRAIN_COLUMN, "order_id") in edges
    assert ("gold_orders_mart", REL.BUILT_FROM, "gold_refunds_mart") in edges and not any(t == "nope" for _, _, t in edges)        # an unknown upstream is dropped
    assert ("gold_orders_mart", REL.IN_DOMAIN, "Sales") in edges
    assert not any(d["cls"] == CLS.DOMAIN and d["label"] == "Unused" for _, d in G.nodes(data=True))                             # only domains a selected table uses
    assert ("Data Ops · gold_orders_mart", REL.HAS_KNOWLEDGE, "Orders runbook") in edges and ("Data Ops · " + job["name"], REL.HAS_KNOWLEDGE, "Orders runbook") in edges
    assert not any(d["cls"] == CLS.KNOWLEDGE_ITEM and d["label"] == "Elsewhere" for _, d in G.nodes(data=True))                  # about a table this agent does not use
    assert ("Data Ops · gold_orders_mart", REL.HAS_INCIDENT, "Late load") in edges and ("Late load", REL.OWNED_BY, "Data Platform") in edges
    assert ("Sales", "x", "x") not in edges and any(r == REL.DOCUMENTED_BY for _, r, _ in edges)
    assert kg.violations == [], kg.violations
    ts = kg.tables["gold_orders_mart"]
    assert ts["grain"] == ["order_id"] and ts["built_from"] == ["gold_refunds_mart"] and ts["domains"] == ["Sales"] and ts["defining_sql"]
    assert kg.table_schema("gold_orders_mart")["grain"] == ["order_id"]


@pytest.mark.parametrize("level", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("data_ops", [False, True])
def test_the_maturity_level_still_equals_building_at_that_level(level, data_ops):
    seed()
    cgstore.ensure(AGENT)
    kg, _ = cgstore.load(AGENT)
    cfg = catalog.effective(store.get_config(AGENT))
    assert canon(maturity.mask_graph(kg, level, data_ops)) == canon(KnowledgeGraph(maturity.apply_level(cfg, level, data_ops)))


def test_removing_a_table_from_the_catalog_cleans_what_pointed_at_it():
    seed()
    catalog.unregister("gold_refunds_mart")
    cat = catalog.load()
    assert cat["tables"]["gold_orders_mart"]["built_from"] == ["nope"]                 # the one that no longer exists is gone, the unknown name was never valid anyway
    catalog.unregister(other_table())
    assert [k["id"] for k in catalog.load()["knowledge"]] == ["k1", "k2"] and catalog.load()["knowledge"][1]["tables"] == []


def test_the_api_saves_the_new_lists_and_needs_admin():
    body = [{"id": "d1", "name": "Supply", "description": ""}]
    assert client.put("/api/catalog/domains", json=body).status_code == 403
    assert client.put("/api/catalog/domains", json=body, headers=ADMIN).status_code == 200
    assert client.put("/api/catalog/knowledge", json=[{"id": "k", "title": "T", "kind": "faq", "url": "u"}], headers=ADMIN).status_code == 200
    assert client.put("/api/catalog/incidents", json=[], headers=ADMIN).status_code == 200
    c = client.get("/api/catalog").json()
    assert c["domains"][0]["name"] == "Supply" and c["knowledge"][0]["kind"] == "faq" and c["incidents"] == []


def test_the_ops_tool_returns_incidents_and_knowledge_from_the_graph():
    from app.tools import make_tools
    seed()
    cgstore.ensure(AGENT)
    kg, _ = cgstore.load(AGENT)
    out = json.loads(make_tools(catalog.effective_for(AGENT), kg)["get_table_ops"].invoke({"table": "gold_orders_mart"}))
    assert out["incidents"][0]["title"] == "Late load" and out["incidents"][0]["severity"] == "high" and out["knowledge"][0]["title"] == "Orders runbook"
    assert kg.ops_context("not_a_table") == {}
