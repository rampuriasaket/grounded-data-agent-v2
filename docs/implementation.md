# Implementation notes

What was built from the planning docs, and where it deliberately differs.

## Flow of a data question

```
Supervisor ──► sql_architect         resolves terms and dates itself: resolve_term, get_metric, get_table_schema, find_join_path → validate_sql (never executes)
           ──► data_ops subagent      check_table_health on exactly the tables/metrics the architect used (static ops + live feed)
           ──► run_database          sqlguard (read-only, allowed tables, PII, mandatory filters, LIMIT); attaches governance warnings
           ──► evaluate_result       single-turn Haiku rubric gate (grain/fan-out, sanity, answers the question)
           ──► format_response       Response Formatter (single-turn Haiku): writes the user-facing answer from the actual rows + governance warnings + notes
           ──► final answer          the formatter's text; SQL, rows, badge and the Sources list are attached by the server from tool artifacts
```

The Supervisor holds **no Knowledge Graph tools**; every lookup belongs to a subagent (`ROLE_TOOLS` in `app/agents.py`). Exploratory questions (“what do we have on returns?”, “how is X connected to Y?”) go to the `kg_explorer` subagent, which searches and reads the graph over several steps with no SQL and then hands its `TABLES:`/`METRICS:` to `data_ops`; operational questions go straight to `data_ops`. The full step-by-step flow, with real traces, is in [`question_flow.md`](question_flow.md). Follow-ups work because each chat session is a LangGraph thread (SQLite checkpointer in `data/checkpoints.db`).

## Layers: ontology, catalog, agents

> The step-by-step build of an agent's Knowledge Graph, its class structure and the known limitation are in [`knowledge_graph_construction.md`](knowledge_graph_construction.md).

```
Ontology (global YAML, admin-edited)  ──  the kinds of things and the relations allowed between them
        │ every graph is validated against it
Catalog (global JSON, admin-edited)   ──  everything tied to a table, defined once
        │ agents select tables from it
Agent (JSON, per agent)               ──  selected tables + instructions + guardrails + disabled items + agent-only additions
        │ expanded by catalog.effective()
Knowledge Graph (in memory, per agent)──  ontology applied to the agent's effective knowledge + the live feed
```

* **Ontology:** stored as YAML text in the app database (`ontology_versions`; the newest row is current, older rows are history) (classes + relations). The Ontology page (home) shows it as a wide lane graph with an admin YAML editor: live preview, validation, an "impact on agents" check (which agents' graphs would break), Apply, and history in `data/ontology.history/`. Core classes/relations used by the graph builder cannot be removed.
* **Catalog:** stored in the app database (`catalog_tables` with a unique id per table, `catalog_columns`, `catalog_filters`, `catalog_joins`, `catalog_measures`, `catalog_glossary`, `catalog_jobs`, `catalog_settings`; every row also has an `extra` column so nothing unknown is ever lost). A table has (description, kind, entity, classification, columns with synonyms/PII, filters, operations metadata), `joins.json`, `measures.json`, `glossary.json` (every term tied to tables), `jobs.json`, `settings.json`. Catalog page: browse and (admin) edit; "register" database tables that are not in the catalog yet.
* **Table-level reference views:** each catalog table page also shows, read-only, the measures, glossary terms and joins tagged to it, and its job (with what else that job builds). They are stored once in the global lists; the tags (`tables` on a measure or term, `from`/`to` on a join, `ops.job` on a table) drive the views, and every item has a link that jumps to its global entry for editing. The Jobs tab lists which tables each job builds.
* **Agent config** is now small: `tables` (names), `disabled` (ids per kind), `extras` (agent-only filters, measures, joins, glossary), plus instructions, guardrails, samples, evals, MCP servers. Rules: inherited items are read-only; an agent can **disable** one (never a mandatory filter) or **add its own**. A join appears only when both its tables are selected; a measure when all its tables are; a glossary term when any of its tables is. Disabled columns can never be queried (the SQL guard blocks them, including via `SELECT *`).
* **`catalog.effective(agent)`** expands that into the working configuration consumed by the graph, tools, SQL guard, governance and evals, so none of those changed shape. Agents are rebuilt when the agent file, the catalog or the ontology changes.
* **Instruction precedence:** platform guardrails in code (PII, read-only, mandatory filters, table access) > agent instructions > catalog definitions > defaults. The prompts state that agent instructions are the final authority in a conflict (which also means contradictory instructions override the default "answer with a warning" behaviour: keep them consistent).
* **Admin mode:** a UI switch that sends `X-Admin: 1`; the API rejects ontology/catalog writes without it. There is no authentication yet, so roles can replace the switch later.
* **Migration:** `catalog.migrate_agents()` (run at startup) converted the former per-agent copies into references, keeping `config.pre-catalog.json` next to each agent, and turned anything not in the catalog into agent-only additions.

## Business logic, samples and evals (agent config)

* **Metrics tab = 3 simple things (inherited from the catalog, plus the agent's own):** (1) Filters (semantic = words mapped to SQL, mandatory = always applied; edited as one flat list over all tables), (2) Samples (question + SQL, retrieved by similarity and handed to the SQL Architect as few-shot examples via `get_sample_queries`; also `SampleQuery` nodes in the Knowledge Graph), (3) Measures (a measure is a number plus how to measure it). Each has name, description, synonyms. New items are added at the top. *Dimensions were removed as a capability (see below): a column's own synonyms do the same job.*
* **Evals** (`app/evals.py`, Evals tab): per-agent regression/drift monitoring, separate from the in-run `evaluate_result` gate. A case is a question plus the ground-truth SQL. Running it asks the *real agent* the question in a fresh thread and compares the **result set** of the agent's final query with the result of the ground-truth SQL (run through the same guardrails): column matching ignores names and order, tolerates percent-vs-fraction and rounding, allows extra columns. Output per question: PASS / PARTIAL / FAIL / ERROR, a 0-100 confidence (80% result match, 20% ground-truth tables used), notes, side-by-side rows and SQL, and run history (SQLite `eval_runs`/`eval_results`). **Drift attribution:** ground truth changed = the data moved; agent output changed while truth is the same = instruction / ontology / model drift. Cases run 3 in parallel. Keep eval questions different from Samples, otherwise the agent just copies the answer.
* **Tools & MCP tab:** lists the built-in tools and stores external MCP server definitions (`mcp_servers` in the config). They are not connected yet.

## Ontology vs Knowledge Graph

* **Ontology** (`build_ontology`): classes (Table, Column, Filter, Metric, GlossaryTerm, SampleQuery, Job, Schedule, Incident, Ticket, Runbook, DomainOwner, PlatformTeam, NotificationChannel, SecurityClassification), and the allowed relations between them. It is a pure schema: the Ontology page shows no catalog data (no table names, entity labels or instance counts).
* **Knowledge Graph** (`KnowledgeGraph`): instances compiled from the agent's configuration plus the live feed (both in the database) on every call, so any settings change shows up immediately. It is validated against the ontology (violations = wrong relation types; warnings = missing owner, join to a non-existent table, classification mismatch). Metadata only: rows stay in SQLite.
* Both are NetworkX `MultiDiGraph`s held in memory; the agents never read YAML/JSON directly, only tool results.

## Dimensions were removed (decision, 2026-11-05)

A *dimension* (a named column to slice measures by) was removed as a capability: data, graph class, tool match kind, UI and ontology entries. Reason: for plain columns it duplicated the column's own synonyms. Of 21 dimensions, 18 added nothing beyond them, and Test123 gave identical answers (3 of 3 runs) with its dimensions disabled; "refund reason" resolved straight to `gold_refunds_mart.refund_reason_code`. Measures stay because they carry a formula. A dimension may come back later for derived slices (year from a date, month from a date) or a curated "sliceable by" list. A backup of the project before the removal is in `../grounded-data-agent-backups/`.

## Deviations from the planning docs (and gap fixes)

| Planning doc | Implementation |
|---|---|
| Mandatory filters left to the SQL author (scenarios 1 and 4 forgot them) | Injected into the SQL AST by `sqlguard` (WHERE, or ON for LEFT joins), idempotently |
| `net_sales` summed gross after a one-to-many join (fan-out) | Marts at two grains (`gold_orders_mart` order, `gold_sales_mart` line); metric definitions carry canonical CTE SQL; join paths warn on fan-out; evaluator checks grain |
| `refund_rate` defined two ways | One definition: order level, and a line-level variant for product cuts, both in the metric config |
| `ImpactPropagation` referenced a missing `dependsOn` | `Metric dependsOn Table` edges; `governance.metric_trust` returns TRUSTED / CAVEAT / UNTRUSTED |
| Owner, team, classification were string literals | Real graph nodes and edges (DomainOwner, PlatformTeam, NotificationChannel, SecurityClassification) |
| `maintainedByPlatform` / `notifiesChannel` on Job/Incident | Start from Table (the owner/team/channel are stored per table); `hasClassification` also applies to Column |
| SLA 120 min vs a daily cron | SLAs set per pipeline cadence (hourly 60, daily 1560, weekly 10200) |
| No user/role concept | Still none: guardrails are per agent (`blockPii`, `requireGovernance`, `injectFilters`, `maxRows`) |
| Response Formatter as an LLM tool | Implemented as `format_response`: a single-turn formatter fed the real result rows, so numbers cannot drift; the server attaches SQL/rows/badge/sources deterministically. The supervisor only replies "Done." |
| Governance gate refused answers on critical incidents | Default is **warn**: the query always runs and the incident (id, severity, ticket, impact, last good load) is shown as a warning with the numbers; the server appends a warning if the model forgets. Per agent, `guard.governanceMode: "block"` restores refusing (with an explicit user override) |
| Live ABox (job status, incidents) later | the `platform_state` table (key `live`), a simulated feed with two open incidents; the home page can resolve/reopen them to watch agents unblock |

## Data (`data/retail.db`, deterministic seed 2026)

Story: a US specialty retailer, Thanksgiving 2026 campaign, orders 2026-11-19 to 2026-12-13, platform as-of 2026-12-14 09:00Z.

* raw: `raw_customers` 2.6K, `raw_products` 406, `raw_stores` 25, `raw_orders` 4.8K, `raw_order_items` 11.4K, `raw_returns` 571, `raw_inventory_snapshots` 4.6K, `raw_promotions` 14, `raw_ad_spend` 2.3K
* conformed: `dim_customers` (PII), `dim_products`, `dim_stores`, `dim_promotions`, `dim_date` (holiday flags, campaign phases)
* marts/facts: `gold_orders_mart`, `gold_sales_mart`, `gold_refunds_mart`, `fact_inventory_snapshot`, `fact_ad_spend`
* deliberate mess so filters matter: QA test orders, cancelled/pending orders, pending/rejected refunds, guest checkouts (NULL customer), Thanksgiving Day closed stores.

## Agents (the `agents` table: registry columns + one JSON configuration document)

`thanksgiving_sales` (8 tables), `store_ops` (6), `customer_loyalty` (5, PII-heavy), `marketing_promotions` (5, stale ad-spend incident → DEGRADED caveats). Live incidents: INC-89211 (P1, refunds ingest → blocks refund metrics) and INC-89304 (P3, ad spend delayed → caveat).

## Known limitations / next steps

* No auth or roles; the Anthropic key is read from `.env` only.
* The live feed is simulated; swap `load_live()` for real Databricks/PagerDuty/Jira clients.
* A question typically takes 20 to 60 s (several model calls). Data Ops runs on Haiku; the supervisor may run data_ops and the architect in parallel on follow-ups, the code gate still protects against blocked tables.
* The column list of a table is introspected when an agent is created; use the UI to edit descriptions, but schema drift needs a re-sync (not built).
* The KG view is dense around hub tables; use the layer toggles.


## Storage (the app database)
One SQLite file, `data/agents.db`, holds everything the app manages (see `app/db.py`). Schema changes are numbered migrations applied at startup and recorded in `schema_migrations`, so an existing database upgrades in place. `catalog.load()` and the agent config readers return the same plain dicts as when state was files, so the graph, tools, SQL guard and evals are unchanged. The first start after the move imports the old JSON/YAML once (`app/importer.py`, lossless, re-runnable) and moves the originals to `data/_legacy_json/<timestamp>/`. Each catalog table also links to the connection it lives on, which the Catalog list shows as an engine tag (sqlite, postgres).
