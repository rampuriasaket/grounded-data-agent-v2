"""The Ontology for Data Agent: defined in code with permanent IDs. Labels are data (an admin can change them); structure is not."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import cgstore, ontology, store
from app.graph import KnowledgeGraph
from app.main import app
from app.ontology import CLS, REL, lock

client = TestClient(app)
ADMIN = {"X-Admin": "1"}
AGENT = "thanksgiving_sales"
BASELINE = json.loads((Path(__file__).parent / "fixtures" / "graph_baseline.json").read_text())      # every seeded agent's graph as built before the ontology moved into code


# ───────────── the schema is sound ─────────────
def test_the_schema_checks_itself():
    assert ontology.check_registry() == []
    assert len(ontology.ENTITIES) == 14 and len(ontology.RELATIONSHIPS) == 29


def test_code_uses_ids_that_exist_and_every_entity_and_relationship_has_a_constant():
    consts = {v for k, v in vars(CLS).items() if k.isupper()}, {v for k, v in vars(REL).items() if k.isupper()}
    assert consts[0] == set(ontology.ENTITIES) and consts[1] == set(ontology.RELATIONSHIPS)


def test_every_relationship_pair_has_cardinality_at_both_ends_and_a_declared_direction():
    for r in ontology.load()["relations"]:
        for p in r["pairs"]:
            assert p["out"] in ("1", "0..1", "1..*", "0..*") and p["in"] in ("1", "0..1", "1..*", "0..*"), r["id"]


# ───────────── permanent IDs ─────────────
def test_the_id_lock_matches_the_schema():
    assert lock.problems() == []


def test_removing_changing_or_reusing_an_id_fails(monkeypatch):
    real = lock.read()
    gone = json.loads(json.dumps(real))
    gone["ids"]["cls.removed_for_test"] = {"kind": "entity", "key": "removed_for_test", "status": "active"}
    monkeypatch.setattr(lock, "read", lambda: gone)
    assert any("cls.removed_for_test was removed" in p for p in lock.problems())
    changed = json.loads(json.dumps(real))
    changed["ids"][CLS.TABLE]["key"] = "something_else"
    monkeypatch.setattr(lock, "read", lambda: changed)
    assert any(f"{CLS.TABLE} used to stand for" in p for p in lock.problems())
    reused = json.loads(json.dumps(real))
    reused["ids"][CLS.PERSON]["status"] = "retired"
    monkeypatch.setattr(lock, "read", lambda: reused)
    assert any(f"{CLS.PERSON} is retired and must not be used again" in p for p in lock.problems())
    monkeypatch.setattr(lock, "read", lambda: {"ids": {k: v for k, v in real["ids"].items() if k != CLS.TABLE}})
    assert any(f"{CLS.TABLE} is new" in p for p in lock.problems())


# ───────────── labels are data ─────────────
def label_of(item_id):
    onto = ontology.load()
    for c in onto["classes"]:
        if c["id"] == item_id:
            return c["name"]
        for a in c["attributes"]:
            if a["id"] == item_id:
                return a["name"]
    for r in onto["relations"]:
        if r["id"] == item_id:
            return r["name"]


def test_a_renamed_label_shows_everywhere_but_touches_no_graph():
    cgstore.ensure(AGENT)
    before = cgstore.pointer(AGENT)
    fp = ontology.fingerprint()
    assert client.put(f"/api/admin/labels/{CLS.TABLE}", json={"label": "Dataset", "description": "Our word for it."}, headers=ADMIN).status_code == 200
    assert client.put(f"/api/admin/labels/{REL.HAS_COLUMN}", json={"label": "CONTAINS"}, headers=ADMIN).status_code == 200
    assert label_of(CLS.TABLE) == "Dataset" and label_of(REL.HAS_COLUMN) == "CONTAINS"
    assert ontology.fingerprint() == fp                                        # structure is the same, so nothing is out of date
    st = cgstore.ensure(AGENT)
    assert st["rebuilt"] is False and st["build"] == before["build"]
    kg, _ = cgstore.load(AGENT)
    assert any(d["cls"] == CLS.TABLE for _, d in kg.G.nodes(data=True)) and any(d["rel"] == REL.HAS_COLUMN for _, _, d in kg.G.edges(data=True))
    j = kg.to_json()
    assert {n["class_name"] for n in j["nodes"] if n["cls"] == CLS.TABLE} == {"Dataset"} and {e["rel_name"] for e in j["edges"] if e["rel"] == REL.HAS_COLUMN} == {"CONTAINS"}
    o = client.get("/api/ontology").json()
    assert next(c for c in o["schema"]["classes"] if c["id"] == CLS.TABLE)["name"] == "Dataset"
    assert client.delete(f"/api/admin/labels/{CLS.TABLE}", headers=ADMIN).status_code == 200
    assert label_of(CLS.TABLE) == "Table"                                      # back to the default


def test_label_changes_need_admin_mode_and_a_real_id():
    assert client.get("/api/admin/labels").status_code == 403
    assert client.put(f"/api/admin/labels/{CLS.TABLE}", json={"label": "x"}).status_code == 403
    assert client.put("/api/admin/labels/cls.nope", json={"label": "x"}, headers=ADMIN).status_code == 404
    assert client.put(f"/api/admin/labels/{CLS.TABLE}", json={"label": "x" * 200}, headers=ADMIN).status_code == 422
    rows = client.get("/api/admin/labels", headers=ADMIN).json()
    assert {r["kind"] for r in rows["items"]} == {"entity", "attribute", "relationship", "relationship attribute"} and rows["lock_problems"] == []


# ───────────── the new builder gives the same graph as before, plus the people ─────────────
@pytest.mark.parametrize("agent_id", sorted(BASELINE))
def test_every_node_and_edge_built_before_is_still_built(agent_id):
    cls = {"Table": CLS.TABLE, "Column": CLS.COLUMN, "Filter": CLS.FILTER, "Metric": CLS.METRIC, "GlossaryTerm": CLS.GLOSSARY_TERM, "SampleQuery": CLS.SAMPLE_QUERY, "DataOps": CLS.DATA_OPS, "Job": CLS.JOB}
    rel = {"hasColumn": REL.HAS_COLUMN, "hasFilter": REL.HAS_FILTER, "joinsTo": REL.JOINS_TO, "dependsOn": REL.DEPENDS_ON, "usesTable": REL.USES_TABLE, "refersTo": REL.REFERS_TO,
           "relatesToTable": REL.RELATES_TO_TABLE, "hasDataOps": REL.HAS_DATAOPS}
    old, (kg, _) = BASELINE[agent_id], cgstore.load(agent_id)
    nodes = {n: (d["cls"], d["label"], d["sub"]) for n, d in kg.G.nodes(data=True)}
    for n, (c, label, sub) in old["nodes"].items():
        assert nodes[n] == (cls[c], label, sub), n
    edges = {(f, t, d["rel"], d["label"]) for f, t, d in kg.G.edges(data=True)}
    for f, t, r, label in old["edges"]:
        if r == "materializedBy":                                              # table to job became job WRITES table, and the table's DataOps HAS_JOB
            assert (t, f, REL.WRITES, "") in edges and (f"d:{f[2:]}", t, REL.HAS_JOB, "") in edges, (f, t)
        else:
            assert (f, t, rel[r], "" if label == r else label) in edges, (f, t, r)
    new_nodes = set(nodes) - set(old["nodes"])
    assert {nodes[n][0] for n in new_nodes} <= {CLS.ORG_UNIT, CLS.PERSON, CLS.COMMUNICATION}
    assert kg.violations == []


def test_owners_teams_and_channels_become_nodes_of_their_own():
    kg, _ = cgstore.load(AGENT)
    G = kg.G
    d = "d:gold_refunds_mart"
    out = {(x["rel"], G.nodes[t]["cls"], G.nodes[t]["label"]) for _, t, x in G.out_edges(d, data=True)}
    assert any(r == REL.OWNED_BY and c == CLS.ORG_UNIT for r, c, _ in out)
    assert any(r == REL.STEWARDED_BY and c == CLS.PERSON for r, c, _ in out)
    assert any(r == REL.CONTACT_VIA and c == CLS.COMMUNICATION and label.startswith("#") for r, c, label in out)
    person = next(G.nodes[t] for _, t, x in G.out_edges(d, data=True) if x["rel"] == REL.STEWARDED_BY)
    assert "(" not in person["label"] and person["props"]["title"]              # "Name (Title)" is split into the name and the title
    team = next(G.nodes[t] for _, t, x in G.out_edges(d, data=True) if x["rel"] == REL.OWNED_BY)
    assert team["props"]["unitType"] == "team"


def test_the_graph_is_flagged_when_a_required_attribute_is_empty_or_a_cardinality_is_broken():
    kg, _ = cgstore.load(AGENT)
    t = next(n for n, d in kg.G.nodes(data=True) if d["cls"] == CLS.TABLE)
    kg.G.nodes[t]["props"]["fqn"] = ""
    for u, v, k, d in list(kg.G.edges(keys=True, data=True)):
        if d["rel"] == REL.HAS_COLUMN and u == t:
            kg.G.remove_edge(u, v, k)
    kg.violations = []
    kg._validate()
    label = kg.G.nodes[t]["label"]
    assert any(f"Table {label}: the required attribute Full name is empty" in v for v in kg.violations)
    assert any(f"Table {label} has 0 HAS_COLUMN Column going out; the ontology expects 1..*" in v for v in kg.violations)
