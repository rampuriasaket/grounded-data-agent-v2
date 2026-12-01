"""Read-only probes of the chosen connection, for the setup agent.

The limits and the personal-data gate live HERE, in code, not in a prompt:
  * only tables that are in the plan can be touched, at most MAX rows come back, every query has a time limit and must be one read-only SELECT;
  * a column flagged as personal data (by its name, or by what a small sample of its values looks like) is `suspect` until the user answers, and a column the user
    confirmed is `yes`. Values of suspect or confirmed columns are never read, sampled, counted by value or used in a query: only counts of nulls and distinct values.
"""
import re
import time

import sqlglot
from sqlglot import exp

from app import connections, sqlguard
from app.connectors import ConnectorError, qasset, qident

MAX_SAMPLE, MAX_DISTINCT, MAX_ROWS, TIMEOUT_S, CELL_MAX, MAX_PROFILE_COLS, MAX_TOP_COLS, TOP_N = 20, 50, 50, 10, 200, 80, 12, 15
PII_NAME = re.compile(r"(^|_)(e?mail|phone|mobile|tel|ssn|social_security|passport|dob|birth(date|day)?|address|street|zip|postal|postcode|first_?name|last_?name|full_?name|"
                      r"customer_?name|person_?name|user_?name|surname|ip_?address|card_?number|credit_?card|iban|account_?number|salary|income|gender|race|religion)(_|$)", re.I)
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE = re.compile(r"^\+?[\d\s().-]{9,}$")
DATEISH = re.compile(r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}([ T].*)?$|^\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}$")


def looks_personal(v: str) -> bool:
    """An email address, or something shaped like a phone number (digits with separators). Dates and plain numbers are not."""
    v = v.strip()
    if EMAIL.match(v):
        return True
    if DATEISH.match(v) or not PHONE.match(v):
        return False
    return sum(ch.isdigit() for ch in v) >= 9 and any(ch in " ()+" for ch in v) or (v.count("-") >= 2 and sum(ch.isdigit() for ch in v) >= 9 and not v.startswith("-"))
BLOCKED = ("suspect", "yes")


class ProbeError(Exception):
    """A readable reason a probe was refused or failed. The tools hand it to the agent as text."""


def _cell(v):
    if isinstance(v, (bytes, bytearray)):
        return f"<{len(v)} bytes>"
    if isinstance(v, str) and len(v) > CELL_MAX:
        return v[:CELL_MAX] + "…"
    return v if v is None or isinstance(v, (int, float, bool, str)) else str(v)


class Probe:
    def __init__(self, draft):
        self.draft = draft

    # ───────── plumbing ─────────
    def _open(self):
        try:
            return connections.open_connection(self.draft.plan["connection_id"])
        except ConnectorError as e:
            raise ProbeError(f"Could not open the connection: {e}") from e

    def _t(self, name: str) -> tuple[str, str]:
        try:
            t = self.draft.table(name)
        except KeyError as e:
            raise ProbeError(str(e.args[0])) from e
        return t["schema"], t["name"]

    def _ref(self, con, name: str) -> str:
        s, n = self._t(name)
        return qasset(s, n, con.engine)

    def blocked(self, table: str) -> set[str]:
        return {c["name"].lower() for c in self.draft.table(table)["columns"] if c.get("pii") in BLOCKED}

    def _ensure_columns(self, table: str):
        """The column list of a table, fetched when profile_table has not run yet (agents often call several probes at the same time)."""
        if self.draft.table(table)["columns"]:
            return
        schema, n = self._t(table)
        con = self._open()
        try:
            self._merge_columns(table, con.columns(schema, n))
        finally:
            con.close()

    def _check_cols(self, table: str, cols: list[str], what: str = "use"):
        self._ensure_columns(table)
        have = {c["name"].lower(): c for c in self.draft.table(table)["columns"]}
        for c in cols:
            if str(c).lower() not in have:
                raise ProbeError(f"'{table}' has no column '{c}'.")
            if str(c).lower() in self.blocked(table):
                raise ProbeError(f"Column {table}.{c} is withheld: it may hold personal data and the user has not cleared it. Ask the user, then try again.")

    def _q(self, con, sql: str, limit: int = 1):
        t0 = time.time()
        try:
            r = con.query(sql, limit=limit, timeout_s=TIMEOUT_S)
        except ConnectorError as e:
            raise ProbeError(f"The query failed: {e}") from e
        r["ms"] = round((time.time() - t0) * 1000)
        return r

    def _dialect(self, con) -> str:
        return "postgres" if con.engine == "postgres" else "sqlite"

    # ───────── profile ─────────
    def profile_table(self, name: str) -> dict:
        schema, n = self._t(name)
        con = self._open()
        try:
            asset = next((a for a in con.assets(schema) if a["name"] == n), None)
            if not asset:
                raise ProbeError(f"'{name}' was not found on the connection.")
            cols, keys = con.columns(schema, n), con.keys(schema, n)
            ref = qasset(schema, n, con.engine)
            self._merge_columns(name, cols)
            blocked = {c["name"].lower() for c in self.draft.table(name)["columns"] if c.get("pii") in BLOCKED}
            use = cols[:MAX_PROFILE_COLS]
            rows, stats = self._stats(con, ref, use, blocked)
            top = self._top_values(con, ref, use, stats, blocked, set(keys["pk"]))
            self._detect_pii(con, ref, name, use, stats, blocked)
            blocked = self.blocked(name)
            for c in blocked:
                stats.get(c, {}).pop("min", None); stats.get(c, {}).pop("max", None); top.pop(c, None)
            nn = rows or 0
            uniq = [c["name"] for c in use if rows and stats.get(c["name"], {}).get("distinct") == rows and stats.get(c["name"], {}).get("null_pct") == 0]
            pk_unique = None
            if keys["pk"]:
                pk_unique = self.grain_check(name, keys["pk"]).get("unique") if not set(c.lower() for c in keys["pk"]) & blocked else None
            prof = {"rows": rows, "kind": asset["kind"], "comment": asset.get("comment"), "definition": asset.get("definition"), "pk": keys["pk"], "fks": keys["fks"],
                    "uniques": keys.get("uniques", []), "stats": stats, "top": top, "unique_columns": uniq, "pk_unique": pk_unique, "columns_total": len(cols)}
            ev = f"profiled {len(cols)} columns · {rows if rows is not None else '?'} rows" + (f" · primary key {', '.join(keys['pk'])}{' unique' if pk_unique else ''}" if keys["pk"] else "")
            def go(plan):
                t = plan["tables"][name]
                t["profile"] = prof
                if asset.get("comment") and not t["description"]:
                    t["description"] = asset["comment"]
                t["evidence"] = [e for e in t["evidence"] if not e.startswith("profiled")] + [ev]
            self.draft.mutate(go, "t:" + name)
            return self._summary(name, prof)
        finally:
            con.close()

    def _merge_columns(self, name: str, cols: list[dict]):
        def go(plan):
            have = {c["name"].lower(): c for c in plan["tables"][name]["columns"]}
            out = []
            for c in cols:
                old = have.get(c["name"].lower())
                if old:
                    old.update(type=c["type"], nullable=c["nullable"], pk=c["pk"])
                    out.append(old)
                    continue
                out.append({"name": c["name"], "type": c["type"], "nullable": c["nullable"], "pk": c["pk"], "desc": c.get("comment") or "", "synonyms": [], "valueSyn": {},
                            "pii": "suspect" if PII_NAME.search(c["name"]) else None, "important": False, "source": "agent"})
            plan["tables"][name]["columns"] = out
        self.draft.mutate(go)

    def _stats(self, con, ref: str, cols: list[dict], blocked: set[str]):
        sel = ["COUNT(*) AS n"]
        for i, c in enumerate(cols):
            q = qident(c["name"])
            sel += [f"COUNT({q}) AS nn{i}", f"COUNT(DISTINCT {q}) AS d{i}"]
            if c["name"].lower() not in blocked:
                sel += [f"MIN({q}) AS lo{i}", f"MAX({q}) AS hi{i}"]
        try:
            r = self._q(con, f"SELECT {', '.join(sel)} FROM {ref}")
        except ProbeError:                                    # some column types cannot be summed up (json, blobs): counts only
            sel = ["COUNT(*) AS n"] + [x for i, c in enumerate(cols) for x in (f"COUNT({qident(c['name'])}) AS nn{i}", f"COUNT(DISTINCT {qident(c['name'])}) AS d{i}")]
            r = self._q(con, f"SELECT {', '.join(sel)} FROM {ref}")
        row = dict(zip(r["columns"], r["rows"][0])) if r["rows"] else {}
        n = row.get("n")
        stats = {}
        for i, c in enumerate(cols):
            nn = row.get(f"nn{i}") or 0
            s = {"non_null": nn, "null_pct": round(100 * (1 - nn / n), 1) if n else 0, "distinct": row.get(f"d{i}")}
            if f"lo{i}" in row and c["name"].lower() not in blocked:
                s["min"], s["max"] = _cell(row[f"lo{i}"]), _cell(row[f"hi{i}"])
            stats[c["name"]] = s
        return n, stats

    def _top_values(self, con, ref, cols, stats, blocked, pk):
        out, used = {}, 0
        for c in cols:
            d = stats.get(c["name"], {}).get("distinct")
            if used >= MAX_TOP_COLS or c["name"].lower() in blocked or c["name"] in pk or not d or d > TOP_N:
                continue
            q = qident(c["name"])
            try:
                r = self._q(con, f"SELECT {q}, COUNT(*) FROM {ref} GROUP BY {q} ORDER BY 2 DESC LIMIT {TOP_N}", TOP_N)
            except ProbeError:
                continue
            out[c["name"]] = [[_cell(v), cnt] for v, cnt in r["rows"]]
            used += 1
        return out

    def _detect_pii(self, con, ref, name, cols, stats, blocked):
        """Look at a few values of long text columns, only to decide whether to ask about them. Columns already suspect are never read."""
        checked = 0
        for c in cols:
            if checked >= 10 or c["name"].lower() in blocked or PII_NAME.search(c["name"]):
                continue
            t = (c["type"] or "").lower()
            if not (("char" in t or "text" in t or t == "") and (stats.get(c["name"], {}).get("distinct") or 0) > 20):
                continue
            q = qident(c["name"])
            try:
                vals = [r[0] for r in self._q(con, f"SELECT {q} FROM {ref} WHERE {q} IS NOT NULL LIMIT 20", 20)["rows"] if isinstance(r[0], str)]
            except ProbeError:
                continue
            checked += 1
            if vals and sum(1 for v in vals if looks_personal(v)) / len(vals) >= .5:
                def go(plan, cn=c["name"]):
                    for col in plan["tables"][name]["columns"]:
                        if col["name"] == cn and col.get("pii") is None:
                            col["pii"] = "suspect"
                self.draft.mutate(go, "t:" + name)

    def _summary(self, name: str, prof: dict) -> dict:
        cols = {c["name"]: c for c in self.draft.table(name)["columns"]}
        out = []
        for cn, s in prof["stats"].items():
            c = cols.get(cn, {})
            item = {"name": cn, "type": c.get("type"), "null_pct": s["null_pct"], "distinct": s["distinct"]}
            if c.get("desc"):
                item["comment"] = c["desc"]
            if c.get("pii") in BLOCKED:
                item["pii"] = "WITHHELD: may be personal data; values are not readable until the user answers"
            else:
                if "min" in s:
                    item["min"], item["max"] = s["min"], s["max"]
                if cn in prof["top"]:
                    item["values"] = prof["top"][cn]
            out.append(item)
        return {"table": name, "rows": prof["rows"], "kind": prof["kind"], "comment": prof["comment"], "view_definition": prof["definition"], "primary_key": prof["pk"], "pk_unique": prof["pk_unique"],
                "unique_columns": prof["unique_columns"], "foreign_keys": prof["fks"], "columns": out, "columns_not_profiled": max(0, prof["columns_total"] - MAX_PROFILE_COLS)}

    # ───────── looking at values ─────────
    def sample_rows(self, name: str, n: int = 5, columns: list[str] | None = None) -> dict:
        n = max(1, min(int(n or 5), MAX_SAMPLE))
        self._ensure_columns(name)
        allc = [c["name"] for c in self.draft.table(name)["columns"]]
        blocked = self.blocked(name)
        want = [c for c in (columns or allc) if c.lower() in {x.lower() for x in allc}]
        ok = [c for c in want if c.lower() not in blocked]
        if not ok:
            raise ProbeError("Every requested column is withheld as possible personal data.")
        con = self._open()
        try:
            r = self._q(con, f"SELECT {', '.join(qident(c) for c in ok)} FROM {self._ref(con, name)} LIMIT {n}", n)
        finally:
            con.close()
        return {"table": name, "columns": r["columns"], "rows": [[_cell(v) for v in row] for row in r["rows"]], "withheld": [c for c in want if c.lower() in blocked]}

    def distinct_values(self, name: str, column: str, limit: int = 20) -> dict:
        limit = max(1, min(int(limit or 20), MAX_DISTINCT))
        self._check_cols(name, [column])
        col = self.draft.column(name, column)["name"]
        con = self._open()
        try:
            q, ref = qident(col), self._ref(con, name)
            r = self._q(con, f"SELECT {q}, COUNT(*) FROM {ref} GROUP BY {q} ORDER BY 2 DESC LIMIT {limit}", limit)
            total = self._q(con, f"SELECT COUNT(DISTINCT {q}) FROM {ref}")["rows"][0][0]
        finally:
            con.close()
        return {"table": name, "column": col, "total_distinct": total, "values": [[_cell(v), n] for v, n in r["rows"]], "shown": len(r["rows"])}

    # ───────── checking things ─────────
    def grain_check(self, name: str, cols: list[str]) -> dict:
        self._check_cols(name, cols)
        names = [self.draft.column(name, c)["name"] for c in cols]
        con = self._open()
        try:
            ref = self._ref(con, name)
            rows = self._q(con, f"SELECT COUNT(*) FROM {ref}")["rows"][0][0]
            dist = self._q(con, f"SELECT COUNT(*) FROM (SELECT DISTINCT {', '.join(qident(c) for c in names)} FROM {ref}) x")["rows"][0][0]
        finally:
            con.close()
        return {"table": name, "columns": names, "rows": rows, "distinct": dist, "unique": rows == dist and rows > 0}

    def check_join(self, from_table: str, from_cols: list[str], to_table: str, to_cols: list[str]) -> dict:
        if not from_cols or len(from_cols) != len(to_cols):
            raise ProbeError("Give the same number of columns on both sides.")
        self._check_cols(from_table, from_cols)
        self._check_cols(to_table, to_cols)
        fc = [self.draft.column(from_table, c)["name"] for c in from_cols]
        tc = [self.draft.column(to_table, c)["name"] for c in to_cols]
        con = self._open()
        try:
            a, b = self._ref(con, from_table), self._ref(con, to_table)
            nn = " AND ".join(f"a.{qident(c)} IS NOT NULL" for c in fc)
            on = " AND ".join(f"b.{qident(t)} = a.{qident(f)}" for f, t in zip(fc, tc))
            total = self._q(con, f"SELECT COUNT(*) FROM {a} AS a WHERE {nn}")["rows"][0][0]
            matched = self._q(con, f"SELECT COUNT(*) FROM {a} AS a WHERE {nn} AND EXISTS (SELECT 1 FROM {b} AS b WHERE {on})")["rows"][0][0]
            def uniq(ref, cols):
                nn2 = " AND ".join(f"{qident(c)} IS NOT NULL" for c in cols)
                n = self._q(con, f"SELECT COUNT(*) FROM {ref} WHERE {nn2}")["rows"][0][0]
                d = self._q(con, f"SELECT COUNT(*) FROM (SELECT DISTINCT {', '.join(qident(c) for c in cols)} FROM {ref} WHERE {nn2}) x")["rows"][0][0]
                return n == d
            fu, tu = uniq(a, fc), uniq(b, tc)
        finally:
            con.close()
        card = ("one-to-one" if fu else "many-to-one") if tu else ("one-to-many" if fu else "many-to-many")
        return {"from": f"{from_table}({', '.join(fc)})", "to": f"{to_table}({', '.join(tc)})", "rows_with_key": total, "rows_matched": matched,
                "match_rate": round(matched / total, 4) if total else None, "cardinality": card,
                "fan_out_warning": None if tu else f"{to_table} has several rows per key, so joining multiplies rows of {from_table}. Aggregate {to_table} first."}

    def run_check(self, sql: str, limit: int = 20) -> dict:
        """One read-only SELECT over the plan's tables. Refused if it reads a table outside the plan or a column withheld as personal data."""
        con = self._open()
        try:
            dialect = self._dialect(con)
            try:
                s = sqlguard.readonly(sql, dialect)
                tree = sqlglot.parse_one(s, read=dialect)
            except ValueError as e:
                raise ProbeError(str(e)) from e
            ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
            tables = {t.name for t in tree.find_all(exp.Table) if t.name and t.name.lower() not in ctes}
            plan_tables = {n.lower(): n for n in self.draft.plan["tables"]}
            for t in tables:
                if t.lower() not in plan_tables:
                    raise ProbeError(f"'{t}' is not one of the tables in this plan: {', '.join(self.draft.plan['tables'])}.")
            blocked = set().union(*[self.blocked(plan_tables[t.lower()]) for t in tables]) if tables else set()
            if blocked:
                for c in tree.find_all(exp.Column):
                    if c.name.lower() in blocked:
                        raise ProbeError(f"The query uses column '{c.name}', which is withheld as possible personal data until the user answers.")
                if any(not isinstance(st.parent, exp.Count) for st in tree.find_all(exp.Star)):
                    raise ProbeError("SELECT * would include columns withheld as possible personal data. Name the columns you need.")
            limit = max(1, min(int(limit or 20), MAX_ROWS))
            r = self._q(con, s, limit + 1)
        finally:
            con.close()
        rows = r["rows"][:limit]
        return {"columns": r["columns"], "rows": [[_cell(v) for v in row] for row in rows], "row_count": len(rows), "truncated": len(r["rows"]) > limit, "ms": r["ms"], "sql": s}

    def value_exists(self, table: str, column: str, value: str) -> bool:
        self._check_cols(table, [column])
        col = self.draft.column(table, column)["name"]
        con = self._open()
        try:
            lit = "'" + str(value).replace("'", "''") + "'"
            return bool(self._q(con, f"SELECT 1 FROM {self._ref(con, table)} WHERE {qident(col)} = {lit} LIMIT 1")["rows"])
        finally:
            con.close()

    def filter_check(self, table: str, condition: str) -> dict:
        """How many rows a filter condition keeps, through the same guard as any query."""
        con = self._open()
        try:
            ref = self._ref(con, table)
        finally:
            con.close()
        r = self.run_check(f"SELECT COUNT(*) AS matched, (SELECT COUNT(*) FROM {ref}) AS total FROM {ref} WHERE ({condition})")
        m, t = r["rows"][0]
        return {"matched": m, "total": t, "pct": round(100 * m / t, 1) if t else None, "ms": r["ms"]}
