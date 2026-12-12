"""Database connections (SQLite and Postgres) and adding their tables to the catalog.

Connections live in the app database. A saved password is encrypted with a key that is kept OUTSIDE the database (data/platform/.secret_key),
and is never returned by any API. All access to a connected database is read-only (see app/connectors.py).
"""
import logging
import os
import threading
import time
import uuid

from cryptography.fernet import Fernet, InvalidToken

from app import catalog, connectors, db
from app.config import PLATFORM_DIR
from app.connectors import ConnectorError

KEY_FILE = PLATFORM_DIR / ".secret_key"
_lock = threading.Lock()


# ───────────────────────── connections (stored in the app database; passwords encrypted, never returned) ─────────────────────────
def _fernet() -> Fernet:
    """The key comes from GDA_SECRET_KEY (production: an environment variable or a Docker secret). Without it, a key file is generated and kept next to the
    data for local use; a NEW key makes passwords saved under the old one unreadable, so that is logged."""
    env = os.environ.get("GDA_SECRET_KEY")
    if env:
        try:
            return Fernet(env.encode())
        except ValueError:
            raise RuntimeError("GDA_SECRET_KEY is not a valid key. Make one with: python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\"") from None
    PLATFORM_DIR.mkdir(parents=True, exist_ok=True)
    if not KEY_FILE.exists():
        KEY_FILE.write_bytes(Fernet.generate_key())
        KEY_FILE.chmod(0o600)
        with db.tx() as c:
            if c.execute("SELECT 1 FROM connections WHERE password_enc IS NOT NULL AND password_enc<>''").fetchone():
                logging.getLogger("connections").warning("A new connection key was generated at %s, so saved connection passwords cannot be read. Set GDA_SECRET_KEY to the key they were saved with.", KEY_FILE)
    return Fernet(KEY_FILE.read_bytes())


def _conn_row(r) -> dict:
    d = {k: r[k] for k in ("id", "name", "engine", "path", "host", "port", "database", "user", "sslmode", "password_enc", "created_at")}
    d["last_test"] = db.loads(r["last_test"])
    return d


def _load_conns() -> list[dict]:
    with db.tx() as c:
        return [_conn_row(r) for r in c.execute("SELECT * FROM connections ORDER BY created_at, name")]


def public(c: dict) -> dict:
    return {k: v for k, v in c.items() if k != "password_enc"} | {"has_password": bool(c.get("password_enc"))}


def list_connections() -> list[dict]:
    return [public(c) for c in _load_conns()]


def get_connection(cid: str) -> dict | None:
    with db.tx() as c:
        r = c.execute("SELECT * FROM connections WHERE id=?", (cid,)).fetchone()
    return _conn_row(r) if r else None


def _secret(c: dict) -> dict:
    if not c.get("password_enc"):
        return {}
    try:
        return {"password": _fernet().decrypt(c["password_enc"].encode()).decode()}
    except InvalidToken:
        return {}


def open_connection(cid: str) -> connectors.Connector:
    c = get_connection(cid)
    if not c:
        raise ConnectorError("Unknown connection")
    return connectors.make(c, _secret(c))


def _insert_connection(c, item: dict):
    c.execute("INSERT INTO connections(id,name,engine,path,host,port,database,user,sslmode,password_enc,last_test,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
              (item["id"], item["name"], item["engine"], item.get("path", ""), item.get("host", ""), item.get("port"), item.get("database", ""), item.get("user", ""),
               item.get("sslmode", ""), item.get("password_enc", ""), db.dumps(item["last_test"]) if item.get("last_test") else None, item.get("created_at") or time.time()))


def save_connection(body: dict, cid: str | None = None) -> dict:
    """Create or update. A blank password on update keeps the stored one."""
    engine = body.get("engine")
    if engine not in connectors.ENGINES:
        raise ValueError(f"engine must be one of {', '.join(connectors.ENGINES)}")
    name = (body.get("name") or "").strip()
    if not name:
        raise ValueError("A name is required")
    with _lock:
        cur = get_connection(cid) if cid else None
        if cid and not cur:
            raise KeyError(cid)
        if any(c["name"].lower() == name.lower() and c["id"] != cid for c in _load_conns()):
            raise ValueError(f"A connection named '{name}' already exists")
        item = {"id": cid or "c_" + uuid.uuid4().hex[:6], "name": name, "engine": engine,
                "path": (body.get("path") or "").strip().strip("'\"").strip(), "host": (body.get("host") or "").strip(), "port": int(body.get("port") or 5432),
                "database": (body.get("database") or "").strip(), "user": (body.get("user") or "").strip(), "sslmode": body.get("sslmode") or "prefer",
                "created_at": (cur or {}).get("created_at", time.time()), "last_test": (cur or {}).get("last_test")}
        pw = body.get("password")
        item["password_enc"] = _fernet().encrypt(pw.encode()).decode() if pw else (cur or {}).get("password_enc", "")
        if engine == "sqlite":
            item.update(host="", database="", user="", password_enc="")
        with db.tx() as c:
            if cur:
                c.execute("UPDATE connections SET name=?,engine=?,path=?,host=?,port=?,database=?,user=?,sslmode=?,password_enc=? WHERE id=?",
                          (item["name"], item["engine"], item["path"], item["host"], item["port"], item["database"], item["user"], item["sslmode"], item["password_enc"], item["id"]))
            else:
                _insert_connection(c, item)
    return public(item)


def delete_connection(cid: str):
    with _lock, db.tx() as c:
        c.execute("DELETE FROM connections WHERE id=?", (cid,))     # catalog tables that used it keep their data (their connection becomes unset)


def test_connection(body: dict) -> dict:
    """Test a connection described by the form (password optional) or a saved one (body has id; blank password uses the stored one)."""
    cfg, secrets = dict(body), {}
    saved = get_connection(body["id"]) if body.get("id") else None
    if saved:
        cfg = {**saved, **{k: v for k, v in body.items() if v not in (None, "")}}
        secrets = _secret(saved)
    if body.get("password"):
        secrets = {"password": body["password"]}
    try:
        res = connectors.make(cfg, secrets).test()
    except ConnectorError as e:
        res = {"ok": False, "message": str(e), "latency_ms": 0}
    except Exception as e:  # noqa: BLE001
        res = {"ok": False, "message": connectors._clean(e), "latency_ms": 0}
    if saved:
        with db.tx() as c:
            c.execute("UPDATE connections SET last_test=? WHERE id=?", (db.dumps({"ok": res["ok"], "at": time.time(), "message": res["message"]}), saved["id"]))
    return res


def _akey(a: dict) -> str:
    return f"{a['schema']}.{a['name']}"


def _fmt_rows(n):
    if n is None:
        return ""
    return f"{n/1e6:.1f}M" if n >= 1e6 else f"{n/1e3:.1f}K" if n >= 1e3 else str(n)


def _view_sources(sql: str, own: str, dialect: str) -> set:
    """Names of the tables and views a view's query reads."""
    try:
        import sqlglot
        from sqlglot import exp
        return {t.name for t in sqlglot.parse_one(sql, read=dialect).find_all(exp.Table) if t.name and t.name != own}
    except Exception:  # noqa: BLE001
        return set()


def register_assets(connection_id: str, assets: list[dict]) -> dict:
    """Add tables or views from a connection to the catalog, copying everything the database knows and nothing it does not: table and column comments
    as descriptions, column types, the primary key (which is also the suggested grain, or the first unique key when there is no primary key), whether it is
    a table or a view, a view's query (and the tables it reads, as lineage) and foreign keys as suggested joins. Names already in the catalog are skipped,
    and nothing a person has written is ever overwritten. Returns what was added and a summary of what was copied."""
    con = open_connection(connection_id)
    cl = catalog.load()
    added, skipped, copied = [], [], {"table_comments": 0, "column_comments": 0, "grain": 0, "views": 0, "lineage": 0, "joins": 0}
    keys, defs = {}, {}
    try:
        have = {_akey(a): a for a in con.assets()}
        for x in assets:
            k = f"{x.get('schema') or 'main'}.{x['name']}"
            a = have.get(k)
            if not a:
                skipped.append({"name": x["name"], "why": "not found in this database"})
            elif a["name"] in cl["tables"] or a["name"] in added:
                skipped.append({"name": a["name"], "why": "already in the catalog"})
            else:
                cols = con.columns(a["schema"], a["name"])
                ks = keys[a["name"]] = con.keys(a["schema"], a["name"])
                pkcols = ks["pk"] or (ks["uniques"][0] if ks.get("uniques") else [])
                pk = next((c["name"] for c in cols if c["pk"]), "")
                is_view = a["kind"] == "view"
                t = {"name": a["name"], "fqn": _akey(a) if con.engine == "postgres" else a["name"], "kind": "view" if is_view else "raw", "entity": "", "pk": pk,
                     "rows": _fmt_rows(a["rows"]), "desc": a["comment"] or "",
                     "columns": [{"name": c["name"], "type": c["type"], "desc": c["comment"] or "", "synonyms": [], "valueSyn": {}} for c in cols],
                     "filters": [], "grain": pkcols, "built_from": [], "domains": [], "defining_sql": (a.get("definition") or "") if is_view else "",
                     "connection": connection_id}
                defs[a["name"]] = (a, {c["name"]: c for c in cols})
                catalog.save_table(t)
                added.append(a["name"])
                copied["table_comments"] += bool(a["comment"])
                copied["column_comments"] += sum(1 for c in cols if c["comment"])
                copied["grain"] += bool(pkcols)
                copied["views"] += is_view
        cl = catalog.load()
        for name in added:                                                       # lineage and joins need every table of the batch to be in the catalog first
            a, cols = defs[name]
            t = cl["tables"][name]
            if t.get("defining_sql"):
                up = sorted(u for u in _view_sources(t["defining_sql"], name, "postgres" if con.engine == "postgres" else "sqlite") if u in cl["tables"])
                if up:
                    catalog.save_table({**t, "built_from": up})
                    copied["lineage"] += 1
        joins, seen = list(cl["joins"]), {(j.get("from"), j.get("to"), j.get("clause")) for j in cl["joins"]}
        for name in added:
            a, cols = defs[name]
            for fk in keys[name]["fks"]:
                ref = fk["ref_table"]
                if ref not in cl["tables"] or cl["tables"][ref].get("connection") != connection_id:
                    continue
                clause = " AND ".join(f"{name}.{c} = {ref}.{rc}" for c, rc in zip(fk["cols"], fk["ref_cols"]))
                if (name, ref, clause) in seen:
                    continue
                seen.add((name, ref, clause))
                unique = set(fk["cols"]) == set(keys[name]["pk"]) or any(set(fk["cols"]) == set(u) for u in keys[name].get("uniques", []))
                joins.append({"id": catalog.rid("j"), "name": f"{name} → {ref}", "predicate": "references", "from": name, "to": ref, "clause": clause,
                              "type": "INNER" if all(not cols[c]["nullable"] for c in fk["cols"] if c in cols) else "LEFT", "card": "one-to-one" if unique else "many-to-one",
                              "conf": 1.0, "notes": "Suggested from a foreign key in the database. Review it before agents use it."})
                copied["joins"] += 1
        if copied["joins"]:
            catalog.save_part("joins", joins)
    finally:
        con.close()
    return {"added": added, "skipped": skipped, "copied": copied}
