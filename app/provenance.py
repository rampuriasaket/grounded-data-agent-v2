"""Exact record of which Knowledge Graph / config items one answer touched ("Sources" under an answer).

Pure Python on tool results the run already produced: no model call, so it adds no latency worth measuring.

Each item is one row: the node id, its class, the file and field it lives in, which tools returned it, and whether it was
*used* (it is in the executed SQL, or it is a table the answer is about) or only *looked at* (a tool returned it).
"""
import json
import re

import sqlglot
from sqlglot import exp

from app import ontology
from app.ontology import CLS as C

DIALECT = "sqlite"
CLASS_ORDER = [C.TABLE, C.COLUMN, "Join", C.FILTER, C.METRIC, C.GLOSSARY_TERM, C.SAMPLE_QUERY, C.JOB, C.DATA_OPS]
MAX_LOOKED = 80


def _flat(sql: str) -> str:
    return re.sub(r"[\s()'\"`]+", "", (sql or "").lower())


class Sources:
    def __init__(self, agent_id: str, raw: dict, cfg: dict, kg):
        self.agent_id, self.raw, self.cfg, self.kg = agent_id, raw or {}, cfg, kg
        self.rows: dict[str, dict] = {}
        self.used: set[str] = set()
        self.health_ids: dict[str, set[str]] = {}      # table -> job / data-ops node ids from its health check
        self.joins: list[tuple[str, str, str]] = []    # (from table, to table, readable name)
        self.metrics_reported: list[str] = []          # METRICS: line of the SQL Architect's report

    # ───────────── where an item lives ─────────────
    def _where(self, nid: str, d: dict) -> tuple[str, str]:
        cls, p, ex = d["cls"], d["props"], (self.raw.get("extras") or {})
        has = lambda kind, key, val: any(x.get(key) == val for x in ex.get(kind, []))   # noqa: E731
        own = f"agent {self.agent_id}"
        if cls == C.TABLE:
            return f"catalog › table {d['label']}", "table"
        if cls == C.COLUMN:
            return f"catalog › table {p.get('table')}", "columns"
        if cls == C.FILTER:
            return (own, "extras.filters") if has("filters", "name", d["label"]) else (f"catalog › table {p.get('table')}", "filters")
        if cls == C.METRIC:
            return (own, "extras.measures") if has("measures", "name", d["label"]) else ("catalog › measures", "name")
        if cls == C.GLOSSARY_TERM:
            return (own, "extras.glossary") if has("glossary", "term", d["label"]) else ("catalog › glossary", "term")
        if cls == C.JOB:
            return "data ops › jobs", "job"
        if cls == C.DATA_OPS:
            return "data ops", "health"
        if cls == C.SAMPLE_QUERY:
            return own, "samples"
        return "", ""

    # ───────────── collecting ─────────────
    def look(self, nid: str, tool: str):
        d = self.kg.G.nodes.get(nid)
        if not d:
            return
        r = self.rows.get(nid)
        if not r:
            f, fld = self._where(nid, d)
            r = self.rows[nid] = {"id": nid, "cls": d["cls"], "label": d["label"], "file": f, "field": fld, "via": [], "used": False}
        if tool not in r["via"]:
            r["via"].append(tool)

    def look_join(self, a: str, b: str, name: str, tool: str):
        nid = f"join:{a}->{b}"
        ex = (self.raw.get("extras") or {}).get("joins", [])
        agent_only = any(j.get("name") == name or j.get("predicate") == name for j in ex)
        r = self.rows.setdefault(nid, {"id": nid, "cls": "Join", "label": f"{a} → {b} ({name})", "via": [], "used": False,
                                       "file": f"agent {self.agent_id}" if agent_only else "catalog › joins", "field": "extras.joins" if agent_only else "joins"})
        if tool not in r["via"]:
            r["via"].append(tool)
        if (a, b, name) not in self.joins:
            self.joins.append((a, b, name))

    def feed(self, tool: str, args: dict, content: str, art: dict | None):
        """Record what one tool call returned. Never raises: a parse problem just means fewer rows."""
        try:
            self._feed(tool, args or {}, content, art)
        except Exception:  # noqa: BLE001
            pass

    def _feed(self, tool: str, args: dict, content: str, art):
        try:
            data = json.loads(content) if content and content.lstrip()[:1] in "{[" else {}
        except Exception:  # noqa: BLE001
            data = {}
        if tool == "kg_search":
            for h in data.get("hits", []):
                self.look(h.get("id", ""), tool)
        elif tool == "resolve_term":
            for m in data.get("matches", []):
                self.look(m.get("id", ""), tool)
        elif tool == "get_metric":
            if data.get("metric"):
                self.look(f"m:{data['metric']}", tool)
            for t in data.get("required_tables", []):
                self.look(f"t:{t}", tool)
            for jp in data.get("join_paths", []):
                self._hops(jp, tool)
        elif tool == "get_table_schema":
            if data.get("table"):
                self.look(f"t:{data['table']}", tool)
        elif tool == "find_join_path":
            self._hops(data, tool)
        elif tool == "kg_neighbors":
            self.look((data.get("node") or {}).get("id", ""), tool)
        elif tool == "get_sample_queries":
            qs = {s.get("question") for s in data.get("samples", [])}
            for k, sm in enumerate(self.cfg.get("samples", [])):
                if sm.get("question") in qs:
                    self.look(f"sq:{k}", tool)
        elif tool == "get_table_ops":
            if data.get("table"):
                self.look(f"t:{data['table']}", tool)
        elif tool == "check_table_health" and art:
            for t, h in art.get("tables", {}).items():
                ids = {f"d:{t}"}
                self.look(f"t:{t}", tool)
                for jn in h.get("jobs", []):
                    for jid, node in self.kg.G.nodes(data=True):
                        if node["cls"] == C.JOB and node["label"] == jn["name"]:
                            ids.update({jid, "dj:" + jid.removeprefix("j:")})
                for nid in ids:
                    self.look(nid, tool)
                self.health_ids.setdefault(t, set()).update(i for i in ids if i in self.rows)
        elif tool == "run_database" and art and not art.get("error"):
            for t in art.get("tables", []):
                self.look(f"t:{t}", tool)
            for f in art.get("injected", []):
                tbl, _, name = str(f).partition(": ")
                self.look(f"f:{tbl}.{name}", tool)

    def _hops(self, jp: dict, tool: str):
        for h in (jp or {}).get("hops", []):
            self.look(f"t:{h['from']}", tool)
            self.look(f"t:{h['to']}", tool)
            self.look_join(h["from"], h["to"], h.get("predicate", ""), tool)

    def note_architect_report(self, text: str):
        m = re.search(r"METRICS:\s*(.+)", text or "")
        if m:
            self.metrics_reported = [x.strip() for x in m.group(1).split(",") if x.strip() and x.strip().lower() != "none"]

    # ───────────── used vs looked at ─────────────
    def _columns_in_sql(self, sql: str, tables: set[str]) -> set[tuple[str, str]]:
        """(table, column) pairs the executed SQL references, resolved through aliases."""
        out: set[tuple[str, str]] = set()
        try:
            tree = sqlglot.parse_one(sql, read=DIALECT)
        except Exception:  # noqa: BLE001
            return out
        alias = {t.alias_or_name.lower(): t.name for t in tree.find_all(exp.Table) if t.name in tables}
        cols = {t: {c["name"].lower() for c in self.kg.tables[t]["columns"]} for t in tables if t in self.kg.tables}
        for c in tree.find_all(exp.Column):
            name = c.name.lower()
            if c.table:
                t = alias.get(c.table.lower())
                if t and name in cols.get(t, ()):
                    out.add((t, name))
            else:
                owners = [t for t in tables if name in cols.get(t, ())]
                if len(owners) == 1:
                    out.add((owners[0], name))
        return out

    def finish(self, last_query: dict | None, touched: set[str]) -> list[dict]:
        """Never raises: sources are an add-on and must not be able to break an answer."""
        try:
            return self._finish(last_query, touched)
        except Exception:  # noqa: BLE001
            return []

    def _finish(self, last_query: dict | None, touched: set[str]) -> list[dict]:
        sql = (last_query or {}).get("final_sql") or ""
        tables = set((last_query or {}).get("tables") or touched)
        for t in tables:
            self.look(f"t:{t}", "answer")
            self.used.add(f"t:{t}")
            self.used.update(self.health_ids.get(t, ()))
        for f in (last_query or {}).get("injected", []):
            tbl, _, name = str(f).partition(": ")
            self.look(f"f:{tbl}.{name}", "run_database")
            self.used.add(f"f:{tbl}.{name}")
        used_cols = set()
        if sql:
            used_cols = self._columns_in_sql(sql, tables)
            for t, c in used_cols:
                real = next((x["name"] for x in self.kg.tables[t]["columns"] if x["name"].lower() == c), c)
                self.look(f"c:{t}.{real}", "run_database")
                self.used.add(f"c:{t}.{real}")
            flat = _flat(sql)
            for t in tables:                      # every filter of a used table whose condition appears in the executed SQL (written by the model or injected)
                for f in self.kg.tables.get(t, {}).get("filters", []):
                    try:
                        cond = _flat(sqlglot.parse_one(f["sql"], read=DIALECT).sql(dialect=DIALECT))
                    except Exception:  # noqa: BLE001
                        cond = _flat(f["sql"])
                    if cond and cond in flat:
                        self.look(f"f:{t}.{f['name']}", "run_database")
                        self.used.add(f"f:{t}.{f['name']}")
        for m in self.metrics_reported:
            self.look(f"m:{m}", "sql_architect")
            self.used.add(f"m:{m}")
        for a, b, _ in self.joins:
            if a in tables and b in tables:
                self.used.add(f"join:{a}->{b}")
        for nid, r in self.rows.items():
            r["used"] = nid in self.used
        rank = lambda r: (not r["used"], CLASS_ORDER.index(r["cls"]) if r["cls"] in CLASS_ORDER else 99, r["label"])   # noqa: E731
        rows = sorted(self.rows.values(), key=rank)
        used = [r for r in rows if r["used"]]
        looked = [r for r in rows if not r["used"]]
        names = ontology.class_names(self.kg.onto)
        out = used + looked[:MAX_LOOKED]
        for r in out:
            r["cls_name"] = names.get(r["cls"], r["cls"])        # what people read; "cls" stays the permanent ID
        return out
