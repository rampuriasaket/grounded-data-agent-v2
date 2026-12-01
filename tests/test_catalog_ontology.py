import copy

import pytest

from app import catalog, ontology
from app.graph import KnowledgeGraph
from app.ontology import CLS, REL
from app import sqlguard


@pytest.fixture(scope="module")
def cat():
    return catalog.load()


def agent(tables, **kw):
    return catalog.normalize_agent({"id": "t", "name": "t", "tables": tables, "guard": {"blockPii": True, "injectFilters": True, "maxRows": 100}, **kw})


def test_selecting_tables_imports_their_items(cat):
    eff = catalog.effective(agent(["gold_orders_mart", "dim_customers"]), cat)
    assert {t["name"] for t in eff["tables"]} == {"gold_orders_mart", "dim_customers"}
    assert any(j["to"] == "dim_customers" for j in eff["joins"])           # join appears only because both ends are selected
    assert not any(j["to"] == "gold_refunds_mart" for j in eff["joins"])
    assert "net_sales" not in {m["name"] for m in eff["metrics"]["measures"]}   # needs gold_refunds_mart too
    assert any(g["term"] == "VIP" for g in eff["glossary"])


def test_empty_selection_has_no_joins(cat):
    eff = catalog.effective(agent([]), cat)
    assert eff["tables"] == [] and eff["joins"] == [] and eff["metrics"]["measures"] == []


def test_measure_needs_all_its_tables(cat):
    names = lambda tables: {m["name"] for m in catalog.effective(agent(tables), cat)["metrics"]["measures"]}   # noqa: E731
    assert "net_sales" in names(["gold_sales_mart", "gold_refunds_mart"])      # both of its tables selected
    assert "net_sales" not in names(["gold_sales_mart"])                       # one of them is missing
    assert "net_sales" not in names(["gold_refunds_mart"])


def test_net_revenue_has_one_governed_definition_reachable_by_line_level_agents(cat):
    """Regression for the Test123 drift: 'net revenue' must resolve to one metric, and refunds must say how they attach to a period."""
    eff = catalog.effective(agent(["dim_date", "gold_sales_mart", "gold_refunds_mart"]), cat)
    hits = [m for m in eff["metrics"]["measures"] if "net revenue" in [x.lower() for x in m.get("synonyms", [])] or m["name"] == "net_revenue"]
    assert [m["name"] for m in hits] == ["net_sales"]                          # exactly one, not several competing definitions
    assert "ORDER date" in next(m for m in eff["metrics"]["measures"] if m["name"] == "refund_amount")["desc"]
    assert any(g["term"] == "Refund attribution" for g in eff["glossary"])


def test_disable_inherited_item_but_never_a_mandatory_filter(cat):
    a = agent(["gold_orders_mart"])
    sem = next(f for f in cat["tables"]["gold_orders_mart"]["filters"] if f["type"] == "semantic")
    mand = next(f for f in cat["tables"]["gold_orders_mart"]["filters"] if f["type"] == "mandatory")
    a["disabled"]["filters"] = [sem["id"], mand["id"]]
    names = {f["name"] for f in catalog.effective(a, cat)["tables"][0]["filters"]}
    assert sem["name"] not in names and mand["name"] in names


def test_agent_only_extras_are_added(cat):
    a = agent(["gold_orders_mart"])
    a["extras"]["filters"] = [{"id": "x", "table": "gold_orders_mart", "name": "big", "sql": "order_total > 500", "aliases": ["huge"]}]
    a["extras"]["measures"] = [{"id": "y", "name": "my_measure", "formula": "COUNT(*)", "tables": ["gold_orders_mart"]}]
    eff = catalog.effective(a, cat)
    assert "big" in {f["name"] for f in eff["tables"][0]["filters"]} and "my_measure" in {m["name"] for m in eff["metrics"]["measures"]}


def test_disabled_column_cannot_be_queried(cat):
    a = agent(["gold_orders_mart"])
    a["disabled"]["columns"] = ["gold_orders_mart.promo_code"]
    eff = catalog.effective(a, cat)
    assert "promo_code" not in {c["name"] for c in eff["tables"][0]["columns"]}
    assert not sqlguard.prepare(eff, "SELECT promo_code FROM gold_orders_mart").ok
    assert not sqlguard.prepare(eff, "SELECT o.promo_code FROM gold_orders_mart o").ok
    assert not sqlguard.prepare(eff, "SELECT * FROM gold_orders_mart").ok
    assert sqlguard.prepare(eff, "SELECT order_id FROM gold_orders_mart").ok


def test_glossary_always_tied_to_a_table(cat):
    assert all(g["tables"] for g in cat["glossary"])


def test_old_agent_shape_converts_to_references(cat):
    old = {"id": "o", "name": "o", "tables": [{"name": "gold_orders_mart", "enabled": True, "filters": [{"name": "mine", "type": "semantic", "sql": "1=1", "aliases": []}]}, {"name": "dim_stores", "enabled": False, "filters": []}],
           "joins": [], "metrics": {"measures": [{"name": "custom_m", "formula": "1", "tables": []}]}, "glossary": [], "ops": {}}
    new = catalog.to_agent_shape(old, cat)
    assert new["tables"] == ["gold_orders_mart"] and new["extras"]["filters"][0]["name"] == "mine" and new["extras"]["measures"][0]["name"] == "custom_m"


def test_every_glossary_term_is_tied_to_a_table(cat):
    kg = KnowledgeGraph(catalog.catalog_config(cat))
    terms = [n for n, d in kg.G.nodes(data=True) if d["cls"] == CLS.GLOSSARY_TERM]
    assert terms
    for n in terms:
        assert any(d["rel"] == REL.RELATES_TO_TABLE for _, _, d in kg.G.out_edges(n, data=True)), kg.G.nodes[n]["label"]


def test_agent_only_term_without_table_warns(cat):
    a = agent(["gold_orders_mart"])
    a["extras"]["glossary"] = [{"id": "g1", "term": "Loose term", "def": "x", "synonyms": [], "tables": []}]
    kg = KnowledgeGraph(catalog.effective(a, cat))
    assert any("Loose term" in w and "not tied" in w for w in kg.warnings)


def test_data_ops_is_one_layer_and_only_shows_for_tables_in_scope(cat):
    a = agent(["gold_orders_mart", "gold_refunds_mart"])
    eff = catalog.effective(a, cat)
    on = KnowledgeGraph(eff, {"cols": False, "filters": False, "sem": False, "ops": True})
    classes = {d["cls"] for _, d in on.G.nodes(data=True)}
    assert {CLS.DATA_OPS, CLS.JOB, CLS.ORG_UNIT, CLS.PERSON, CLS.COMMUNICATION} <= classes
    assert all("HAS_COLUMN" in v for v in on.violations)                          # only the columns layer is switched off in this build, so only that is short
    assert not classes & {"Incident", "Ticket", "Runbook", "Schedule", "DomainOwner", "PlatformTeam", "NotificationChannel", "SecurityClassification"}
    health = {d["label"]: d["props"]["health"] for _, d in on.G.nodes(data=True) if d["cls"] == CLS.DATA_OPS}
    assert "CRITICAL-INC" in health.values()                                     # the refunds job
    off = KnowledgeGraph(eff, {"cols": False, "filters": False, "sem": False, "ops": False})
    assert CLS.DATA_OPS not in {d["cls"] for _, d in off.G.nodes(data=True)}


def test_dimension_capability_is_removed(cat):
    """Dimensions were removed on purpose (column synonyms do the same job): no data, no graph class, no tool kind, no ontology entry."""
    assert all("dimensions" not in t for t in cat["tables"].values())
    eff = catalog.effective(agent(["gold_orders_mart", "dim_products"]), cat)
    assert "dimensions" not in eff["metrics"]
    kg = KnowledgeGraph(eff)
    assert not [n for n, d in kg.G.nodes(data=True) if d["cls"] == "cls.dimension"]
    assert not any(r["kind"] == "dimension" for r in kg.resolve_term("category"))
    onto = ontology.load()
    assert "cls.dimension" not in {c["id"] for c in onto["classes"]} and not {"rel.derived_from", "rel.available_on"} & {r["id"] for r in onto["relations"]}
    assert "dimensions" not in catalog.normalize_agent({"tables": [], "disabled": {"dimensions": ["x"]}, "extras": {"dimensions": [{}]}})["extras"]
