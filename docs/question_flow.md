# What happens when the Supervisor receives a question

A step-by-step view of one chat turn, from the HTTP request to the answer on screen. For how the Knowledge Graph itself is built and displayed see [`knowledge_graph_construction.md`](knowledge_graph_construction.md); for the design decisions see [`implementation.md`](implementation.md).

**The design in one line:** the Supervisor orchestrates and holds **no Knowledge Graph tools**. Every lookup belongs to a subagent: the **SQL Architect** (data questions), the **KG Explorer** (exploratory questions) or **Data Ops** (health, owners, contacts).

## At a glance

```
User question
   |  POST /api/agents/{id}/chat   (the chat session is the LangGraph thread, so follow-ups remember context)
   v
0. Server: get the agent (cached; rebuilt if config, catalog, ontology or live feed changed)
   v
1. SUPERVISOR classifies the question (no KG tools of its own)
   |
   +-- A. DATA question ---------------------------------------------------------------+
   |      2. sql_architect      resolve terms and dates, write + validate one SQL query   |
   |      3. data_ops           is the data behind it healthy? who owns it?               |
   |      4. run_database       guardrails in code, then SQLite                           |
   |      5. evaluate_result    quality gate (PASS / FAIL); errors and FAIL go back to 2  |
   |                                                                                      |
   +-- B. EXPLORATORY question  --> kg_explorer (several KG steps, no SQL) --> data_ops
   +-- C. OPERATIONAL question  --> data_ops
                                   |
                                   v
6. format_response   writes the user-facing answer from the real results
   v
7. Server assembles the final event (answer text, badge, SQL, rows, Sources) and saves it to the chat history
   v
8. UI shows the answer (Helpful button on data answers)
```

## Step by step

### 0. Request and agent lookup
- The UI streams `POST /api/agents/{id}/chat`. The message is saved to the session's history (SQLite `data/agents.db`).
- `get_agent` returns the compiled agent for this id. It is cached by `agent config | catalog | ontology | live-feed` fingerprint, so any change to one of them rebuilds the agent (and its Knowledge Graph) on the next question.
- The supervisor and its three subagents run as one LangChain `deepagents` graph. Every tool call and result is streamed back to the UI as a "step".

### 1. Supervisor classifies the question
The supervisor (Sonnet, prompt in `app/agents.py`) puts every question in one of three buckets and uses the conversation so far for follow-ups (it carries filters, time ranges and metric over unless the user changes them). It then **delegates at once**; it does no searching or schema reading itself.

| Bucket | Example | Route |
|---|---|---|
| **A. Data** | "Electronics return rate in Thanksgiving week" | `sql_architect`, `data_ops`, run, evaluate, format |
| **B. Exploratory / metadata** | "What do we have on returns?", "How is Customer connected to Refund?" | `kg_explorer`, then `data_ops`, then format |
| **C. Operational** | "Is the refunds data healthy?", "Who owns this table?" | `data_ops`, then format |

For multi-part or ambiguous requests it may first call `write_todos` to plan.

### Path A: data question

#### 2. `sql_architect` writes the SQL (Sonnet subagent)
The supervisor delegates to it first and immediately, giving it the exact question, the platform as-of time, any carried context and the PII rule. The Architect **resolves terms and date ranges itself** from the Knowledge Graph. It calls, in order:

| # | Tool | Reads | Purpose |
|---|---|---|---|
| 1 | `get_sample_queries` | the agent's saved Samples | example questions with reference SQL, ranked by word overlap with the question |
| 2 | `resolve_term` (per business term) | the Knowledge Graph | map words like "online" or "Cyber Week" to a metric, filter, column value, glossary term or table |
| 3 | `get_metric` | measure definitions + graph | governed formula and canonical SQL |
| 4 | `get_table_schema` | effective config | grain, exact column names, PII flags |
| 5 | `find_join_path` | `joinsTo` edges in the graph | shortest join path with fan-out warnings |
| 6 | `validate_sql` | effective config | dry run (parse and plan, **never executes**); fix and retry up to 3 times |

It returns the validated SQL plus two lines: `TABLES:` and `METRICS:` it used.

#### 3. `data_ops` checks health, owners and contacts (Haiku subagent)
The supervisor passes exactly those tables and metrics. `check_table_health` reads the static ops metadata **and the live feed file, re-read on every call**, so health is never stale. It reports HEALTHY / DEGRADED / CRITICAL_DEGRADED per table, incidents (id, severity, ticket, runbook, owner, channel), data age against the SLA, and metric trust.
- **Warn mode (default):** the query always runs; incidents are shown as a warning with the numbers.
- **Block mode** (`guard.governanceMode: "block"`): a critical incident refuses to run unless the user explicitly overrides.

#### 4. `run_database` (guardrails in code)
The supervisor runs the SQL through `app/sqlguard.py` before SQLite sees it:
- read-only; only the agent's allowed tables; disabled columns blocked (including via `SELECT *`);
- PII columns blocked;
- mandatory filters **injected into the SQL AST** (WHERE, or ON for LEFT joins), so the model cannot forget them;
- `LIMIT` applied; governance gate checked.

**Retry 1:** if it errors, the supervisor sends the error back to `sql_architect` to fix (up to 3 rounds). The warnings from step 3 are attached to the result.

#### 5. `evaluate_result` (Haiku rubric gate)
A single-turn reviewer sees the question, final SQL, columns, the first 20 rows, injected filters and table health. It checks that the result answers the question, that grain and joins are right (no fan-out or double counting), and that values are sane. It does **not** fail a result because of table health (Data Ops handles that).
**Retry 2:** on FAIL the supervisor sends the issues back to `sql_architect` and re-runs (up to 2 rounds). Both retry limits are instructions in the Supervisor's prompt, not enforced by code. Each retry is a fresh delegation, so the Supervisor must repeat the previous SQL and the problem in its message.

### Paths B and C: no SQL
- **B (exploratory):** the supervisor delegates to `kg_explorer`, a multi-step subagent (Haiku) that works only from the Knowledge Graph: `kg_search`, `kg_neighbors`, `list_tables`, `get_table_schema`, `get_metric`, `find_join_path`. It returns its findings plus `TABLES:` and `METRICS:` lines. The supervisor then calls `data_ops` for those tables, so the answer always carries their health.
- **C (operational):** delegated straight to `data_ops`.
- **A Data Ops check is mandatory whenever an answer is about specific tables or metrics, on every path.** The Supervisor prompt tells it to delegate to `data_ops` with those names before `format_response`. It is also enforced in code: the server records every table the run touched (`get_table_schema`, `find_join_path`, `get_metric`, `kg_neighbors` on a table, `run_database`) and every table a health check covered. If any table was used but not checked, the server runs the same health check itself, adds a "Data Ops" step, sets the health badge and appends the incident warning if the text lacks it (`governance.uncovered_check`, `agents.run`). Searching or listing tables does not count as "using" them.

### 6. `format_response` writes the answer (Haiku)
For every path the final text comes from this tool, never from the supervisor. It is fed the **actual result rows** (data questions) or the findings (explore/ops), plus the health findings and notes (date ranges, metric definition, assumptions), so the numbers cannot drift from the data. The supervisor then replies only "Done."

### 7. The server assembles the final event
`run()` in `app/agents.py` collects the tool artifacts and builds the answer payload:
- `text`: the formatter's answer (plus an appended warning if the data had incidents and the text forgot to mention them);
- `badge`: HEALTHY / DEGRADED / CRITICAL_DEGRADED from the health of the tables used, or "Knowledge graph" when no table was used;
- `query`: final SQL, columns, rows, execution time, injected filters, as-of time; `sqls`: every query used;
- `sources`: the exact graph/config items the run touched (see "Sources" below).

These are attached **deterministically by the server** from tool artifacts, not written by a model. The turn is saved to the chat history.

### 8. UI
The answer, table of rows, collapsible SQL and the collapsible **Sources** list are shown. Data answers get a **Helpful** button.

## Sources: exactly what an answer touched
Under each answer, a collapsible **Sources** list replaces the old grounding chips. It is built by `app/provenance.py` from the tool results the run already produced: plain Python, no model call, no measurable latency (a real data question took 39 s with it against 41 s before).

Each row shows the item's **class and label**, its **node id** (for example `f:gold_sales_mart.campaign_date_bounds`), **where it lives** (place → field, such as `catalog › table gold_sales_mart → filters`, `catalog › measures`, `live feed`, or `agent <id> → extras.measures` for agent-only items) and **which tools returned it**.

| Group | What goes in it |
|---|---|
| **Used in this answer** | tables in the executed SQL (or, with no SQL, the tables the answer is about); columns the SQL references, resolved through aliases with `sqlglot`; every filter of a used table whose condition appears in the executed SQL (injected by the platform or written by the model); the metrics the SQL Architect reported on its `METRICS:` line; joins between two used tables; and the job, incident, ticket, runbook, owner, team and channel found by the health check on a used table |
| **Looked at, not used** | everything else a tool returned: `kg_search` hits, `resolve_term` matches, tables from `get_metric` that the SQL did not use, sample queries, glossary terms, and so on (capped at 80) |

Used/looked-at is judged by code, not by a model. When it cannot tell (for example a glossary term, or a filter written differently from its catalog definition) the item is shown as *looked at*, so the list can under-claim use but never over-claim it.

## Side flow: thumbs-up
👍 → one Haiku call summarises the conversation, the response (no figures) and each query's purpose → saved as `pending` in `data/agents/<id>/corpus.json` → an owner approves it in the agent's **Feedbacks** tab. *Planned, not built yet:* the `sql_architect` gets a `get_corpus_hints` tool that reads approved entries, usable only when `evaluate_result` flagged a problem.

## Who does what

| | **Supervisor** (Sonnet) | **SQL Architect** (Sonnet) | **KG Explorer** (Haiku) | **Data Ops** (Haiku) |
|---|---|---|---|---|
| **Job** | Classify, delegate, run the SQL, check it, hand over to the formatter | Turn one business question into one validated SQLite query | Answer exploratory questions from the Knowledge Graph over several steps | Health, freshness, incidents, owners, who to contact, metric trust |
| **Tools** | `run_database`, `evaluate_result`, `format_response` (plus delegation and `write_todos`). **No KG tools** | `get_sample_queries`, `resolve_term`, `get_table_schema`, `get_metric`, `find_join_path`, `validate_sql` | `list_tables`, `kg_search`, `kg_neighbors`, `get_table_schema`, `get_metric`, `find_join_path` | `check_table_health`, `get_table_ops`, `kg_neighbors`, `kg_search` |
| **Used on** | every question | data questions | exploratory questions | every question that names tables, plus operational questions |
| **Never does** | any KG lookup; write SQL or the answer text | run the query, check health, search the graph freely | write SQL, read rows, check health | explore the ontology, write SQL |
| **Hands back** | "Done." after `format_response` | SQL plus `TABLES:` and `METRICS:` | findings plus `TABLES:` and `METRICS:` | health report |

The **evaluator** and **formatter** are single-turn Haiku calls (tools), not agents. The role-to-tool table lives in one place, `ROLE_TOOLS` in `app/agents.py`, and a test checks that the Supervisor holds no KG tools and that the SQL-writing tools stay with the Architect.

**Remaining overlap, on purpose.** The Architect and the Explorer both have `get_table_schema`, `get_metric` and `find_join_path`, but they never run in the same question: data questions use the Architect, exploratory questions use the Explorer. Every tool is ordinary code that returns JSON; the models decide which tool to call next and what to make of the result.

## Worked example 1: exploratory question, "How is a customer connected to a refund?"
A real run (agent `thanksgiving_sales`). The Supervisor makes **three** calls, all delegations or the final formatter; it touches no KG tool.

| Who | Action | What comes back |
|---|---|---|
| Supervisor | classifies as **B, exploratory**, delegates to `kg_explorer` with the question and context | |
| KG Explorer | about 9 tool calls in 2 or 3 rounds: `kg_search`, `get_table_schema`, `find_join_path`, `kg_neighbors`, `get_metric` | the join path customer, order, refund; the columns, filters and metrics involved |
| Supervisor | receives the Explorer's report with its `TABLES:` and `METRICS:` lines, delegates to `data_ops` with exactly those names | |
| Data Ops | `check_table_health` | `gold_refunds_mart` CRITICAL_DEGRADED (P1 INC-89211); the other tables healthy; `refund_amount` and `refund_rate` UNTRUSTED |
| Supervisor | `format_response(kind="explore", notes=<findings + health>)` | the formatter writes the answer with the incident warning on top; the server sets the badge CRITICAL_DEGRADED |

The whole run took about 32 s, roughly 8 s more than when the Supervisor explored by itself: the extra delegation and the Explorer's report are the cost of the cleaner split.

## Worked example 2: data question, "What was the return rate for electronics during Cyber Week, by refund reason?"
Also a real run. The Supervisor delegates within about 2.5 s and never searches.

| Who | Action | What comes back |
|---|---|---|
| Supervisor | classifies as **A, data**, delegates to `sql_architect` | |
| SQL Architect | `get_sample_queries`, then **four `resolve_term` calls in parallel** ("Cyber Week", "electronics", "return rate", "refund reason") | Cyber Week resolves to 2026-11-30 to 2026-12-04; "electronics" to `dim_products.category = 'Electronics'`; "return rate" to metric `refund_rate` |
| SQL Architect | `get_metric`, three `get_table_schema`, `find_join_path`, then drafts and `validate_sql` | the metric formula, grain and columns of each table, the join path with its fan-out warning |
| SQL Architect | **reports back** | SQL plus `TABLES:` and `METRICS:` |
| Supervisor | delegates to `data_ops` with those tables and metrics | |
| Data Ops | `check_table_health` | `gold_refunds_mart` CRITICAL_DEGRADED; the others healthy |
| Supervisor | `run_database` with the Architect's SQL **unchanged** | 4 rows; the guard injected the mandatory filters |
| Supervisor | `evaluate_result` | PASS (the refunds table being degraded is a warning, not a failure) |
| Supervisor | `format_response(kind="data", notes=...)` | the answer from the real rows, with the incident warning |

## What to take from the two runs
- **The Supervisor makes no KG calls.** It sends a delegation within seconds, so there is no duplicated lookup: terms and dates are resolved once, by the Architect.
- **Search tools return candidates, not answers.** The Explorer and the Architect read the hits and then open items by exact name.
- **Only the Architect writes SQL and only the Supervisor runs it.** The split keeps the guardrails in one place (`run_database`), so a subagent can never bypass them.
- **Calls that do not depend on each other are made in the same step**, which is why several tools share a timestamp.
- **Where the prompt, not code, still decides:** the order of steps and the retry limits. Health checking, the code guard and PII blocking do not depend on the prompt.

## Where each rule is enforced

| Rule | Enforced by |
|---|---|
| Classify and route the question | prompt (Supervisor) |
| The Supervisor does no KG lookups | **code**: it simply holds no KG tools (`ROLE_TOOLS`) |
| Order of steps, retry limits | prompt (Supervisor) |
| Read-only SQL, allowed tables, disabled columns, PII | **code** (`sqlguard`) |
| Mandatory filters | **code** (injected into the SQL AST) |
| Governance gate (block mode) | **code** (`run_database`) |
| Numbers in the answer | **code**: formatter is fed the real rows; server attaches SQL, rows, badge |
| Data Ops check on every table an answer uses | prompt (Supervisor delegates) **and code** (server runs the check if it was skipped) |
| Incident warning visible to the user | **code** (server appends it if the text omits it) |

## Models and typical cost
Supervisor and SQL Architect: the agent's model (default `claude-sonnet-5-5`). KG Explorer, Data Ops, evaluator, formatter and feedback summary: `claude-haiku-5-5`. A data question typically takes 30 to 40 seconds and an exploratory one about 30, mostly model thinking time.

---

# Technical walk-through: one `kg_search` call, end to end

The question "where does tokenization happen, in the Supervisor, the KG Explorer or the SQL Architect?" has a short answer: **in neither. It happens inside ordinary Python code in the tool.** The model only chooses the query string. Every step below is numbered in the order it runs.

```
 LLM (KG Explorer, or whoever calls it)            Python, same process, no model call
 ───────────────────────────────────────          ─────────────────────────────────────────────────────────
 1. emits tool call kg_search("returns")  ──►     2. tools.py: kg_search(query) ─► kg.search(query)
                                                   3. normalise + tokenize the query          (graph.py)
                                                   4. scan every node, score its text
                                                   5. sort, keep the top 12
 7. LLM reads the hits, picks the next    ◄──     6. JSON string returned as a ToolMessage
    tool calls (its own judgement)
```

1. **The model decides to search and writes the query string.** The KG Explorer (exploratory questions) and the Data Ops subagent have `kg_search`; the Supervisor has no KG tools and the SQL Architect uses `resolve_term` instead. The model passes plain text such as `"returns"` or `"refunds"`. (The model's own internal tokenization of text into sub-word pieces is unrelated and invisible to us.)
2. **The `deepagents` runtime runs the Python function `kg_search`** (`app/tools.py`) in the server process. No model is called; it just calls `kg.search(query)` on the agent's in-memory Knowledge Graph.
3. **Tokenize the query** (`KnowledgeGraph.search`, `app/graph.py`), in three small steps:
   - `_norm`: lowercase, and turn every run of characters that is not a letter or digit into a single space. `"what do we have on returns?"` → `"what do we have on returns"`. This also turns `store_return` into `store return`, so identifiers split into words.
   - split on spaces and drop words of 2 characters or fewer plus a fixed stop list (*the, and, for, what, which, have, does, our, any, all, how, are, tables, table, data*) → `["returns"]`.
   - `_singular`: strip a trailing `s` from words longer than 3 letters (not `ss`) → `["return"]`. This is a crude stemmer, not a language model: `status` becomes `statu`, but it is applied to both sides of every comparison, so it stays consistent.
4. **Score every node.** The code loops over all nodes in the graph except Schedule and SecurityClassification. For each node it builds a list of `(field, text)` pairs: the label, synonyms and aliases, value synonyms, and description, definition, formula, SQL, entity, source and sample question. Each text goes through the same `_norm`, and each query keyword is compared with it:
   - the keyword equals the whole text: 6 points for a name, synonym or value, 2 for other fields;
   - the keyword starts a word inside the text: 3 for a name or synonym, 4 for a table's description, 1 for other fields.
   A node's score is the sum of its matches.
5. **Sort and cut.** Nodes with a score above 0 are sorted by score, highest first, and the first **12** are kept. There is no threshold and no re-ranking.
6. **Return.** Each hit becomes `{id, class, label, sub, score, matched}`; the list is turned into a JSON string and delivered to the calling agent as a tool result message. That message is appended to the agent's conversation, which is the only place it lives. Nothing is cached or stored.
7. **Now the model takes over.** This is the "what happens to the 12 nodes" step. No code ranks or filters them any further. The calling model reads the JSON in its context and, as ordinary reasoning, decides what it still needs. In practice it:
   - looks at the `class`, `label` and `sub` of each hit to see which **tables** they belong to (a column hit's `sub` says `gold_refunds_mart · STRING`);
   - ignores weak or irrelevant hits (low scores, odd classes);
   - calls detail tools **by exact name** for what it picked: `get_table_schema(table)`, `get_metric(name)`, `find_join_path(a, b)`, `kg_neighbors(node)`. These look names up in the config or graph and do no searching;
   - and finishes with a written report (findings plus `TABLES:` and `METRICS:` lines) that goes back to the Supervisor.

   Independent calls are issued in the same step, so they run in parallel.


### What the Supervisor passes to a subagent

This section follows two real runs, showing what the Supervisor **sends** and what comes **back**. The text is copied from the runs; a second run of the same question words things a little differently, but the shape is the same.

**What a subagent can see.** A subagent starts with a **fresh context**: its own system prompt plus **one text message, the `description` field of the `task` call**, written by the Supervisor model. It does not see the user's message, the Supervisor's earlier turns or the other subagents' work, unless the Supervisor copies the relevant facts into that text. This is why the Supervisor writes the question out in full.

**The Supervisor does no lookups of its own.** Earlier versions let the Supervisor search the graph first, to turn "Cyber Week" into dates before briefing the Architect. That duplicated the Architect's own `resolve_term` calls, so the Supervisor's KG tools were removed. It now forwards the question and lets the subagent resolve everything.

#### Data question: "What was the return rate for electronics during Cyber Week, by refund reason?"

**Step 1: delegation to `sql_architect`** (the whole message; sent within about 2.5 s):

> Question: "What was the return rate for electronics during Cyber Week, by refund reason?" As-of time: 2026-12-14T09:00:00Z. Data covers orders 2026-11-19 to 2026-12-13. Resolve "Cyber Week", "electronics" (category), "return rate" and "refund reason" via the Knowledge Graph. PII rule: never project names, email, phone, address; aggregate only. Draft and validate one SQLite query; report the SQL, TABLES and METRICS used, resolved date range, metric definition, filters and assumptions. Round rates to one decimal in percent.

Note what is in it: the question verbatim, the **as-of time** and the data range, the **terms to resolve** (the Supervisor names them but does not resolve them), the PII rule and what to return. It contains no dates or metric definition: the Architect looks those up.

**Step 2: what the Architect sends back.** The validated SQL, an explanation, and two closing lines:

```sql
WITH lines AS (
  SELECT s.order_item_id
  FROM gold_sales_mart s
  JOIN dim_products p ON p.product_id = s.product_id
  WHERE p.category = 'Electronics'
    AND s.order_date BETWEEN '2026-11-30' AND '2026-12-04'
    AND s.is_test_transaction = 0
    AND s.order_status IN ('COMPLETED','SHIPPED','DELIVERED')
),
total AS (
  SELECT COUNT(DISTINCT order_item_id) AS total_lines FROM lines
),
refunded AS (
  SELECT r.refund_reason_code, COUNT(DISTINCT r.order_item_id) AS refunded_lines
  FROM gold_refunds_mart r
  JOIN lines l ON l.order_item_id = r.order_item_id
  WHERE r.refund_status = 'PROCESSED'
  GROUP BY r.refund_reason_code
)
SELECT f.refund_reason_code,
       f.refunded_lines,
       t.total_lines,
       ROUND(f.refunded_lines * 100.0 / NULLIF(t.total_lines, 0), 1) AS return_rate_pct
FROM refunded f CROSS JOIN total t
ORDER BY return_rate_pct DESC, f.refund_reason_code
```

> I validated the query but didn't run it, so I have no result numbers.
>
> - **Terms resolved:**
>   - "Cyber Week" is Monday 2026-11-30 to Friday 2026-12-04 (`dim_date.campaign_phase = 'CYBER_WEEK'`). I filtered on the order date.
>   - "Electronics" is `dim_products.category = 'Electronics'`.
>   - "Refund reason" is `gold_refunds_mart.refund_reason_code`.
>   - "Return rate" maps to the governed `refund_rate`. Because this is a category cut, I used its line-level form: distinct refunded order lines divided by distinct order lines.
> - **Rate definition:** The numerator is the processed refunded Electronics lines for each reason. The denominator is all Electronics lines in Cyber Week, the same for every reason. The reason-level rates therefore add up to the overall Electronics return rate. They are not the share within each reason.
> - **Joins and filters:**
>   - I joined `gold_sales_mart` to `dim_products` on `product_id`.
>   - I joined `gold_refunds_mart` to the sales lines on `order_item_id`. I aggregated refunds in a CTE, so the join doesn't fan out.
>   - Filters: `refund_status = 'PROCESSED'`, `is_test_transaction = 0`, and `order_status IN ('COMPLETED','SHIPPED','DELIVERED')`. The platform also added the campaign date bounds.
>   - No PII columns are used.
> - **Assumptions and warnings:**
>   - Refunds are counted whenever they were processed, as long as the order was placed in Cyber Week. The data covers orders through 2026-12-13, as of 2026-12-14T09:00Z.
>   - I had no governance health-check tool, so I didn't run one. Check for any open incident on the source tables before you quote these numbers.
>   - Reasons with no refunds don't appear in the output.
>
> TABLES: gold_sales_mart, dim_products, gold_refunds_mart
> METRICS: refund_rate

**Step 3: delegation to `data_ops`**, using the `TABLES:` and `METRICS:` lines from step 2:

> Check pipeline health, freshness vs SLA, open incidents (ticket, runbook), owners for tables: gold_sales_mart, dim_products, gold_refunds_mart; metric: refund_rate. As-of 2026-12-14T09:00:00Z.

**Step 4: the Supervisor runs the SQL and checks it.** `run_database(sql)` takes the Architect's SQL **unchanged**; the platform injects mandatory filters and runs it. `evaluate_result(question, claim)` gets the claim "Electronics Cyber Week (2026-11-30 to 2026-12-04) return rate by reason: DEFECTIVE_ITEM 3.0%, BUYERS_REMORSE 1.9%, LATE_DELIVERY 0.3%, NOT_AS_DESCRIBED 0.3% of 371 lines (20 refunded lines, ~5.4% overall)." and replied **PASS**.

**Step 5: the Supervisor briefs the Response Formatter.** `format_response(kind="data", notes=...)` receives one `notes` text merging everything it learned: the Data Ops warning, the resolved terms and dates (reported by the Architect), the metric definition and the result figures:

> WARNING (CRITICAL_DEGRADED): gold_refunds_mart has open P1 incident INC-89211 (ticket DATA-4092, IN_PROGRESS, Data Platform On-Call; channel #retail-ops-thanksgiving). The refunds ingest job (job_refunds_ingest) FAILED at 2026-12-14T08:14Z with SchemaMismatchException on refund_amount from POS_US_EAST_04. Last good load 2026-12-14T05:02Z (237 min old vs 60 min SLA). Refund figures may be stale/incomplete (esp. 08:00-11:00 EST POS spike), so return rates may be understated. refund_rate metric is UNTRUSTED until resolved. Runbook: tg-pos-refund-recovery. gold_sales_mart and dim_products are HEALTHY.
>
> Resolved: Cyber Week = 2026-11-30 to 2026-12-04 (dim_date.campaign_phase = CYBER_WEEK), filtered on order_date. Electronics = dim_products.category='Electronics'. Reason = gold_refunds_mart.refund_reason_code. Metric: line-level refund_rate = distinct processed refunded order lines (refund_status='PROCESSED') / distinct Electronics order lines (denominator 371 lines, same for every reason). Filters: is_test_transaction=0, order_status IN (COMPLETED, SHIPPED, DELIVERED); platform campaign date bounds injected. Tables: gold_sales_mart, dim_products, gold_refunds_mart. As-of 2026-12-14T09:00Z. Amounts USD (none shown). No PII.
>
> Results: DEFECTIVE_ITEM 11 lines = 3.0%; BUYERS_REMORSE 7 = 1.9%; LATE_DELIVERY 1 = 0.3%; NOT_AS_DESCRIBED 1 = 0.3%. Total 20 refunded lines of 371 = about 5.4% overall (per-reason rates sum to overall if each line has one reason). Reasons with no refunds not listed.

#### Exploratory question: "How is a customer connected to a refund?"

**Step 1: delegation to `kg_explorer`:**

> Question: "How is a customer connected to a refund?" Explore the Knowledge Graph for the Thanksgiving 2026 sales & returns campaign. Report the tables, the join path (join keys and columns) linking customers to refunds (for example via orders), the relevant columns, any related metrics or definitions, and any mandatory filters. No SQL and no rows. Do not project PII columns. Finish with an explicit list of TABLES and METRICS your findings concern.

**Step 2: what the Explorer sends back** (its own searches and schema reads stay inside its private context):

> **Path: customer → order → refund**
>
> - **Join 1:** `dim_customers` → `gold_orders_mart` (predicate `placedBy`): `gold_orders_mart.customer_id = dim_customers.customer_id`. LEFT join, many-to-one. Guest orders have NULL `customer_id`.
> - **Join 2:** `gold_orders_mart` → `gold_refunds_mart` (predicate `refundedBy`): `gold_orders_mart.order_id = gold_refunds_mart.original_order_id`. LEFT join, one-to-many.
> - **Fan-out:** the second hop multiplies rows. One order can have several refund rows, so aggregate refunds to order grain (or use COUNT DISTINCT) before joining to customers.
> - **Line-level option:** `gold_refunds_mart.order_item_id` → `gold_sales_mart.order_item_id` (`lineRefundedBy`).
>
> **Relevant columns**
> - `gold_refunds_mart`: `refund_id` (PK), `original_order_id`, `order_item_id`, `refund_date`, `refund_reason_code`, `quantity_returned`, `refund_amount`, `refund_status`, `return_channel`, `is_full_refund`.
> - `gold_orders_mart`: `order_id` (PK), `customer_id`, `order_date`, `channel_type`, `order_total`.
> - `dim_customers`: `customer_id`. Its other columns are PII and must not be projected; analyze by `customer_id`.
>
> **Mandatory filters**
> - Refunds: `refund_status = 'PROCESSED'` (auto-injected).
> - Orders: `is_test_transaction = 0`; `order_status IN ('COMPLETED','SHIPPED','DELIVERED')`; `order_date BETWEEN '2026-11-19' AND '2026-12-26'` (catalog). Your agent instructions set the campaign window to 2026-11-19 to 2026-12-13. Those instructions take precedence, so use 2026-12-13 and flag the discrepancy to the data owner.
>
> **Metrics**
> - `refund_amount`: money refunded, PROCESSED only (`SUM(gold_refunds_mart.refund_amount)`).
> - `refund_rate`: orders with at least one processed refund / orders.
> - `active_customers`, `orders_per_customer`, `revenue_per_customer` for customer-level context.
>
> **Glossary:** "Active customer" (at least one valid order in the period).
>
> TABLES: dim_customers, gold_orders_mart, gold_refunds_mart, gold_sales_mart
> METRICS: refund_amount, refund_rate, active_customers, orders_per_customer, revenue_per_customer

**Step 3: delegation to `data_ops`**, with the tables and metrics from the Explorer's last two lines:

> Check pipeline health, freshness vs SLA, open incidents (with ticket and runbook), owners and who to contact, and security classification/trust for these tables: dim_customers, gold_orders_mart, gold_refunds_mart, gold_sales_mart; and metrics: refund_amount, refund_rate, active_customers, orders_per_customer, revenue_per_customer. As-of time: 2026-12-14T09:00:00Z.

**Step 4: `format_response(kind="explore", notes=...)`.** The notes merge the Data Ops warning and the Explorer's findings, so the formatter can write the answer and put the incident first:

> WARNING (data health: CRITICAL_DEGRADED): gold_refunds_mart has open incident INC-89211 (P1, OPEN): SchemaMismatchException on refund_amount from POS_US_EAST_04. Last run FAILED at 08:14Z; last success 05:02Z, 237 min old vs 60-min SLA (as of 2026-12-14T09:00Z). Ticket DATA-4092 (IN_PROGRESS, Data Platform On-Call). Runbook: tg-pos-refund-recovery (quarantine bad records to DLQ, enable permissive casting, run manual catch-up backfill). Owner: Sarah Jenkins, Data Platform POS Squad; PagerDuty PD_TG_REFUNDS_INGEST; channel #retail-ops-thanksgiving. Refund figures are stale and the metrics refund_amount and refund_rate are UNTRUSTED until the incident closes. Other tables are HEALTHY: dim_customers (175 min old, SLA 1560), gold_orders_mart (105 min old, SLA 1560), gold_sales_mart (105 min old). Metrics active_customers, orders_per_customer and revenue_per_customer are TRUSTED.
>
> FINDINGS: A customer connects to a refund through the order: customer -> order -> refund.
> Join 1: dim_customers -> gold_orders_mart (predicate placedBy). gold_orders_mart.customer_id = dim_customers.customer_id. LEFT join, many-to-one. Guest orders have NULL customer_id.
> Join 2: gold_orders_mart -> gold_refunds_mart (predicate refundedBy). gold_orders_mart.order_id = gold_refunds_mart.original_order_id. LEFT join, one-to-many.
> Fan-out: One order can have several refund rows, so aggregate refunds to order grain (or use COUNT DISTINCT) before joining to customers.
> Line-level option: gold_refunds_mart.order_item_id -> gold_sales_mart.order_item_id (lineRefundedBy). gold_sales_mart is line grain.
> Relevant columns: gold_refunds_mart: refund_id (PK), original_order_id, order_item_id, refund_date, refund_reason_code, quantity_returned, refund_amount, refund_status, return_channel, is_full_refund. gold_orders_mart: order_id (PK), customer_id, order_date, channel_type, order_total. dim_customers: customer_id (other columns are PII and must not be projected; analyze by customer_id only).
> Mandatory filters: refunds refund_status = 'PROCESSED' (auto-injected). Orders: is_test_transaction = 0; order_status IN ('COMPLETED','SHIPPED','DELIVERED'); catalog order_date window is 2026-11-19 to 2026-12-26, but the agent instructions set the campaign window to 2026-11-19 to 2026-12-13, and that takes precedence. Flag this discrepancy to the data owner.
> Metrics: refund_amount = SUM(gold_refunds_mart.refund_amount), PROCESSED only. refund_rate = orders with at least one processed refund / orders. Customer context: active_customers, orders_per_customer, revenue_per_customer. Glossary: Active customer = at least one valid order in the period.
> Security: dim_customers is PII_RESTRICTED (contact Priya Nair, #ask-identity-data). Orders, refunds and sales marts are CONFIDENTIAL_FINANCIAL.
> TABLES: dim_customers, gold_orders_mart, gold_refunds_mart, gold_sales_mart. METRICS: refund_amount, refund_rate, active_customers, orders_per_customer, revenue_per_customer.

#### Summary: who sees what

| Piece of information | Supervisor | `sql_architect` / `kg_explorer` | `data_ops` | Formatter |
|---|---|---|---|---|
| User's question | yes | only if copied into its description | only if copied | yes, as an argument |
| `kg_search` hits, schemas, metric definitions | **no** | yes (their own tool results) | no | no |
| Resolved dates, metric, columns | only via the subagent's report | yes | no | yes, in `notes` |
| SQL | yes, from the Architect's reply | writes it | no | via the result rows |
| Table health and incidents | yes, from the Data Ops reply | no | writes it | yes, in `notes` |
| Result rows | yes, from `run_database` | no | no | yes |

### Which tool tokenizes, and who uses it

| Tool | Used by | How it matches |
|---|---|---|
| `kg_search` | KG Explorer, Data Ops | steps 3 to 5 above: keywords scored over every node's text |
| `resolve_term` | SQL Architect | **no splitting into keywords.** The whole phrase is normalised (`_norm` + `_singular`) and compared with each node's text as *exact* or *partial* (whole phrase at word boundaries). That is why "Thanksgiving week" resolves as a unit |
| `get_sample_queries` | SQL Architect | splits the question into keywords with its own stop list and ranks each saved sample by the share of keywords found in the sample's question and SQL (top 3) |
| `get_table_schema`, `get_metric`, `find_join_path`, `kg_neighbors` | KG Explorer, SQL Architect (not the Supervisor) | exact name lookup, no search |

So the SQL Architect has no `kg_search` at all; it relies on `resolve_term`, which is stricter. That is also why synonyms in the catalog matter so much: both tools only know the words that are written down in the graph.

---
# How `kg_search` finds things (no vectors involved)

`kg_search` does **not** use embeddings or a vector index, and nothing is vectorized. It is plain keyword matching with a hand-written scoring rule, run over a graph small enough (a few hundred nodes per agent) to scan completely on every call. In `KnowledgeGraph.search` (`app/graph.py`):

**1. "Tokenize the query"** means cut the question into clean keywords:
- lowercase it and split it into words;
- drop short words (2 letters or fewer) and filler words such as *the, what, which, have, our, any, all, how, tables, data*;
- reduce plurals to singular, so "returns" becomes "return".

*"what do we have on returns?"* → `["return"]`.

**2. "Score every node"** means loop over every node in the graph. Each node has searchable text: its **name**, its **synonyms and aliases**, its **value synonyms** (for example "online" → `WEB`), and text fields such as description, definition, formula, SQL, entity and sample question. For each keyword and each text field:

| Match | Points |
|---|---|
| keyword equals the whole name, synonym or value | **6** |
| keyword equals a whole description, definition or other text field | 2 |
| keyword starts a word inside a name or synonym | 3 |
| keyword starts a word inside a table description | 4 |
| keyword starts a word inside any other text | 1 |

A node's score is the sum over all its matches, and the tool returns the **top 12** with the reason each matched (`matched`).

**Real output** (agent `thanksgiving_sales`):

```
query: "what do we have on returns?"        → keyword: return
  10  Filter        store_return        name + sql + synonym "in-store return"
  10  GlossaryTerm  Return window       name + definition + synonym "return policy"
   9  Metric        refund_rate         synonyms "return rate", "returns rate", "percentage returned"
   8  Column        refund_reason_code  description "Why the item was returned" + synonyms
   7  Column        quantity_returned   name + synonym "returned units"
```

Note that `refund_rate` and `refund_reason_code` were found even though their names do not contain "return": they match through their **synonyms**.

**What this means in practice**
- It matches **words and word prefixes, not meaning**. "money back requests" finds only `mail_return` (via "mailed back"), `refund_amount` (via the synonym "returned money") and weaker hits, and misses the core refund tables. A paraphrase with no synonym or shared word will not be found.
- Typos do not match.
- **Synonyms are therefore the main lever** for search quality. Every synonym added in the Catalog directly improves `kg_search`, `resolve_term` and the SQL Architect's term resolution.
- The same family of approach is used elsewhere: `resolve_term` uses exact or partial string matches, and `get_sample_queries` ranks samples by word overlap with the question. Neither uses vectors.

**If we ever want meaning-based search:** embed each node's text once, store the vectors, and add a nearest-neighbour step, or blend it with these keyword scores. It is cheap at this graph size. It adds a model dependency and makes results less predictable for exact names, so a hybrid (keyword + vector) would be the usual choice. This is not built.
