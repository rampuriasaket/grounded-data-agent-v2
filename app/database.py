"""Read-only execution against retail.db."""
import sqlite3
import time

from app.config import RETAIL_DB


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{RETAIL_DB}?mode=ro", uri=True, timeout=10, check_same_thread=False)
    con.execute("PRAGMA query_only = ON")
    return con


def explain(sql: str) -> str | None:
    """Return an error string if SQLite cannot plan the statement (unknown column, bad syntax...)."""
    con = _connect()
    try:
        con.execute("EXPLAIN QUERY PLAN " + sql).fetchall()
        return None
    except sqlite3.Error as e:
        return str(e)
    finally:
        con.close()


def execute(sql: str, timeout_s: float = 20.0, max_rows: int = 1000) -> dict:
    con = _connect()
    t0 = time.time()
    con.set_progress_handler(lambda: 1 if time.time() - t0 > timeout_s else 0, 100000)
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description or []]
        rows = [list(r) for r in cur.fetchmany(max_rows)]
        return {"columns": cols, "rows": rows, "row_count": len(rows), "exec_ms": int((time.time() - t0) * 1000)}
    finally:
        con.close()
