import copy
import json

import pytest

from app import governance
from app import catalog
from app.graph import KnowledgeGraph


@pytest.fixture(scope="module")
def cfg():
    return catalog.effective_for("thanksgiving_sales")


def test_kg_conforms_to_ontology(cfg):
    kg = KnowledgeGraph(cfg)
    assert kg.violations == []
    assert kg.G.number_of_nodes() > 60


def test_kg_reflects_settings_changes(cfg):
    c = copy.deepcopy(cfg)
    c["tables"][0]["filters"].append({"name": "zz_filter", "type": "mandatory", "sql": "1=1", "aliases": []})
    kg = KnowledgeGraph(c)
    assert "f:gold_orders_mart.zz_filter" in kg.G


def test_resolve_term_synonyms(cfg):
    kg = KnowledgeGraph(cfg)
    assert any(r["kind"] == "metric" and r["target"] == "refund_rate" for r in kg.resolve_term("return rate"))
    assert any(r["kind"] == "value" and "Electronics" in r["target"] for r in kg.resolve_term("gadgets"))
    assert any(r["kind"] == "predicate" and "digital" in r["target"] for r in kg.resolve_term("online"))
    assert any(r["kind"] == "glossary" for r in kg.resolve_term("thanksgiving week"))


def test_join_path_fanout_warning(cfg):
    kg = KnowledgeGraph(cfg)
    p = kg.join_path("gold_orders_mart", "gold_refunds_mart")
    assert p["hops"][0]["fan_out_when_traversed_this_way"] and "warning" in p
    assert "warning" not in kg.join_path("gold_sales_mart", "dim_products")


def test_search_finds_returns(cfg):
    labels = {h["label"] for h in KnowledgeGraph(cfg).search("returns")}
    assert "gold_refunds_mart" in labels


def test_declared_health_flows_to_tables_and_metrics(cfg):
    refunds = governance.table_health(cfg, "gold_refunds_mart")
    assert refunds["status"] == "CRITICAL-INC" and refunds["own_status"] == "HEALTHY"          # the table itself is fine; its job is declared critical
    assert "INC-89211" in refunds["jobs"][0]["note"] and refunds["freshness"] == "assumed degraded"
    assert refunds["contact"]["owner"] and refunds["contact"]["channels"]                      # who to contact appears because it is not healthy
    ok = governance.table_health(cfg, "gold_orders_mart")
    assert ok["status"] == "HEALTHY" and "contact" not in ok and ok["freshness"] == "assumed fresh"   # ... and only then
    res = governance.check(cfg, ["gold_orders_mart"], ["net_sales", "gross_sales"])
    trust = {m["metric"]: m["trust"] for m in res["metrics"]}
    assert trust["net_sales"] == "UNTRUSTED" and trust["gross_sales"] == "TRUSTED"
    assert res["overall_status"] == "CRITICAL-INC"


def test_degraded_dq_is_a_caveat_not_a_block():
    c = catalog.effective_for("marketing_promotions")
    h = governance.table_health(c, "fact_ad_spend")
    assert h["status"] == "DEGRADED-DQ"
    m = next(x for x in c["metrics"]["measures"] if "fact_ad_spend" in x.get("tables", []))
    assert governance.metric_trust(c, m, {"fact_ad_spend": h})["trust"] == "CAVEAT"


def test_health_is_declared_over_rest_style_updates_and_reverses():
    from app import dataops
    c0 = catalog.effective_for("thanksgiving_sales")
    tid = c0["ops"]["tables"]["gold_refunds_mart"]["table_id"]
    jid = c0["ops"]["jobs"][[j["name"] for j in c0["ops"]["jobs"]].index(c0["ops"]["tables"]["gold_refunds_mart"]["jobs"][0]["name"])]["id"]
    before = governance.table_health(c0, "gold_refunds_mart")
    dataops.update_job(jid, {"health": "HEALTHY", "note": "Fixed and backfilled."}, "pipeline-bot")
    healed = governance.table_health(catalog.effective_for("thanksgiving_sales"), "gold_refunds_mart")
    assert healed["status"] == "HEALTHY" and "contact" not in healed
    dataops.update_table(tid, {"health": "DEGRADED-DQ", "note": "Backfill still running."}, "owner")
    degraded = governance.table_health(catalog.effective_for("thanksgiving_sales"), "gold_refunds_mart")
    assert degraded["status"] == "DEGRADED-DQ" and degraded["note"] == "Backfill still running." and degraded["note_by"] == "owner"
    dataops.update_table(tid, {"health": "HEALTHY", "note": ""}, "owner")
    dataops.update_job(jid, {"health": "CRITICAL-INC", "note": "reopened"}, "pipeline-bot")
    assert governance.table_health(catalog.effective_for("thanksgiving_sales"), "gold_refunds_mart")["status"] == before["status"]


def test_health_change_invalidates_the_cached_agent():
    from app import dataops
    v = catalog.fingerprint()
    c = catalog.effective_for("thanksgiving_sales")
    dataops.update_table(c["ops"]["tables"]["gold_orders_mart"]["table_id"], {"note": "x"}, "t")
    assert catalog.fingerprint() != v


def test_governance_is_never_skipped_for_tables_an_answer_uses():
    from app import catalog, governance, store
    cfg = catalog.effective(store.get_config("thanksgiving_sales"))
    assert governance.tables_in_call(cfg, "get_table_schema", {"table": "gold_refunds_mart"}) == {"gold_refunds_mart"}
    assert governance.tables_in_call(cfg, "find_join_path", {"from_table": "gold_refunds_mart", "to_table": "gold_orders_mart"}) == {"gold_refunds_mart", "gold_orders_mart"}
    assert governance.tables_in_call(cfg, "kg_neighbors", {"node": "t:gold_refunds_mart"}) == {"gold_refunds_mart"}
    assert "gold_refunds_mart" in governance.tables_in_call(cfg, "get_metric", {"name": "refund_rate"})
    assert governance.tables_in_call(cfg, "list_tables", {}) == set() and governance.tables_in_call(cfg, "kg_search", {"query": "returns"}) == set()
    assert governance.tables_in_call(cfg, "get_table_schema", {"table": "not_a_table"}) == set()
    # only the tables nobody checked get checked
    res = governance.uncovered_check(cfg, {"gold_refunds_mart", "dim_date"}, {"dim_date"})
    assert set(res["tables"]) == {"gold_refunds_mart"}
    assert governance.uncovered_check(cfg, {"dim_date"}, {"dim_date"}) is None


def test_supervisor_has_no_kg_tools_and_roles_do_not_overlap_needlessly():
    from app import agents, catalog, store, tools
    from app.graph import KnowledgeGraph
    cfg = catalog.effective(store.get_config("thanksgiving_sales"))
    T = tools.make_tools(cfg, KnowledgeGraph(cfg))
    R = agents.ROLE_TOOLS
    assert all(n in T for names in R.values() for n in names)                       # every assigned tool exists
    kg_tools = {"kg_search", "kg_neighbors", "list_tables", "get_table_schema", "get_metric", "find_join_path", "resolve_term", "get_sample_queries"}
    assert not kg_tools & set(R["supervisor"])                                      # the Supervisor orchestrates only
    assert set(R["supervisor"]) == {"run_database", "evaluate_result", "format_response"}
    assert "kg_search" not in R["sql_architect"]                                    # it resolves terms with resolve_term, health is Data Ops' job
    assert not {"check_table_health", "get_table_ops"} & (set(R["sql_architect"]) | set(R["kg_explorer"]))   # health only in Data Ops
    assert not {"resolve_term", "get_sample_queries", "validate_sql"} & set(R["kg_explorer"])                 # SQL-writing tools stay with the Architect
