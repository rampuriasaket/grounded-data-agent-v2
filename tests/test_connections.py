"""Connections (SQLite, Postgres) and adding their tables to the catalog."""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import catalog, connections, connectors, db
from app.main import app

client = TestClient(app)


@pytest.fixture
def shop(tmp_path):
    path = tmp_path / "shop.db"
    con = sqlite3.connect(path)
    con.executescript("""
      CREATE TABLE customers(customer_id INTEGER PRIMARY KEY, email TEXT, tier TEXT);
      CREATE TABLE orders(order_id INTEGER PRIMARY KEY, customer_id INTEGER, amount REAL, status TEXT);
      CREATE VIEW big_orders AS SELECT * FROM orders WHERE amount > 10;
      INSERT INTO customers VALUES (1,'a@x.com','gold'); INSERT INTO orders VALUES (1,1,10,'DONE'),(2,1,20,'DONE');
    """)
    con.commit()
    con.close()
    return connections.save_connection({"name": "shop", "engine": "sqlite", "path": str(path)})


def test_connection_test_and_secrets(shop):
    assert connections.test_connection({"engine": "sqlite", "path": shop["path"]})["ok"]
    assert connections.test_connection({"engine": "sqlite", "path": f'  "{shop["path"]}" '})["ok"]            # pasted quotes and spaces are tolerated
    bad = connections.test_connection({"engine": "sqlite", "path": "/no/such/file.db"})
    assert not bad["ok"] and "not found" in bad["message"].lower()
    pg = connections.save_connection({"name": "pg", "engine": "postgres", "host": "h", "database": "d", "user": "u", "password": "s3cret"})
    assert pg["has_password"] and "password_enc" not in pg and "s3cret" not in json.dumps(connections.list_connections())
    from app.config import META_DB
    with db.tx() as c:
        stored = c.execute("SELECT password_enc FROM connections WHERE id=?", (pg["id"],)).fetchone()["password_enc"]
    assert stored and "s3cret" not in stored and b"s3cret" not in META_DB.read_bytes()                        # encrypted at rest, in the database
    assert connections.save_connection({"name": "pg", "engine": "postgres", "host": "h2", "database": "d", "user": "u", "password": ""}, pg["id"])["has_password"]   # blank keeps it


def test_access_is_read_only(shop):
    with pytest.raises(connectors.ConnectorError):
        connections.open_connection(shop["id"]).query("DELETE FROM orders")
    assert sqlite3.connect(shop["path"]).execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 2


def test_register_assets_skips_existing_and_unregister_cascades(shop):
    r = connections.register_assets(shop["id"], [{"schema": "main", "name": "customers"}, {"schema": "main", "name": "orders"}, {"schema": "main", "name": "ghost"}, {"schema": "main", "name": "big_orders"}])
    assert r["added"] == ["customers", "orders", "big_orders"] and r["skipped"][0]["name"] == "ghost"
    t = catalog.load()["tables"]["orders"]
    assert t["connection"] == shop["id"] and t["pk"] == "order_id" and {c["name"]: c["type"] for c in t["columns"]}["amount"] == "REAL" and t["filters"] == []
    assert "classification" not in t and all("pii" not in c for c in t["columns"])
    assert connections.register_assets(shop["id"], [{"schema": "main", "name": "orders"}])["skipped"][0]["why"] == "already in the catalog"   # a selected table cannot be added twice
    assert catalog.load()["dataops"]["tables"]["orders"]["health"] == "HEALTHY"                                                          # it gets its Data Ops record right away
    catalog.save_part("joins", [{"id": "j1", "from": "orders", "to": "customers"}, {"id": "j2", "from": "customers", "to": "customers"}])
    catalog.save_part("measures", [{"id": "m1", "name": "a", "tables": ["orders"]}, {"id": "m2", "name": "b", "tables": ["customers"]}])
    catalog.save_part("glossary", [{"id": "g1", "term": "x", "tables": ["orders"]}, {"id": "g2", "term": "y", "tables": ["orders", "customers"]}])
    assert catalog.unregister("orders") == {"joins": 1, "measures": 1, "terms": 1}
    cl = catalog.load()
    assert "orders" not in cl["tables"] and "orders" not in cl["dataops"]["tables"]                                                      # its Data Ops went with it
    assert [j["id"] for j in cl["joins"]] == ["j2"] and [(g["id"], g["tables"]) for g in cl["glossary"]] == [("g2", ["customers"])]


def test_a_connection_that_tables_use_cannot_be_deleted_and_the_api_is_consistent(shop):
    connections.register_assets(shop["id"], [{"schema": "main", "name": "customers"}])
    assert client.delete(f"/api/connections/{shop['id']}").status_code == 403                                                  # admin only
    assert client.delete(f"/api/connections/{shop['id']}", headers={"X-Admin": "1"}).status_code == 409                       # and refused while tables use it
    cat = client.get("/api/catalog").json()
    assert cat["connections"][shop["id"]]["engine"] == "sqlite" and cat["tables"]["customers"]["connection"] == shop["id"]
    assert client.post("/api/catalog/tables/customers/unregister", headers={"X-Admin": "1"}).status_code == 200
    assert client.delete(f"/api/connections/{shop['id']}", headers={"X-Admin": "1"}).status_code == 200
    assert client.post("/api/catalog/tables/gold_orders_mart/unregister", headers={"X-Admin": "1"}).status_code == 409            # an agent uses it


@pytest.fixture
def warehouse(tmp_path):
    path = tmp_path / "wh.db"
    con = sqlite3.connect(path)
    con.executescript("""
      CREATE TABLE customers(customer_id INTEGER PRIMARY KEY, email TEXT UNIQUE, tier TEXT);
      CREATE TABLE orders(order_id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(customer_id), amount REAL);
      CREATE TABLE order_lines(order_id INTEGER NOT NULL REFERENCES orders(order_id), line_no INTEGER NOT NULL, sku TEXT, PRIMARY KEY(order_id, line_no));
      CREATE TABLE customer_profile(customer_id INTEGER PRIMARY KEY REFERENCES customers(customer_id), bio TEXT);
      CREATE TABLE loose(code TEXT, note TEXT);
      CREATE UNIQUE INDEX ux_loose_code ON loose(code);
      CREATE VIEW big_orders AS SELECT o.order_id, c.email FROM orders o JOIN customers c ON c.customer_id = o.customer_id WHERE o.amount > 10;
    """)
    con.commit()
    con.close()
    return connections.save_connection({"name": "wh", "engine": "sqlite", "path": str(path)})


def test_the_connector_reports_unique_keys_views_and_foreign_keys(warehouse):
    con = connections.open_connection(warehouse["id"])
    try:
        assets = {a["name"]: a for a in con.assets()}
        assert assets["big_orders"]["kind"] == "view" and assets["big_orders"]["definition"].startswith("SELECT o.order_id") and assets["orders"]["definition"] is None
        assert con.keys("main", "customers")["uniques"] == [["email"]] and con.keys("main", "loose")["uniques"] == [["code"]]
        assert con.keys("main", "order_lines")["pk"] == ["order_id", "line_no"]
        assert con.keys("main", "orders")["fks"][0]["ref_table"] == "customers"
    finally:
        con.close()


def test_registering_tables_copies_as_much_as_the_database_knows(warehouse):
    before = len(catalog.load()["joins"])
    r = connections.register_assets(warehouse["id"], [{"schema": "main", "name": n} for n in ("customers", "orders", "order_lines", "customer_profile", "loose", "big_orders")])
    assert r["skipped"] == [] and r["copied"]["joins"] == 3 and r["copied"]["views"] == 1 and r["copied"]["lineage"] == 1
    cat = catalog.load()
    t = cat["tables"]
    assert t["customers"]["grain"] == ["customer_id"] and t["order_lines"]["grain"] == ["order_id", "line_no"] and t["loose"]["grain"] == ["code"]     # primary key, composite key, or first unique key
    assert t["big_orders"]["kind"] == "view" and t["big_orders"]["defining_sql"].startswith("SELECT o.order_id") and t["big_orders"]["built_from"] == ["customers", "orders"]
    assert t["orders"]["kind"] == "raw" and t["orders"]["defining_sql"] == ""
    joins = {(j["from"], j["to"]): j for j in cat["joins"]}
    assert joins[("orders", "customers")]["clause"] == "orders.customer_id = customers.customer_id" and joins[("orders", "customers")]["card"] == "many-to-one" and joins[("orders", "customers")]["type"] == "INNER"
    assert joins[("customer_profile", "customers")]["card"] == "one-to-one"                                                                          # its key is the foreign key
    assert joins[("order_lines", "orders")]["card"] == "many-to-one" and ("customers", "orders") not in joins
    again = connections.register_assets(warehouse["id"], [{"schema": "main", "name": "orders"}])
    assert again["added"] == [] and len(catalog.load()["joins"]) == before + 3                                                                                # nothing is duplicated


def test_a_table_registered_before_its_parent_gets_no_join_to_a_table_that_is_not_there(warehouse):
    before = catalog.load()["joins"]
    r = connections.register_assets(warehouse["id"], [{"schema": "main", "name": "orders"}])
    assert r["copied"]["joins"] == 0 and catalog.load()["joins"] == before
