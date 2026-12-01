"""Data Ops: platform-defined health, notes and ops block for tables and jobs, and the REST endpoints that publish them."""
import pytest
from fastapi.testclient import TestClient

from app import catalog, dataops
from app.main import app

client = TestClient(app)


def _ids(table="gold_orders_mart"):
    return catalog.load()["tables"][table]["id"]


def test_every_table_has_an_id_and_a_default_healthy_record():
    cat = catalog.load()
    for n, t in cat["tables"].items():
        v = cat["dataops"]["tables"][n]
        assert v["table_id"] == t["id"] and v["health"] in dataops.HEALTH


def test_publish_over_rest_and_read_back():
    tid = _ids("dim_stores")
    r = client.put(f"/api/dataops/tables/{tid}", json={"health": "DEGRADED-DQ", "note": "Two stores report late.", "owner": "Marcus", "team": "Ops",
                                                       "channels": ["#stores", "teams: Store Ops"], "instructions": "Check POS sync first.", "source": "store-monitor"})
    assert r.status_code == 200
    v = client.get(f"/api/dataops/tables/{tid}").json()
    assert v["health"] == "DEGRADED-DQ" and v["note"] == "Two stores report late." and v["note_by"] == "store-monitor" and v["note_at"]
    assert v["channels"] == ["#stores", "teams: Store Ops"] and v["freshness"] == "assumed degraded" and v["jobs"][0]["name"]      # still linked to its job
    p = client.patch(f"/api/dataops/tables/{tid}", json={"health": "HEALTHY"})                                                      # PATCH is the same partial update
    assert p.status_code == 200 and p.json()["note"] == "Two stores report late." and p.json()["note_by"] == "store-monitor"       # the note is untouched by a status change
    assert client.put(f"/api/dataops/tables/{tid}", json={"note": "Resolved."}).json()["note_by"] != "store-monitor"                 # a new note records its own source


def test_only_the_platform_defined_fields_and_values_are_accepted():
    tid = _ids()
    for bad in ({"health": "BROKEN"}, {"note": "x" * 2001}, {"channels": "#a"}, {"channels": ["a"] * 13}, {"colour": "red"}, {"owner": 5}, {"jobs": "j1"}):
        assert client.put(f"/api/dataops/tables/{tid}", json=bad).status_code == 422, bad
    assert client.put("/api/dataops/tables/tbl_nope", json={"health": "HEALTHY"}).status_code == 404
    assert client.get("/api/dataops/tables/tbl_nope").status_code == 404
    assert client.get(f"/api/dataops/tables/{tid}").json()["health"] == "HEALTHY"                                                   # a rejected request changes nothing


def test_a_table_is_as_unhealthy_as_its_worst_job():
    tid = _ids("gold_refunds_mart")
    v = client.get(f"/api/dataops/tables/{tid}").json()
    assert v["own_health"] == "HEALTHY" and v["health"] == "CRITICAL-INC" and v["reasons"]
    client.put(f"/api/dataops/tables/{tid}", json={"health": "DEGRADED-DQ"})
    assert client.get(f"/api/dataops/tables/{tid}").json()["health"] == "CRITICAL-INC"      # the worse one wins
    j = v["jobs"][0]
    client.put(f"/api/dataops/jobs/{j['id']}", json={"health": "HEALTHY", "note": ""})
    assert client.get(f"/api/dataops/tables/{tid}").json()["health"] == "DEGRADED-DQ"       # now its own status shows


def test_jobs_are_global_and_a_table_can_point_to_several():
    a = client.post("/api/dataops/jobs", json={"name": "Nightly load", "schedule": {"cron": "0 3 * * *", "tz": "UTC"}, "owner": "Ana", "channels": ["#etl"]}).json()
    b = client.post("/api/dataops/jobs", json={"name": "Late fixups", "cron": "30 6 * * *"}).json()
    assert a["cron"] == "0 3 * * *" and a["tz"] == "UTC" and a["id"].startswith("job_") and a["health"] == "HEALTHY"
    assert client.post("/api/dataops/jobs", json={"name": "nightly LOAD"}).status_code == 422                     # names are unique, case-insensitively
    tid = _ids("dim_date")
    client.put(f"/api/dataops/tables/{tid}", json={"jobs": [a["id"], b["id"]]})
    assert [j["name"] for j in client.get(f"/api/dataops/tables/{tid}").json()["jobs"]] == ["Nightly load", "Late fixups"]
    assert client.put(f"/api/dataops/tables/{tid}", json={"jobs": ["job_nope"]}).status_code == 422
    client.put(f"/api/dataops/jobs/{b['id']}", json={"health": "CRITICAL-INC", "note": "disk full"})
    assert client.get(f"/api/dataops/tables/{tid}").json()["health"] == "CRITICAL-INC"                            # inherited from either job
    assert client.delete(f"/api/dataops/jobs/{b['id']}").status_code == 422                                       # in use: refused unless forced
    d = client.delete(f"/api/dataops/jobs/{b['id']}?force=true")
    assert d.status_code == 200 and d.json()["unlinked_from"] == ["dim_date"]
    assert client.get(f"/api/dataops/tables/{tid}").json()["health"] == "HEALTHY" and client.get(f"/api/dataops/jobs/{b['id']}").status_code == 404


def test_unregistering_a_table_removes_its_data_ops_and_links():
    from app import db
    tid = _ids("dim_promotions")
    client.put(f"/api/dataops/tables/{tid}", json={"note": "temp"})
    catalog.delete_table("dim_promotions")
    assert client.get(f"/api/dataops/tables/{tid}").status_code == 404
    with db.tx() as c:
        assert c.execute("SELECT COUNT(*) FROM dataops WHERE entity_id=?", (tid,)).fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM table_jobs WHERE table_id=?", (tid,)).fetchone()[0] == 0
    assert client.get("/api/dataops/jobs").json()                                                                  # jobs themselves are global and stay


def test_the_agent_view_is_read_only_and_shows_the_contact_only_when_not_healthy():
    v = client.get("/api/agents/thanksgiving_sales/dataops").json()
    assert v["overall_status"] == "CRITICAL-INC" and v["as_of"]
    by = {t["table"]: t for t in v["tables"]}
    assert by["gold_refunds_mart"]["status"] == "CRITICAL-INC" and by["gold_refunds_mart"]["contact"]["channels"]
    assert by["gold_orders_mart"]["status"] == "HEALTHY" and "contact" not in by["gold_orders_mart"]
    assert client.put("/api/agents/thanksgiving_sales/dataops", json={}).status_code == 405                       # nothing to write here: tables and jobs are the source of truth
    assert by["gold_refunds_mart"]["table_id"] == _ids("gold_refunds_mart")


def test_changing_health_changes_what_an_agent_is_compiled_from():
    before = catalog.fingerprint()
    client.put(f"/api/dataops/tables/{_ids('gold_sales_mart')}", json={"health": "CRITICAL-INC", "note": "sales feed broken"})
    assert catalog.fingerprint() != before
    cfg = catalog.effective_for("thanksgiving_sales")
    assert cfg["ops"]["tables"]["gold_sales_mart"]["health"] == "CRITICAL-INC"
