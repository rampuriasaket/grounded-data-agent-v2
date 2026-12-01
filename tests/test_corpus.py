from app import corpus


def test_thumbs_up_creates_pending_entry_once(monkeypatch):
    monkeypatch.setattr(corpus, "summarize", lambda h, q, a, s: {"context_summary": "c", "response_summary": "r", "queries": [{"sql": x, "purpose": "p"} for x in s]})
    e = corpus.add_thumbs_up("a1", "s1", "3", [], "q?", "answer", ["select 1", "select 2"])
    assert e["status"] == "pending" and e["rating"] == "up" and len(e["queries"]) == 2
    again = corpus.add_thumbs_up("a1", "s1", "3", [], "q?", "answer", ["select 1", "select 2"])
    assert again["id"] == e["id"] and len(corpus.load("a1")) == 1      # same answer rated twice: one entry


def test_unknown_agent_has_an_empty_corpus_and_a_bad_row_is_skipped():
    assert corpus.load("nobody") == []
    from app import db
    with db.tx() as c:
        c.execute("INSERT INTO corpus_entries(id, agent_id, status, created_at, data) VALUES('bad1','a9','pending',0,'{not json')")
    assert corpus.load("a9") == []


def _seed(monkeypatch):
    monkeypatch.setattr(corpus, "summarize", lambda h, q, a, s: {"context_summary": "c", "response_summary": "r", "queries": [{"sql": x, "purpose": "p"} for x in s]})
    return corpus.add_thumbs_up("a1", "s1", "1", [], "q?", "ans", ["select 1"])


def test_owner_can_approve_edit_and_remove(monkeypatch):
    e = _seed(monkeypatch)
    out = corpus.update("a1", e["id"], {"status": "approved", "context_summary": "new", "queries": [{"sql": " select 2 ", "purpose": "x"}, {"sql": "  ", "purpose": "blank"}]})
    assert out["status"] == "approved" and out["context_summary"] == "new"
    assert out["queries"] == [{"sql": "select 2", "purpose": "x"}]          # blank queries are dropped, text trimmed
    assert corpus.update("a1", e["id"], {"status": "bogus"})["status"] == "approved"   # unknown status ignored
    assert corpus.update("a1", "nope", {"status": "approved"}) is None
    assert corpus.delete("a1", e["id"]) and corpus.load("a1") == [] and not corpus.delete("a1", e["id"])


def test_manual_entry_is_approved_immediately(monkeypatch):
    _seed(monkeypatch)
    m = corpus.add_manual("a1", {"question": "How many orders?", "queries": [{"sql": "select count(*) from gold_orders_mart", "purpose": "order count"}]})
    assert m["status"] == "approved" and m["rating"] == "manual" and len(corpus.load("a1")) == 2


def test_review_endpoints_need_no_admin_mode():
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    assert c.post("/api/agents/test123/corpus", json={"question": " "}).status_code == 400     # reaches validation, not a 403
    assert c.patch("/api/agents/test123/corpus/zzz", json={"status": "approved"}).status_code == 404
    assert c.delete("/api/agents/test123/corpus/zzz").status_code == 404
