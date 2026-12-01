import json

import pytest

from app import database
from app import catalog
from app.graph import KnowledgeGraph
from app.tools import make_tools


@pytest.fixture(scope="module")
def tools():
    cfg = catalog.effective_for("thanksgiving_sales")
    return make_tools(cfg, KnowledgeGraph(cfg))


def run(tools, sql, **kw):
    content, art = tools["run_database"].func(sql, config={"configurable": {"thread_id": "t"}}, **kw)
    return json.loads(content), art


def test_run_database_ok_and_filters(tools):
    d, art = run(tools, "SELECT COUNT(*) AS n FROM gold_orders_mart")
    assert d["ok"] and d["rows"][0][0] == 4475 and len(art["injected"]) == 3


def test_unhealthy_data_still_answers_with_a_warning(tools):
    d, art = run(tools, "SELECT SUM(refund_amount) FROM gold_refunds_mart")
    assert d["ok"] and d["rows"][0][0] > 0                                       # Data Ops never withholds numbers
    w = d["GOVERNANCE_WARNINGS"][0]
    assert w["status"] == "CRITICAL-INC" and "INC-89211" in w["jobs"][0]["note"] and w["contact"]["channels"]
    assert art["warnings"] and "overridden" not in art


def test_healthy_tables_carry_no_warning(tools):
    d, _ = run(tools, "SELECT COUNT(*) FROM gold_orders_mart")
    assert d["ok"] and "GOVERNANCE_WARNINGS" not in d


def test_unknown_table_rejected_and_pii_is_the_platforms_job(tools):
    assert not run(tools, "SELECT * FROM raw_orders")[0]["ok"]                    # a table this agent was not given
    assert run(tools, "SELECT customer_email FROM dim_customers LIMIT 1")[0]["ok"]     # no PII blocking here: the platform protects data at source


def test_database_is_read_only():
    with pytest.raises(Exception):
        database.execute("DELETE FROM gold_orders_mart")
