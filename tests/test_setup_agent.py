"""Setup with AI Agent, plan only: the plan draft, the database probes with their limits and the personal-data gate, the plan tools, and saved drafts.
No model is called here. Nothing the setup agent does may touch the catalog, the agents or Data Ops."""
import json
import sqlite3

import pytest

from app import catalog, connections, db, store
from app.setup_agent import plan as planmod
from app.setup_agent import store as runs
from app.setup_agent.plan import Draft, apply_edit, new_plan
from app.setup_agent.probe import Probe, ProbeError
from app.setup_agent.tools import apply_answer, make_tools


@pytest.fixture
def shop(tmp_path):
    path = tmp_path / "shop.db"
    con = sqlite3.connect(path)
    con.executescript("""
      CREATE TABLE customers(customer_id INTEGER PRIMARY KEY, email TEXT, contact TEXT, tier TEXT);
      CREATE TABLE orders(order_id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(customer_id), amount REAL, status TEXT, is_test INTEGER);
    """)
    for i in range(1, 31):
        con.execute("INSERT INTO customers VALUES (?,?,?,?)", (i, f"user{i}@example.com", f"+1 215 555 {1000 + i}", "gold" if i % 3 == 0 else "basic"))
    for i in range(1, 101):
        con.execute("INSERT INTO orders VALUES (?,?,?,?,?)", (i, (i % 30) + 1 if i != 100 else None, float(i), "DONE" if i % 10 else "CANCELLED", 1 if i % 25 == 0 else 0))
    con.commit()
    con.close()
    return connections.save_connection({"name": "shop", "engine": "sqlite", "path": str(path)})


def make(shop, tables=("customers", "orders"), brief="a shop"):
    d = Draft(new_plan(shop["id"], [{"schema": "main", "name": t} for t in tables], brief))
    return d, Probe(d), make_tools(d)


def call(T, tool_name, /, **kw):
    return json.loads(T[tool_name].invoke(kw))


# ───────────── the plan ─────────────
def test_the_table_limit_is_ten_and_lives_in_one_place():
    ok = [{"name": f"t{i}"} for i in range(10)]
    assert len(new_plan("c", ok, "")["tables"]) == 10
    with pytest.raises(ValueError, match="at most 10"):
        new_plan("c", ok + [{"name": "t10"}], "")
    with pytest.raises(ValueError):
        new_plan("c", [], "")
    with pytest.raises(ValueError, match="twice"):
        new_plan("c", [{"name": "a"}, {"name": "a"}], "")


def test_every_change_bumps_the_version_and_notes_what_changed():
    d = Draft(new_plan("c", [{"name": "a"}], ""))
    row = d.upsert("measures", lambda x: x["name"], {"name": "m"})
    assert d.plan["version"] == 1 and d.plan["changed"] == [row["id"]]
    again = d.upsert("measures", lambda x: x["name"], {"name": "m", "desc": "x"})
    assert again["id"] == row["id"] and len(d.plan["measures"]) == 1 and again["desc"] == "x"           # same key replaces, never duplicates
    d.drop("measures", row["id"])
    assert row["id"] in d.plan["dropped"]
    d.drop("measures", row["id"], False)
    assert d.plan["dropped"] == []
    with pytest.raises(KeyError):
        d.drop("measures", "nope")


def test_direct_edits_are_limited_to_a_few_fields():
    d = Draft(new_plan("c", [{"name": "a"}], ""))
    d.plan["tables"]["a"]["columns"] = [{"name": "x", "desc": "", "synonyms": []}]
    apply_edit(d, {"op": "set", "path": "tables.a.description", "value": "Orders"})
    apply_edit(d, {"op": "set", "path": "tables.a.columns.x.synonyms", "value": ["buyer", " ", "client"]})
    apply_edit(d, {"op": "set", "path": "agent.name", "value": "Shop"})
    assert d.plan["tables"]["a"]["description"] == "Orders" and d.plan["tables"]["a"]["source"] == "user"
    assert d.plan["tables"]["a"]["columns"][0]["synonyms"] == ["buyer", "client"] and d.plan["agent"]["name"] == "Shop"
    for bad in ({"op": "set", "path": "connection_id", "value": "x"}, {"op": "set", "path": "tables.a.profile", "value": "x"}, {"op": "delete"}):
        with pytest.raises(ValueError):
            apply_edit(d, bad)


# ───────────── probes ─────────────
def test_profile_reads_the_table_and_withholds_personal_data(shop):
    d, p, T = make(shop)
    out = call(T, "profile_table", table="customers")
    cols = {c["name"]: c for c in out["columns"]}
    assert out["rows"] == 30 and out["primary_key"] == ["customer_id"] and out["pk_unique"] is True and "customer_id" in out["unique_columns"]
    assert "WITHHELD" in cols["email"]["pii"] and "min" not in cols["email"] and "values" not in cols["email"]          # named like personal data: never read
    assert "WITHHELD" in cols["contact"]["pii"]                                                                       # the name is harmless, its values look like phone numbers
    assert "pii" not in cols["tier"] and cols["tier"]["values"][0][0] in ("basic", "gold")
    t = d.plan["tables"]["customers"]
    assert [c["pii"] for c in t["columns"] if c["name"] in ("email", "contact")] == ["suspect", "suspect"] and t["profile"]["rows"] == 30
    assert "user1@example.com" not in json.dumps(d.snapshot())                                                         # no personal value reached the plan either
    o = call(T, "profile_table", table="orders")
    assert o["foreign_keys"][0]["ref_table"] == "customers" and {c["name"]: c for c in o["columns"]}["customer_id"]["null_pct"] == 1.0


def test_dates_and_plain_numbers_are_not_mistaken_for_personal_data():
    from app.setup_agent.probe import looks_personal
    for v in ("2026-11-19", "2026/11/19", "2026-11-19 09:30:00", "19.11.2026", "1000000001", "12345678901", "-5551234567", "hello world"):
        assert not looks_personal(v), v
    for v in ("a@b.co", "+1 215 555 1234", "(215) 555-1234", "215-555-1234", "+44 20 7946 0958"):
        assert looks_personal(v), v


def test_a_text_column_of_dates_is_not_withheld(tmp_path):
    path = tmp_path / "d.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, placed TEXT, ref TEXT)")
    for i in range(1, 31):
        con.execute("INSERT INTO t VALUES (?,?,?)", (i, f"2026-11-{(i % 28) + 1:02d} 10:00:00", f"{1000000000 + i}"))
    con.commit(); con.close()
    c = connections.save_connection({"name": "d", "engine": "sqlite", "path": str(path)})
    d, p, T = make(c, tables=("t",))
    out = call(T, "profile_table", table="t")
    assert all("pii" not in col for col in out["columns"]) and call(T, "distinct_values", table="t", column="placed")["total_distinct"] > 20


def test_a_withheld_column_is_closed_to_every_probe_until_the_user_answers(shop):
    d, p, T = make(shop)
    call(T, "profile_table", table="customers")
    assert "withheld" in call(T, "distinct_values", table="customers", column="email")["error"]
    s = call(T, "sample_rows", table="customers", rows=3)
    assert "email" not in s["columns"] and "email" in s["withheld"] and "tier" in s["columns"]
    assert "withheld" in call(T, "run_check", sql="SELECT email FROM customers")["error"].lower()
    assert "SELECT *" in call(T, "run_check", sql="SELECT * FROM customers")["error"]
    assert call(T, "run_check", sql="SELECT COUNT(*) FROM customers")["rows"] == [[30]]                              # counting rows is fine
    q = call(T, "ask_question", text="Is email personal data?", options=["Yes, treat as personal data", "No"], kind="pii", table="customers", columns=["email", "contact"])
    assert d.plan["tables"]["customers"]["status"] == "studying"
    call(T, "finish_table", table="customers")
    assert d.plan["tables"]["customers"]["status"] == "needs_answer"
    apply_answer(d, q["id"], index=0)                                                                                   # yes: closed for good
    assert "withheld" in call(T, "distinct_values", table="customers", column="email")["error"] and d.plan["tables"]["customers"]["status"] == "ready"
    q2 = call(T, "ask_question", text="Is contact personal data?", options=["Yes", "No, it is a store line"], kind="pii", table="customers", columns=["contact"])
    apply_answer(d, q2["id"], index=1)                                                                                  # no: the user cleared it
    assert call(T, "distinct_values", table="customers", column="contact")["total_distinct"] == 30


def test_queries_stay_inside_the_plan_and_are_limited(shop):
    d, p, T = make(shop, tables=("orders",))
    call(T, "profile_table", table="orders")
    assert "not one of the tables" in call(T, "run_check", sql="SELECT * FROM customers")["error"]
    assert "read-only" in call(T, "run_check", sql="DELETE FROM orders")["error"].lower() or "Only SELECT" in call(T, "run_check", sql="DELETE FROM orders")["error"]
    assert "one statement" in call(T, "run_check", sql="SELECT 1; SELECT 2")["error"].lower()
    r = call(T, "run_check", sql="SELECT order_id FROM orders", limit=500)
    assert r["row_count"] == 50 and r["truncated"] is True                                                              # never more than 50 rows
    assert call(T, "sample_rows", table="orders", rows=500)["rows"].__len__() == 20                                      # never more than 20 sample rows
    assert call(T, "distinct_values", table="orders", column="status", limit=500)["total_distinct"] == 2
    assert "no column" in call(T, "distinct_values", table="orders", column="nope")["error"]


def test_a_join_is_measured_before_it_is_added(shop):
    d, p, T = make(shop)
    call(T, "profile_table", table="customers"); call(T, "profile_table", table="orders")
    r = call(T, "check_join", from_table="orders", from_columns=["customer_id"], to_table="customers", to_columns=["customer_id"])
    assert r["match_rate"] == 1.0 and r["rows_with_key"] == 99 and r["cardinality"] == "many-to-one" and r["fan_out_warning"] is None
    added = call(T, "add_join", from_table="orders", from_columns=["customer_id"], to_table="customers", to_columns=["customer_id"], name="placed by")
    assert added["confidence"] == "high" and d.plan["joins"][0]["card"] == "many-to-one" and d.plan["joins"][0]["check"]["rows_matched"] == 99
    call(T, "add_join", from_table="orders", from_columns=["customer_id"], to_table="customers", to_columns=["customer_id"], name="renamed")
    assert len(d.plan["joins"]) == 1 and d.plan["joins"][0]["name"] == "renamed"                                       # replaced, not duplicated
    rev = call(T, "check_join", from_table="customers", from_columns=["customer_id"], to_table="orders", to_columns=["customer_id"])
    assert rev["cardinality"] == "one-to-many" and "multiplies" in rev["fan_out_warning"]
    assert "same number" in call(T, "check_join", from_table="orders", from_columns=["customer_id", "status"], to_table="customers", to_columns=["customer_id"])["error"]
    assert "withheld" in call(T, "check_join", from_table="orders", from_columns=["customer_id"], to_table="customers", to_columns=["email"])["error"]


# ───────────── plan tools ─────────────
def test_measures_filters_and_samples_must_run_before_they_enter_the_plan(shop):
    d, p, T = make(shop, tables=("orders",))
    call(T, "profile_table", table="orders")
    bad = call(T, "add_measure", name="broken", description="x", sql="SELECT SUM(nope) FROM orders")
    assert "error" in bad and d.plan["measures"] == []
    ok = call(T, "add_measure", name="revenue", description="Order total", sql="SELECT SUM(amount) FROM orders", synonyms=["sales"], tables=["orders"])
    assert ok["result_preview"] == [[5050.0]] and d.plan["measures"][0]["check"]["ok"] and d.plan["measures"][0]["tables"] == ["orders"]
    f = call(T, "add_filter", table="orders", name="exclude_test", condition="is_test = 0", kind="mandatory", why="ignore test orders")
    assert d.plan["filters"][0]["check"] == {"matched": 96, "total": 100, "pct": 96.0, "ms": d.plan["filters"][0]["check"]["ms"]} and "96.0%" in f["evidence"]
    assert "error" in call(T, "add_filter", table="orders", name="x", condition="nope = 1")
    assert "must be" in call(T, "add_filter", table="orders", name="x", condition="1=1", kind="other")["error"]
    s = call(T, "add_sample", question="How many orders?", sql="SELECT COUNT(*) FROM orders")
    assert s["rows"] == 1 and "error" in call(T, "add_sample", question="bad", sql="SELECT FROM")
    assert len(d.plan["samples"]) == 1


def test_describing_tables_and_columns_and_back_and_forth_edits(shop):
    d, p, T = make(shop)
    call(T, "profile_table", table="orders")
    call(T, "set_table_field", table="orders", field="description", value="One row per order.", evidence="order_id is unique")
    call(T, "set_table_field", table="orders", field="kind", value="fact")
    assert "must be" in call(T, "set_table_field", table="orders", field="status", value="x")["error"]
    call(T, "set_column", table="orders", column="amount", description="Order value", important=True)
    call(T, "add_synonym", table="orders", column="amount", synonym="revenue")
    call(T, "add_synonym", table="orders", column="amount", synonym="REVENUE")                                         # no duplicates, whatever the case
    call(T, "add_synonym", table="orders", column="amount", synonym="sales")
    t = d.plan["tables"]["orders"]
    amount = next(c for c in t["columns"] if c["name"] == "amount")
    assert t["description"] == "One row per order." and t["kind"] == "fact" and amount["desc"] == "Order value" and amount["important"] and amount["synonyms"] == ["revenue", "sales"]
    assert call(T, "add_value_synonym", table="orders", column="status", value="CANCELLED", synonym="voided")["synonyms"] == ["voided"]
    assert "does not occur" in call(T, "add_value_synonym", table="orders", column="status", value="NOPE", synonym="x")["error"]
    g = call(T, "set_grain", table="orders", columns=["order_id"])
    assert g["unique"] is True and t["grain"] == ["order_id"] and t["grain_check"]["unique"]
    assert call(T, "set_grain", table="orders", columns=["status"])["unique"] is False
    v = d.plan["version"]
    call(T, "set_column", table="orders", column="amount", description="Order value after discounts")                     # the user asks for a change, it replaces
    assert next(c for c in d.plan["tables"]["orders"]["columns"] if c["name"] == "amount")["desc"] == "Order value after discounts" and d.plan["version"] > v and d.plan["changed"] == ["c:orders.amount"]
    assert call(T, "drop_item", kind="table", item_id="orders")["ok"] and "orders" in d.plan["dropped"]
    assert "error" in call(T, "drop_item", kind="join", item_id="zzz")


def test_nothing_the_setup_agent_does_reaches_the_catalog(shop):
    def counts():
        with db.tx() as c:
            return [c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("catalog_tables", "catalog_columns", "catalog_joins", "catalog_measures", "catalog_glossary", "catalog_domains",
                                                                                   "catalog_knowledge", "catalog_incidents", "agents", "dataops")], db.meta_get("catalog_version")
    before = counts()
    d, p, T = make(shop)
    for t in ("customers", "orders"):
        call(T, "profile_table", table=t)
    call(T, "add_measure", name="n", description="d", sql="SELECT COUNT(*) FROM orders")
    call(T, "add_join", from_table="orders", from_columns=["customer_id"], to_table="customers", to_columns=["customer_id"])
    call(T, "add_glossary", term="VIP", definition="gold tier", tables=["customers"])
    call(T, "set_agent", name="Shop", purpose="Answers shop questions")
    assert counts() == before


# ───────────── saved drafts ─────────────
def test_drafts_are_saved_separately_and_deleted_alone(shop):
    d, p, T = make(shop)
    r = runs.create(shop["id"], "Shop setup", "a shop", d.snapshot())
    assert r["status"] == "draft" and r["plan"]["tables"].keys() == {"customers", "orders"} and r["messages"] == []
    d.mutate(lambda pl: pl["agent"].__setitem__("name", "Shop"))
    runs.save(r["id"], plan=d.snapshot(), messages=[{"role": "user", "text": "hi"}])
    got = runs.get(r["id"])
    assert got["plan"]["agent"]["name"] == "Shop" and got["messages"][0]["text"] == "hi" and [x["id"] for x in runs.list_runs()] == [r["id"]]
    n = len(catalog.load()["tables"])
    assert runs.delete(r["id"]) and runs.get(r["id"]) is None and runs.delete(r["id"]) is False and len(catalog.load()["tables"]) == n


# ───────────── the API ─────────────
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.setup_agent import runner  # noqa: E402

client = TestClient(app)
ADMIN = {"X-Admin": "1"}


def create(shop, tables=("customers", "orders"), brief="A shop agent.\nMore text.", headers=ADMIN):
    return client.post("/api/setup/runs", json={"connection_id": shop["id"], "tables": [{"schema": "main", "name": t} for t in tables], "brief": brief}, headers=headers)


def test_creating_a_run_checks_admin_the_limit_and_the_tables(shop):
    assert create(shop, headers={}).status_code == 403
    assert create(shop, tables=("ghost",)).status_code == 422 and "Not found" in create(shop, tables=("ghost",)).json()["detail"]
    assert client.post("/api/setup/runs", json={"connection_id": "nope", "tables": [{"name": "orders"}]}, headers=ADMIN).status_code == 404
    many = [{"schema": "main", "name": f"t{i}"} for i in range(11)]
    r = client.post("/api/setup/runs", json={"connection_id": shop["id"], "tables": many}, headers=ADMIN)
    assert r.status_code == 422 and "at most 10" in r.json()["detail"]
    ok = create(shop)
    assert ok.status_code == 200 and ok.json()["title"] == "A shop agent." and set(ok.json()["plan"]["tables"]) == {"customers", "orders"}
    t = client.get(f"/api/setup/connections/{shop['id']}/tables").json()
    assert {x["name"] for x in t} == {"customers", "orders"}


def test_edits_and_answers_change_the_saved_plan(shop):
    rid = create(shop).json()["id"]
    draft = runner.state(rid)["draft"]
    call(make_tools(draft), "profile_table", table="customers")
    q = call(make_tools(draft), "ask_question", text="Personal data?", options=["Yes", "No"], kind="pii", table="customers", columns=["email"])
    assert client.patch(f"/api/setup/runs/{rid}/plan", json={"edits": [{"op": "set", "path": "tables.customers.description", "value": "People who buy."}]}).status_code == 403
    r = client.patch(f"/api/setup/runs/{rid}/plan", json={"edits": [{"op": "set", "path": "tables.customers.description", "value": "People who buy."}]}, headers=ADMIN)
    assert r.status_code == 200 and "t:customers" in r.json()["changed"] and runs.get(rid)["plan"]["tables"]["customers"]["description"] == "People who buy."
    assert client.patch(f"/api/setup/runs/{rid}/plan", json={"edits": [{"op": "set", "path": "connection_id", "value": "x"}]}, headers=ADMIN).status_code == 422
    a = client.post(f"/api/setup/runs/{rid}/answer", json={"question_id": q["id"], "option": 0}, headers=ADMIN)
    assert a.status_code == 200 and a.json()["question"]["answer"]["index"] == 0
    assert [c["pii"] for c in runs.get(rid)["plan"]["tables"]["customers"]["columns"] if c["name"] == "email"] == ["yes"]
    assert client.post(f"/api/setup/runs/{rid}/answer", json={"question_id": "q99", "option": 0}, headers=ADMIN).status_code == 422
    assert client.get(f"/api/setup/runs/{rid}").json()["plan"]["tables"]["customers"]["description"] == "People who buy."


def test_chat_streams_events_starts_from_the_brief_and_one_at_a_time(shop, monkeypatch):
    rid = create(shop).json()["id"]
    seen = []

    def fake(run_id, message, refs=None):
        seen.append(message)
        st = runner.state(run_id)
        assert st["busy"] is True
        yield {"type": "plan", "plan": st["draft"].snapshot(), "changed": []}
        yield {"type": "step", "who": "Setup agent", "kind": "call", "text": "Reading the plan"}
        yield {"type": "message", "text": "Done."}
    monkeypatch.setattr(runner, "run", fake)
    assert client.post(f"/api/setup/runs/{rid}/chat", json={}).status_code == 403
    r = client.post(f"/api/setup/runs/{rid}/chat", json={}, headers=ADMIN)
    evs = [json.loads(l[6:]) for l in r.text.split("\n\n") if l.startswith("data: ")]
    assert [e["type"] for e in evs] == ["plan", "step", "message", "done"]
    assert "Tables: customers, orders" in seen[0] and "A shop agent." in seen[0]                                       # no message: the brief starts the conversation
    assert runner.state(rid)["busy"] is False
    runner.state(rid)["busy"] = True
    assert client.post(f"/api/setup/runs/{rid}/chat", json={"message": "hi"}, headers=ADMIN).status_code == 409        # one message at a time
    runner.state(rid)["busy"] = False
    runs.save(rid, messages=[{"role": "user", "text": "x"}])
    assert client.post(f"/api/setup/runs/{rid}/chat", json={}, headers=ADMIN).status_code == 422                       # later messages need text


def test_approve_never_creates_anything_and_runs_can_be_deleted(shop):
    rid = create(shop).json()["id"]
    before = len(catalog.load()["tables"]), len(store.list_agent_ids())
    r = client.post(f"/api/setup/runs/{rid}/approve", headers=ADMIN)
    assert r.status_code == 409 and "Plan only" in r.json()["detail"]
    assert (len(catalog.load()["tables"]), len(store.list_agent_ids())) == before
    assert client.delete(f"/api/setup/runs/{rid}").status_code == 403
    assert client.delete(f"/api/setup/runs/{rid}", headers=ADMIN).status_code == 200 and client.get(f"/api/setup/runs/{rid}").status_code == 404
    assert [x["id"] for x in client.get("/api/setup/runs").json()] == []


def test_a_probe_works_before_the_table_was_profiled(shop):
    d, p, T = make(shop, tables=("orders",))
    assert call(T, "sample_rows", table="orders", rows=2)["columns"][0] == "order_id"                                  # agents often ask for several things at once
    assert call(T, "distinct_values", table="orders", column="status")["total_distinct"] == 2


# ───────────── adding tables to a plan that exists ─────────────
def test_tables_can_be_added_up_to_the_limit_and_dropping_makes_room():
    d = Draft(new_plan("c", [{"name": f"t{i}"} for i in range(9)], ""))
    assert d.add_tables([{"name": "t9"}]) == ["t9"] and d.plan["changed"] == ["t:t9"] and d.plan["tables"]["t9"]["status"] == "studying" and "t9" in d.plan["agent"]["tables"]
    with pytest.raises(ValueError, match="at most 10"):
        d.add_tables([{"name": "t10"}])
    with pytest.raises(ValueError, match="already in the plan"):
        d.add_tables([{"name": "t9"}])
    d.plan["dropped"] = ["t0"]                                                                    # a dropped table no longer counts
    assert d.add_tables([{"name": "t10"}]) == ["t10"]


def test_the_agent_can_list_and_add_tables_from_chat(shop):
    d, p, T = make(shop, tables=("orders",))
    av = call(T, "list_available_tables")
    assert [t["table"] for t in av["available"]] == ["customers"] and av["in_plan"] == 1
    assert "Not found" in call(T, "add_tables", tables=["ghost"])["error"]
    r = call(T, "add_tables", tables=["customers"])
    assert r["added"] == ["customers"] and set(d.plan["tables"]) == {"orders", "customers"}
    assert "already in the plan" in call(T, "add_tables", tables=["customers"])["error"]
    assert call(T, "profile_table", table="customers")["rows"] == 30                                # and it can be studied right away


def test_the_api_adds_tables_to_a_saved_plan(shop):
    rid = create(shop, tables=("orders",)).json()["id"]
    body = {"tables": [{"schema": "main", "name": "customers"}]}
    assert client.post(f"/api/setup/runs/{rid}/tables", json=body).status_code == 403
    assert client.post(f"/api/setup/runs/{rid}/tables", json={"tables": [{"name": "ghost"}]}, headers=ADMIN).status_code == 422
    runner.state(rid)["busy"] = True
    assert client.post(f"/api/setup/runs/{rid}/tables", json=body, headers=ADMIN).status_code == 409
    runner.state(rid)["busy"] = False
    r = client.post(f"/api/setup/runs/{rid}/tables", json=body, headers=ADMIN)
    assert r.status_code == 200 and r.json()["added"] == ["customers"] and "t:customers" in r.json()["changed"]
    assert set(runs.get(rid)["plan"]["tables"]) == {"orders", "customers"}
    assert client.post(f"/api/setup/runs/{rid}/tables", json=body, headers=ADMIN).status_code == 422          # already there


# ───────────── replying about items in the plan ("Discuss") ─────────────
def test_a_reference_resolves_to_the_items_current_content(shop):
    d, p, T = make(shop)
    call(T, "profile_table", table="orders"); call(T, "profile_table", table="customers")
    j = call(T, "add_join", from_table="orders", from_columns=["customer_id"], to_table="customers", to_columns=["customer_id"])
    m = call(T, "add_measure", name="revenue", description="Order total", sql="SELECT SUM(amount) FROM orders")
    call(T, "add_glossary", term="VIP", definition="gold tier", tables=["customers"])
    call(T, "set_column", table="orders", column="amount", description="Order value")
    call(T, "ask_question", text="Cancelled orders?", options=["Keep", "Exclude"])
    plan = d.snapshot()
    ref = lambda k, i: planmod.describe_ref(plan, k, i)  # noqa: E731
    assert ref("join", j["id"])["card"] == "many-to-one" and ref("measure", m["id"])["sql"].startswith("SELECT SUM") and ref("glossary", "g3")["term"] == "VIP"
    assert ref("column", "orders.amount")["desc"] == "Order value" and ref("table", "orders")["columns"][0]["name"] == "order_id" and ref("agent", "agent")["model"]
    assert ref("question", "q4")["text"] == "Cancelled orders?"
    assert ref("measure", "m99") is None and ref("column", "orders.nope") is None and ref("table", "ghost") is None and ref("zzz", "1") is None


def test_the_message_to_the_agent_carries_the_referenced_items_and_the_users_words(shop):
    d, p, T = make(shop, tables=("orders",))
    call(T, "profile_table", table="orders")
    m = call(T, "add_measure", name="revenue", description="Order total", sql="SELECT SUM(amount) FROM orders")
    text = planmod.compose(d.snapshot(), "exclude test orders", [{"kind": "measure", "id": m["id"]}, {"kind": "measure", "id": "m99"}])
    assert text.startswith("The user is replying about these items") and f"measure {m['id']}" in text and "SELECT SUM(amount)" in text and text.endswith("The user says: exclude test orders")
    assert "m99" not in text                                                                                          # an item that is gone is skipped
    assert planmod.compose(d.snapshot(), "hello", []) == "hello" and planmod.compose(d.snapshot(), "hello", [{"kind": "measure", "id": "m99"}]) == "hello"
    many = planmod.compose(d.snapshot(), "x", [{"kind": "table", "id": "orders"}] * 20)
    assert many.count("- table orders") == planmod.MAX_REFS
    assert planmod.clean_refs([{"kind": "table", "id": "orders", "label": "orders"}, {"kind": "evil", "id": "x"}, "junk", {"kind": "join"}]) == [{"kind": "table", "id": "orders", "label": "orders"}]


def test_the_runner_sends_the_context_and_keeps_the_references_with_the_message(shop, monkeypatch):
    rid = create(shop, tables=("orders",)).json()["id"]
    draft = runner.state(rid)["draft"]
    m = call(make_tools(draft), "add_measure", name="revenue", description="d", sql="SELECT COUNT(*) FROM orders")
    got = []

    class Stub:
        def stream(self, payload, *a, **k):
            got.append(payload["messages"][0].content)
            return iter([])
    runner.state(rid)["agent"] = Stub()
    list(runner.run(rid, "rename it", [{"kind": "measure", "id": m["id"], "label": "revenue"}]))
    assert "measure " + m["id"] in got[0] and got[0].endswith("The user says: rename it")
    saved = runs.get(rid)["messages"]
    assert saved[0] == {"role": "user", "text": "rename it", "refs": [{"kind": "measure", "id": m["id"], "label": "revenue"}]}       # the screen shows the chip again after a reload


def test_the_chat_endpoint_passes_the_references_on(shop, monkeypatch):
    rid = create(shop).json()["id"]
    seen = []

    def fake(run_id, message, refs=None):
        seen.append((message, refs))
        yield {"type": "message", "text": "ok"}
    monkeypatch.setattr(runner, "run", fake)
    client.post(f"/api/setup/runs/{rid}/chat", json={"message": "change it", "refs": [{"kind": "table", "id": "orders", "label": "orders"}]}, headers=ADMIN)
    runs.save(rid, messages=[{"role": "user", "text": "x"}])
    client.post(f"/api/setup/runs/{rid}/chat", json={"message": "again", "refs": [{"kind": "table", "id": "orders", "label": "orders"}]}, headers=ADMIN)
    assert seen[-1] == ("again", [{"kind": "table", "id": "orders", "label": "orders"}])
