"""Dimensions: a column role, a table's default time column and a measure's allowed dimensions, from the catalog into the context graph and the agent's tools."""
from fastapi.testclient import TestClient

from app import catalog, cgstore, store, tools
from app.graph import KnowledgeGraph
from app.main import app
from app.schema import R

client = TestClient(app)
ADMIN = {"X-Admin": "1"}
AGENT = "thanksgiving_sales"


def seed(measure_dims=None):
    cat = catalog.load()
    orders = cat["tables"]["gold_orders_mart"]
    cols = [{**c, "role": {"channel_type": "dimension", "order_status": "dimension", "order_date": "time", "units": "bogus"}.get(c["name"], "")} for c in orders["columns"]]
    catalog.save_table({**orders, "columns": cols, "default_time": "order_date"})
    if measure_dims is not None:
        catalog.save_part("measures", [{**m, **measure_dims} if m["name"] == "gross_sales" else m for m in cat["measures"]])


def graph():
    cgstore.ensure(AGENT)
    return cgstore.load(AGENT)[0]


def test_roles_and_default_time_are_kept_and_unknown_values_are_dropped():
    seed()
    t = catalog.load()["tables"]["gold_orders_mart"]
    roles = {c["name"]: c.get("role", "") for c in t["columns"]}
    assert roles["channel_type"] == "dimension" and roles["order_date"] == "time" and roles["units"] == "" and t["default_time"] == "order_date"
    catalog.save_table({**t, "default_time": "channel_type"})                       # the default time column must be a column marked "time"
    assert not catalog.load()["tables"]["gold_orders_mart"].get("default_time")


def test_a_measure_with_no_dimensions_uses_the_dimension_columns_and_default_time_of_its_tables():
    seed()
    m = graph().metric("gross_sales")
    assert m["dimensions"] == ["gold_orders_mart.channel_type", "gold_orders_mart.order_status"] and m["time_dimension"] == "gold_orders_mart.order_date"
    schema = graph().table_schema("gold_orders_mart")
    assert schema["default_time_column"] == "order_date" and {c["name"]: c.get("role") for c in schema["columns"]}["channel_type"] == "dimension"


def test_a_measure_can_list_its_own_dimensions_and_time_column_and_they_become_edges():
    seed({"dimensions": ["gold_orders_mart.order_status", "gold_orders_mart.nope"], "time_dimension": "gold_orders_mart.order_ts"})
    kg = graph()
    m = kg.metric("gross_sales")
    assert m["dimensions"] == ["gold_orders_mart.order_status"] and m["time_dimension"] == "gold_orders_mart.order_ts"       # a reference to a column that does not exist is dropped
    edges = {(kg.G.nodes[f]["label"], d["rel"], kg.G.nodes[t]["label"]) for f, t, d in kg.G.edges(data=True)}
    assert ("gross_sales", R.BY_DIMENSION, "order_status") in edges and ("gross_sales", R.TIME_DIMENSION, "order_ts") in edges
    assert ("gross_sales", R.BY_DIMENSION, "channel_type") not in edges


def test_the_agent_tool_returns_the_dimensions_with_the_metric():
    seed()
    kg = graph()
    out = tools.make_tools(kg.cfg, kg)["get_metric"].invoke({"name": "gross_sales"})
    assert "gold_orders_mart.channel_type" in str(out) and "gold_orders_mart.order_date" in str(out)


def test_the_catalog_api_round_trips_the_new_fields():
    seed()
    t = client.get("/api/catalog").json()["tables"]["gold_orders_mart"]
    assert t["default_time"] == "order_date" and next(c for c in t["columns"] if c["name"] == "channel_type")["role"] == "dimension"
    t["columns"][0]["role"] = "dimension"
    assert client.put("/api/catalog/tables/gold_orders_mart", json=t, headers=ADMIN).status_code == 200
    assert client.get("/api/catalog").json()["tables"]["gold_orders_mart"]["columns"][0]["role"] == "dimension"


def test_a_graph_built_without_any_roles_still_works():
    cfg = catalog.effective(store.get_config(AGENT))
    for t in cfg["tables"]:
        t["default_time"] = ""
        for c in t["columns"]:
            c["role"] = ""
    kg = KnowledgeGraph(cfg)
    assert "dimensions" not in kg.metric("gross_sales") and "time_dimension" not in kg.metric("gross_sales")
    assert not any(d["rel"] in (R.BY_DIMENSION, R.TIME_DIMENSION) for _, _, d in kg.G.edges(data=True))


def test_an_agent_can_switch_a_dimension_off_and_it_becomes_a_plain_column():
    seed()
    cfg = store.get_config(AGENT)
    store.save_config(AGENT, {**cfg, "disabled": {**cfg.get("disabled", {}), "dimensions": ["gold_orders_mart.channel_type", "gold_orders_mart.order_date"]}})
    kg = graph()
    m = kg.metric("gross_sales")
    assert m["dimensions"] == ["gold_orders_mart.order_status"] and not m.get("time_dimension")
    assert not kg.table_schema("gold_orders_mart").get("default_time_column")
    assert "role" not in next(c for c in kg.table_schema("gold_orders_mart")["columns"] if c["name"] == "channel_type")
