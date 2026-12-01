"""Saved drafts. This is the only thing the setup agent persists, and it is separate from the catalog: deleting a run deletes only the draft."""
import time
import uuid

from app import db


def create(connection_id: str, title: str, brief: str, plan: dict) -> dict:
    rid = "run_" + uuid.uuid4().hex[:10]
    now = time.time()
    with db.tx() as c:
        c.execute("INSERT INTO setup_runs(id, connection_id, title, brief, status, plan, messages, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                  (rid, connection_id, title[:120], brief, "draft", db.dumps(plan), db.dumps([]), now, now))
    return get(rid)


def get(rid: str) -> dict | None:
    with db.tx() as c:
        r = c.execute("SELECT * FROM setup_runs WHERE id=?", (rid,)).fetchone()
    if not r:
        return None
    return {"id": r["id"], "connection_id": r["connection_id"], "title": r["title"], "brief": r["brief"], "status": r["status"], "plan": db.loads(r["plan"], {}),
            "messages": db.loads(r["messages"], []), "created_at": r["created_at"], "updated_at": r["updated_at"]}


def list_runs() -> list[dict]:
    with db.tx() as c:
        rows = c.execute("SELECT id, connection_id, title, status, created_at, updated_at FROM setup_runs ORDER BY updated_at DESC").fetchall()
    return [dict(r) for r in rows]


def save(rid: str, plan: dict | None = None, messages: list | None = None, status: str | None = None):
    sets, vals = ["updated_at=?"], [time.time()]
    if plan is not None:
        sets.append("plan=?"); vals.append(db.dumps(plan))
    if messages is not None:
        sets.append("messages=?"); vals.append(db.dumps(messages))
    if status is not None:
        sets.append("status=?"); vals.append(status)
    with db.tx() as c:
        c.execute(f"UPDATE setup_runs SET {', '.join(sets)} WHERE id=?", (*vals, rid))


def delete(rid: str) -> bool:
    with db.tx() as c:
        return c.execute("DELETE FROM setup_runs WHERE id=?", (rid,)).rowcount > 0
