"""Database connectors for onboarding: SQLite and Postgres behind one small interface.

Everything here is READ-ONLY by construction (SQLite is opened with mode=ro; Postgres sessions are forced read-only with a statement
timeout), so onboarding can look at a database without being able to change it. The same methods work for both engines:

    test()                       -> {ok, message, latency_ms, version, tables, views}
    schemas()                    -> [schema, ...]
    assets(schema=None)          -> [{schema, name, kind: table|view, rows, comment, definition}]   (definition: the query behind a view)
    columns(schema, name)        -> [{name, type, nullable, comment, pk}]
    keys(schema, name)           -> {pk: [...], uniques: [[cols], ...], fks: [{cols, ref_schema, ref_table, ref_cols}]}
    query(sql, limit, timeout_s) -> {columns, rows}            (read-only, limited)
"""
import re
import sqlite3
import time
from pathlib import Path

ENGINES = ("sqlite", "postgres")


def qident(name: str) -> str:
    """Quote an identifier (works for SQLite and Postgres)."""
    return '"' + str(name).replace('"', '""') + '"'


def _view_query(ddl: str | None) -> str | None:
    """The query behind a SQLite view: its CREATE VIEW statement without the 'CREATE VIEW name AS' part."""
    if not ddl:
        return None
    m = re.match(r"\s*CREATE\s+(?:TEMP(?:ORARY)?\s+)?VIEW\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:\"[^\"]*\"|\S+?)\s*(?:\([^)]*\))?\s+AS\s+(.*)$", ddl, re.S | re.I)
    return (m.group(1) if m else ddl).strip().rstrip(";")


def qasset(schema: str | None, name: str, engine: str) -> str:
    return qident(name) if engine == "sqlite" or not schema else f"{qident(schema)}.{qident(name)}"


class ConnectorError(Exception):
    """A connection or query problem, with a message safe to show to the user (never contains a password)."""


class Connector:
    engine = ""

    def close(self):
        pass

    def test(self) -> dict:
        t0 = time.time()
        try:
            version = self._version()
            a = self.assets()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "message": _clean(e), "latency_ms": round((time.time() - t0) * 1000)}
        finally:
            self.close()
        return {"ok": True, "message": "Connected", "latency_ms": round((time.time() - t0) * 1000), "version": version,
                "tables": sum(1 for x in a if x["kind"] == "table"), "views": sum(1 for x in a if x["kind"] == "view")}


def _clean(e: Exception) -> str:
    """One readable line, without credentials."""
    msg = " ".join(str(e).split())[:300]
    return re.sub(r"(password=)\S+", r"\1***", msg)


# ───────────────────────── SQLite ─────────────────────────
class SQLiteConnector(Connector):
    engine = "sqlite"

    def __init__(self, path: str):
        p = Path(str(path).strip().strip("'\"").strip()).expanduser()   # tolerate pasted quotes and spaces
        if not p.exists():
            raise ConnectorError(f"File not found: {p}")
        self.path = p
        try:
            self.db = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
            self.db.execute("SELECT 1 FROM sqlite_master LIMIT 1")
        except sqlite3.Error as e:
            raise ConnectorError(f"Not a readable SQLite database: {_clean(e)}") from e

    def close(self):
        try:
            self.db.close()
        except Exception:  # noqa: BLE001
            pass

    def _version(self):
        return "SQLite " + sqlite3.sqlite_version

    def schemas(self):
        return ["main"]

    def assets(self, schema=None):
        out = []
        for name, kind, ddl in self.db.execute("SELECT name, type, sql FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"):
            rows = None
            try:
                rows = self.db.execute(f"SELECT COUNT(*) FROM {qident(name)}").fetchone()[0]
            except sqlite3.Error:
                pass
            out.append({"schema": "main", "name": name, "kind": kind, "rows": rows, "comment": None, "definition": _view_query(ddl) if kind == "view" else None})
        return out

    def columns(self, schema, name):
        return [{"name": r[1], "type": r[2] or "", "nullable": not r[3], "comment": None, "pk": bool(r[5])} for r in self.db.execute(f"PRAGMA table_info({qident(name)})")]

    def keys(self, schema, name):
        pk = [c["name"] for c in self.columns(schema, name) if c["pk"]]
        fks: dict[int, dict] = {}
        for r in self.db.execute(f"PRAGMA foreign_key_list({qident(name)})"):
            f = fks.setdefault(r[0], {"cols": [], "ref_schema": "main", "ref_table": r[2], "ref_cols": []})
            f["cols"].append(r[3]); f["ref_cols"].append(r[4])
        uniques = []
        for idx in self.db.execute(f"PRAGMA index_list({qident(name)})").fetchall():          # seq, name, unique, origin, partial
            if idx[2] and idx[3] != "pk" and not idx[4]:
                cols = [r[2] for r in self.db.execute(f"PRAGMA index_info({qident(idx[1])})")]
                if cols and None not in cols:
                    uniques.append(cols)
        return {"pk": pk, "uniques": uniques, "fks": list(fks.values())}

    def query(self, sql, limit=200, timeout_s=15):
        deadline = time.time() + timeout_s
        self.db.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 10000)
        try:
            cur = self.db.execute(sql)
            cols = [d[0] for d in cur.description or []]
            rows = [list(r) for r in cur.fetchmany(limit)]
        except sqlite3.Error as e:
            raise ConnectorError(_clean(e)) from e
        finally:
            self.db.set_progress_handler(None, 0)
        return {"columns": cols, "rows": rows}


# ───────────────────────── Postgres ─────────────────────────
class PostgresConnector(Connector):
    engine = "postgres"
    SYSTEM = ("pg_catalog", "information_schema", "pg_toast")

    def __init__(self, host: str, port: int, database: str, user: str, password: str = "", sslmode: str = "prefer"):
        import psycopg
        try:
            self.db = psycopg.connect(host=host, port=int(port or 5432), dbname=database, user=user, password=password or None, sslmode=sslmode or "prefer",
                                      connect_timeout=6, autocommit=True, options="-c default_transaction_read_only=on -c statement_timeout=15000")
        except Exception as e:  # noqa: BLE001
            raise ConnectorError(_clean(e)) from e

    def close(self):
        try:
            self.db.close()
        except Exception:  # noqa: BLE001
            pass

    def _rows(self, sql, params=()):
        with self.db.cursor() as c:
            c.execute(sql, params)
            return c.fetchall()

    def _version(self):
        return "PostgreSQL " + self._rows("SHOW server_version")[0][0].split(" ")[0]

    def schemas(self):
        return [r[0] for r in self._rows("SELECT schema_name FROM information_schema.schemata ORDER BY 1") if r[0] not in self.SYSTEM and not r[0].startswith("pg_")]

    def assets(self, schema=None):
        sql = """SELECT n.nspname, c.relname, CASE WHEN c.relkind IN ('v','m') THEN 'view' ELSE 'table' END, NULLIF(c.reltuples, -1)::bigint, obj_description(c.oid),
                        CASE WHEN c.relkind IN ('v','m') THEN pg_get_viewdef(c.oid, true) END
                 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                 WHERE c.relkind IN ('r','p','v','m') AND n.nspname NOT IN ('pg_catalog','information_schema','pg_toast') AND n.nspname NOT LIKE 'pg_%%'
                 AND (%s::text IS NULL OR n.nspname = %s) ORDER BY 1, 2"""
        return [{"schema": r[0], "name": r[1], "kind": r[2], "rows": int(r[3]) if r[3] is not None else None, "comment": r[4], "definition": r[5]} for r in self._rows(sql, (schema, schema))]

    def columns(self, schema, name):
        sql = """SELECT a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull, col_description(a.attrelid, a.attnum),
                        COALESCE(a.attnum = ANY(i.indkey), false)
                 FROM pg_attribute a
                 JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
                 LEFT JOIN pg_index i ON i.indrelid = c.oid AND i.indisprimary
                 WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum"""
        return [{"name": r[0], "type": r[1], "nullable": r[2], "comment": r[3], "pk": bool(r[4])} for r in self._rows(sql, (schema, name))]

    def keys(self, schema, name):
        pk = [c["name"] for c in self.columns(schema, name) if c["pk"]]
        sql = """SELECT con.oid, (SELECT array_agg(att.attname ORDER BY k.ord) FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord) JOIN pg_attribute att ON att.attrelid = con.conrelid AND att.attnum = k.attnum),
                        fn.nspname, fc.relname, (SELECT array_agg(att.attname ORDER BY k.ord) FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord) JOIN pg_attribute att ON att.attrelid = con.confrelid AND att.attnum = k.attnum)
                 FROM pg_constraint con JOIN pg_class c ON c.oid = con.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace
                 JOIN pg_class fc ON fc.oid = con.confrelid JOIN pg_namespace fn ON fn.oid = fc.relnamespace
                 WHERE con.contype = 'f' AND n.nspname = %s AND c.relname = %s"""
        usql = """SELECT (SELECT array_agg(att.attname ORDER BY k.ord) FROM unnest(i.indkey) WITH ORDINALITY k(attnum, ord) JOIN pg_attribute att ON att.attrelid = i.indrelid AND att.attnum = k.attnum)
                  FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE i.indisunique AND NOT i.indisprimary AND i.indpred IS NULL AND i.indexprs IS NULL AND n.nspname = %s AND c.relname = %s"""
        return {"pk": pk, "uniques": [list(r[0]) for r in self._rows(usql, (schema, name)) if r[0]],
                "fks": [{"cols": list(r[1]), "ref_schema": r[2], "ref_table": r[3], "ref_cols": list(r[4])} for r in self._rows(sql, (schema, name))]}

    def query(self, sql, limit=200, timeout_s=15):
        try:
            with self.db.cursor() as c:
                c.execute(f"SET statement_timeout = {int(timeout_s) * 1000}")
                c.execute(sql)
                cols = [d.name for d in c.description or []]
                rows = [list(r) for r in c.fetchmany(limit)]
            return {"columns": cols, "rows": rows}
        except Exception as e:  # noqa: BLE001
            raise ConnectorError(_clean(e)) from e


# ───────────────────────── factory ─────────────────────────
def make(cfg: dict, secrets: dict | None = None) -> Connector:
    """cfg is a saved connection (no password in it); secrets holds the password. Raises ConnectorError with a readable message."""
    secrets = secrets or {}
    engine = cfg.get("engine")
    if engine == "sqlite":
        if not cfg.get("path"):
            raise ConnectorError("A file path is required.")
        return SQLiteConnector(cfg["path"])
    if engine == "postgres":
        for k in ("host", "database", "user"):
            if not cfg.get(k):
                raise ConnectorError(f"'{k}' is required.")
        return PostgresConnector(cfg["host"], cfg.get("port") or 5432, cfg["database"], cfg["user"], secrets.get("password", ""), cfg.get("sslmode") or "prefer")
    raise ConnectorError(f"Unsupported engine '{engine}'. Supported: {', '.join(ENGINES)}.")
