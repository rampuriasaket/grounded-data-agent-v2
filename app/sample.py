"""Sample data for a catalog table.

One read-only query against the table's own database connection. By default `SELECT * ... LIMIT 100`; with Admin mode anyone may type any single SELECT.
At most 500 rows come back (one more is fetched to know whether there were more). Values are made JSON-safe, and very long ones are cut, so the page stays light.
"""
import datetime
import decimal
import json
import math
import time
import uuid

from app import catalog, connections, sqlguard
from app.connectors import ConnectorError, qasset

MAX_ROWS = 500
DEFAULT_LIMIT = 100
TIMEOUT_S = 15
CELL_MAX = 2000


class SampleError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def default_sql(table: dict, engine: str) -> str:
    fqn = table.get("fqn") or table["name"]
    schema, name = (fqn.split(".", 1) if engine == "postgres" and "." in fqn else (None, fqn))
    return f"SELECT * FROM {qasset(schema, name, engine)} LIMIT {DEFAULT_LIMIT}"


def jsonable(v):
    if v is None or isinstance(v, (bool, int)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else str(v)
    if isinstance(v, str):
        return v if len(v) <= CELL_MAX else v[:CELL_MAX] + "…"
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, (decimal.Decimal, uuid.UUID)):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(v))} bytes>"
    if isinstance(v, (list, dict, tuple)):
        return jsonable(json.dumps(v, default=str, ensure_ascii=False))
    return jsonable(str(v))


def run(name: str, sql: str | None, admin: bool = False) -> dict:
    t = catalog.load()["tables"].get(name)
    if not t:
        raise SampleError(f"'{name}' is not in the catalog.", 404)
    cid = t.get("connection")
    conn = connections.get_connection(cid) if cid else None
    if not conn:
        raise SampleError("This table has no database connection. Add one under Connections.", 409)
    engine = conn["engine"]
    default = default_sql(t, engine)
    asked = default if sql is None else sql.strip()           # no query at all means the default; an empty box is a mistake worth saying so
    if " ".join(asked.split()) != " ".join(default.split()) and not admin:
        raise SampleError("Admin mode is required to run your own queries.", 403)
    try:
        clean = sqlguard.readonly(asked, "postgres" if engine == "postgres" else "sqlite")
    except ValueError as e:
        raise SampleError(str(e), 400) from e
    final = f"SELECT * FROM ({clean}) AS _sample LIMIT {MAX_ROWS + 1}" if engine == "postgres" else clean     # a server that sends everything at once must not
    try:
        con = connections.open_connection(cid)
    except ConnectorError as e:
        raise SampleError(f"Could not reach the database: {e}", 502) from e
    t0 = time.time()
    try:
        res = con.query(final, limit=MAX_ROWS + 1, timeout_s=TIMEOUT_S)
    except ConnectorError as e:
        raise SampleError(str(e), 400) from e
    finally:
        con.close()
    rows = res["rows"]
    return {"table": name, "engine": engine, "sql": clean, "columns": res["columns"], "rows": [[jsonable(v) for v in r] for r in rows[:MAX_ROWS]],
            "truncated": len(rows) > MAX_ROWS, "max_rows": MAX_ROWS, "ms": int((time.time() - t0) * 1000)}
