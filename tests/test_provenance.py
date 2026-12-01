import pytest

from app import catalog, provenance, store
from app.graph import KnowledgeGraph


@pytest.fixture(scope="module")
def setup():
    raw = store.get_config("thanksgiving_sales")
    cfg = catalog.effective(raw)
    return raw, cfg, KnowledgeGraph(cfg)


SQL = ("SELECT COUNT(DISTINCT r.order_item_id) AS refunded FROM gold_sales_mart AS s JOIN gold_refunds_mart AS r ON r.order_item_id = s.order_item_id "
       "WHERE s.is_test_transaction = 0 AND r.refund_status = 'PROCESSED' AND s.order_date BETWEEN '2026-11-23' AND '2026-11-29'")


def test_sources_separate_used_from_looked_at(setup):
    raw, cfg, kg = setup
    src = provenance.Sources("thanksgiving_sales", raw, cfg, kg)
    src.feed("kg_search", {"query": "returns"}, '{"hits":[{"id":"f:gold_refunds_mart.store_return"},{"id":"m:refund_rate"}]}', None)
    src.feed("get_metric", {"name": "refund_rate"}, '{"metric":"refund_rate","required_tables":["gold_orders_mart","gold_refunds_mart"],"join_paths":[]}', None)
    src.note_architect_report("```sql\nselect 1\n```\nTABLES: gold_sales_mart\nMETRICS: refund_rate")
    last = {"final_sql": SQL, "tables": ["gold_sales_mart", "gold_refunds_mart"], "injected": []}
    rows = {r["id"]: r for r in src.finish(last, set())}
    assert rows["t:gold_sales_mart"]["used"] and rows["t:gold_refunds_mart"]["used"]
    assert not rows["t:gold_orders_mart"]["used"]                       # returned by get_metric, not in the SQL
    assert rows["m:refund_rate"]["used"]                                # the architect reported it
    assert not rows["f:gold_refunds_mart.store_return"]["used"]         # found by kg_search only
    assert rows["c:gold_refunds_mart.refund_status"]["used"] and rows["c:gold_sales_mart.order_date"]["used"]   # columns resolved through aliases
    assert rows["f:gold_refunds_mart.processed_refunds_only"]["used"]   # mandatory filter written in the SQL, not only injected
    assert rows["m:refund_rate"]["file"] == "catalog › measures"
    assert rows["t:gold_sales_mart"]["file"] == "catalog › table gold_sales_mart"


def test_agent_only_items_point_to_the_agent_config(setup):
    raw, cfg, kg = setup
    raw = {**raw, "extras": {**raw.get("extras", {}), "measures": [{"id": "x", "name": "refund_rate"}]}}
    src = provenance.Sources("thanksgiving_sales", raw, cfg, kg)
    src.look("m:refund_rate", "t")
    assert src.rows["m:refund_rate"]["file"] == "agent thanksgiving_sales" and src.rows["m:refund_rate"]["field"] == "extras.measures"


def test_bad_input_never_raises(setup):
    raw, cfg, kg = setup
    src = provenance.Sources("thanksgiving_sales", raw, cfg, kg)
    src.feed("kg_search", {}, "not json", None)
    src.feed("resolve_term", {}, '{"matches":[{"id":"nope"}]}', None)
    assert src.finish({"final_sql": "this is not sql", "tables": ["gold_sales_mart"], "injected": ["bad format"]}, set()) is not None
