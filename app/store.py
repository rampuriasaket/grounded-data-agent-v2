"""Persistence for agents, chats and evals. Everything lives in the app database (app/db.py):

* Agent registry (queryable columns) + the full agent configuration (one JSON document) in the `agents` table
* Chat sessions and messages, eval runs and results in their own tables
"""
import hashlib
import json
import re
import threading
import time
import uuid

from app import db

_lock = threading.Lock()
meta = db.tx            # a transaction on the app database (kept under this name for older callers)


def init_db():
    db.migrate()


# ───────────── agent configs ─────────────
def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return s or "agent"


def exists(agent_id: str) -> bool:
    with meta() as c:
        return c.execute("SELECT 1 FROM agents WHERE id=? AND config IS NOT NULL", (agent_id,)).fetchone() is not None


def unique_id(name: str) -> str:
    base, n = slugify(name)[:40], 0
    cand = base
    while exists(cand):
        n += 1
        cand = f"{base}_{n}"
    return cand


def raw_config(agent_id: str) -> dict | None:
    """The stored configuration exactly as saved (no defaults applied)."""
    with meta() as c:
        r = c.execute("SELECT config FROM agents WHERE id=?", (agent_id,)).fetchone()
    return db.loads(r["config"]) if r and r["config"] else None


def get_config(agent_id: str) -> dict:
    cfg = raw_config(agent_id)
    if cfg is None:
        raise KeyError(agent_id)
    from app import catalog
    return catalog.normalize_agent(cfg)


def config_version(agent_id: str) -> str:
    with meta() as c:
        r = c.execute("SELECT config FROM agents WHERE id=?", (agent_id,)).fetchone()
    return hashlib.sha1(r["config"].encode()).hexdigest() if r and r["config"] else ""


def _write_agent(c, cfg: dict, created=None):
    now = time.time()
    c.execute(
        """INSERT INTO agents(id,name,description,color,model,config_path,created_at,updated_at,config) VALUES(?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET name=excluded.name, description=excluded.description, color=excluded.color,
           model=excluded.model, updated_at=excluded.updated_at, config=excluded.config""",
        (cfg["id"], cfg.get("name", ""), cfg.get("desc", ""), cfg.get("color", ""), cfg.get("model", ""), "", created or now, now, db.dumps(cfg)))
    db.note_change("agent:" + cfg["id"])


def save_config(agent_id: str, cfg: dict) -> dict:
    cfg = dict(cfg)
    cfg["id"] = agent_id
    with _lock, meta() as c:
        _write_agent(c, cfg)
    return cfg


def create_agent(cfg: dict) -> dict:
    cfg = dict(cfg)
    cfg["id"] = cfg.get("id") or unique_id(cfg["name"])
    with _lock, meta() as c:
        _write_agent(c, cfg)
    return cfg


def delete_agent(agent_id: str):
    with _lock, meta() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM chat_sessions WHERE agent_id=?", (agent_id,))]
        for s in ids:
            c.execute("DELETE FROM chat_messages WHERE session_id=?", (s,))
        c.execute("DELETE FROM chat_sessions WHERE agent_id=?", (agent_id,))
        c.execute("DELETE FROM eval_results WHERE agent_id=?", (agent_id,))
        c.execute("DELETE FROM eval_runs WHERE agent_id=?", (agent_id,))
        c.execute("DELETE FROM corpus_entries WHERE agent_id=?", (agent_id,))
        c.execute("DELETE FROM agents WHERE id=?", (agent_id,))
        c.execute("DELETE FROM cg_builds WHERE agent_id=?", (agent_id,))
    from app import cgstore
    cgstore.forget_agent(agent_id)


def list_agent_ids() -> list[str]:
    with meta() as c:
        return [r["id"] for r in c.execute("SELECT id FROM agents WHERE config IS NOT NULL ORDER BY created_at, name")]


def list_configs() -> list[dict]:
    out = []
    for aid in list_agent_ids():
        try:
            out.append(get_config(aid))
        except KeyError:
            pass
    return out


# ───────────── chat history ─────────────
def create_session(agent_id: str, title: str = "New chat") -> dict:
    sid, now = uuid.uuid4().hex[:12], time.time()
    with meta() as c:
        c.execute("INSERT INTO chat_sessions VALUES(?,?,?,?,?)", (sid, agent_id, title, now, now))
    return {"id": sid, "agent_id": agent_id, "title": title, "created_at": now, "updated_at": now}


def list_sessions(agent_id: str) -> list[dict]:
    with meta() as c:
        return [dict(r) for r in c.execute("SELECT * FROM chat_sessions WHERE agent_id=? ORDER BY updated_at DESC LIMIT 50", (agent_id,))]


def get_session(session_id: str):
    with meta() as c:
        r = c.execute("SELECT * FROM chat_sessions WHERE id=?", (session_id,)).fetchone()
        return dict(r) if r else None


def add_message(session_id: str, role: str, payload: dict):
    with meta() as c:
        c.execute("INSERT INTO chat_messages(session_id,role,payload,created_at) VALUES(?,?,?,?)", (session_id, role, json.dumps(payload, default=str), time.time()))
        c.execute("UPDATE chat_sessions SET updated_at=? WHERE id=?", (time.time(), session_id))


def set_session_title(session_id: str, title: str):
    with meta() as c:
        c.execute("UPDATE chat_sessions SET title=? WHERE id=?", (title[:80], session_id))


def get_messages(session_id: str) -> list[dict]:
    with meta() as c:
        return [{"role": r["role"], **json.loads(r["payload"])} for r in c.execute("SELECT role,payload FROM chat_messages WHERE session_id=? ORDER BY id", (session_id,))]


def delete_session(session_id: str):
    with meta() as c:
        c.execute("DELETE FROM chat_messages WHERE session_id=?", (session_id,))
        c.execute("DELETE FROM chat_sessions WHERE id=?", (session_id,))


# ───────────── eval history ─────────────
def create_eval_run(agent_id: str, total: int) -> str:
    rid = uuid.uuid4().hex[:10]
    with meta() as c:
        c.execute("INSERT INTO eval_runs VALUES(?,?,?,?,?)", (rid, agent_id, time.time(), total, ""))
    return rid


def finish_eval_run(run_id: str, summary: dict):
    with meta() as c:
        c.execute("UPDATE eval_runs SET summary=? WHERE run_id=?", (json.dumps(summary), run_id))


def save_eval_result(run_id: str, agent_id: str, eval_id: str, payload: dict):
    with meta() as c:
        c.execute("INSERT INTO eval_results(run_id,agent_id,eval_id,created_at,payload) VALUES(?,?,?,?,?)", (run_id, agent_id, eval_id, time.time(), json.dumps(payload, default=str)))


def previous_eval_result(agent_id: str, eval_id: str):
    with meta() as c:
        r = c.execute("SELECT payload FROM eval_results WHERE agent_id=? AND eval_id=? ORDER BY id DESC LIMIT 1", (agent_id, eval_id)).fetchone()
    return json.loads(r["payload"]) if r else None


def eval_overview(agent_id: str, history: int = 8) -> dict:
    out: dict = {}
    with meta() as c:
        rows = c.execute("SELECT eval_id, payload, created_at FROM eval_results WHERE agent_id=? ORDER BY id DESC", (agent_id,)).fetchall()
        last = c.execute("SELECT * FROM eval_runs WHERE agent_id=? AND summary<>'' ORDER BY created_at DESC LIMIT 1", (agent_id,)).fetchone()
    for r in rows:
        d = out.setdefault(r["eval_id"], {"latest": None, "history": []})
        p = json.loads(r["payload"])
        if d["latest"] is None:
            d["latest"] = p
        if len(d["history"]) < history:
            d["history"].append({"run_id": p.get("run_id"), "created_at": r["created_at"], "verdict": p.get("verdict"), "confidence": p.get("confidence")})
    return {"cases": out, "last_run": ({**dict(last), "summary": json.loads(last["summary"])} if last else None)}
