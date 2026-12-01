"""SQL safety + enforcement, applied to every query before it touches the database.

* single read-only SELECT (CTEs / unions allowed)
* only tables enabled for the agent
* mandatory filters injected into the AST (WHERE, or ON for LEFT joins), idempotently
* row limit enforced
"""
import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

DIALECT = "sqlite"


@dataclass
class Prepared:
    ok: bool
    sql: str = ""
    error: str = ""
    tables: list = field(default_factory=list)
    injected: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def _key(e: exp.Expression) -> str:
    e = e.copy()
    for c in e.find_all(exp.Column):
        c.set("table", None)
    return re.sub(r"\s+", " ", e.sql(dialect=DIALECT).lower())


def _conjuncts(e):
    if e is None:
        return
    if isinstance(e, exp.And):
        yield from _conjuncts(e.left)
        yield from _conjuncts(e.right)
    elif isinstance(e, exp.Paren):
        yield from _conjuncts(e.this)
    else:
        yield e


def _and(a, b):
    return b if a is None else exp.And(this=exp.paren(a) if isinstance(a, exp.Or) else a, expression=exp.paren(b) if isinstance(b, exp.Or) else b)


_WRITES = (exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Alter, exp.Command, exp.Pragma, exp.Attach, exp.Merge)


def readonly(sql: str, dialect: str = DIALECT) -> str:
    """The statement, tidied, if it is ONE read-only query. Otherwise a ValueError with a plain reason. Used where people may type any query (catalog sample data);
    the connection itself is also read-only, so this is a clear message first, not the only protection."""
    s = (sql or "").strip().rstrip(";").strip()
    if not s:
        raise ValueError("Write a query first.")
    try:
        parsed = [p for p in sqlglot.parse(s, read=dialect) if p is not None]
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"The SQL could not be parsed: {str(e)[:300]}") from e
    if len(parsed) != 1:
        raise ValueError("Run one statement at a time.")
    tree = parsed[0]
    if not isinstance(tree, exp.Query) or tree.find(*_WRITES):
        raise ValueError("Only SELECT queries are allowed here. This view is read-only.")
    if tree.find(exp.Into):
        raise ValueError("SELECT ... INTO creates a table, so it is not allowed here. This view is read-only.")
    return s


def prepare(cfg: dict, sql: str, tables: dict | None = None) -> Prepared:
    """`cfg` supplies the agent's settings (guard, hidden columns). The tables, columns and mandatory filters come from `tables` (read from the context graph)
    when given, otherwise from the configuration."""
    guard = cfg.get("guard", {})
    enabled = tables if tables is not None else {t["name"]: t for t in cfg["tables"] if t.get("enabled")}
    sql = (sql or "").strip().rstrip(";").strip()
    if not sql:
        return Prepared(False, error="Empty SQL.")
    try:
        parsed = sqlglot.parse(sql, read=DIALECT)
    except Exception as e:  # noqa: BLE001
        return Prepared(False, error=f"SQL could not be parsed: {str(e)[:300]}")
    parsed = [p for p in parsed if p is not None]
    if len(parsed) != 1:
        return Prepared(False, error="Exactly one SQL statement is allowed.")
    tree = parsed[0]
    if not isinstance(tree, exp.Query):
        return Prepared(False, error="Only SELECT queries are allowed (read-only).")
    forbidden = (exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Alter, exp.Command, exp.Pragma, exp.Attach, exp.Merge)
    if tree.find(*forbidden):
        return Prepared(False, error="Only read-only SELECT queries are allowed.")

    ctes = {c.alias.lower() for c in tree.find_all(exp.CTE) if c.alias}
    real = [t for t in tree.find_all(exp.Table) if t.name and t.name.lower() not in ctes]
    names = []
    for t in real:
        n = t.name
        if n not in enabled:
            avail = ", ".join(sorted(enabled))
            return Prepared(False, error=f"Table '{n}' is not available to this agent. Available tables: {avail}.")
        if n not in names:
            names.append(n)

    hidden = set(cfg.get("hidden_columns", []))      # "table.column" the agent has disabled: never queryable
    if hidden:
        alias_map = {t.alias_or_name.lower(): t.name.lower() for t in real}
        in_query = list(dict.fromkeys(t.name.lower() for t in real))
        visible = {n.lower(): {c["name"].lower() for c in t["columns"]} for n, t in enabled.items()}
        for col in tree.find_all(exp.Column):
            nm = col.name.lower()
            if col.table:
                tb = alias_map.get(col.table.lower())
                bad = bool(tb) and f"{tb}.{nm}" in hidden
            else:
                cands = [t for t in in_query if nm in visible.get(t, set()) or f"{t}.{nm}" in hidden]
                bad = bool(cands) and all(f"{t}.{nm}" in hidden for t in cands)
            if bad:
                return Prepared(False, error=f"Column '{col.name}' is not available to this agent.")
        for star in tree.find_all(exp.Star):
            if isinstance(star.parent, (exp.Select, exp.Column)) and any(f"{t}." in h for t in in_query for h in hidden if h.startswith(f"{t}.")):
                return Prepared(False, error="SELECT * would expose columns that are not available to this agent. List the columns explicitly.")

    injected = []
    if guard.get("injectFilters", True):
        for tbl in list(real):
            flt = [f for f in enabled[tbl.name]["filters"] if f["type"] == "mandatory"]
            if not flt:
                continue
            alias = tbl.alias_or_name
            parent = tbl.parent
            in_join = isinstance(parent, exp.Join) and parent.this is tbl
            side = (parent.args.get("side") or "").upper() if in_join else ""
            sel = tbl.find_ancestor(exp.Select)
            if sel is None:
                continue
            for f in flt:
                try:
                    cond = sqlglot.parse_one(f["sql"], read=DIALECT)
                except Exception:  # noqa: BLE001
                    continue
                k = _key(cond)
                for col in cond.find_all(exp.Column):
                    if not col.table:
                        col.set("table", exp.to_identifier(alias))
                if in_join and side in ("LEFT",):
                    on = parent.args.get("on")
                    if k not in {_key(c) for c in _conjuncts(on)}:
                        parent.set("on", _and(on, cond))
                        injected.append(f"{tbl.name}: {f['name']}")
                else:
                    where = sel.args.get("where")
                    existing = {_key(c) for c in _conjuncts(where.this if where else None)}
                    # table-qualified duplicates only count when they reference this alias
                    if k not in existing:
                        sel.set("where", exp.Where(this=_and(where.this if where else None, cond)))
                        injected.append(f"{tbl.name}: {f['name']}")

    max_rows = int(guard.get("maxRows", 1000) or 1000)
    lim = tree.args.get("limit") if isinstance(tree, exp.Select) else None
    warnings = []
    if isinstance(tree, exp.Select):
        cur = None
        if lim is not None and isinstance(lim.expression, exp.Literal) and lim.expression.is_int:
            cur = int(lim.expression.name)
        if cur is None or cur > max_rows:
            tree = tree.limit(max_rows)
            if cur and cur > max_rows:
                warnings.append(f"LIMIT reduced to {max_rows}.")
    else:  # UNION / INTERSECT: wrap so the row cap applies to the whole result
        tree = exp.select("*").from_(tree.subquery("q")).limit(max_rows)
    final = tree.sql(dialect=DIALECT, pretty=True)
    return Prepared(True, sql=final, tables=names, injected=sorted(set(injected)), warnings=warnings)
