"""Deep agent construction (supervisor + sql_architect + kg_explorer + data_ops subagents) and the streaming runner."""
import json
import sqlite3
import threading
from collections import OrderedDict
import time
from typing import Iterator

from deepagents import create_deep_agent
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.sqlite import SqliteSaver

from app import cgstore, governance, provenance, store
from app.config import CHECKPOINT_DB
from app import dataops, maturity
from app.graph import KnowledgeGraph
from app.tools import LAST_RUN, make_tools

WHO = {"data_ops": "Data Ops", "sql_architect": "SQL Architect", "kg_explorer": "Context Graph Explorer"}
# Who may call which tool. The Supervisor orchestrates and holds NO context graph tools: every lookup belongs to a subagent.
ROLE_TOOLS = {
    "supervisor": ["run_database", "evaluate_result", "format_response"],
    "sql_architect": ["get_sample_queries", "resolve_term", "get_table_schema", "get_metric", "find_join_path", "validate_sql"],
    "data_ops": ["check_table_health", "get_table_ops", "kg_neighbors", "kg_search"],
    "kg_explorer": ["list_tables", "kg_search", "kg_neighbors", "get_table_schema", "get_metric", "find_join_path"],
}
TOOL_WHO = {  # which actor a tool call is attributed to when it can't be inferred from nesting
    "check_table_health": "Data Ops", "get_table_ops": "Data Ops", "validate_sql": "SQL Architect",
    "run_database": "Supervisor", "evaluate_result": "Evaluator", "format_response": "Response Formatter",
}

_checkpointer = None
_cp_lock = threading.Lock()
_chats: "OrderedDict[tuple, dict]" = OrderedDict()    # (chat, agent, level, mode) -> the compiled agent with THIS chat's own copy of the context graph
_MAX_CHATS = 200
_build_lock = threading.Lock()


def checkpointer():
    global _checkpointer
    with _cp_lock:
        if _checkpointer is None:
            _checkpointer = SqliteSaver(sqlite3.connect(CHECKPOINT_DB, check_same_thread=False))
        return _checkpointer


def _model(name: str, max_tokens=8192):
    return ChatAnthropic(model=name, max_tokens=max_tokens)


SUPERVISOR_PROMPT = """You are the Supervisor of a grounded data agent called "{name}". {desc}
Platform as-of time (treat as "now"/"today" and as the data-freshness reference): {as_of}. Data covers orders 2026-11-19 to 2026-12-13.

## Agent instructions (final authority)
{instructions}
These agent instructions are the final truth. If they conflict with catalog definitions (glossary, metric notes), sample queries, or any default behaviour described in this prompt, follow the agent instructions. The only exceptions are the platform guardrails enforced in code (PII protection, read-only SQL, mandatory filters, table access), which cannot be overridden.

## Classify every question first
A. DATA question (needs numbers from tables)  -> data workflow below.
B. EXPLORATORY / METADATA question (what data exists, how things connect, definitions, columns, joins, metrics, jobs) -> delegate to the `kg_explorer` subagent with the exact question and any prior-turn context it needs. It explores the context graph over as many steps as it needs and reports its findings plus the TABLES and METRICS they concern. No SQL. Then delegate to `data_ops` with exactly those names BEFORE format_response, and put its status (and any incident) in the notes: users must always be told the health of the data an answer is about.
C. OPERATIONAL question (data health, what is wrong, who to contact) -> delegate to the `data_ops` subagent and answer. No SQL.
You have no context graph tools yourself: every lookup belongs to a subagent. Do not try to search, read schemas or resolve terms on your own.
Follow-ups: use the conversation so far; carry filters, time ranges and metric over unless the user changes them. Exploratory follow-ups to data answers are fine, and vice versa.

## Data workflow (do the steps in order, keep delegations focused)
1. For multi-part or ambiguous requests call write_todos with a short plan.
2. Delegate to `sql_architect` FIRST and immediately, with no lookups of your own. Give it the exact question, the platform as-of time, any prior-turn context it needs (carried filters, time range, metric) and the PII rule. It resolves every term and date range itself from the context graph (for example "Cyber Week"), drafts and validates one SQLite query, and reports the TABLES and METRICS it used.
3. Delegate to `data_ops` with just the table names and metric names the architect reported. It checks the declared data health and who to contact for exactly those tables.
{gov_step}
4. Call run_database with the SQL. On error, send the error back to `sql_architect` to fix (max 3 rounds).
5. Call evaluate_result(question, claim). If FAIL, fix with `sql_architect` and re-run (max 2 rounds).
6. Write the final answer.

## Final answer
The user-facing answer is written by the `format_response` tool (the Response Formatter), never by you.
- Data questions: after evaluate_result passes, call format_response(question, kind="data", notes=...) once. In notes put the resolved date ranges, the metric definition used and key assumptions (take them from the SQL Architect's report); if a PII request was refused, say so there.
- Exploratory / operational questions (no SQL): once you have the findings (from `kg_explorer` and `data_ops`), call format_response(question, kind="explore" or "ops", notes=<the COMPLETE findings, including the health status>) once.
- When format_response returns, reply with exactly: Done. Never paste SQL or write the answer yourself. If the evaluator returns FAIL, fix the real issue and re-run silently first.
"""

GOV_WARN_STEP = """   - Data Ops never stops you from answering. Whatever the status (HEALTHY, DEGRADED-DQ or CRITICAL-INC), run the query with the data that is currently available, then answer. If the user pushes back after a warning ("answer anyway"), just run it.
   - If DEGRADED-DQ or CRITICAL-INC: the answer MUST carry a clearly visible warning (see answer rules)."""
DATA_OPS_PROMPT = """You are the Data Ops analyst for the data agent "{name}". Platform as-of time: {as_of}.
Your only job is data health and who to contact: you do NOT explore the context graph or write SQL (the SQL Architect does that).
You receive table names (and metric names). Call check_table_health(tables, metrics) ONCE with all of them. If you were given a business phrase instead of table names (an operational question such as "is the refunds data healthy?"), use kg_search once to find the table first.
Health is DECLARED by the owners: HEALTHY, DEGRADED-DQ (a data-quality concern) or CRITICAL-INC (an incident). A table is as unhealthy as the worst of itself and its jobs. When it is not healthy, freshness is assumed degraded.
Then report concisely (under 150 words):
   - OVERALL: HEALTHY | DEGRADED-DQ | CRITICAL-INC, then each table's status and reason.
   - For every non-healthy table: the owner's note exactly as written, the job and its schedule, and who to contact (owner, team, channels) plus any instructions.
   - Metric trust: TRUSTED | CAVEAT | UNTRUSTED.
   - RECOMMENDATION: PROCEED (healthy) | PROCEED_WITH_WARNING (not healthy: the answer must carry the note as a warning). {gov_rec}
For purely operational questions (who owns X, what is wrong with the data), answer them directly from the tool results."""

EXPLORER_PROMPT = """You are the Context Graph Explorer for the data agent "{name}". You answer exploratory and metadata questions from the context graph only: what data exists, definitions, columns, joins, metrics, glossary terms, and how things connect. You never write or run SQL and you never read table rows.

Process (be economical: usually two or three rounds of tool calls are enough; open only what the question needs, and do not wander into unrelated jobs, joins or tables):
1. Search first: kg_search(query) with the key words of the question (try synonyms if the hits look weak). Use list_tables() for broad "what do we have" questions.
2. Read the hits and decide which matter. Search hits are pointers, not answers. Open what you need by exact name: get_table_schema(table), get_metric(name), find_join_path(a, b), kg_neighbors(node, depth).
3. For questions about relationships, follow the connections (kg_neighbors depth 2, find_join_path) instead of guessing.
Return under 200 words: the findings the question needs, stated precisely (names, definitions, grain, joins, caveats such as fan-out), then exactly these two lines:
TABLES: <comma-separated table names the findings are about>
METRICS: <comma-separated governed metric names involved, or none>
Never reveal PII values; saying that a column is PII is fine.
{instructions_block}"""

ARCHITECT_PROMPT = """You are the SQL Architect for the data agent "{name}". Write ONE correct SQLite query for the task you are given.

Process:
0. Call get_sample_queries(question) once: the data owner's saved example questions with reference SQL. Reuse their filters, metric definitions and style when they fit.
1. Call resolve_term for every business term in the task (metrics, categories, channels, holidays and date phrases such as "Cyber Week", synonyms). You resolve terms and dates yourself; the task only gives you the question and context. Use returned predicates and values verbatim.
2. If a governed metric is involved call get_metric and follow its formula and canonical SQL example.
3. Call get_table_schema for each table you plan to use (grain, exact column names, PII flags). For multi-table queries call find_join_path and use ONLY the approved joins in the context graph; heed fan-out warnings.
4. Draft the SQL, then call validate_sql. If invalid, fix and re-validate (max 3 tries).

Rules:
- SQLite dialect: date(), strftime(), no ILIKE, booleans are 1/0, multiply by 1.0 for decimal division, no schema prefixes.
- Use explicit YYYY-MM-DD dates (glossary / dim_date flags); never CURRENT_DATE.
- Grain discipline: never SUM order-level amounts (gold_orders_mart.order_total / gross_amount / discount_applied_amount) after joining to a line-level or refund table; aggregate the many side in a CTE first. Count orders with COUNT(DISTINCT order_id).
- Mandatory filters are injected by the platform; you may include them but you do not have to.
- Never select PII columns. Select only what is needed, alias columns clearly, ORDER BY for rankings, LIMIT for top-N.
- Rate metrics: compute numerator and denominator over the SAME population.
{instructions_block}
Return: the final validated SQL in one ```sql block, then 2-4 short bullets (terms resolved, joins used, assumptions such as the date range), then exactly these two lines:
TABLES: <comma-separated table names used>
METRICS: <comma-separated governed metric names used, or none>"""


def _cut(text: str, old: str, new: str = "") -> str:
    assert old in text, "supervisor prompt changed: " + old[:60]   # fail loudly if the full prompt is edited without updating the variant derived from it
    return text.replace(old, new, 1)


# The full agent's supervisor prompt without its Data Ops steps (used by nothing today except experiments that keep the full agent but switch Data Ops off).
SUPERVISOR_NO_OPS = SUPERVISOR_PROMPT
for _o, _n in [(" Then delegate to `data_ops` with exactly those names BEFORE format_response, and put its status (and any incident) in the notes: users must always be told the health of the data an answer is about.", ""),
               ("C. OPERATIONAL question (data health, what is wrong, who to contact) -> delegate to the `data_ops` subagent and answer. No SQL.\n", ""),
               ("3. Delegate to `data_ops` with just the table names and metric names the architect reported. It checks the declared data health and who to contact for exactly those tables.\n{gov_step}\n", ""),
               ("4. Call run_database", "3. Call run_database"), ("5. Call evaluate_result", "4. Call evaluate_result"), ("6. Write the final answer.", "5. Write the final answer."),
               ("(from `kg_explorer` and `data_ops`)", "(from `kg_explorer`)"), ('kind="explore" or "ops", notes=<the COMPLETE findings, including the health status>', 'kind="explore", notes=<the COMPLETE findings>')]:
    SUPERVISOR_NO_OPS = _cut(SUPERVISOR_NO_OPS, _o, _n)

SUPERVISOR_LITE = """You are the Supervisor of a data agent called "{name}". {desc}
Platform as-of time (treat it as "now" and "today"): {as_of}.

## How to answer
- DATA question (it needs numbers from tables):
  1. Delegate to `sql_architect` FIRST and immediately, with the exact question, the as-of time and any prior-turn context it needs. It looks up what it needs with its own tools, drafts and validates ONE SQLite query, and reports the TABLES it used.
  2. Call run_database with that SQL. On an error, send the error back to `sql_architect` to fix (max 3 rounds).
  3. Call evaluate_result(question, claim). If it returns FAIL, fix with `sql_architect` and re-run (max 2 rounds).
  4. Call format_response(question, kind="data", notes=...) once. In notes put the period, population, metric definition and key assumptions, taken from the architect's report.
- QUESTION ABOUT THE DATA ITSELF (what tables or columns exist): delegate to `sql_architect` to look it up with its tools, then call format_response(question, kind="explore", notes=<the findings>) once.
You have no lookup tools yourself: every lookup belongs to `sql_architect`. For follow-ups use the conversation so far and carry filters, time ranges and metrics over unless the user changes them.
When format_response returns, reply with exactly: Done. Never paste SQL or write the answer yourself.
"""

TOOL_LINES = {
    "list_tables": "list_tables(): the tables you may use.",
    "get_table_schema": "get_table_schema(table): a table's columns and types.",
    "find_tables": "find_tables(query): search tables by their descriptions.",
    "search_columns": "search_columns(query): search columns by name and description.",
    "get_joins": "get_joins(table): the approved joins; use ONLY these to join tables.",
    "get_filters": "get_filters(table): the business filters defined for a table (mandatory ones are added to your SQL by the platform).",
    "get_sample_queries": "get_sample_queries(question): the data owner's saved example questions with reference SQL; reuse their conventions when they fit.",
    "resolve_term": "resolve_term(term): maps a business word (a metric, category, holiday or date phrase, a synonym) to columns, values, filters or glossary definitions; use what it returns verbatim.",
    "kg_search": "kg_search(query): search the whole context graph (tables, columns, filters, metrics, glossary terms).",
    "kg_neighbors": "kg_neighbors(node, depth): what a node is connected to.",
    "find_join_path": "find_join_path(from_table, to_table): the join path between two tables, with fan-out warnings.",
    "get_metric": "get_metric(name): a governed metric's formula, the tables it needs and a canonical SQL example; follow it.",
    "validate_sql": "validate_sql(sql): a dry run of your query; returns the final SQL or the exact error.",
}

ARCHITECT_LITE = """You are the SQL Architect for a data agent. Write ONE correct SQLite query for the task you are given.

You may use ONLY these tools:
{tool_lines}

Look up what you need with them; never guess a table, column, join or definition you have not seen. Draft the query, then call validate_sql (fix and re-validate, max 3 tries).

Rules:
- SQLite dialect: date(), strftime(), no ILIKE, booleans are 1/0, multiply by 1.0 for decimal division, no schema prefixes.
- Use explicit YYYY-MM-DD dates; never CURRENT_DATE.
- Grain discipline: do not SUM amounts of a coarser grain after joining to a finer-grained table; aggregate the many side first. Count entities with COUNT(DISTINCT id).
- Rate metrics: compute numerator and denominator over the SAME population.
- Select only what is needed, alias columns clearly, ORDER BY for rankings, LIMIT for top-N.
Return: the final validated SQL in one ```sql block, then 2-4 short bullets (what you looked up, joins used, assumptions such as the date range), then exactly these two lines:
TABLES: <comma-separated table names used>
METRICS: <comma-separated governed metric names used, or none>"""


def build_agent(cfg: dict, level: int = maturity.DEFAULT_LEVEL, experiment: bool = False, key: str | None = None, kg: KnowledgeGraph | None = None):
    """The deep agent at a maturity level. `cfg` is the already level-applied configuration (see maturity.apply_level). The full agent (chat M5) has the supervisor,
    SQL architect, KG explorer and Data Ops; every other case is the plain ladder: supervisor + SQL architect with exactly the tools of that level."""
    prof = maturity.profile(level, experiment)
    kg = kg or KnowledgeGraph(cfg)
    T = make_tools(cfg, kg)
    ctx = dict(name=cfg["name"], desc=cfg.get("desc", ""), as_of=dataops.as_of(), instructions=cfg.get("instructions", ""),
               gov_step=GOV_WARN_STEP, gov_rec="Never recommend refusing to answer; list what is affected so the warning can be precise.")
    main_model = _model(cfg.get("model", "claude-sonnet-5-5"))
    sup_tools = [T[n] for n in ROLE_TOOLS["supervisor"]]
    if not prof["full"]:
        names = [n for n in maturity.architect_tools(prof["level"]) if n in T]
        architect = {"name": "sql_architect", "description": "Looks up what it needs with its tools, then writes and validates ONE SQLite query. Call it FIRST and immediately for data questions, with the exact question, the as-of time and any context. Returns validated SQL plus the TABLES it used.",
                     "system_prompt": ARCHITECT_LITE.format(tool_lines="\n".join("- " + TOOL_LINES[n] for n in names)), "tools": [T[n] for n in names], "model": main_model}
        return create_deep_agent(model=main_model, tools=sup_tools, system_prompt=SUPERVISOR_LITE.format(**ctx), subagents=[architect], checkpointer=checkpointer(), name=f"supervisor_{cfg['id']}_m{prof['level']}")
    pick = lambda role: [T[n] for n in ROLE_TOOLS[role]]
    instr = f"\nAgent instructions (final authority: if they conflict with catalog definitions or sample queries, follow them; platform guardrails still apply):\n{ctx['instructions']}\n"
    subagents = [
        {"name": "data_ops", "description": "Data operations only: declared data health (HEALTHY, DEGRADED-DQ, CRITICAL-INC), the owner's note, jobs, who to contact and metric trust for GIVEN table/metric names. Call it AFTER sql_architect (data questions) or kg_explorer (exploratory questions), passing the tables and metrics they reported; also use it for operational questions.",
         "system_prompt": DATA_OPS_PROMPT.format(**ctx), "tools": pick("data_ops"), "model": _model("claude-haiku-5-5", 4096)},
        {"name": "sql_architect", "description": "Resolves terms and dates, gets metric definitions, schemas and join paths from the context graph, and writes + validates one SQLite query. Call it FIRST and immediately for data questions, with the exact question, the as-of time and any context. Returns validated SQL plus the TABLES and METRICS it used.",
         "system_prompt": ARCHITECT_PROMPT.format(name=cfg["name"], instructions_block=instr), "tools": pick("sql_architect"), "model": main_model},
        {"name": "kg_explorer", "description": "Answers exploratory and metadata questions from the context graph over several steps: what data exists, definitions, columns, joins, metrics, how things connect. No SQL, no rows. Call it for exploratory questions with the exact question and context. Returns findings plus the TABLES and METRICS they concern.",
         "system_prompt": EXPLORER_PROMPT.format(name=cfg["name"], instructions_block=instr), "tools": pick("kg_explorer"), "model": _model("claude-haiku-5-5", 4096)},
    ]
    return create_deep_agent(model=main_model, tools=sup_tools, system_prompt=SUPERVISOR_PROMPT.format(**ctx), subagents=subagents, checkpointer=checkpointer(), name=f"supervisor_{cfg['id']}")


def _key(agent_id: str, level: int, experiment: bool) -> str:
    return agent_id if (level >= 5 and not experiment) else f"{agent_id}@m{level}{'x' if experiment else ''}"


def thread_id(session_id: str, level: int, experiment: bool = False) -> str:
    """The conversation memory a question runs against. The full agent (chat M5) keeps the chat's own memory, as always. Every lower level has its own memory
    inside the chat, so a follow-up stays at its level and nothing a higher level learned can leak into a lower one."""
    return session_id if (level >= 5 and not experiment) else f"{session_id}:m{level}{'x' if experiment else ''}"


def chat_agent(agent_id: str, session_id: str, level: int = maturity.DEFAULT_LEVEL, experiment: bool = False):
    """(compiled agent, level-applied config, this chat's graph view, build number, notice) for one chat at a maturity level.
    The full context graph is loaded from its saved file into THIS chat's memory (nothing is shared between chats). Before each question the build this chat
    holds is compared with the agent's current one: the same build changes nothing, a different one reloads the graph (and the agent) and returns a notice."""
    level = maturity.clamp(level)
    prof = maturity.profile(level, experiment)
    full, build, notice = cgstore.chat_graph(session_id, agent_id)
    key = (session_id, agent_id, level, bool(experiment))
    with _build_lock:
        e = _chats.get(key)
        if e and e["build"] == build:
            _chats.move_to_end(key)
            return e["agent"], e["cfg"], e["kg"], build, notice
        view = maturity.mask_graph(full, level, prof["data_ops"])
        cfg = view.cfg
        if not prof["instructions"]:
            cfg["instructions"] = ""
        agent = build_agent(cfg, level, experiment, _key(agent_id, level, experiment), view)
        _chats[key] = {"build": build, "agent": agent, "cfg": cfg, "kg": view}
        _chats.move_to_end(key)
        while len(_chats) > _MAX_CHATS:
            _chats.popitem(last=False)
        return agent, cfg, view, build, notice


def invalidate(agent_id: str):
    """Drop every chat's compiled agent for this agent (the next question builds it again from the current graph)."""
    with _build_lock:
        for k in [k for k in _chats if k[1] == agent_id]:
            _chats.pop(k, None)


def forget(session_id: str):
    with _build_lock:
        for k in [k for k in _chats if k[0] == session_id]:
            _chats.pop(k, None)
    cgstore.forget_chat(session_id)


# ───────────── streaming ─────────────
def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")


def _short(s, n=400):
    s = str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def _call_step(who, name, args):
    a = args or {}
    if name == "task":
        sub = WHO.get(a.get("subagent_type"), a.get("subagent_type", "subagent"))
        return {"who": "Supervisor", "kind": "delegate", "text": f"Delegating to <b>{sub}</b>", "detail": _short(a.get("description", ""), 4000), "detail_label": f"Input passed to {sub}"}
    if name == "write_todos":
        todos = a.get("todos") or []
        return {"who": "Supervisor", "kind": "plan", "text": "Planning the work", "detail": " → ".join(t.get("content", "") for t in todos if isinstance(t, dict))[:400]}
    text = {
        "resolve_term": lambda: f"Looking up “{a.get('term')}” in the glossary, synonyms and metrics", "get_table_schema": lambda: f"Reading schema of <b>{a.get('table')}</b>",
        "get_metric": lambda: f"Looking up metric <b>{a.get('name')}</b>", "find_join_path": lambda: f"Finding join path <b>{a.get('from_table')}</b> → <b>{a.get('to_table')}</b>",
        "list_tables": lambda: "Listing available tables", "kg_search": lambda: f"Searching the context graph for “{a.get('query')}”",
        "kg_neighbors": lambda: f"Exploring context graph neighbours of <b>{a.get('node')}</b>", "check_table_health": lambda: f"Checking health of {', '.join(a.get('tables') or [])}",
        "get_table_ops": lambda: f"Reading operational metadata of <b>{a.get('table')}</b>", "get_sample_queries": lambda: "Looking up similar saved sample questions", "find_tables": lambda: f"Searching tables for “{a.get('query')}”", "search_columns": lambda: f"Searching columns for “{a.get('query')}”", "get_joins": lambda: f"Looking up approved joins{' of ' + str(a.get('table')) if a.get('table') else ''}", "get_filters": lambda: f"Looking up business filters{' of ' + str(a.get('table')) if a.get('table') else ''}", "validate_sql": lambda: "Validating draft SQL (dry run)",
        "run_database": lambda: "Running the query on the lakehouse (SQLite)", "evaluate_result": lambda: "Evaluating the result against the rubric",
        "format_response": lambda: "Composing the grounded answer from the results",
    }.get(name, lambda: f"Calling {name}")()
    detail = a.get("sql") if name in ("validate_sql", "run_database") else None
    return {"who": TOOL_WHO.get(name, who), "kind": "tool", "text": text, "detail": detail, "tool": name}


def _result_step(who, name, content: str):
    try:
        d = json.loads(content)
    except Exception:  # noqa: BLE001
        d = None
    who = TOOL_WHO.get(name, who)
    if name == "run_database" and isinstance(d, dict):
        if d.get("ok"):
            t = f"Query returned <b>{d['row_count']}</b> row{'s' if d['row_count'] != 1 else ''} in {d['exec_ms']} ms"
            if d.get("mandatory_filters_injected"):
                t += f" · platform injected {len(d['mandatory_filters_injected'])} mandatory filter(s)"
            return {"who": who, "kind": "result", "text": t}
        return {"who": who, "kind": "result", "text": "Query rejected: " + _short(d.get("error"), 240)}
    if name == "validate_sql" and isinstance(d, dict):
        return {"who": who, "kind": "result", "text": "SQL valid" + (f" · filters injected: {', '.join(d.get('mandatory_filters_injected') or [])}" if d.get("valid") and d.get("mandatory_filters_injected") else "") if d.get("valid") else "SQL invalid: " + _short(d.get("error"), 240)}
    if name == "check_table_health" and isinstance(d, dict):
        return {"who": who, "kind": "result", "text": f"Overall <b>{d['overall_status']}</b> · " + ", ".join(f"{t}: {h['status']}" for t, h in d["tables"].items())}
    if name == "evaluate_result" and isinstance(d, dict):
        return {"who": who, "kind": "result", "text": f"Evaluator verdict: <b>{d.get('verdict')}</b>" + (f" · {'; '.join(d.get('issues') or [])}" if d.get("issues") else "")}
    if name == "resolve_term" and isinstance(d, dict):
        m = d.get("matches") or []
        return {"who": who, "kind": "result", "text": (f"“{d['term']}” → " + "; ".join(f"{x['kind']} {x['target']}" for x in m[:3])) if m else f"“{d['term']}”: no match"}
    if name == "find_join_path" and isinstance(d, dict):
        return {"who": who, "kind": "result", "text": " → ".join([d["from"]] + [h["to"] for h in d.get("hops", [])]) + (" (fan-out warning)" if d.get("warning") else "") if d.get("hops") else _short(content, 200)}
    if name == "kg_search" and isinstance(d, dict):
        return {"who": who, "kind": "result", "text": f"{len(d.get('hits', []))} context graph hits: " + ", ".join(h["label"] for h in d.get("hits", [])[:6])}
    if name == "task":
        return {"who": "Supervisor", "kind": "result", "text": "Received the subagent's report"}
    if name == "format_response":
        return {"who": who, "kind": "result", "text": "Answer ready" if "delivered" in content else _short(content, 200)}
    if name == "get_table_schema" and isinstance(d, dict):
        if "error" in d:
            return {"who": who, "kind": "result", "text": _short(d["error"], 200)}
        mf = ", ".join(f["name"] for f in d.get("mandatory_filters_auto_injected", [])) or "none"
        return {"who": who, "kind": "result", "text": f"<b>{d['table']}</b> ({d['kind']}): {len(d['columns'])} columns · mandatory filters: {mf} · {len(d.get('semantic_predicates', []))} semantic predicates · {len(d.get('joins', []))} joins"}
    if name == "get_sample_queries" and isinstance(d, dict):
        n = len(d.get("samples", []))
        return {"who": who, "kind": "result", "text": f"{n} similar sample{'' if n == 1 else 's'} found" + (": " + "; ".join(x["question"][:60] for x in d["samples"]) if n else "")}
    if name == "get_metric" and isinstance(d, dict):
        return {"who": who, "kind": "result", "text": (f"<b>{d['metric']}</b> = {_short(d['formula'], 150)} · tables: {', '.join(d['required_tables'])}" + (" · canonical SQL available" if d.get("canonical_sql_example") else "")) if "metric" in d else _short(d.get("error", ""), 200)}
    if name == "kg_neighbors" and isinstance(d, dict):
        n = d.get("node")
        return {"who": who, "kind": "result", "text": f"{n['label']} ({n['class']}): {len(d.get('relations', []))} relations" if n else _short(d.get("error", ""), 200)}
    if name == "list_tables" and isinstance(d, list):
        return {"who": who, "kind": "result", "text": f"{len(d)} tables: " + ", ".join(t["table"] for t in d)}
    if name == "get_table_ops" and isinstance(d, dict):
        return {"who": who, "kind": "result", "text": f"{d['table']}: status {d.get('status')} · {d.get('freshness', 'assumed fresh')} · {len(d.get('jobs') or [])} job(s) · {sum(1 for i in d.get('incidents') or [] if i.get('status') != 'resolved')} open incident(s) · {len(d.get('knowledge') or [])} knowledge item(s)"}
    return {"who": who, "kind": "result", "text": _short(content, 220)}


def run(agent_id: str, session_id: str, user_text: str, record: bool = True, level: int = maturity.DEFAULT_LEVEL, experiment: bool = False) -> Iterator[dict]:
    """Yield UI events: step* then final (or error). `level` is the maturity level (1 to 5; the chat's default is 5, the full agent)."""
    t0 = time.time()
    try:
        level = maturity.clamp(level)
        agent, cfg, kg, build, notice = chat_agent(agent_id, session_id, level, experiment)
    except Exception as e:  # noqa: BLE001
        yield {"type": "error", "message": f"Could not build agent: {e}"}
        return
    if notice:
        yield {"type": "notice", "text": notice}
    steps, subs = [], []
    health: dict[str, str] = {}
    last_query = None
    src = provenance.Sources(agent_id, store.get_config(agent_id), cfg, kg)
    pending_args: dict[str, dict] = {}
    all_sqls: list[str] = []
    touched: set[str] = set()      # tables the answer is about
    covered: set[str] = set()      # tables a health check already covered
    formatted_text = ""
    final_text = ""
    tid = thread_id(session_id, level, experiment)
    LAST_RUN.pop(tid, None)
    pending_calls: dict[str, str] = {}

    def emit(step):
        step["t"] = round(time.time() - t0, 1)
        steps.append(step)
        return {"type": "step", **step}

    try:
        stream = agent.stream({"messages": [HumanMessage(user_text)]}, {"configurable": {"thread_id": tid}, "recursion_limit": 90}, stream_mode="updates", subgraphs=True)
        for ns, chunk in stream:
            for node, upd in (chunk or {}).items():
                if not isinstance(upd, dict):
                    continue
                msgs = upd.get("messages") or []
                if hasattr(msgs, "value"):  # Overwrite wrapper
                    msgs = msgs.value
                for m in msgs:
                    who = "Supervisor" if not ns else (WHO.get(subs[-1], "Subagent") if subs else "Subagent")
                    if isinstance(m, AIMessage):
                        txt = _text(m.content).strip()
                        if m.tool_calls:
                            if txt:
                                yield emit({"who": who, "kind": "think", "text": _short(txt, 500)})
                            for tc in m.tool_calls:
                                pending_calls[tc["id"]] = tc["name"]
                                pending_args[tc["id"]] = tc["args"] or {}
                                touched |= governance.tables_in_call(cfg, tc["name"], tc["args"])
                                if tc["name"] == "task":
                                    subs.append((tc["args"] or {}).get("subagent_type"))
                                yield emit(_call_step(who, tc["name"], tc["args"]))
                        elif txt:
                            if not ns:
                                final_text = txt
                            else:
                                src and src.note_architect_report(txt)
                                yield emit({"who": who, "kind": "report", "text": _short(txt, 4000), "detail_label": "Reply returned to the Supervisor"})
                    elif isinstance(m, ToolMessage):
                        name = m.name or pending_calls.get(m.tool_call_id, "")
                        content = _text(m.content)
                        if name == "task" and subs:
                            subs.pop()
                        art = m.artifact if isinstance(getattr(m, "artifact", None), dict) else None
                        src and src.feed(name, pending_args.get(m.tool_call_id, {}), content, art)
                        if name == "run_database" and art and not art.get("error"):
                            last_query = art
                            touched |= set(art.get("tables", []))
                            covered |= set(art.get("health", {}))
                            if art.get("final_sql") and art["final_sql"] not in all_sqls:
                                all_sqls.append(art["final_sql"])
                        if name == "format_response" and art and art.get("text"):
                            formatted_text = art["text"]
                        if name == "check_table_health" and art:
                            covered |= set(art.get("tables", {}))
                            for t, h in art.get("tables", {}).items():
                                health[t] = h["status"]
                        yield emit(_result_step(who, name, content))
    except Exception as e:  # noqa: BLE001
        yield {"type": "error", "message": f"{type(e).__name__}: {str(e)[:400]}", "steps": steps}
        return

    gap = governance.uncovered_check(cfg, touched, covered) if maturity.profile(level, experiment)["data_ops"] else None   # safety net (full agent only): tables used in the answer that nobody health-checked
    if gap:
        yield emit({"who": "Data Ops", "kind": "result", "text": f"Platform health check on tables the answer used: {', '.join(gap['tables'])} → {gap['overall_status']}"})
        src and src.feed("check_table_health", {}, "", gap)
        for t, h in gap["tables"].items():
            health[t] = h["status"]
    overall = "CRITICAL-INC" if "CRITICAL-INC" in health.values() else "DEGRADED-DQ" if "DEGRADED-DQ" in health.values() else ("HEALTHY" if health else None)
    badge = {"HEALTHY": ["ok", "HEALTHY"], "DEGRADED-DQ": ["warn", "DEGRADED-DQ"], "CRITICAL-INC": ["bad", "CRITICAL-INC"]}.get(overall)
    if not badge and any(s.get("tool", "").startswith("kg_") or s.get("tool") in ("list_tables", "get_table_schema", "find_join_path") for s in steps) and not last_query:
        badge = ["acc", "Context graph"]
    final_text = formatted_text or final_text
    # safety net: if the data is not healthy, the user must see it even if the model forgot the warning
    def _warn_line(table: str, status: str, note: str, contact: dict, reasons: list) -> str:
        who = ", ".join(x for x in [contact.get("owner"), contact.get("team")] if x)
        ch = ", ".join(contact.get("channels") or [])
        return ("\n\n⚠ **Data warning:** `" + table + "` is **" + status + "**. " + ((note or "").strip() + " " if note else ", ".join(reasons)[:200] + ". ")
                + ("Contact: " + who + (" (" + ch + ")" if ch else "") + ". " if who or ch else "") + "Figures drawn from it may be incomplete or out of date.")
    if last_query and last_query.get("warnings") and "Data warning" not in final_text:
        w = last_query["warnings"][0]
        final_text += _warn_line(w["table"], w["status"], w.get("note", ""), w.get("contact", {}), w.get("reasons", []))
    if gap and "Data warning" not in final_text:
        for t, h in gap["tables"].items():
            if h["status"] != "HEALTHY":
                final_text += _warn_line(t, h["status"], h.get("note", ""), h.get("contact", {}), h.get("reasons", []))
                break
    final = {"type": "final", "level": level, "cg_build": build, "notice": notice, "question": user_text, "text": final_text or "(no answer produced)", "badge": badge, "secs": round(time.time() - t0, 1), "sources": (src.finish(last_query, touched) if src else []), "sqls": all_sqls,
             "query": ({k: last_query[k] for k in ("final_sql", "columns", "rows", "row_count", "exec_ms", "injected", "as_of", "warnings", "tables")} if last_query else None)}
    if record:
        store.add_message(session_id, "assistant", {"steps": steps, "answer": final, "cg_build": build})
    yield final
