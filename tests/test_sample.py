"""Sample data on the catalog page: a read-only query per table, capped at 500 rows, with a clear message when it cannot run."""
import datetime
import decimal
import uuid

import pytest
from fastapi.testclient import TestClient

from app import sample, sqlguard
from app.main import app

client = TestClient(app)
ADMIN = {"X-Admin": "1"}


def q(table, sql=None, admin=False):
    return client.post(f"/api/catalog/tables/{table}/query", json={"sql": sql}, headers=ADMIN if admin else {})


def test_the_default_is_select_star_limit_100_and_needs_no_admin():
    r = q("gold_orders_mart")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["sql"] == 'SELECT * FROM "gold_orders_mart" LIMIT 100'
    assert len(d["rows"]) == 100 and d["truncated"] is False and len(d["columns"]) > 3 and d["ms"] >= 0
    assert all(len(row) == len(d["columns"]) for row in d["rows"])


def test_a_query_of_your_own_needs_admin_mode_and_runs_any_select():
    no = q("gold_orders_mart", "SELECT order_status, COUNT(*) AS n FROM gold_orders_mart GROUP BY 1")
    assert no.status_code == 403 and "Admin mode" in no.json()["detail"]
    ok = q("gold_orders_mart", "SELECT order_status, COUNT(*) AS n FROM gold_orders_mart GROUP BY 1 ORDER BY n DESC", admin=True)
    assert ok.status_code == 200
    d = ok.json()
    assert d["columns"] == ["order_status", "n"] and d["rows"] and sum(r[1] for r in d["rows"]) > 100
    other = q("gold_orders_mart", "SELECT * FROM dim_stores LIMIT 3", admin=True).json()        # any table on that database, not only this one
    assert len(other["rows"]) == 3
    cte = q("gold_orders_mart", "WITH x AS (SELECT 1 AS a) SELECT a FROM x", admin=True)
    assert cte.status_code == 200 and cte.json()["rows"] == [[1]]


def test_at_most_500_rows_come_back_and_it_says_when_there_were_more():
    d = q("gold_sales_mart", "SELECT * FROM gold_sales_mart", admin=True).json()                 # about 11,000 rows in the table
    assert len(d["rows"]) == 500 and d["truncated"] is True and d["max_rows"] == 500
    exact = q("gold_sales_mart", "SELECT * FROM gold_sales_mart LIMIT 500", admin=True).json()
    assert len(exact["rows"]) == 500 and exact["truncated"] is False                               # exactly 500 is not "more"
    small = q("gold_sales_mart", "SELECT * FROM gold_sales_mart LIMIT 7", admin=True).json()
    assert len(small["rows"]) == 7 and small["truncated"] is False


@pytest.mark.parametrize("sql", [
    "DELETE FROM gold_orders_mart",
    "UPDATE gold_orders_mart SET order_status = 'x'",
    "INSERT INTO gold_orders_mart SELECT * FROM gold_orders_mart",
    "DROP TABLE gold_orders_mart",
    "CREATE TABLE t AS SELECT 1",
    "PRAGMA table_info(gold_orders_mart)",
    "ATTACH DATABASE 'x.db' AS x",
    "SELECT 1; SELECT 2",
    "SELECT 1; DROP TABLE gold_orders_mart",
    "   ",
])
def test_anything_that_is_not_one_read_only_select_is_refused_with_a_reason(sql):
    r = q("gold_orders_mart", sql, admin=True)
    assert r.status_code == 400 and r.json()["detail"]
    assert q("gold_orders_mart").json()["rows"]                                                    # and nothing was harmed


def test_an_error_from_the_database_is_returned_as_a_clear_message():
    r = q("gold_orders_mart", "SELECT no_such_column FROM gold_orders_mart", admin=True)
    assert r.status_code == 400 and "no_such_column" in r.json()["detail"]
    r = q("gold_orders_mart", "SELEC * FROM gold_orders_mart", admin=True)
    assert r.status_code == 400 and r.json()["detail"]


def test_unknown_table_and_missing_connection():
    assert q("nope").status_code == 404
    from app import catalog
    t = catalog.load()["tables"]["gold_orders_mart"]
    catalog.save_table({**t, "connection": ""})
    r = q("gold_orders_mart")
    assert r.status_code == 409 and "connection" in r.json()["detail"]


def test_the_database_is_opened_read_only_so_even_a_missed_check_cannot_write():
    from app import connections
    from app.connectors import ConnectorError
    cid = next(c["id"] for c in connections.list_connections() if c["engine"] == "sqlite")
    con = connections.open_connection(cid)
    try:
        with pytest.raises(ConnectorError):
            con.query("DELETE FROM gold_orders_mart", limit=1)
    finally:
        con.close()


def test_postgres_default_quotes_the_schema_and_the_table():
    t = {"name": "orders", "fqn": "sales.orders"}
    assert sample.default_sql(t, "postgres") == 'SELECT * FROM "sales"."orders" LIMIT 100'
    assert sample.default_sql({"name": "o", "fqn": 'we"ird'}, "sqlite") == 'SELECT * FROM "we""ird" LIMIT 100'


def test_cells_are_made_json_safe_and_long_values_are_cut():
    assert sample.jsonable(datetime.datetime(2026, 11, 27, 9, 30)) == "2026-11-27T09:30:00"
    assert sample.jsonable(datetime.date(2026, 11, 27)) == "2026-11-27"
    assert sample.jsonable(decimal.Decimal("12.50")) == "12.50"
    assert sample.jsonable(uuid.UUID(int=1)) == "00000000-0000-0000-0000-000000000001"
    assert sample.jsonable(b"abc") == "<3 bytes>" and sample.jsonable(float("nan")) == "nan"
    assert sample.jsonable({"a": [1, 2]}) == '{"a": [1, 2]}' and sample.jsonable(None) is None and sample.jsonable(True) is True
    long = sample.jsonable("x" * 5000)
    assert len(long) == sample.CELL_MAX + 1 and long.endswith("…")


def test_the_read_only_check_also_covers_postgres_syntax():
    assert sqlguard.readonly("SELECT * FROM t;", "postgres") == "SELECT * FROM t"
    for bad in ("SELECT * INTO new_t FROM t", "COPY t TO '/tmp/x'", "DO $$ BEGIN END $$", "SELECT 1; SELECT 2"):
        with pytest.raises(ValueError):
            sqlguard.readonly(bad, "postgres")
