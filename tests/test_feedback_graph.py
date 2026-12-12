"""Approved feedback becomes sample queries in the context graph: approve adds, move-to-pending takes out, remove deletes for good."""
from fastapi.testclient import TestClient

from app import cgstore, corpus, store
from app.graph import sample_queries
from app.schema import C as CLS
from app.main import app

AGENT = "thanksgiving_sales"
client = TestClient(app)
SQL = "SELECT refund_reason, SUM(refund_amount) AS amt FROM gold_refunds_mart GROUP BY 1 ORDER BY amt DESC LIMIT 5"


def entry(status):
    e = corpus.add_manual(AGENT, {"question": "Zebra widget refund reasons", "queries": [{"sql": SQL, "purpose": "Top reasons"}]})
    if status != "approved":
        corpus.update(AGENT, e["id"], {"status": status})
    return e["id"]


def feedback_nodes():
    kg = cgstore.load(AGENT)[0]
    return [d for _, d in kg.G.nodes(data=True) if d["cls"] == CLS.SAMPLE_QUERY and d["props"].get("source") == "feedback"]


def patch(eid, status):
    assert client.patch(f"/api/agents/{AGENT}/corpus/{eid}", json={"status": status}).status_code == 200


def test_approve_adds_pending_and_disabled_take_out_and_delete_is_permanent():
    eid = entry("pending")
    assert feedback_nodes() == []                                    # pending never reaches the graph
    patch(eid, "approved")
    nodes = feedback_nodes()
    assert len(nodes) == 1 and nodes[0]["props"]["question"] == "Zebra widget refund reasons" and nodes[0]["props"]["sql"] == SQL
    kg = cgstore.load(AGENT)[0]
    assert any("Zebra" in s["question"] for s in kg.samples)         # what get_sample_queries reads
    assert sample_queries(kg.samples, "zebra widget refund reasons")[0]["sql"] == SQL
    patch(eid, "pending")                                            # disable
    assert feedback_nodes() == [] and not any("Zebra" in s["question"] for s in cgstore.load(AGENT)[0].samples)
    patch(eid, "approved")
    assert len(feedback_nodes()) == 1
    assert client.delete(f"/api/agents/{AGENT}/corpus/{eid}").status_code == 200
    assert feedback_nodes() == [] and all(x["id"] != eid for x in corpus.load(AGENT))


def test_the_build_records_why_it_rebuilt_and_catalog_samples_are_untouched():
    before = len([s for s in cgstore.load(AGENT)[0].samples])
    eid = entry("approved")
    cgstore.ensure(AGENT)
    assert "approved feedback changed" in cgstore.pointer(AGENT)["reason"]
    assert len(cgstore.load(AGENT)[0].samples) == before + 1
    corpus.delete(AGENT, eid)
    cgstore.ensure(AGENT)
    assert len(cgstore.load(AGENT)[0].samples) == before
