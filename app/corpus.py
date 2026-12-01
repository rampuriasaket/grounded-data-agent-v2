"""Approved-answer corpus (per agent), stored in the app database (corpus_entries).

A thumbs-up on an answer stores a short summary of the conversation, a summary of the response (no figures or rows) and every SQL
query used, each with a one-line purpose. Entries start as `pending`; an owner approves them later. Deleting the agent deletes its corpus.
"""
import threading
import time
import uuid

from pydantic import BaseModel, Field

from app import db

_lock = threading.Lock()


def load(agent_id: str) -> list[dict]:
    with db.tx() as c:
        rows = c.execute("SELECT data FROM corpus_entries WHERE agent_id=? ORDER BY seq", (agent_id,)).fetchall()
    return [d for d in (db.loads(r["data"]) for r in rows) if isinstance(d, dict)]


def _insert(agent_id: str, e: dict):
    with db.tx() as c:
        db.note_change("agent:" + agent_id)          # the context graph is built partly from approved entries
        c.execute("INSERT INTO corpus_entries(id, agent_id, status, created_at, data) VALUES(?,?,?,?,?)", (e["id"], agent_id, e.get("status"), e.get("created_at"), db.dumps(e)))


def _write(agent_id: str, e: dict):
    with db.tx() as c:
        db.note_change("agent:" + agent_id)
        c.execute("UPDATE corpus_entries SET status=?, data=? WHERE id=? AND agent_id=?", (e.get("status"), db.dumps(e), e["id"], agent_id))


class Summary(BaseModel):
    context_summary: str = Field(description="2-3 sentences: what the user asked and how the discussion led here. No figures or row values.")
    response_summary: str = Field(description="2-3 sentences: what the answer told the user (approach, definitions, caveats). No figures or row values.")
    query_purposes: list[str] = Field(description="One short purpose line per SQL query, in the same order as given.")


def summarize(history: list[dict], question: str, answer: str, sqls: list[str]) -> dict:
    from langchain_anthropic import ChatAnthropic
    convo = "\n".join(f"{h['role'].upper()}: {h['text'][:600]}" for h in history[-8:])
    prompt = (
        "Summarize a data-analyst chat turn that the user rated helpful, so it can serve later as a hint. Never include numbers, row values or names of people. "
        "Describe the approach and business meaning instead.\n\n"
        f"EARLIER CONVERSATION:\n{convo or '(none)'}\n\nQUESTION: {question}\n\nANSWER SHOWN TO USER:\n{answer[:1500]}\n\n"
        + ("SQL QUERIES USED:\n" + "\n".join(f"[{i + 1}] {s}" for i, s in enumerate(sqls)) if sqls else "SQL QUERIES USED: none")
    )
    model = ChatAnthropic(model="claude-haiku-5-5", max_tokens=900).with_structured_output(Summary)
    s = model.invoke(prompt)
    purposes = (s.query_purposes + [""] * len(sqls))[: len(sqls)]
    return {"context_summary": s.context_summary, "response_summary": s.response_summary,
            "queries": [{"sql": q, "purpose": p} for q, p in zip(sqls, purposes)]}


def add_thumbs_up(agent_id: str, session_id: str, message_id: str, history: list[dict], question: str, answer: str, sqls: list[str]) -> dict:
    """Idempotent per (session, message): rating the same answer twice returns the existing entry."""
    with _lock:
        items = load(agent_id)
        hit = next((x for x in items if x.get("session_id") == session_id and x.get("message_id") == message_id), None)
        if hit:
            return hit
    body = summarize(history, question, answer, sqls)   # model call outside the lock
    with _lock:
        items = load(agent_id)
        entry = {"id": uuid.uuid4().hex[:10], "status": "pending", "rating": "up", "created_at": time.time(), "question": question,
                 "session_id": session_id, "message_id": message_id, **body}
        _insert(agent_id, entry)
    return entry


# ───────────── what the context graph takes from the corpus ─────────────
def approved_samples(agent_id: str) -> list[dict]:
    """Every query of every approved entry, as a sample question-to-SQL pair. Pending and rejected entries never reach the graph."""
    out = []
    for e in load(agent_id):
        if e.get("status") != "approved" or not str(e.get("question", "")).strip():
            continue
        for q in e.get("queries") or []:
            if str(q.get("sql", "")).strip():
                out.append({"question": e["question"].strip(), "sql": q["sql"].strip(), "purpose": q.get("purpose", ""), "source": "feedback", "entry": e["id"]})
    return out


def fingerprint(agent_id: str) -> str:
    """A short version of what the graph would take from the corpus: it changes only when an approved entry is added, edited, disabled or removed."""
    import hashlib
    return hashlib.sha1(db.dumps(approved_samples(agent_id)).encode()).hexdigest()[:12]


# ───────────── owner review ─────────────
STATUSES = ("pending", "approved", "rejected")
EDITABLE = ("question", "context_summary", "response_summary", "queries")


def _clean_queries(qs) -> list[dict]:
    return [{"sql": str(q.get("sql", "")).strip(), "purpose": str(q.get("purpose", "")).strip()} for q in (qs or []) if isinstance(q, dict) and str(q.get("sql", "")).strip()]


def update(agent_id: str, entry_id: str, patch: dict) -> dict | None:
    """Change status and/or the editable text of one entry. Returns the entry, or None if unknown."""
    with _lock:
        items = load(agent_id)
        e = next((x for x in items if x["id"] == entry_id), None)
        if not e:
            return None
        if patch.get("status") in STATUSES and patch["status"] != e["status"]:
            e["status"] = patch["status"]
            e["reviewed_at"] = time.time()
        for k in EDITABLE:
            if k in patch:
                e[k] = _clean_queries(patch[k]) if k == "queries" else str(patch[k]).strip()
        e["edited_at"] = time.time()
        _write(agent_id, e)
        return e


def delete(agent_id: str, entry_id: str) -> bool:
    with _lock, db.tx() as c:
        db.note_change("agent:" + agent_id)
        return c.execute("DELETE FROM corpus_entries WHERE id=? AND agent_id=?", (entry_id, agent_id)).rowcount > 0


def add_manual(agent_id: str, data: dict) -> dict:
    """An owner-written entry: approved immediately."""
    with _lock:
        items = load(agent_id)
        e = {"id": uuid.uuid4().hex[:10], "status": "approved", "rating": "manual", "created_at": time.time(), "reviewed_at": time.time(),
             "question": str(data.get("question", "")).strip(), "context_summary": str(data.get("context_summary", "")).strip(),
             "response_summary": str(data.get("response_summary", "")).strip(), "queries": _clean_queries(data.get("queries"))}
        _insert(agent_id, e)
        return e
