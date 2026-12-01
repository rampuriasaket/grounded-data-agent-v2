"""The tools the setup agents call. Probe tools look at the database (read-only, limited); plan tools change the draft. Every tool returns JSON text, and an
error is returned as {"error": ...} so the agent can read it and try again."""
import functools
import json

from langchain_core.tools import tool

from app.setup_agent.plan import Draft
from app.setup_agent.probe import BLOCKED, Probe, ProbeError

MAX_SYNONYMS = 20


def _j(x) -> str:
    return json.dumps(x, default=str, ensure_ascii=False)


def _safe(fn):
    """Turn a refusal into text the agent can read, instead of an exception that would stop the run."""
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        try:
            return _j(fn(*a, **kw))
        except ProbeError as e:
            return _j({"error": str(e)})
        except KeyError as e:
            return _j({"error": str(e.args[0]) if e.args else "Not found."})
        except (ValueError, TypeError) as e:
            return _j({"error": str(e)})
    return wrapper


def recompute_status(plan: dict):
    """A studied table is `ready`, or `needs_answer` while a question about it is open."""
    open_tables = {q.get("table") for q in plan["questions"] if q.get("answer") is None and q["id"] not in plan["dropped"]}
    for name, t in plan["tables"].items():
        if t["status"] != "studying":
            t["status"] = "needs_answer" if name in open_tables else "ready"


def apply_answer(draft: Draft, qid: str, index: int | None = None, text: str | None = None) -> dict:
    """The user's answer to a question. A personal-data question is applied here, in code: the first option means 'yes, personal data'."""
    def go(plan):
        q = next((x for x in plan["questions"] if x["id"] == qid), None)
        if not q:
            raise KeyError(f"No question with id '{qid}'.")
        if index is not None:
            if not 0 <= index < len(q["options"]):
                raise ValueError("That option does not exist.")
            q["answer"] = {"index": index, "text": q["options"][index]}
        elif text:
            q["answer"] = {"index": None, "text": str(text)[:1000]}
        else:
            raise ValueError("Give an option or some text.")
        if q.get("kind") == "pii" and q["answer"]["index"] is not None and q.get("table"):
            for c in plan["tables"][q["table"]]["columns"]:
                if c["name"].lower() in {x.lower() for x in q.get("columns") or []}:
                    c["pii"] = "yes" if q["answer"]["index"] == 0 else "no"
        recompute_status(plan)
        return q
    return draft.mutate(go, qid)


def make_tools(draft: Draft) -> dict:
    probe = Probe(draft)
    T = {}

    def add(fn):
        T[fn.__name__] = tool(_safe(fn))
        return fn

    # ───────── reading the plan and the database ─────────
    @add
    def get_plan() -> dict:
        """The current plan: agent, tables with their columns, joins, measures, filters, glossary, sample questions, open questions and what the user dropped. Read it before changing anything, because the user can edit it too."""
        return draft.compact()

    @add
    def list_tables() -> dict:
        """The tables in this plan (the only tables you may use), with their kind and row count when profiled. `sql_name` is how to write the table in SQL."""
        from app.connectors import qasset
        con = probe._open()
        try:
            eng = con.engine
        finally:
            con.close()
        return {"tables": [{"table": n, "sql_name": qasset(t["schema"], t["name"], eng), "status": t["status"], "rows": (t.get("profile") or {}).get("rows")} for n, t in draft.plan["tables"].items()]}

    @add
    def profile_table(table: str) -> dict:
        """Study one table: columns with types and comments, row count, null % and distinct counts, min and max, the most common values of low-cardinality columns, keys and foreign keys, a view's query, and which columns are unique. Columns that may hold personal data are marked WITHHELD and their values are not shown."""
        return probe.profile_table(table)

    @add
    def sample_rows(table: str, rows: int = 5, columns: list[str] | None = None) -> dict:
        """A few rows of a table (at most 20). Columns withheld as possible personal data are left out."""
        return probe.sample_rows(table, rows, columns)

    @add
    def distinct_values(table: str, column: str, limit: int = 20) -> dict:
        """The distinct values of one column with how often each occurs (at most 50), plus the total number of distinct values. Refused for withheld columns."""
        return probe.distinct_values(table, column, limit)

    @add
    def check_join(from_table: str, from_columns: list[str], to_table: str, to_columns: list[str]) -> dict:
        """Test a join by query: the share of rows that find a match, whether each side's key is unique, the cardinality, and a fan-out warning."""
        return probe.check_join(from_table, from_columns, to_table, to_columns)

    @add
    def run_check(sql: str, limit: int = 20) -> dict:
        """Run one read-only SELECT over the tables in this plan (at most 50 rows, 10 second limit). Use it to test a formula or an idea before you add it to the plan. Write table names as `sql_name` from list_tables."""
        return probe.run_check(sql, limit)

    @add
    def list_available_tables() -> dict:
        """Tables on the connection that are NOT in the plan yet (name, kind, row count, comment). Use it when the user asks to add tables."""
        con = probe._open()
        try:
            have = set(draft.plan["tables"])
            rows = [{"table": a["name"], "schema": a["schema"], "kind": a["kind"], "rows": a.get("rows"), "comment": a.get("comment")} for a in con.assets() if a["name"] not in have]
        finally:
            con.close()
        return {"available": rows[:200], "in_plan": len([t for t in have if t not in draft.plan["dropped"]]), "max": 10}

    @add
    def add_tables(tables: list[str]) -> dict:
        """Add tables from the connection to the plan (at most 10 tables in total, not counting dropped ones). They start as 'studying': afterwards start a table_analyst for each new table, then the joins planner for how they connect."""
        con = probe._open()
        try:
            found = {a["name"]: a for a in con.assets()}
        finally:
            con.close()
        missing = [t for t in tables if t not in found]
        if missing:
            raise ValueError(f"Not found on the connection: {', '.join(missing)}. Use list_available_tables.")
        names = draft.add_tables([{"schema": found[t]["schema"], "name": t} for t in tables])
        return {"ok": True, "added": names, "note": "Now start a table_analyst for each added table."}

    # ───────── changing the plan ─────────
    @add
    def set_table_field(table: str, field: str, value: str, evidence: str = "") -> dict:
        """Set a table's `description` (what a row is and what the table is for, 1 to 2 sentences, no numbers), `entity` (the business thing one row describes, such as Customer) or `kind` (the team's word: fact, dim, mart, raw, view...)."""
        if field not in ("description", "entity", "kind"):
            raise ValueError("field must be description, entity or kind.")
        t = draft.table(table)
        def go(plan):
            t[field] = str(value).strip()[:2000]
            t["source"] = "agent"
            if evidence:
                t["evidence"] = [*t["evidence"], str(evidence)[:300]][-8:]
        draft.mutate(go, "t:" + table)
        return {"ok": True, "table": table, field: t[field]}

    @add
    def set_grain(table: str, columns: list[str]) -> dict:
        """Say which columns make a row unique. It is checked by query and the result is stored with the plan."""
        r = probe.grain_check(table, columns)
        t = draft.table(table)
        def go(plan):
            t["grain"], t["grain_check"] = r["columns"], {"rows": r["rows"], "distinct": r["distinct"], "unique": r["unique"]}
        draft.mutate(go, "t:" + table)
        return {**r, "note": "unique" if r["unique"] else "NOT unique: these columns do not identify a row"}

    @add
    def set_column(table: str, column: str, description: str = "", important: bool | None = None) -> dict:
        """Describe a column (what it holds and when to use it; 1 sentence) and/or mark it important. Mark only the columns people will actually ask about."""
        c = draft.column(table, column)
        def go(plan):
            if description:
                c["desc"] = str(description).strip()[:1000]
            if important is not None:
                c["important"] = bool(important)
        draft.mutate(go, f"c:{table}.{c['name']}")
        return {"ok": True, "column": c["name"], "desc": c["desc"], "important": c["important"]}

    @add
    def add_synonym(table: str, column: str, synonym: str) -> dict:
        """Add a business word that means this column (for example 'revenue' for order_total)."""
        c = draft.column(table, column)
        s = str(synonym).strip()
        if not s:
            raise ValueError("The synonym is empty.")
        def go(plan):
            if s.lower() not in [x.lower() for x in c["synonyms"]] and len(c["synonyms"]) < MAX_SYNONYMS:
                c["synonyms"].append(s)
        draft.mutate(go, f"c:{table}.{c['name']}")
        return {"ok": True, "column": c["name"], "synonyms": c["synonyms"]}

    @add
    def add_value_synonym(table: str, column: str, value: str, synonym: str) -> dict:
        """Add a word that means one particular VALUE of a column (for example 'gadgets' for the value 'Electronics'). The value must exist in the column."""
        c = draft.column(table, column)
        if not probe.value_exists(table, column, value):
            raise ValueError(f"The value '{value}' does not occur in {table}.{c['name']}. Check distinct_values.")
        s = str(synonym).strip()
        def go(plan):
            lst = c["valueSyn"].setdefault(str(value), [])
            if s and s.lower() not in [x.lower() for x in lst]:
                lst.append(s)
        draft.mutate(go, f"c:{table}.{c['name']}")
        return {"ok": True, "column": c["name"], "value": value, "synonyms": c["valueSyn"][str(value)]}

    @add
    def add_join(from_table: str, from_columns: list[str], to_table: str, to_columns: list[str], name: str = "", note: str = "") -> dict:
        """Add a join to the plan. It is tested by query first and the measured match rate and cardinality are stored with it. Replaces an existing join between the same columns."""
        r = probe.check_join(from_table, from_columns, to_table, to_columns)
        rate = r["match_rate"] or 0
        conf = "high" if rate >= .98 else "medium" if rate >= .8 else "low"
        fc = [draft.column(from_table, c)["name"] for c in from_columns]
        tc = [draft.column(to_table, c)["name"] for c in to_columns]
        item = {"from": from_table, "to": to_table, "from_cols": fc, "to_cols": tc, "name": name or f"{from_table} to {to_table}", "note": str(note)[:300],
                "card": r["cardinality"], "check": r, "confidence": conf,
                "evidence": f"{round(rate * 100, 1)}% of {from_table} rows find a match in {to_table}; {r['cardinality']}" + (f"; {r['fan_out_warning']}" if r["fan_out_warning"] else "")}
        row = draft.upsert("joins", lambda x: (x["from"], x["to"], tuple(x["from_cols"]), tuple(x["to_cols"])), item)
        return {"ok": True, "id": row["id"], "confidence": conf, "evidence": item["evidence"]}

    @add
    def add_measure(name: str, description: str, sql: str, synonyms: list[str] | None = None, tables: list[str] | None = None) -> dict:
        """Add a governed measure (a number and how to compute it). The SQL is run first; if it fails nothing is added and you get the error. Use sql_name from list_tables."""
        r = probe.run_check(sql, 5)
        item = {"name": str(name).strip(), "desc": str(description).strip()[:500], "sql": r["sql"], "synonyms": [str(x) for x in (synonyms or [])][:MAX_SYNONYMS],
                "tables": [t for t in (tables or []) if t in draft.plan["tables"]], "check": {"ok": True, "rows": r["rows"][:3], "columns": r["columns"], "ms": r["ms"]}}
        row = draft.upsert("measures", lambda x: x["name"].lower(), item)
        return {"ok": True, "id": row["id"], "result_preview": r["rows"][:3]}

    @add
    def add_filter(table: str, name: str, condition: str, kind: str = "semantic", aliases: list[str] | None = None, why: str = "") -> dict:
        """Add a filter on one table: a SQL condition (no WHERE). kind 'mandatory' is applied to every query (test or cancelled records, for example); 'semantic' is used when a business word asks for it (Cyber Week). It is tested by query first."""
        if kind not in ("mandatory", "semantic"):
            raise ValueError("kind must be mandatory or semantic.")
        r = probe.filter_check(table, condition)
        item = {"table": table, "name": str(name).strip(), "sql": str(condition).strip(), "kind": kind, "aliases": [str(x) for x in (aliases or [])][:MAX_SYNONYMS], "why": str(why)[:300],
                "check": r, "evidence": f"keeps {r['matched']} of {r['total']} rows ({r['pct']}%)"}
        row = draft.upsert("filters", lambda x: (x["table"], x["name"].lower()), item)
        return {"ok": True, "id": row["id"], "evidence": item["evidence"]}

    @add
    def add_glossary(term: str, definition: str, synonyms: list[str] | None = None, tables: list[str] | None = None) -> dict:
        """Add a business term and its definition, tied to the tables it is about."""
        item = {"term": str(term).strip(), "def": str(definition).strip()[:800], "synonyms": [str(x) for x in (synonyms or [])][:MAX_SYNONYMS], "tables": [t for t in (tables or []) if t in draft.plan["tables"]]}
        row = draft.upsert("glossary", lambda x: x["term"].lower(), item)
        return {"ok": True, "id": row["id"]}

    @add
    def add_sample(question: str, sql: str) -> dict:
        """Add a sample question with its SQL. The SQL is run first; if it fails nothing is added. These also become the evaluation questions."""
        r = probe.run_check(sql, 5)
        item = {"question": str(question).strip(), "sql": r["sql"], "check": {"ok": True, "rows": r["row_count"], "ms": r["ms"]}}
        row = draft.upsert("samples", lambda x: x["question"].lower(), item)
        return {"ok": True, "id": row["id"], "rows": r["row_count"]}

    @add
    def set_agent(name: str = "", purpose: str = "", instructions: str = "") -> dict:
        """Draft the agent itself: a short name, its purpose in a sentence or two, and instructions (how it should answer, which definitions are final)."""
        def go(plan):
            for k, v in (("name", name), ("purpose", purpose), ("instructions", instructions)):
                if v:
                    plan["agent"][k] = str(v).strip()[:4000]
        draft.mutate(go, "agent")
        return {"ok": True, "agent": draft.plan["agent"]}

    @add
    def ask_question(text: str, options: list[str], kind: str = "choice", table: str = "", columns: list[str] | None = None) -> dict:
        """Ask the user something you cannot decide from the data. Give 2 to 4 short options, the recommended one first. For kind 'pii' (personal data), name the table and columns; the first option must mean 'yes, treat as personal data'. The user's answer is applied for you and you will be told."""
        if kind not in ("choice", "pii"):
            raise ValueError("kind must be choice or pii.")
        opts = [str(o).strip() for o in options if str(o).strip()][:4]
        if len(opts) < 2:
            raise ValueError("Give at least two options.")
        if kind == "pii":
            draft.table(table)
            for c in columns or []:
                draft.column(table, c)
        item = {"text": str(text).strip()[:600], "options": opts, "kind": kind, "table": table, "columns": list(columns or []), "answer": None}
        row = draft.upsert("questions", lambda x: x["text"].lower(), item)
        def st(plan):
            recompute_status(plan)
        draft.mutate(st, row["id"])
        return {"ok": True, "id": row["id"], "note": "The user will answer on screen. Carry on with what you can do without the answer."}

    @add
    def finish_table(table: str, summary: str = "") -> dict:
        """Call once when you have finished studying a table: it marks the table ready (or needs_answer while a question about it is open)."""
        t = draft.table(table)
        def go(plan):
            t["status"] = "ready"
            if summary:
                t["evidence"] = [*t["evidence"], str(summary)[:300]][-8:]
            recompute_status(plan)
        draft.mutate(go, "t:" + table)
        return {"ok": True, "status": t["status"]}

    @add
    def drop_item(kind: str, item_id: str) -> dict:
        """Drop an item from the plan (kind: join, measure, filter, glossary, sample, question) or a table (kind 'table'). It stays visible, struck through, so the user can bring it back."""
        from app.setup_agent.plan import KINDS
        if kind == "table":
            def go(plan):
                if item_id not in plan["tables"]:
                    raise KeyError(f"No table '{item_id}'.")
                plan["dropped"] = sorted(set(plan["dropped"]) | {item_id})
            draft.mutate(go, "t:" + item_id)
        else:
            if kind not in KINDS:
                raise ValueError("Unknown kind.")
            draft.drop(KINDS[kind], item_id)
        return {"ok": True}

    return T
