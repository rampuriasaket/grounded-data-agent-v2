"""The context graph (CG) of each agent, persisted in the app database.

One FULL graph per agent is one row of `cg_builds`: the build number, what it was built from, and the graph itself (`graph`, JSON). It is built from the
agent's compiled configuration (the catalog tables it selected, its own additions, Data Ops). A build is one transaction, so the row is always whole.

Keeping it in step
  * Trigger: any committed change to the catalog, an agent's settings, or Data Ops schedules a rebuild (debounced, in the background).
  * Check: every use compares what the graph was built from (agent settings, catalog version, feedback, builder format) with now, and rebuilds if they differ.
    So a missed trigger (a restore, a crash, a manual edit) cannot leave an agent answering from an old graph.
  * A failed build keeps the last good graph.

Each chat holds its own copy in memory, loaded from the row. Before every question the chat compares the build it last saw with the current one and
reloads when they differ. There is no memory shared between chats or users.
"""
import json
import logging
import os
import threading
import time
from collections import OrderedDict

from app import db

log = logging.getLogger("cgstore")
DEBOUNCE = 1.0
FORMAT = 6                            # bump when the builder records something new in the graph, so saved graphs are rebuilt (6: the graph is stored in the database)
MAX_CHATS = 200                       # chats whose graph is held in memory (least recently used leave first)

_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


def _lock(agent_id: str) -> threading.RLock:
    """One build per agent at a time. (Two server processes on one database may both build; the result is the same and the last write wins.)"""
    with _locks_guard:
        return _locks.setdefault(agent_id, threading.RLock())
_mem: "OrderedDict[tuple, tuple]" = OrderedDict()      # (session, agent) -> (build, full graph)
_mem_lock = threading.Lock()


# ───────────── the saved row ─────────────
def sources(agent_id: str) -> dict:
    """What the graph is built from, as three short versions."""
    from app import catalog, corpus, store
    return {"agent": store.config_version(agent_id), "catalog": catalog.fingerprint(), "feedback": corpus.fingerprint(agent_id), "format": FORMAT}


def pointer(agent_id: str) -> dict | None:
    with db.tx() as c:                                           # not the graph itself: it is large and only `load` needs it
        r = c.execute("SELECT agent_id, build, built_at, sources, reason, nodes, edges, error, graph IS NOT NULL AS has_graph FROM cg_builds WHERE agent_id=?", (agent_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["sources"] = db.loads(d.get("sources"), {})
    return d


def _current(ptr: dict | None, src: dict) -> bool:
    return bool(ptr and ptr["has_graph"] and ptr["sources"] == src)


def _reason(old: dict | None, new: dict) -> str:
    if not old:
        return "first build"
    parts = []
    if old.get("agent") != new["agent"]:
        parts.append("the agent's settings changed")
    if old.get("catalog") != new["catalog"]:
        parts.append("the catalog or Data Ops changed")
    if old.get("feedback") != new["feedback"]:
        parts.append("approved feedback changed")
    if old.get("format") != new["format"]:
        parts.append("the graph format was upgraded")
    return ", ".join(parts) or "the saved graph was missing"


def _build(agent_id: str, ptr: dict | None, src: dict) -> None:
    from app import catalog, store
    from app.graph import KnowledgeGraph
    cfg = catalog.effective(store.get_config(agent_id))         # always the full configuration
    from app import corpus
    cfg["samples"] = [*cfg.get("samples", []), *corpus.approved_samples(agent_id)]   # approved feedback joins the catalog's samples
    kg = KnowledgeGraph(cfg)
    n = (ptr["build"] if ptr else 0) + 1
    now = time.time()
    reason = _reason(ptr["sources"] if ptr else None, src)
    with db.tx() as c:
        c.execute("""INSERT INTO cg_builds(agent_id,build,built_at,sources,reason,nodes,edges,graph,error) VALUES(?,?,?,?,?,?,?,?,NULL)
                     ON CONFLICT(agent_id) DO UPDATE SET build=excluded.build, built_at=excluded.built_at, sources=excluded.sources, reason=excluded.reason,
                     nodes=excluded.nodes, edges=excluded.edges, graph=excluded.graph, error=NULL""",
                  (agent_id, n, now, db.dumps(src), reason, kg.G.number_of_nodes(), kg.G.number_of_edges(), db.dumps({"build": n, **kg.to_bundle()})))


def ensure(agent_id: str, force: bool = False) -> dict:
    """The current build of an agent's graph: {build, built_at, reason, rebuilt, stale, error, ...}. Rebuilds only when what it was built from
    changed (or the saved graph is missing). If a rebuild fails the last good graph is kept and the result says so (stale, error)."""
    def status(ptr, rebuilt, stale=False, error=None):
        return {**{k: ptr[k] for k in ("build", "built_at", "reason", "nodes", "edges")}, "rebuilt": rebuilt, "stale": stale, "error": error}
    ptr, src = pointer(agent_id), sources(agent_id)
    if not force and _current(ptr, src):
        return status(ptr, False)
    with _lock(agent_id):                                       # whoever got here first builds; the rest find it done
        ptr, src = pointer(agent_id), sources(agent_id)
        if not force and _current(ptr, src):
            return status(ptr, False)
        try:
            _build(agent_id, ptr, src)
        except Exception as e:  # noqa: BLE001
            log.warning("context graph build failed for %s: %s", agent_id, e)
            if ptr and ptr["has_graph"]:
                with db.tx() as c:
                    c.execute("UPDATE cg_builds SET error=? WHERE agent_id=?", (str(e)[:500], agent_id))
                return status(ptr, False, True, str(e))
            raise
        return status(pointer(agent_id), True)


def load(agent_id: str):
    """(full graph, build number) read from the saved row. The build number is the one inside the graph."""
    from app.graph import KnowledgeGraph
    ensure(agent_id)
    with db.tx() as c:
        b = json.loads(c.execute("SELECT graph FROM cg_builds WHERE agent_id=?", (agent_id,)).fetchone()["graph"])
    return KnowledgeGraph.from_bundle(b), b["build"]


# ───────────── each chat's own copy ─────────────
def persisted_seen(session_id: str):
    """The build a chat last answered from (kept with its last answer, so it survives a restart)."""
    from app import store
    for m in reversed(store.get_messages(session_id)):
        if m.get("role") == "assistant" and m.get("cg_build") is not None:
            return m["cg_build"]
    return None


def chat_graph(session_id: str, agent_id: str):
    """(full graph, build, notice) for this chat. Loaded from the database into this chat's memory the first time, and reloaded only when the agent's current
    build differs from the one this chat holds. `notice` says what changed (or None), to be shown to the user before the answer."""
    st = ensure(agent_id)
    key = (session_id, agent_id)
    with _mem_lock:
        held = _mem.get(key)
        if held and held[0] == st["build"]:
            _mem.move_to_end(key)
            return held[1], held[0], None
    kg, build = load(agent_id)
    seen = held[0] if held else persisted_seen(session_id)
    notice = None
    if seen is not None and seen != build:
        notice = f"The context graph was refreshed (build {seen} to {build}) because {st['reason']}."
    elif seen is None and st["rebuilt"]:
        notice = f"The context graph was rebuilt before your first question (build {build}) because {st['reason']}."
    with _mem_lock:
        _mem[key] = (build, kg)
        _mem.move_to_end(key)
        while len(_mem) > MAX_CHATS:
            _mem.popitem(last=False)
    return kg, build, notice


def forget_chat(session_id: str):
    with _mem_lock:
        for k in [k for k in _mem if k[0] == session_id]:
            _mem.pop(k, None)


def forget_agent(agent_id: str):
    with _mem_lock:
        for k in [k for k in _mem if k[1] == agent_id]:
            _mem.pop(k, None)
    with db.tx() as c:
        c.execute("DELETE FROM cg_builds WHERE agent_id=?", (agent_id,))


# ───────────── triggers ─────────────
_pending: set = set()
_all = False
_timer: threading.Timer | None = None
_pend_lock = threading.Lock()


def autosync_on() -> bool:
    return os.environ.get("GDA_CG_AUTOSYNC", "1") != "0"


def schedule(agent_ids=None):
    """Rebuild these agents' graphs soon (all agents when None). Quick consecutive changes become one rebuild."""
    global _all, _timer
    with _pend_lock:
        if agent_ids is None:
            _all = True
        else:
            _pending.update(agent_ids)
        if not autosync_on():
            return
        if _timer:
            _timer.cancel()
        _timer = threading.Timer(DEBOUNCE, run_pending)
        _timer.daemon = True
        _timer.start()


def run_pending() -> list[str]:
    """Do the scheduled rebuilds now. Returns the agents whose graph was rebuilt."""
    global _all, _timer
    from app import store
    with _pend_lock:
        ids = set(store.list_agent_ids()) if _all else set(_pending)
        _pending.clear()
        _all = False
        _timer = None
    rebuilt = []
    for a in sorted(ids):
        try:
            if store.exists(a) and ensure(a)["rebuilt"]:
                rebuilt.append(a)
        except Exception as e:  # noqa: BLE001
            log.warning("scheduled context graph build failed for %s: %s", a, e)
    return rebuilt


def verify_all() -> dict:
    """At start: every agent's graph matches what it should be built from, or is rebuilt."""
    from app import store
    out = {}
    for a in store.list_agent_ids():
        try:
            out[a] = ensure(a)["build"]
        except Exception as e:  # noqa: BLE001
            out[a] = f"error: {e}"
    return out


def _on_change(keys: set):
    if "catalog_version" in keys:
        schedule(None)
    else:
        ids = [k[6:] for k in keys if k.startswith("agent:")]
        if ids:
            schedule(ids)


if _on_change not in db.CHANGE_HOOKS:
    db.CHANGE_HOOKS.append(_on_change)
