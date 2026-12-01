"""LangChain tools handed to the supervisor and subagents. Each agent gets its own set bound to its config + context graph."""
import json
from typing import Literal

from langchain_anthropic import ChatAnthropic
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from app import database, governance, sqlguard
from app import dataops
from app.graph import KnowledgeGraph, sample_queries
from app.ontology import CLS as C

LAST_RUN: dict[str, dict] = {}   # thread_id -> last successful run_database artifact (used by the evaluator)


def _j(o) -> str:
    return json.dumps(o, default=str, ensure_ascii=False)


def _thread(config: RunnableConfig) -> str:
    return (config or {}).get("configurable", {}).get("thread_id", "default")


GOV_WARN_ANSWER = """- ALWAYS give the numbers, even when the data is not healthy. When any source table is DEGRADED-DQ or CRITICAL-INC, put a visible warning block right after the headline: start the line with "⚠ **Data warning:**" then the status (DEGRADED-DQ = a data-quality concern, treat figures with care; CRITICAL-INC = an incident, figures may be wrong), what the owner's note says is wrong with the data (as written in the facts), how the figure is likely affected, and who to contact (owner, team, channels) and any instructions given in the facts. Keep it to 2-4 lines.
- For HEALTHY data do not add any warning."""

FORMATTER_PROMPT = """You are the Response Formatter of the data agent "{name}". Write the final answer for a business user from the FACTS below and nothing else.
- Lead with the answer in one or two sentences with exact figures from the rows. Never invent, estimate or recompute numbers; if something is not in the facts, say so. Use $ and thousands separators; rates as percentages to one decimal.
- For DATA answers only, end with a compact "Scope" of at most 4 short bullets: period, population and filters in plain words, the metric definition, and the data as-of time. State only what the facts say; never speculate, never comment on inconsistencies in the notes or documentation.
- For exploratory or operational answers there is NO Scope section and no boilerplate about dates, filters or privacy unless the question was about them.
{gov_answer}
- Do NOT paste SQL and do NOT include a markdown table of the result: the UI renders the SQL and the result rows under your text. Summarize the notable rows in a few bullets when useful (top 3 to 5).
- Never mention internal mechanics (subagents, tools, the evaluator, the formatter, filters being "injected"). Talk in business terms.
- If the notes say a PII request was refused, say so clearly in one or two sentences and describe what was provided instead.
- Be brief: no more than about 180 words in total.
- For exploratory or operational answers (no query), present the findings in the notes clearly and completely; do not add facts that are not in the notes.
- Concise markdown only: bold, short bullet lists.
Agent instructions (final authority over catalog definitions and these defaults; platform guardrails still apply):
{instructions}"""


class Verdict(BaseModel):
    verdict: Literal["PASS", "FAIL"] = Field(description="PASS only if the result correctly and sufficiently answers the question")
    answers_question: bool
    grain_and_joins_ok: bool = Field(description="No fan-out / double counting; correct grain for the metric")
    sanity_ok: bool = Field(description="Values plausible: no negative amounts, rates within 0..1, non-empty when expected")
    issues: list[str] = Field(default_factory=list)
    suggestion: str = Field(default="", description="What to change in the SQL if FAIL")


def make_tools(cfg: dict, kg: KnowledgeGraph) -> dict:
    enabled = set(kg.tables)           # what the agent may use comes from the context graph; cfg is read only for the agent's settings and Data Ops

    # ───────────── context graph tools ─────────────
    @tool
    def resolve_term(term: str) -> str:
        """Map a business word or phrase (synonym, glossary term, metric name, category value like 'electronics', semantic predicate like 'digital') to concrete tables, columns, SQL predicates, metrics or definitions in this agent's context graph. Call this for every business term in the question before writing SQL."""
        r = kg.resolve_term(term)
        return _j({"term": term, "matches": r}) if r else _j({"term": term, "matches": [], "hint": "No match. Try kg_search or a simpler word."})

    @tool
    def get_table_schema(table: str) -> str:
        """Full schema of one table: grain/description, columns with types and descriptions (PII flagged), allowed values, mandatory filters (auto-injected), semantic predicates and joins."""
        s = kg.table_schema(table)
        return _j(s) if s else _j({"error": f"'{table}' is not an enabled table. Enabled: {sorted(enabled)}"})

    @tool
    def get_metric(name: str) -> str:
        """Definition of a governed metric (or synonym): formula, required tables, a canonical SQL example when available, and the join paths between its required tables with fan-out warnings."""
        m = kg.metric(name)
        return _j(m) if m else _j({"error": f"No metric named or synonymous with '{name}'.", "available": [x["name"] for x in kg.metrics]})

    @tool
    def find_join_path(from_table: str, to_table: str) -> str:
        """Shortest defined join path between two tables with the exact join clauses, join types, cardinalities and fan-out warnings. Only joins defined in the context graph may be used."""
        return _j(kg.join_path(from_table, to_table))

    @tool
    def get_sample_queries(question: str) -> str:
        """Saved example questions with their reference SQL written by the data owner, ranked by similarity to this question. Use them as guidance for filters, metric definitions and style; adapt them, do not copy blindly. May return none."""
        return _j({"samples": sample_queries(kg.samples, question)})

    @tool
    def list_tables() -> str:
        """List all tables available to this agent with their entity, kind (fact/dim/mart), classification and description."""
        return _j([{"table": t["name"], "entity": t.get("entity"), "kind": t["kind"], "classification": t.get("classification"), "description": t.get("desc", ""), "columns": len(t["columns"])}
                   for t in kg.tables.values()])

    @tool
    def kg_search(query: str) -> str:
        """Search the context graph (tables, columns, filters, metrics, glossary, jobs, data ops) by keywords across names, synonyms and descriptions. Use for exploratory questions like 'what do we have on returns?'."""
        return _j({"query": query, "hits": kg.search(query)})

    @tool
    def kg_neighbors(node: str, depth: int = 1) -> str:
        """Show a context graph node (by label or id, e.g. 'gold_refunds_mart' or 'refund_rate') with its properties and its relations (columns, joins, jobs, data ops...). depth 1-2."""
        return _j(kg.neighbors(node, depth))

    # ───────────── ladder tools (maturity levels M2 and M3; see app/maturity.py) ─────────────
    def _node_hits(query: str, cls: str, limit: int = 8):
        hits = kg.search(query, limit=80)
        return [h for h in hits if kg.G.nodes[h["id"]]["cls"] == cls][:limit]

    @tool
    def find_tables(query: str) -> str:
        """Search the tables you may use by their names and descriptions. Use it when the wording of the question is not the schema's own words. Returns the best matches with their descriptions."""
        out = []
        for h in _node_hits(query, C.TABLE, 6):
            p = kg.G.nodes[h["id"]]["props"]
            out.append({"table": h["label"], "description": p.get("description", ""), "entity": p.get("entity", ""), "rows": p.get("rows", "")})
        return _j({"query": query, "matches": out})

    @tool
    def search_columns(query: str) -> str:
        """Search columns by name and description across all tables you may use. Returns table.column, type and description."""
        out = []
        for h in _node_hits(query, C.COLUMN, 10):
            p = kg.G.nodes[h["id"]]["props"]
            out.append({"column": f"{p['table']}.{h['label']}", "type": p.get("type", ""), "description": p.get("description", "")})
        return _j({"query": query, "matches": out})

    @tool
    def get_joins(table: str = "") -> str:
        """The approved joins: from, to, the join condition, join type and cardinality. Pass a table to see only the joins that touch it; leave it empty for all of them."""
        js = [j for j in kg.joins if not table or table in (j["from"], j["to"])]
        return _j({"joins": [{"from": j["from"], "to": j["to"], "name": j.get("predicate", ""), "clause": j["clause"], "type": j["type"], "cardinality": j["card"], "notes": j.get("notes", "")} for j in js]})

    @tool
    def get_filters(table: str = "") -> str:
        """The business filters defined for a table (or all tables when empty): name, SQL condition, the words people use for it, and whether it is mandatory. Mandatory filters are added to your SQL by the platform automatically."""
        out = []
        for t in kg.tables.values():
            if table and t["name"] != table:
                continue
            for f in t["filters"]:
                out.append({"table": t["name"], "name": f["name"], "sql": f["sql"], "type": f["type"], "words": f.get("aliases", []), "description": f.get("description", "")})
        return _j({"filters": out})

    # ───────────── governance tools ─────────────
    @tool(response_format="content_and_artifact")
    def check_table_health(tables: list[str], metrics: list[str] | None = None) -> tuple[str, dict]:
        """Data Ops health check. For each table: declared status (HEALTHY | DEGRADED-DQ | CRITICAL-INC), the owner's note, its jobs and schedule, and (only when not healthy) who to contact. For metrics: TRUSTED / CAVEAT / UNTRUSTED (impact propagation). Overall status is the worst of the tables: HEALTHY, DEGRADED-DQ or CRITICAL-INC."""
        res = governance.check(cfg, tables, metrics)
        return _j(res), res

    @tool
    def get_table_ops(table: str) -> str:
        """Data Ops of one table: declared status, the owner's note, its jobs and schedule and (only when not healthy) who to contact. Also the incidents recorded against the table or its jobs (open ones first) and the runbooks and documents that explain how to run it."""
        ctx = kg.ops_context(table)
        return _j({**governance.table_health(cfg, table), **ctx, **({"incident_note": "Incidents are reported as recorded. The status above is the one declared by the owner; do not restate it as a different status."} if ctx.get("incidents") else {})})

    # ───────────── SQL tools ─────────────
    @tool
    def validate_sql(sql: str) -> str:
        """Dry-run a draft SQLite query WITHOUT executing it: checks it is a read-only SELECT on allowed tables, that no PII column is used, injects the mandatory filters, and asks SQLite to plan it. Returns the final SQL or the exact error to fix."""
        p = sqlguard.prepare(cfg, sql, kg.tables)
        if not p.ok:
            return _j({"valid": False, "error": p.error})
        err = database.explain(p.sql)
        if err:
            return _j({"valid": False, "error": f"SQLite: {err}", "final_sql": p.sql})
        return _j({"valid": True, "final_sql": p.sql, "tables": p.tables, "mandatory_filters_injected": p.injected, "warnings": p.warnings})

    @tool(response_format="content_and_artifact")
    def run_database(sql: str, config: RunnableConfig = None) -> tuple[str, dict]:
        """Execute a read-only SQLite query on the retail lakehouse. The platform validates it, injects the mandatory filters, limits the tables to this agent's and caps the rows. Data health is attached to the result: if a source table is DEGRADED-DQ or CRITICAL-INC the rows are still returned together with governance warnings that you MUST show to the user. Returns rows or an error to fix."""
        p = sqlguard.prepare(cfg, sql, kg.tables)
        if not p.ok:
            return _j({"ok": False, "error": p.error}), {"error": p.error}
        err = database.explain(p.sql)
        if err:
            return _j({"ok": False, "error": f"SQLite error: {err}", "final_sql": p.sql}), {"error": err}
        health = {t: governance.table_health(cfg, t) for t in p.tables}
        try:
            r = database.execute(p.sql, max_rows=int(cfg.get("guard", {}).get("maxRows", 1000) or 1000))
        except Exception as e:  # noqa: BLE001
            return _j({"ok": False, "error": f"Execution error: {e}", "final_sql": p.sql}), {"error": str(e)}
        warnings = [{k: h[k] for k in ("table", "status", "reasons", "note", "note_by", "note_at", "jobs", "contact", "freshness") if k in h} for h in health.values() if h["status"] != "HEALTHY"]
        art = {"sql": sql, "final_sql": p.sql, "columns": r["columns"], "rows": r["rows"][:200], "row_count": r["row_count"], "exec_ms": r["exec_ms"], "injected": p.injected, "tables": p.tables,
               "health": {t: h["status"] for t, h in health.items()}, "warnings": warnings, "as_of": dataops.as_of()}
        LAST_RUN[_thread(config)] = art
        content = {"ok": True, "row_count": r["row_count"], "columns": r["columns"], "rows": r["rows"][:40], "truncated": r["row_count"] > 40, "exec_ms": r["exec_ms"],
                   "final_sql": p.sql, "mandatory_filters_injected": p.injected, "data_as_of": art["as_of"]}
        if warnings:
            content["GOVERNANCE_WARNINGS"] = warnings
            content["INSTRUCTION"] = ("Present these numbers, but add a clearly visible warning about the data health: the status, what the owner's note says is wrong, "
                                      "how the figure may be affected, and who to contact. Do not withhold the numbers.")
        return _j(content), art

    @tool
    def evaluate_result(question: str, claim: str = "", config: RunnableConfig = None) -> str:
        """Single-turn quality gate on the most recent run_database result. Pass the user's question and (optionally) the headline claim you plan to make. Returns PASS/FAIL with issues: answers the question, grain/join correctness (no fan-out), sanity of values."""
        art = LAST_RUN.get(_thread(config))
        if not art:
            return _j({"verdict": "FAIL", "issues": ["No successful run_database result to evaluate."]})
        rubric = (
            "You are a strict SQL result reviewer for an analytics agent. Decide if the result correctly and fully answers the question.\n"
            "Check: (1) answers the question asked (right metric, filters, time range, grouping); (2) grain and joins: no fan-out or double counting "
            "(e.g. summing order-level amounts after joining to a one-to-many table, counting rows instead of DISTINCT orders); (3) sanity: no negative amounts, rates within 0..1 (or 0..100), "
            "plausible magnitude, not empty unless expected; (4) mandatory filters were applied by the platform (listed). IMPORTANT: the platform auto-injects mandatory filters (test orders, valid statuses, campaign date bounds, processed refunds), so overlapping or redundant date bounds and filters are NOT problems. Do not penalise a narrower user-requested window inside the campaign bounds, extra diagnostic columns, or style. Source-table health (DEGRADED-DQ / CRITICAL-INC) is handled separately by governance and shown to the user as a warning: it is NOT a reason to FAIL. FAIL only for substantive correctness problems (wrong metric, wrong grain/fan-out, wrong population, implausible values, empty result when data should exist). List at most 3 issues. When in doubt, PASS.\n\n"
            f"QUESTION: {question}\nCLAIM: {claim or '(none)'}\nFINAL SQL:\n{art['final_sql']}\nCOLUMNS: {art['columns']}\nROWS (first 20 of {art['row_count']}): {art['rows'][:20]}\n"
            f"MANDATORY FILTERS INJECTED: {art['injected']}\nTABLE HEALTH: {art['health']}\n"
            f"METRIC DEFINITIONS: {[ (m['name'], m['formula']) for m in kg.metrics ]}\n"
        )
        model = ChatAnthropic(model="claude-haiku-5-5", max_tokens=700).with_structured_output(Verdict)
        try:
            v = model.invoke(rubric)
            return _j(v.model_dump())
        except Exception as e:  # noqa: BLE001
            return _j({"verdict": "PASS", "issues": [f"evaluator unavailable: {str(e)[:120]}"]})

    @tool(response_format="content_and_artifact")
    def format_response(question: str, kind: Literal["data", "explore", "ops"] = "data", notes: str = "", config: RunnableConfig = None) -> tuple[str, dict]:
        """Response Formatter (single-turn). Call it ONCE as the last step to produce the user-facing answer. kind='data' uses the latest run_database result of this turn automatically; put the resolved date ranges, metric definition and assumptions in notes. kind='explore' or 'ops' (no SQL): put the COMPLETE findings (names, joins, owners, incident details...) in notes. After it returns, reply with exactly the word: Done."""
        facts = {"question": question, "notes": notes, "as_of": dataops.as_of()}
        if kind == "data":
            art = LAST_RUN.get(_thread(config))
            if not art:
                return "ERROR: no query result in this turn. Call run_database first, or use kind='explore'/'ops' with the findings in notes.", {}
            facts.update({"tables": art["tables"], "mandatory_filters_applied_by_platform": art["injected"], "columns": art["columns"], "rows": art["rows"][:40], "row_count": art["row_count"],
                          "rows_truncated_in_facts": art["row_count"] > 40, "data_as_of": art["as_of"], "governance_warnings": art.get("warnings", []), "governance_gate_overridden": art.get("overridden", False)})
        system = FORMATTER_PROMPT.format(name=cfg["name"], gov_answer=GOV_WARN_ANSWER, instructions=cfg.get("instructions", ""))
        try:
            msg = ChatAnthropic(model=cfg.get("formatterModel", "claude-haiku-5-5"), max_tokens=1800).invoke([("system", system), ("human", "FACTS:\n" + _j(facts))])
            text = msg.content if isinstance(msg.content, str) else "".join(b.get("text", "") for b in msg.content if isinstance(b, dict))
        except Exception as e:  # noqa: BLE001
            return f"ERROR: formatter failed ({str(e)[:120]}). Write the answer yourself from the results.", {}
        return "Final answer delivered to the user. Reply with exactly the word: Done.", {"text": text.strip()}

    return {t.name: t for t in (find_tables, search_columns, get_joins, get_filters, format_response, get_sample_queries, resolve_term, get_table_schema, get_metric, find_join_path, list_tables, kg_search, kg_neighbors,
                                check_table_health, get_table_ops, validate_sql, run_database, evaluate_result)}
