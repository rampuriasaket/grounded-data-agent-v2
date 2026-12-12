"""The global data catalog: everything tied to a table, defined once. Stored in the app database (see app/db.py).

  catalog_tables / catalog_columns / catalog_filters   a table (with a stable unique id) and what belongs to it: description, kind,
                                                       entity, classification, columns (descriptions, synonyms, PII), filters, ops metadata
  catalog_joins        joins between two tables         catalog_measures   measures (a number + how to measure it)
  catalog_glossary     business terms tied to tables
Data Ops (jobs, health, notes) lives next to it in app/dataops.py and is delivered to agents inside the same compiled configuration.

load() still returns the same plain dict as when the catalog was files, so the graph, tools, SQL guard and evals are unchanged.
An agent only *selects tables* and adds behaviour. `effective()` expands that selection into the full working configuration
(the same shape the graph, tools, SQL guard and evals consume): global items are inherited read-only, an agent can disable
an inherited item (never a mandatory filter) or add agent-only items.
"""
import copy
import json
import time
import uuid

from app import dataops, db

LIST_PARTS = ("joins", "measures", "glossary", "domains", "knowledge", "incidents")
AGENT_LISTS = ("filters", "measures", "glossary", "joins")
DISABLE_KINDS = ("columns", "filters", "measures", "joins", "glossary", "dimensions")     # "dimensions": "table.column" ids switched off for one agent

# (key in the dict the app uses, database column, type)  t=text  b=bool  j=json list/dict  n=number.
# A value that does not fit its type, or a key not listed here, goes to the row's `extra` column: nothing is ever dropped.
TABLE_SPEC = [("fqn", "fqn", "t"), ("kind", "kind", "t"), ("entity", "entity", "t"), ("pk", "pk", "t"), ("rows", "rows", "t"), ("desc", "description", "t")]
COLUMN_SPEC = [("type", "type", "t"), ("desc", "description", "t"), ("synonyms", "synonyms", "j"), ("valueSyn", "value_syn", "j")]
# retired attributes: dropped on save so an old payload (or an old UI tab) cannot bring them back
RETIRED_TABLE_KEYS = ("classification", "ops", "dimensions")
RETIRED_COLUMN_KEYS = ("pii",)
ROLES = ("dimension", "time")        # what a column is for: a dimension to group or filter by, or the date column to measure over. Anything else is a plain column.
FILTER_SPEC = [("id", "id", "t"), ("name", "name", "t"), ("type", "type", "t"), ("sql", "sql", "t"), ("aliases", "aliases", "j"), ("description", "description", "t")]
PART_SPEC = {
    "joins": ("catalog_joins", [("id", "id", "t"), ("name", "name", "t"), ("predicate", "predicate", "t"), ("from", "from_table", "t"), ("to", "to_table", "t"),
                                ("clause", "clause", "t"), ("type", "type", "t"), ("card", "card", "t"), ("conf", "conf", "n"), ("notes", "notes", "t")]),
    "measures": ("catalog_measures", [("id", "id", "t"), ("name", "name", "t"), ("synonyms", "synonyms", "j"), ("formula", "formula", "t"), ("tables", "tables", "j"),
                                      ("desc", "description", "t"), ("sql", "sql", "t")]),
    "glossary": ("catalog_glossary", [("id", "id", "t"), ("term", "term", "t"), ("def", "definition", "t"), ("synonyms", "synonyms", "j"), ("tables", "tables", "j")]),
    "domains": ("catalog_domains", [("id", "id", "t"), ("name", "name", "t"), ("description", "description", "t")]),
    "knowledge": ("catalog_knowledge", [("id", "id", "t"), ("title", "title", "t"), ("kind", "kind", "t"), ("store", "store", "t"), ("url", "url", "t"), ("description", "description", "t"),
                                        ("updated_at", "updated_at", "t"), ("tables", "tables", "j"), ("jobs", "jobs", "j"), ("metrics", "metrics", "j")]),
    "incidents": ("catalog_incidents", [("id", "id", "t"), ("title", "title", "t"), ("severity", "severity", "t"), ("status", "status", "t"), ("started_at", "started_at", "t"),
                                        ("resolved_at", "resolved_at", "t"), ("summary", "summary", "t"), ("impact", "impact", "t"), ("external_id", "external_id", "t"),
                                        ("team", "team", "t"), ("tables", "tables", "j"), ("jobs", "jobs", "j")]),
}


def rid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:6]}"


def _pack(d: dict, spec: list, skip: tuple = ()) -> tuple[dict, dict]:
    vals, extra = {}, {}
    known = {k for k, _, _ in spec}
    for k, col, ty in spec:
        if k not in d:
            vals[col] = None
            continue
        v = d[k]
        if ty == "t" and isinstance(v, str):
            vals[col] = v
        elif ty == "b" and isinstance(v, bool):
            vals[col] = int(v)
        elif ty == "j" and isinstance(v, (list, dict)):
            vals[col] = db.dumps(v)
        elif ty == "n" and isinstance(v, (int, float)) and not isinstance(v, bool):
            vals[col] = v
        else:
            vals[col] = None
            extra[k] = v
    for k, v in d.items():
        if k not in known and k not in skip:
            extra[k] = v
    return vals, extra


def _unpack(row, spec: list) -> dict:
    d = {}
    for k, col, ty in spec:
        v = row[col]
        if v is None:
            continue
        d[k] = bool(v) if ty == "b" else db.loads(v) if ty == "j" else v
    d.update(db.loads(row["extra"], {}))
    return d


def exists() -> bool:
    with db.tx() as c:
        return c.execute("SELECT 1 FROM catalog_tables LIMIT 1").fetchone() is not None


def load() -> dict:
    with db.tx() as c:
        cols, filters = {}, {}
        for r in c.execute("SELECT * FROM catalog_columns ORDER BY table_id, position"):
            cols.setdefault(r["table_id"], []).append({"name": r["name"], **_unpack(r, COLUMN_SPEC)})
        for r in c.execute("SELECT * FROM catalog_filters ORDER BY table_id, position"):
            filters.setdefault(r["table_id"], []).append(_unpack(r, FILTER_SPEC))
        tables = {}
        for r in c.execute("SELECT * FROM catalog_tables ORDER BY name"):
            t = {"id": r["id"], "name": r["name"], **_unpack(r, TABLE_SPEC)}
            if r["connection_id"]:
                t["connection"] = r["connection_id"]
            t["columns"] = cols.get(r["id"], [])
            t["filters"] = filters.get(r["id"], [])
            tables[r["name"]] = t
        cat = {"tables": tables}
        for part, (tbl, spec) in PART_SPEC.items():
            cat[part] = [_unpack(r, spec) for r in c.execute(f"SELECT * FROM {tbl} ORDER BY position")]
    cat["dataops"] = dataops.snapshot()
    return cat


def table_id(name: str) -> str | None:
    with db.tx() as c:
        r = c.execute("SELECT id FROM catalog_tables WHERE name=?", (name,)).fetchone()
    return r["id"] if r else None


def save_table(t: dict):
    """Create or replace one table by name (its id is kept). Columns and filters are replaced as given."""
    t = {k: v for k, v in t.items() if k not in RETIRED_TABLE_KEYS}
    name = t["name"]
    t["columns"] = [{k: v for k, v in c.items() if k != "role" or v in ROLES} for c in t.get("columns") or []]      # an unknown role is dropped
    if t.get("default_time") not in {c["name"] for c in t["columns"] if c.get("role") == "time"}:
        t.pop("default_time", None)                                                                             # the default date column must be a column marked "time"
    vals, extra = _pack({k: v for k, v in t.items() if k not in ("name", "id", "connection", "columns", "filters")}, TABLE_SPEC)
    with db.tx() as c:
        conn_id = t.get("connection")
        if not (isinstance(conn_id, str) and c.execute("SELECT 1 FROM connections WHERE id=?", (conn_id,)).fetchone()):
            conn_id = None
        r = c.execute("SELECT id FROM catalog_tables WHERE name=?", (name,)).fetchone()
        tid = r["id"] if r else "tbl_" + uuid.uuid4().hex[:8]
        row = {**vals, "extra": db.dumps(extra) if extra else None, "connection_id": conn_id}
        if r:
            c.execute(f"UPDATE catalog_tables SET {', '.join(k + '=?' for k in row)} WHERE id=?", (*row.values(), tid))
        else:
            c.execute(f"INSERT INTO catalog_tables(id, name, {', '.join(row)}) VALUES(?,?,{','.join('?' * len(row))})", (tid, name, *row.values()))
        c.execute("DELETE FROM catalog_columns WHERE table_id=?", (tid,))
        c.execute("DELETE FROM catalog_filters WHERE table_id=?", (tid,))
        for i, col in enumerate(t.get("columns") or []):
            v, ex = _pack({k: x for k, x in col.items() if k != "name" and k not in RETIRED_COLUMN_KEYS}, COLUMN_SPEC)
            c.execute(f"INSERT INTO catalog_columns(table_id, position, name, {', '.join(v)}, extra) VALUES(?,?,?,{','.join('?' * len(v))},?)",
                      (tid, i, col["name"], *v.values(), db.dumps(ex) if ex else None))
        for i, f in enumerate(t.get("filters") or []):
            v, ex = _pack(f, FILTER_SPEC)
            c.execute(f"INSERT INTO catalog_filters(table_id, position, {', '.join(v)}, extra) VALUES(?,?,{','.join('?' * len(v))},?)",
                      (tid, i, *v.values(), db.dumps(ex) if ex else None))
        db.bump(c, "catalog_version")


def delete_table(name: str):
    with db.tx() as c:
        r = c.execute("SELECT id FROM catalog_tables WHERE name=?", (name,)).fetchone()
        if r:
            dataops.on_table_deleted(c, r["id"])
        c.execute("DELETE FROM catalog_tables WHERE name=?", (name,))   # columns and filters follow (ON DELETE CASCADE)
        db.bump(c, "catalog_version")


def save_part(part: str, data):
    """Replace one list (joins / measures / glossary)."""
    if part not in LIST_PARTS:
        raise KeyError(part)
    with db.tx() as c:
        tbl, spec = PART_SPEC[part]
        c.execute(f"DELETE FROM {tbl}")
        for i, item in enumerate(data or []):
            v, ex = _pack(item, spec)
            c.execute(f"INSERT INTO {tbl}(position, {', '.join(v)}, extra) VALUES(?,{','.join('?' * len(v))},?)", (i, *v.values(), db.dumps(ex) if ex else None))
        db.bump(c, "catalog_version")


def fingerprint() -> str:
    """Changes whenever the catalog changes (agents cache their compiled graph against it)."""
    return db.meta_get("catalog_version", "0")


def backup(label: str, obj) -> None:
    """Keep the previous version of something that is about to be replaced (e.g. a table published over an existing one)."""
    with db.tx() as c:
        c.execute("INSERT INTO catalog_history(label, data, created_at) VALUES(?,?,?)", (label, db.dumps(obj), time.time()))


# ───────────── agent config defaults ─────────────
def normalize_agent(cfg: dict) -> dict:
    cfg.setdefault("tables", [])
    d = cfg.setdefault("disabled", {})
    for k in DISABLE_KINDS:
        d.setdefault(k, [])
    e = cfg.setdefault("extras", {})
    for k in AGENT_LISTS:
        e.setdefault(k, [])
    e.pop("dimensions", None)
    for k, v in (("samples", []), ("evals", []), ("mcp_servers", []), ("suggestions", [])):
        cfg.setdefault(k, v)
    return cfg


# ───────────── effective configuration ─────────────
def effective(agent: dict, cat: dict | None = None) -> dict:
    cat = cat or load()
    agent = normalize_agent(copy.deepcopy(agent))
    sel = [n for n in agent["tables"] if n in cat["tables"]]
    S = set(sel)
    dis = {k: set(v) for k, v in agent["disabled"].items()}
    ex = agent["extras"]
    off = set(dis["dimensions"])
    tables, ops_tables, hidden = [], {}, []
    dops = cat.get("dataops") or {"tables": {}, "jobs": []}
    for n in sel:
        t = cat["tables"][n]
        cols, hid = [], []
        for c in t["columns"]:
            (hid if f"{n}.{c['name']}" in dis["columns"] else cols).append({**c, "role": ""} if f"{n}.{c['name']}" in off else c)
        hidden += [f"{n}.{c['name']}".lower() for c in hid]
        filters = [dict(f) for f in t["filters"] if not (f["id"] in dis["filters"] and f.get("type") != "mandatory")]   # a mandatory filter can never be disabled
        filters += [{"id": f.get("id", ""), "name": f["name"], "type": f.get("type", "semantic"), "sql": f["sql"], "aliases": f.get("aliases", []), "description": f.get("description", "")}
                    for f in ex["filters"] if f.get("table") == n]
        colnames = {c["name"] for c in cols}
        tables.append({"name": n, "fqn": t.get("fqn", n), "kind": t["kind"], "entity": t.get("entity", ""), "enabled": True, "pk": t.get("pk", ""),
                       "rows": t.get("rows", ""), "desc": t.get("desc", ""), "columns": cols, "filters": filters,
                       "grain": [g for g in t.get("grain") or [] if g in colnames], "built_from": [u for u in t.get("built_from") or [] if u in S and u != n],
                       "domains": list(t.get("domains") or []), "defining_sql": t.get("defining_sql", ""),
                       "default_time": t["default_time"] if t.get("default_time") in colnames and f"{n}.{t['default_time']}" not in off else ""})
        ops_tables[n] = dops["tables"].get(n) or dataops.empty_view(n)
    measures = [dict(m) for m in cat["measures"] if m["id"] not in dis["measures"] and set(m.get("tables", [])) <= S]
    for m in measures:
        if m.get("dimensions"):
            m["dimensions"] = [d for d in m["dimensions"] if d not in off]
        if m.get("time_dimension") in off:
            m["time_dimension"] = ""
    measures += [{"name": m["name"], "synonyms": m.get("synonyms", []), "formula": m.get("formula", ""), "tables": m.get("tables", []), "desc": m.get("desc", ""), "sql": m.get("sql", ""),
                 "dimensions": m.get("dimensions", []), "time_dimension": m.get("time_dimension", "")} for m in ex["measures"]]
    joins = [dict(j) for j in cat["joins"] if j["id"] not in dis["joins"] and j["from"] in S and j["to"] in S]
    joins += [{**j, "name": j.get("name") or f"{j['from']} → {j['to']}", "conf": 1.0} for j in ex["joins"] if j.get("from") in S and j.get("to") in S]
    glossary = [dict(g) for g in cat["glossary"] if g["id"] not in dis["glossary"] and S & set(g.get("tables", []))]
    glossary += [{"term": g["term"], "def": g.get("def", ""), "synonyms": g.get("synonyms", []), "tables": g.get("tables", [])} for g in ex["glossary"]]
    job_ids = {j["id"] for o in ops_tables.values() for j in o["jobs"]}
    jobs = [dict(j) for j in dops["jobs"] if j["id"] in job_ids]
    used_domains = {d for t in tables for d in t["domains"]}
    names = {m["name"] for m in measures}
    domains = [dict(d) for d in cat.get("domains", []) if d.get("id") in used_domains]
    knowledge = [dict(k) for k in cat.get("knowledge", []) if S & set(k.get("tables") or []) or job_ids & set(k.get("jobs") or []) or names & set(k.get("metrics") or [])]
    incidents = [dict(i) for i in cat.get("incidents", []) if S & set(i.get("tables") or []) or job_ids & set(i.get("jobs") or [])]
    out = {k: v for k, v in agent.items() if k not in ("tables", "disabled", "extras")}
    out.update(tables=tables, joins=joins, metrics={"measures": measures}, glossary=glossary, domains=domains, knowledge=knowledge, incidents=incidents,
               ops={"tables": ops_tables, "jobs": jobs},
               hidden_columns=hidden)
    return out


def effective_for(agent_id: str) -> dict:
    from app import store
    return effective(store.get_config(agent_id))


def catalog_config(cat: dict | None = None) -> dict:
    """A virtual agent that selects every catalog table (used for the global graph and counts)."""
    cat = cat or load()
    return effective({"id": "__catalog__", "name": "Catalog", "tables": list(cat["tables"]), "guard": {"injectFilters": True}}, cat)


# ───────────── migration: old per-agent copies → catalog references ─────────────
def to_agent_shape(old: dict, cat: dict) -> dict:
    sel = [t["name"] for t in old.get("tables", []) if isinstance(t, dict) and t.get("enabled") and t["name"] in cat["tables"]]
    extras = {k: [] for k in AGENT_LISTS}
    for t in old.get("tables", []):
        if not (isinstance(t, dict) and t.get("enabled")) or t["name"] not in cat["tables"]:
            continue
        have = {f["name"] for f in cat["tables"][t["name"]]["filters"]}
        for f in t.get("filters", []):
            if f["name"] not in have:
                extras["filters"].append({"id": rid("f"), "table": t["name"], "name": f["name"], "type": "semantic", "sql": f.get("sql", ""), "aliases": f.get("aliases", []), "description": f.get("description", "")})
    meas = {m["name"] for m in cat["measures"]}
    for m in old.get("metrics", {}).get("measures", []):
        if m["name"] not in meas:
            extras["measures"].append({"id": rid("m"), **{k: m.get(k) for k in ("name", "synonyms", "formula", "tables", "desc", "sql")}})
    terms = {g["term"] for g in cat["glossary"]}
    for g in old.get("glossary", []):
        if g["term"] not in terms:
            extras["glossary"].append({"id": rid("g"), "term": g["term"], "def": g.get("def", ""), "synonyms": g.get("synonyms", []), "tables": []})
    jk = {(j["from"], j["to"], j["predicate"]) for j in cat["joins"]}
    for j in old.get("joins", []):
        if (j["from"], j["to"], j["predicate"]) not in jk and j["from"] in sel and j["to"] in sel:
            extras["joins"].append({"id": rid("j"), **{k: j.get(k) for k in ("name", "predicate", "from", "to", "clause", "type", "card")}})
    new = {k: v for k, v in old.items() if k not in ("tables", "joins", "metrics", "glossary", "ops")}
    new.update(tables=sel, disabled={k: [] for k in DISABLE_KINDS}, extras=extras)
    return normalize_agent(new)


def unregister(name: str) -> dict:
    """Remove a table from the catalog and everything that cannot exist without it: joins touching it, measures that need it, and its link
    on glossary terms (a term tagged only to this table goes too). Returns what was removed."""
    cat = load()
    if name not in cat["tables"]:
        raise KeyError(name)
    joins = [j for j in cat["joins"] if name not in (j.get("from"), j.get("to"))]
    measures = [m for m in cat["measures"] if name not in (m.get("tables") or [])]
    gloss, dropped_terms = [], 0
    for g in cat["glossary"]:
        if name in (g.get("tables") or []):
            rest = [t for t in g["tables"] if t != name]
            if not rest:
                dropped_terms += 1
                continue
            g = {**g, "tables": rest}
        gloss.append(g)
    out = {"joins": len(cat["joins"]) - len(joins), "measures": len(cat["measures"]) - len(measures), "terms": dropped_terms}
    for part in ("knowledge", "incidents"):                                                           # an item about this table stays, without the link
        items = [{**x, "tables": [t for t in x.get("tables") or [] if t != name]} if name in (x.get("tables") or []) else x for x in cat[part]]
        if items != cat[part]:
            save_part(part, items)
    for other in cat["tables"].values():                                                              # lineage that pointed at it
        if name in (other.get("built_from") or []):
            save_table({**other, "built_from": [u for u in other["built_from"] if u != name]})
    save_part("joins", joins)
    save_part("measures", measures)
    save_part("glossary", gloss)
    delete_table(name)
    return out
