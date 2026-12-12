"""The app database (SQLite, data/agents.db): the single home of everything the app manages.

catalog (tables, columns, filters, joins, measures, glossary) · agents · connections ·
feedback corpus · Data Ops (jobs, health, notes) · chats · evals.  No JSON/YAML files are used to manage the app.

Schema changes are numbered migrations (MIGRATIONS below), applied in order at startup and recorded in schema_migrations, so an
existing database upgrades in place. SQL is kept portable so a Postgres backend can replace this module later.
"""
import json
import sqlite3
import threading
import time
from contextlib import contextmanager

from app.config import META_DB

_migrate_lock = threading.Lock()


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(META_DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


_noted = threading.local()
CHANGE_HOOKS: list = []          # functions called with the set of change keys after a transaction commits (the context graph registers one)


def note_change(key: str):
    """Remember that this transaction changed something the context graph is built from. Hooks run only after the commit."""
    if not hasattr(_noted, "keys"):
        _noted.keys = set()
    _noted.keys.add(key)


def _drain() -> set:
    keys = getattr(_noted, "keys", None) or set()
    _noted.keys = set()
    return keys


@contextmanager
def tx():
    """One transaction: commits on success, rolls back on any error."""
    con = connect()
    try:
        yield con
        con.commit()
        keys = _drain()
        for fn in CHANGE_HOOKS:
            try:
                fn(keys) if keys else None
            except Exception:  # noqa: BLE001   (a hook must never break a save)
                pass
    except Exception:
        _drain()
        con.rollback()
        raise
    finally:
        con.close()


def dumps(v) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


def loads(s, default=None):
    if s is None or s == "":
        return default
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return default


# ───────────── key/value helpers ─────────────
def meta_get(key: str, default=None):
    with tx() as c:
        r = c.execute("SELECT value FROM app_meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def meta_set(key: str, value: str, con=None):
    q = "INSERT INTO app_meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value"
    if con is not None:
        con.execute(q, (key, value))
    else:
        with tx() as c:
            c.execute(q, (key, value))


def bump(con, key: str) -> int:
    """Increment a counter inside the caller's transaction (used to tell caches the catalog changed)."""
    r = con.execute("SELECT value FROM app_meta WHERE key=?", (key,)).fetchone()
    n = (int(r["value"]) if r else 0) + 1
    meta_set(key, str(n), con)
    note_change(key)
    return n


# ───────────── migrations ─────────────
def _has_column(con, table: str, col: str) -> bool:
    return any(r[1] == col for r in con.execute(f"PRAGMA table_info({table})"))


def _m1_baseline(con):
    """Everything. Safe on a database from before migrations existed (CREATE IF NOT EXISTS; adds agents.config)."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS app_meta(key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS platform_state(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL);

    -- agents: the registry (queryable columns) plus the full configuration as one JSON document (config).
    -- config_path is a leftover from when configs were files; it is always ''.
    CREATE TABLE IF NOT EXISTS agents(
        id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT, color TEXT, model TEXT,
        config_path TEXT NOT NULL DEFAULT '', created_at REAL, updated_at REAL, config TEXT);
    CREATE TABLE IF NOT EXISTS chat_sessions(
        id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, title TEXT, created_at REAL, updated_at REAL);
    CREATE TABLE IF NOT EXISTS chat_messages(
        id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL);
    CREATE TABLE IF NOT EXISTS eval_runs(
        run_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, created_at REAL, total INTEGER, summary TEXT);
    CREATE TABLE IF NOT EXISTS eval_results(
        id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, agent_id TEXT NOT NULL, eval_id TEXT NOT NULL, created_at REAL, payload TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS ix_evalres ON eval_results(agent_id, eval_id);
    CREATE INDEX IF NOT EXISTS ix_msgs_session ON chat_messages(session_id);
    CREATE INDEX IF NOT EXISTS ix_sess_agent ON chat_sessions(agent_id);

    CREATE TABLE IF NOT EXISTS connections(
        id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, engine TEXT NOT NULL,
        path TEXT, host TEXT, port INTEGER, database TEXT, user TEXT, sslmode TEXT,
        password_enc TEXT, last_test TEXT, created_at REAL);

    -- catalog: a table has a stable unique id (used by APIs); columns and filters belong to it and go with it.
    -- Every entity also has an 'extra' JSON column so an attribute this schema does not know yet is never lost.
    CREATE TABLE IF NOT EXISTS catalog_tables(
        id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, fqn TEXT, kind TEXT, entity TEXT, pk TEXT, classification TEXT,
        rows TEXT, description TEXT, ops TEXT, extra TEXT,
        connection_id TEXT REFERENCES connections(id) ON DELETE SET NULL);
    CREATE TABLE IF NOT EXISTS catalog_columns(
        table_id TEXT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE, position INTEGER NOT NULL, name TEXT NOT NULL,
        type TEXT, description TEXT, pii INTEGER, synonyms TEXT, value_syn TEXT, extra TEXT, PRIMARY KEY(table_id, name));
    CREATE TABLE IF NOT EXISTS catalog_filters(
        pk INTEGER PRIMARY KEY AUTOINCREMENT, table_id TEXT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE, position INTEGER NOT NULL,
        id TEXT, name TEXT, type TEXT, sql TEXT, aliases TEXT, description TEXT, extra TEXT);
    CREATE INDEX IF NOT EXISTS ix_filters_table ON catalog_filters(table_id, position);
    CREATE TABLE IF NOT EXISTS catalog_joins(
        pk INTEGER PRIMARY KEY AUTOINCREMENT, position INTEGER NOT NULL, id TEXT, name TEXT, predicate TEXT, from_table TEXT, to_table TEXT,
        clause TEXT, type TEXT, card TEXT, conf, notes TEXT, extra TEXT);
    CREATE TABLE IF NOT EXISTS catalog_measures(
        pk INTEGER PRIMARY KEY AUTOINCREMENT, position INTEGER NOT NULL, id TEXT, name TEXT, synonyms TEXT, formula TEXT, tables TEXT,
        description TEXT, sql TEXT, extra TEXT);
    CREATE TABLE IF NOT EXISTS catalog_glossary(
        pk INTEGER PRIMARY KEY AUTOINCREMENT, position INTEGER NOT NULL, id TEXT, term TEXT, definition TEXT, synonyms TEXT, tables TEXT, extra TEXT);
    CREATE TABLE IF NOT EXISTS catalog_jobs(
        pk INTEGER PRIMARY KEY AUTOINCREMENT, position INTEGER NOT NULL, id TEXT, name TEXT, engine TEXT, cron TEXT, tz TEXT, extra TEXT);
    CREATE TABLE IF NOT EXISTS catalog_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS catalog_history(
        id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT NOT NULL, data TEXT NOT NULL, created_at REAL);

    -- feedback corpus (thumbs-up answers awaiting or past owner review)
    CREATE TABLE IF NOT EXISTS corpus_entries(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, agent_id TEXT NOT NULL, status TEXT, created_at REAL, data TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS ix_corpus_agent ON corpus_entries(agent_id);

    CREATE TABLE IF NOT EXISTS onb_sessions(
        id TEXT PRIMARY KEY, connection_id TEXT NOT NULL, title TEXT, state TEXT NOT NULL, created_at REAL, updated_at REAL);
    CREATE TABLE IF NOT EXISTS onb_messages(
        id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL);
    CREATE TABLE IF NOT EXISTS onb_staged(
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, data TEXT NOT NULL,
        evidence TEXT, status TEXT NOT NULL, created_at REAL, updated_at REAL);
    CREATE INDEX IF NOT EXISTS ix_onbm ON onb_messages(session_id);
    CREATE INDEX IF NOT EXISTS ix_onbs ON onb_staged(session_id);
    """)
    if not _has_column(con, "agents", "config"):
        con.execute("ALTER TABLE agents ADD COLUMN config TEXT")


def _m2_data_ops(con):
    """Data Ops becomes platform-defined (see app/dataops.py): jobs are global, a table points to jobs, and a table and a job each have one record
    (health, note, ops block). The old per-table ops JSON, classification, column PII flag, security/axiom settings and the live feed are converted
    and then removed. Runs on a database that already holds data (the converted values are computed from it) or on an empty one."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS jobs(
        id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, cron TEXT, tz TEXT, engine TEXT);
    CREATE TABLE IF NOT EXISTS table_jobs(
        table_id TEXT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE, job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        position INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(table_id, job_id));
    CREATE TABLE IF NOT EXISTS dataops(
        entity_type TEXT NOT NULL CHECK(entity_type IN ('table','job')), entity_id TEXT NOT NULL,
        health TEXT NOT NULL DEFAULT 'HEALTHY' CHECK(health IN ('HEALTHY','DEGRADED-DQ','CRITICAL-INC')),
        note TEXT, note_by TEXT, note_at REAL, owner TEXT, team TEXT, channels TEXT, instructions TEXT, updated_at REAL, updated_by TEXT,
        PRIMARY KEY(entity_type, entity_id));
    """)
    for t in ("catalog_jobs", "catalog_settings", "platform_state", "onb_sessions", "onb_messages", "onb_staged"):
        con.execute(f"DROP TABLE IF EXISTS {t}")
    for table, col in (("catalog_tables", "ops"), ("catalog_tables", "classification"), ("catalog_columns", "pii")):
        if _has_column(con, table, col):
            con.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
    for table in ("catalog_tables", "catalog_columns"):               # retired attributes that landed in 'extra' (they did not fit their column type)
        for r in con.execute(f"SELECT rowid, extra FROM {table} WHERE extra IS NOT NULL").fetchall():
            d = loads(r[1], None)
            if isinstance(d, dict) and any(k in d for k in ("classification", "ops", "pii", "dimensions")):
                for k in ("classification", "ops", "pii", "dimensions"):
                    d.pop(k, None)
                con.execute(f"UPDATE {table} SET extra=? WHERE rowid=?", (dumps(d) if d else None, r[0]))
    bump(con, "catalog_version")


def _m3_context_graph(con):
    """Each agent has one persisted context graph. This row records its current build and what it was built from, so a chat can tell whether the graph it
    holds is still the latest (the graph itself is stored in this row from migration 8 on)."""
    con.execute("""CREATE TABLE IF NOT EXISTS cg_builds(
        agent_id TEXT PRIMARY KEY, build INTEGER NOT NULL, built_at REAL, sources TEXT, reason TEXT,
        nodes INTEGER, edges INTEGER, violations INTEGER, ontology_version INTEGER, error TEXT)""")


def _m4_ontology_in_code(con):
    """The ontology is now defined in code (app/ontology/) with permanent IDs, so the stored YAML versions are gone. Only what an admin may change is kept:
    the labels and descriptions they override, by ID."""
    con.execute("DROP TABLE IF EXISTS ontology_versions")
    con.execute("CREATE TABLE IF NOT EXISTS ontology_labels(id TEXT PRIMARY KEY, label TEXT, description TEXT, updated_at REAL)")


def _m5_catalog_domains_knowledge_incidents(con):
    """Three more global catalog lists: business domains, knowledge items (documents, runbooks, contracts) and incidents. Tables, jobs and metrics are
    referred to by name or id inside each item, like the glossary refers to tables."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS catalog_domains(
        pk INTEGER PRIMARY KEY AUTOINCREMENT, position INTEGER NOT NULL, id TEXT, name TEXT, description TEXT, extra TEXT);
    CREATE TABLE IF NOT EXISTS catalog_knowledge(
        pk INTEGER PRIMARY KEY AUTOINCREMENT, position INTEGER NOT NULL, id TEXT, title TEXT, kind TEXT, store TEXT, url TEXT, description TEXT,
        updated_at TEXT, tables TEXT, jobs TEXT, metrics TEXT, extra TEXT);
    CREATE TABLE IF NOT EXISTS catalog_incidents(
        pk INTEGER PRIMARY KEY AUTOINCREMENT, position INTEGER NOT NULL, id TEXT, title TEXT, severity TEXT, status TEXT, started_at TEXT, resolved_at TEXT,
        summary TEXT, impact TEXT, external_id TEXT, team TEXT, tables TEXT, jobs TEXT, extra TEXT);
    """)
    bump(con, "catalog_version")


def _m6_setup_runs(con):
    """Drafts made by Setup with AI Agent. Plan only: a draft is never the catalog, and nothing here is applied anywhere."""
    con.execute("""CREATE TABLE IF NOT EXISTS setup_runs(
        id TEXT PRIMARY KEY, connection_id TEXT, title TEXT, brief TEXT, status TEXT, plan TEXT, messages TEXT, created_at REAL, updated_at REAL)""")


def _m7_drop_ontology(con):
    """The ontology is gone: its label overrides and the per-build violation counters are no longer used."""
    con.execute("DROP TABLE IF EXISTS ontology_labels")
    for col in ("violations", "ontology_version"):
        if _has_column(con, "cg_builds", col):
            con.execute(f"ALTER TABLE cg_builds DROP COLUMN {col}")


def _m8_graph_in_database(con):
    """Each agent's saved context graph moves from data/graphs/<agent>/kg.json into the cg_builds row. Old graphs are simply rebuilt on first use."""
    if not _has_column(con, "cg_builds", "graph"):
        con.execute("ALTER TABLE cg_builds ADD COLUMN graph TEXT")
    con.execute("UPDATE cg_builds SET sources=NULL")


MIGRATIONS = [(1, _m1_baseline), (2, _m2_data_ops), (3, _m3_context_graph), (4, _m4_ontology_in_code), (5, _m5_catalog_domains_knowledge_incidents), (6, _m6_setup_runs), (7, _m7_drop_ontology), (8, _m8_graph_in_database)]


def migrate() -> list[int]:
    """Apply any migration not yet recorded. Idempotent and safe to call on every start."""
    done = []
    with _migrate_lock:
        con = connect()
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at REAL)")
            have = {r[0] for r in con.execute("SELECT version FROM schema_migrations")}
            for v, fn in MIGRATIONS:
                if v not in have:
                    fn(con)
                    con.execute("INSERT INTO schema_migrations VALUES(?,?)", (v, time.time()))
                    con.commit()
                    done.append(v)
        finally:
            con.close()
    return done
