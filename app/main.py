"""FastAPI app: ontology, catalog, Data Ops, agents, graphs, chat (SSE), evals, connections, and the static UI.

Writes to the ontology and the catalog need the admin header (X-Admin: 1). There is no auth yet: the UI's "Admin mode" switch
sets it, so real roles can replace the switch later without touching the screens.
"""
import copy
import json
import sqlite3

from typing import Any

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel

from app import agents, bootstrap, catalog, cgstore, cypher_export, sample, connections, corpus, dataops, maturity, database, evals, governance, ontology, sqlguard, store
from app.config import RETAIL_DB, UI_DIR
from app.graph import KnowledgeGraph, build_ontology
from app.setup_agent import plan as setup_plan, runner as setup_runner, store as setup_store, tools as setup_tools
from app.ontology import CLS as C

app = FastAPI(title="Grounded Data Agents")


def require_admin(x_admin: str | None = Header(default=None)):
    if x_admin != "1":
        raise HTTPException(403, "Admin mode is required to change the ontology or the catalog.")


@app.on_event("startup")
def startup():
    report = bootstrap.run()
    if report.get("imported"):
        print("Imported the old file-based state into the database:", report["imported"], "| originals moved to", report["archived_to"])
    cgstore.verify_all()          # every agent's saved context graph matches what it should be built from, or is rebuilt


def _cfg(agent_id: str) -> dict:
    try:
        return store.get_config(agent_id)
    except KeyError:
        raise HTTPException(404, f"Unknown agent '{agent_id}'")


def _eff(agent_id: str) -> dict:
    return catalog.effective(_cfg(agent_id))


# ───────────── ontology (defined in code; an admin can change labels and descriptions) ─────────────
@app.get("/api/ontology")
def get_ontology():
    onto = ontology.load()
    return {"schema": onto, "graph": build_ontology(onto), "fingerprint": ontology.fingerprint()}


def _label_rows() -> list[dict]:
    onto = ontology.load()
    rows = []
    for c in onto["classes"]:
        rows.append({"id": c["id"], "kind": "entity", "owner": "", "default_label": c["default_name"], "label": c["name"], "default_description": c["default_description"], "description": c["description"]})
        rows += [{"id": a["id"], "kind": "attribute", "owner": c["name"], "default_label": a["default_name"], "label": a["name"], "default_description": a["default_description"], "description": a["description"]} for a in c["attributes"]]
    for r in onto["relations"]:
        rows.append({"id": r["id"], "kind": "relationship", "owner": "", "default_label": r["default_name"], "label": r["name"], "default_description": r["default_description"], "description": r["description"]})
        rows += [{"id": a["id"], "kind": "relationship attribute", "owner": r["name"], "default_label": a["default_name"], "label": a["name"], "default_description": a["default_description"], "description": a["description"]} for a in r["attributes"]]
    return rows


class LabelIn(BaseModel):
    label: str = ""
    description: str = ""


@app.get("/api/admin/labels", dependencies=[Depends(require_admin)])
def admin_labels():
    from app.ontology import lock
    return {"items": _label_rows(), "lock_problems": lock.problems()}


@app.put("/api/admin/labels/{item_id}", dependencies=[Depends(require_admin)])
def admin_set_label(item_id: str, body: LabelIn):
    if item_id not in ontology.known_label_ids():
        raise HTTPException(404, "Unknown ontology id")
    if len(body.label) > 80 or len(body.description) > 600:
        raise HTTPException(422, "Label up to 80 characters, description up to 600.")
    ontology.labels.set_override(item_id, body.label, body.description)
    return {"ok": True}


@app.delete("/api/admin/labels/{item_id}", dependencies=[Depends(require_admin)])
def admin_reset_label(item_id: str):
    if item_id not in ontology.known_label_ids():
        raise HTTPException(404, "Unknown ontology id")
    ontology.labels.reset(item_id)
    return {"ok": True}


# ───────────── catalog (global; admin edits) ─────────────
@app.get("/api/catalog")
def get_catalog():
    cat = catalog.load()
    cat["connections"] = {c["id"]: {"name": c["name"], "engine": c["engine"]} for c in connections.list_connections()}   # lets the UI tag each table with its engine
    return cat


class SampleIn(BaseModel):
    sql: str | None = None


@app.post("/api/catalog/tables/{name}/query")
def catalog_table_query(name: str, body: SampleIn, x_admin: str | None = Header(default=None)):
    """Sample data for a catalog table: the default SELECT * LIMIT 100 for anyone, or one read-only SELECT of your own with Admin mode. At most 500 rows."""
    try:
        return sample.run(name, body.sql, admin=(x_admin == "1"))
    except sample.SampleError as e:
        raise HTTPException(e.status, str(e))


@app.put("/api/catalog/tables/{name}", dependencies=[Depends(require_admin)])
def put_catalog_table(name: str, t: dict):
    if t.get("name") != name:
        raise HTTPException(422, "table name mismatch")
    catalog.save_table(t)
    return {"ok": True}


@app.put("/api/catalog/{part}", dependencies=[Depends(require_admin)])
def put_catalog_part(part: str, data: Any = Body(...)):
    try:
        catalog.save_part(part, data)
    except KeyError:
        raise HTTPException(404, f"unknown catalog part '{part}'")
    return {"ok": True}


@app.post("/api/catalog/tables/add", dependencies=[Depends(require_admin)])
def catalog_add_tables(body: dict = Body(...)):
    try:
        return connections.register_assets(body.get("connection_id", ""), body.get("tables", []))
    except connections.ConnectorError as e:
        raise HTTPException(502, str(e))


@app.post("/api/catalog/tables/{name}/unregister", dependencies=[Depends(require_admin)])
def catalog_unregister(name: str):
    if name not in catalog.load()["tables"]:
        raise HTTPException(404, "Not in the catalog")
    users = [a["name"] for a in store.list_configs() if name in a.get("tables", [])]
    if users:
        raise HTTPException(409, f"Used by: {', '.join(users)}. Remove it from those agents first.")
    return {"ok": True, "removed": catalog.unregister(name)}


@app.delete("/api/catalog/tables/{name}", dependencies=[Depends(require_admin)])
def delete_catalog_table(name: str):
    users = [a["name"] for a in store.list_configs() if name in a.get("tables", [])]
    if users:
        raise HTTPException(409, f"Used by: {', '.join(users)}. Remove it from those agents first.")
    catalog.delete_table(name)
    return {"ok": True}


# ───────────── agents ─────────────
@app.get("/api/agents")
def list_agents():
    return store.list_configs()


class NewAgent(BaseModel):
    name: str
    desc: str = ""
    template: str = "blank"


@app.post("/api/agents")
def create_agent(body: NewAgent):
    colors = ["#4f46e5", "#0d9488", "#c2410c", "#be185d", "#0369a1", "#7c3aed"]
    color = colors[len(store.list_agent_ids()) % len(colors)]
    if body.template != "blank":
        cfg = copy.deepcopy(_cfg(body.template))
    else:
        cfg = {"model": "claude-sonnet-5-5", "source": "SQLite · retail.db",
               "instructions": "You are a grounded data analyst. Answer only from governed tables in the ontology, resolve business terms first, and never project PII.",
               "guard": {"injectFilters": True, "maxRows": 500}, "suggestions": [], "tables": []}
    cfg.update(name=body.name, desc=body.desc, color=color)
    cfg.pop("id", None)
    return store.create_agent(catalog.normalize_agent(cfg))


@app.get("/api/agents/{agent_id}")
def get_agent(agent_id: str):
    return _cfg(agent_id)


@app.put("/api/agents/{agent_id}")
def put_agent(agent_id: str, cfg: dict):
    _cfg(agent_id)
    for k in ("name", "tables", "guard"):
        if k not in cfg:
            raise HTTPException(422, f"config missing '{k}'")
    if any(not isinstance(t, str) for t in cfg["tables"]):
        raise HTTPException(422, "'tables' must be a list of catalog table names")
    saved = store.save_config(agent_id, cfg)
    agents.invalidate(agent_id)
    return {"ok": True, "id": saved["id"]}


@app.delete("/api/agents/{agent_id}")
def delete_agent(agent_id: str):
    _cfg(agent_id)
    store.delete_agent(agent_id)
    agents.invalidate(agent_id)
    return {"ok": True}


# ───────────── agent knowledge graph / health ─────────────
@app.get("/api/agents/{agent_id}/graph")
def graph(agent_id: str, cols: bool = False, filters: bool = True, sem: bool = True, ops: bool = True):
    _cfg(agent_id)
    st = cgstore.ensure(agent_id)                      # loading the page refreshes the graph, but only if it is out of date
    kg, _ = cgstore.load(agent_id)
    show = ({C.TABLE} | ({C.COLUMN} if cols else set()) | ({C.FILTER} if filters else set()) | ({C.METRIC, C.SAMPLE_QUERY, C.GLOSSARY_TERM, C.DOMAIN} if sem else set())
            | ({C.DATA_OPS, C.JOB, C.ORG_UNIT, C.PERSON, C.COMMUNICATION, C.INCIDENT, C.KNOWLEDGE_ITEM} if ops else set()))
    kg.G.remove_nodes_from([n for n, d in kg.G.nodes(data=True) if d["cls"] not in show])
    return {**kg.to_json(), "build": {k: st[k] for k in ("build", "built_at", "reason", "ontology_version", "rebuilt", "stale", "error")}}


@app.get("/api/agents/{agent_id}/graph.cypher")
def graph_cypher(agent_id: str):
    cfg = _cfg(agent_id)
    cgstore.ensure(agent_id)
    kg, _ = cgstore.load(agent_id)
    return Response(cypher_export.graph_to_cypher(kg, cfg.get("name", agent_id)), media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{agent_id}-context-graph.cypher"'})


@app.get("/api/ontology.cypher")
def ontology_cypher():
    return Response(cypher_export.ontology_to_cypher(), media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="ontology-for-data-agent.cypher"'})


@app.get("/api/agents/{agent_id}/health")
def health(agent_id: str):
    cfg = _eff(agent_id)
    return governance.check(cfg, [t["name"] for t in cfg["tables"]], [m["name"] for m in cfg["metrics"]["measures"]])


# ───────────── chat ─────────────
@app.get("/api/agents/{agent_id}/sessions")
def sessions(agent_id: str):
    _cfg(agent_id)
    return store.list_sessions(agent_id)


@app.post("/api/agents/{agent_id}/sessions")
def new_session(agent_id: str):
    _cfg(agent_id)
    return store.create_session(agent_id)


@app.get("/api/sessions/{session_id}/messages")
def messages(session_id: str):
    if not store.get_session(session_id):
        raise HTTPException(404)
    return store.get_messages(session_id)


@app.delete("/api/sessions/{session_id}")
def del_session(session_id: str):
    store.delete_session(session_id)
    agents.forget(session_id)
    return {"ok": True}


class ChatIn(BaseModel):
    session_id: str
    message: str
    level: int = maturity.DEFAULT_LEVEL      # maturity level 1 to 5 (5 = the full agent)


@app.post("/api/agents/{agent_id}/chat")
def chat(agent_id: str, body: ChatIn):
    _cfg(agent_id)
    sess = store.get_session(body.session_id)
    if not sess or sess["agent_id"] != agent_id:
        raise HTTPException(404, "Unknown session")
    store.add_message(body.session_id, "user", {"text": body.message})
    if not store.get_messages(body.session_id)[:-1]:
        store.set_session_title(body.session_id, body.message)

    def gen():
        for ev in agents.run(agent_id, body.session_id, body.message, level=body.level):
            yield f"data: {json.dumps(ev, default=str)}\n\n"
        yield "data: {\"type\": \"done\"}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ───────────── feedback (thumbs-up → corpus) ─────────────
class ThumbsIn(BaseModel):
    session_id: str
    message_id: str
    question: str
    answer: str
    sqls: list[str] = []


@app.post("/api/agents/{agent_id}/feedback/up")
def thumbs_up(agent_id: str, body: ThumbsIn):
    _cfg(agent_id)
    sess = store.get_session(body.session_id)
    if not sess or sess["agent_id"] != agent_id:
        raise HTTPException(404, "Unknown session")
    history = []
    for m in store.get_messages(body.session_id)[:-2]:   # everything before the rated turn
        t = m.get("text") if m["role"] == "user" else (m.get("answer") or {}).get("text")
        if t:
            history.append({"role": m["role"], "text": t})
    try:
        entry = corpus.add_thumbs_up(agent_id, body.session_id, body.message_id, history, body.question, body.answer, body.sqls)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Could not summarize: {type(e).__name__}")
    return {"id": entry["id"], "status": entry["status"]}


@app.get("/api/agents/{agent_id}/corpus")
def corpus_list(agent_id: str):
    _cfg(agent_id)
    return corpus.load(agent_id)


@app.post("/api/agents/{agent_id}/corpus")
def corpus_add(agent_id: str, body: dict = Body(...)):
    _cfg(agent_id)
    if not str(body.get("question", "")).strip():
        raise HTTPException(400, "A question is required.")
    return corpus.add_manual(agent_id, body)


@app.patch("/api/agents/{agent_id}/corpus/{entry_id}")
def corpus_update(agent_id: str, entry_id: str, body: dict = Body(...)):
    _cfg(agent_id)
    e = corpus.update(agent_id, entry_id, body)
    if not e:
        raise HTTPException(404, "Unknown entry")
    return e


@app.delete("/api/agents/{agent_id}/corpus/{entry_id}")
def corpus_delete(agent_id: str, entry_id: str):
    _cfg(agent_id)
    if not corpus.delete(agent_id, entry_id):
        raise HTTPException(404, "Unknown entry")
    return {"ok": True}


# ───────────── Setup with AI Agent (plan only: drafts are saved, nothing reaches the catalog) ─────────────
class SetupIn(BaseModel):
    connection_id: str
    tables: list[dict]
    brief: str = ""
    title: str = ""


class SetupChatIn(BaseModel):
    message: str = ""
    refs: list[dict] = []


class SetupEditsIn(BaseModel):
    edits: list[dict]


class SetupAnswerIn(BaseModel):
    question_id: str
    option: int | None = None
    text: str | None = None


def _setup_run(rid: str) -> dict:
    r = setup_store.get(rid)
    if not r:
        raise HTTPException(404, "Unknown setup run")
    return r


def _setup_payload(rid: str) -> dict:
    r = _setup_run(rid)
    r["plan"] = setup_runner.state(rid)["draft"].snapshot()      # while the server runs, the live draft is the truth
    return r


@app.get("/api/setup/connections/{cid}/tables")
def setup_tables(cid: str):
    try:
        con = connections.open_connection(cid)
    except connections.ConnectorError as e:
        raise HTTPException(502, str(e))
    try:
        return [{k: a.get(k) for k in ("schema", "name", "kind", "rows", "comment")} for a in con.assets()]
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e)[:300])
    finally:
        con.close()


@app.post("/api/setup/runs", dependencies=[Depends(require_admin)])
def setup_create(body: SetupIn):
    if not connections.get_connection(body.connection_id):
        raise HTTPException(404, "Unknown connection")
    try:
        plan = setup_plan.new_plan(body.connection_id, body.tables, body.brief)
    except ValueError as e:
        raise HTTPException(422, str(e))
    try:
        con = connections.open_connection(body.connection_id)
        try:
            have = {(a["schema"], a["name"]) for a in con.assets()} | {("main", a["name"]) for a in con.assets()}
        finally:
            con.close()
    except connections.ConnectorError as e:
        raise HTTPException(502, str(e))
    missing = [t["name"] for t in body.tables if (t.get("schema") or "main", t["name"]) not in have]
    if missing:
        raise HTTPException(422, f"Not found on the connection: {', '.join(missing)}.")
    title = (body.title or body.brief.strip().split("\n")[0] or "Setup")[:80]
    r = setup_store.create(body.connection_id, title, body.brief, plan)
    return r


@app.get("/api/setup/runs")
def setup_list():
    return setup_store.list_runs()


@app.get("/api/setup/runs/{rid}")
def setup_get(rid: str):
    return _setup_payload(rid)


@app.delete("/api/setup/runs/{rid}", dependencies=[Depends(require_admin)])
def setup_delete(rid: str):
    if st := setup_runner._states.get(rid):
        if st["busy"]:
            raise HTTPException(409, "This run is working right now.")
    if not setup_store.delete(rid):
        raise HTTPException(404, "Unknown setup run")
    setup_runner.forget(rid)
    return {"ok": True}


@app.patch("/api/setup/runs/{rid}/plan", dependencies=[Depends(require_admin)])
def setup_edit(rid: str, body: SetupEditsIn):
    _setup_run(rid)
    draft = setup_runner.state(rid)["draft"]
    try:
        for e in body.edits:
            setup_plan.apply_edit(draft, e)
    except (ValueError, KeyError) as e:
        raise HTTPException(422, str(e.args[0]) if isinstance(e, KeyError) else str(e))
    setup_store.save(rid, plan=draft.snapshot())
    return {"plan": draft.snapshot(), "changed": draft.drain_changes()}


class SetupTablesIn(BaseModel):
    tables: list[dict]


@app.post("/api/setup/runs/{rid}/tables", dependencies=[Depends(require_admin)])
def setup_add_tables(rid: str, body: SetupTablesIn):
    r = _setup_run(rid)
    st = setup_runner.state(rid)
    if st["busy"]:
        raise HTTPException(409, "The setup agent is working. Add tables when it has finished.")
    try:
        con = connections.open_connection(r["connection_id"])
        try:
            have = {(a["schema"], a["name"]) for a in con.assets()} | {("main", a["name"]) for a in con.assets()}
        finally:
            con.close()
    except connections.ConnectorError as e:
        raise HTTPException(502, str(e))
    missing = [t["name"] for t in body.tables if (t.get("schema") or "main", t["name"]) not in have]
    if missing:
        raise HTTPException(422, f"Not found on the connection: {', '.join(missing)}.")
    draft = st["draft"]
    try:
        names = draft.add_tables(body.tables)
    except ValueError as e:
        raise HTTPException(422, str(e))
    setup_store.save(rid, plan=draft.snapshot())
    return {"plan": draft.snapshot(), "changed": draft.drain_changes(), "added": names}


@app.post("/api/setup/runs/{rid}/answer", dependencies=[Depends(require_admin)])
def setup_answer(rid: str, body: SetupAnswerIn):
    _setup_run(rid)
    draft = setup_runner.state(rid)["draft"]
    try:
        q = setup_tools.apply_answer(draft, body.question_id, body.option, body.text)
    except (ValueError, KeyError) as e:
        raise HTTPException(422, str(e.args[0]) if isinstance(e, KeyError) else str(e))
    setup_store.save(rid, plan=draft.snapshot())
    return {"plan": draft.snapshot(), "changed": draft.drain_changes(), "question": q}


@app.post("/api/setup/runs/{rid}/chat", dependencies=[Depends(require_admin)])
def setup_chat(rid: str, body: SetupChatIn):
    r = _setup_run(rid)
    st = setup_runner.state(rid)
    if st["busy"]:
        raise HTTPException(409, "The setup agent is still working on the last message.")
    msg = body.message.strip()
    if not msg:
        if r["messages"]:
            raise HTTPException(422, "Write a message.")
        tables = ", ".join(r["plan"]["tables"])
        msg = f"Here is my brief for a new data agent.\n\nTables: {tables}\n\n{r['brief']}".strip()
    st["busy"] = True

    def gen():
        try:
            for ev in setup_runner.run(rid, msg, body.refs):
                yield f"data: {json.dumps(ev, default=str)}\n\n"
        finally:
            st["busy"] = False
        yield "data: {\"type\": \"done\"}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/setup/runs/{rid}/approve")
def setup_approve(rid: str):
    _setup_run(rid)
    raise HTTPException(409, "Plan only for now: nothing is created in the catalog yet. The plan stays here as a draft.")


# ───────────── SQL preview + evals ─────────────
class SqlIn(BaseModel):
    sql: str


@app.post("/api/agents/{agent_id}/sql/preview")
def sql_preview(agent_id: str, body: SqlIn):
    """Run an author-supplied query through the same guardrails as the agents (used by samples and eval cases)."""
    cfg = _eff(agent_id)
    p = sqlguard.prepare(cfg, body.sql)
    if not p.ok:
        return {"ok": False, "error": p.error}
    err = database.explain(p.sql)
    if err:
        return {"ok": False, "error": f"SQLite: {err}"}
    try:
        r = database.execute(p.sql, max_rows=200)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
    return {"ok": True, "columns": r["columns"], "rows": r["rows"][:10], "row_count": r["row_count"], "exec_ms": r["exec_ms"], "tables": p.tables, "injected": p.injected}


@app.get("/api/agents/{agent_id}/evals")
def evals_overview(agent_id: str):
    _cfg(agent_id)
    return store.eval_overview(agent_id)


class EvalRunIn(BaseModel):
    ids: list[str] | None = None


@app.post("/api/agents/{agent_id}/evals/run")
def evals_run(agent_id: str, body: EvalRunIn):
    _cfg(agent_id)

    def gen():
        for ev in evals.run(agent_id, body.ids):
            yield f"data: {json.dumps(ev, default=str)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ───────────── platform + Data Ops ─────────────
@app.get("/api/maturity")
def maturity_levels():
    """The levels the chat can run at, with what each one adds (for the picker)."""
    return maturity.describe()


@app.get("/api/platform")
def platform():
    return {"as_of": dataops.as_of()}


def _src(request: Request, body: dict) -> str:
    """Who or what published this (free text, kept with the note): the body's 'source', the X-Source header, or the caller's address."""
    return str(body.get("source") or request.headers.get("x-source") or (request.client.host if request.client else ""))[:120]


def _dops(fn, *a):
    try:
        return fn(*a)
    except dataops.DataOpsError as e:
        raise HTTPException(422, str(e))
    except KeyError:
        raise HTTPException(404, "Unknown id")


@app.get("/api/dataops/tables/{table_id}")
def dataops_table(table_id: str):
    return _dops(lambda: dataops.get_table(table_id) or (_ for _ in ()).throw(KeyError(table_id)))


@app.put("/api/dataops/tables/{table_id}")
@app.patch("/api/dataops/tables/{table_id}")
def dataops_table_update(table_id: str, request: Request, body: dict = Body(...)):
    """Partial update: any of health, note, owner, team, channels, instructions, jobs (list of job ids). Anyone may publish; 'source' is recorded."""
    return _dops(dataops.update_table, table_id, body, _src(request, body))


@app.get("/api/dataops/jobs")
def dataops_jobs():
    return dataops.list_jobs()


@app.post("/api/dataops/jobs")
def dataops_job_create(request: Request, body: dict = Body(...)):
    return _dops(dataops.create_job, body, _src(request, body))


@app.get("/api/dataops/jobs/{job_id}")
def dataops_job(job_id: str):
    return _dops(lambda: dataops.get_job(job_id) or (_ for _ in ()).throw(KeyError(job_id)))


@app.put("/api/dataops/jobs/{job_id}")
@app.patch("/api/dataops/jobs/{job_id}")
def dataops_job_update(job_id: str, request: Request, body: dict = Body(...)):
    """Partial update: name, schedule {cron, tz} (or cron, tz), engine, health, note, owner, team, channels, instructions."""
    return _dops(dataops.update_job, job_id, body, _src(request, body))


@app.delete("/api/dataops/jobs/{job_id}")
def dataops_job_delete(job_id: str, force: bool = False):
    return _dops(dataops.delete_job, job_id, force)


@app.get("/api/agents/{agent_id}/dataops")
def agent_dataops(agent_id: str):
    """Read-only: what this agent would warn about, per table it uses. The ops block (who to contact) appears only for tables that are not healthy."""
    cfg = _eff(agent_id)
    out = []
    for t in cfg["tables"]:
        h = governance.table_health(cfg, t["name"])
        out.append({"table": t["name"], "table_id": (cfg["ops"]["tables"].get(t["name"]) or {}).get("table_id"), **h})
    return {"as_of": dataops.as_of(), "overall_status": governance.overall([x["status"] for x in out]), "tables": out}


# ───────────── connections ─────────────
def _conn_or_404(cid: str) -> dict:
    c = connections.get_connection(cid)
    if not c:
        raise HTTPException(404, "Unknown connection")
    return c


@app.get("/api/connections")
def connections_list():
    return connections.list_connections()


@app.post("/api/connections/test")
def connections_test(body: dict = Body(...)):
    return connections.test_connection(body)


@app.post("/api/connections", dependencies=[Depends(require_admin)])
def connections_create(body: dict = Body(...)):
    try:
        return connections.save_connection(body)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/connections/{cid}", dependencies=[Depends(require_admin)])
def connections_update(cid: str, body: dict = Body(...)):
    _conn_or_404(cid)
    try:
        return connections.save_connection(body, cid)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/connections/{cid}", dependencies=[Depends(require_admin)])
def connections_delete(cid: str):
    _conn_or_404(cid)
    used = [n for n, t in catalog.load()["tables"].items() if t.get("connection") == cid]
    if used:
        raise HTTPException(409, f"{len(used)} catalog table{'s' if len(used) != 1 else ''} use this connection ({', '.join(used[:4])}{'…' if len(used) > 4 else ''}). Unregister them first.")
    connections.delete_connection(cid)
    return {"ok": True}


@app.get("/api/connections/{cid}/assets")
def connections_assets(cid: str):
    _conn_or_404(cid)
    try:
        con = connections.open_connection(cid)
        try:
            return con.assets()
        finally:
            con.close()
    except connections.ConnectorError as e:
        raise HTTPException(502, str(e))


@app.get("/ui/{name}")
def ui_file(name: str):
    if name not in ("setup.js", "setup.css"):
        raise HTTPException(404)
    return FileResponse(UI_DIR / name, headers={"Cache-Control": "no-cache"})


@app.get("/")
def index():
    return FileResponse(UI_DIR / "index.html", headers={"Cache-Control": "no-cache"})
