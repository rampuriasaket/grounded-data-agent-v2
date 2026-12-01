import json

import pytest

from app import sqlguard
from app import catalog


@pytest.fixture(scope="module")
def cfg():
    return catalog.effective_for("thanksgiving_sales")


def test_injects_mandatory_filters_where(cfg):
    p = sqlguard.prepare(cfg, "SELECT COUNT(*) FROM gold_orders_mart")
    assert p.ok
    assert "is_test_transaction = 0" in p.sql and "order_status IN" in p.sql and "BETWEEN" in p.sql
    assert len(p.injected) == 3


def test_injects_into_left_join_on(cfg):
    p = sqlguard.prepare(cfg, "SELECT COUNT(*) FROM gold_orders_mart o LEFT JOIN gold_refunds_mart r ON r.original_order_id = o.order_id")
    assert p.ok
    on = p.sql.split("LEFT JOIN")[1]
    assert "refund_status = 'PROCESSED'" in on.split("WHERE")[0]
    assert "o.is_test_transaction = 0" in p.sql


def test_idempotent(cfg):
    p1 = sqlguard.prepare(cfg, "SELECT COUNT(*) FROM gold_orders_mart WHERE is_test_transaction = 0")
    assert not any("exclude_qa" in i for i in p1.injected)


def test_cte_gets_filters_inside(cfg):
    p = sqlguard.prepare(cfg, "WITH r AS (SELECT original_order_id, SUM(refund_amount) a FROM gold_refunds_mart GROUP BY 1) SELECT SUM(a) FROM r")
    assert p.ok and "PROCESSED" in p.sql.split("SELECT SUM(a)")[0]


def test_pii_is_no_longer_the_guards_job(cfg):
    assert sqlguard.prepare(cfg, "SELECT customer_email FROM dim_customers").ok       # the platform protects data at source
    assert sqlguard.prepare(cfg, "SELECT loyalty_tier, COUNT(*) FROM dim_customers GROUP BY 1").ok


def test_readonly_and_tables(cfg):
    assert not sqlguard.prepare(cfg, "DROP TABLE gold_orders_mart").ok
    assert not sqlguard.prepare(cfg, "SELECT 1; SELECT 2").ok
    p = sqlguard.prepare(cfg, "SELECT * FROM raw_orders")
    assert not p.ok and "not available" in p.error


def test_limit(cfg):
    assert "LIMIT 500" in sqlguard.prepare(cfg, "SELECT order_id FROM gold_orders_mart").sql
    assert "LIMIT 500" in sqlguard.prepare(cfg, "SELECT order_id FROM gold_orders_mart LIMIT 99999").sql
    assert "LIMIT 5" in sqlguard.prepare(cfg, "SELECT order_id FROM gold_orders_mart LIMIT 5").sql


def test_union_wrapped(cfg):
    p = sqlguard.prepare(cfg, "SELECT order_id FROM gold_orders_mart UNION SELECT order_id FROM gold_orders_mart")
    assert p.ok and "LIMIT 500" in p.sql
