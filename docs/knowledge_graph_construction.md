# The Knowledge Graph: how it is built, queried and displayed

This is the reference for the agent's Knowledge Graph (KG). It has three parts:

1. **Build**: how the ontology YAML and the catalog/agent JSON files become an in-memory graph.
2. **Query**: how the agents use that graph (and what they do *not* use it for).
3. **Display**: how the UI filters and draws it (no graph library: our own SVG code; NetworkX is backend-only).

```
FILES ON DISK                       BACKEND (Python, in memory)                         BROWSER (JavaScript)
ontology (database) ──parse──►  ontology dict (classes, relations)
catalog (database) ──┐
agent config (database) ┼─effective()─► effective config ─┐
data/platform/live  ─┘                                  ├─► KnowledgeGraph = NetworkX MultiDiGraph ──┬─► agent tools (Part 2)
                                                        │                                             └─► to_json() ─HTTP─► filter → layout → SVG (Part 3)
```

The KG holds **metadata only**. Table rows stay in SQLite and are fetched with SQL. Nothing about the KG is stored: it is compiled on demand.

---

# Part 1: Build

## 1.1 Inputs: which file feeds which relations

Each input lives in its own file. The last column shows the relations (edges) that file is responsible for; the full rules are in the relations table in 1.4.

| Input | File | What it holds | Relations built from it |
|---|---|---|---|
| Ontology | the ontology (`ontology_versions`) | The allowed classes and relations | none (it only validates) |
| Catalog: tables | `catalog_tables`, `catalog_columns`, `catalog_filters` | columns (with PII flag), filters, table classification, `ops` (owner, team, slack, job) | `hasColumn`, `hasFilter`, `hasClassification`, `ownedByBusiness`, `maintainedByPlatform`, `notifiesChannel`, `materializedBy` |
| Catalog: joins | `catalog_joins` | named joins between two tables | `joinsTo` |
| Catalog: measures | `catalog_measures` | metric formulas and the tables they need | `dependsOn` |
| Catalog: glossary | `catalog_glossary` | business terms, definitions, table tags | `relatesToTable`, `refersTo` |
| Catalog: jobs | `catalog_jobs` | pipelines with cron and timezone | `governedBy` (and the Job and Schedule nodes) |
| Catalog: settings | `catalog_settings` | security levels and their rules | none (rules become properties of SecurityClassification nodes) |
| Agent config | `agents.config` | `tables` (selection), `disabled`, `extras` (agent-only filters, measures, joins, glossary), `samples` | selects and trims everything above; `extras` feed the same relations as their catalog counterparts; `samples` feed `usesTable` |
| Live feed | `platform_state` (live) | job status, incidents, tickets, runbooks (simulated) | `hasExecutionIncident`, `trackedIn`, `mitigatedBy`, `escalatesTo` |

## 1.2 Ontology: YAML → in-memory dict (`app/ontology.py`)
`parse()` reads the YAML and returns `{classes: [{name, group, description, core}], relations: [{name, domain, range, description, core}]}`, rejecting a file that has unknown groups, relations pointing at missing classes, or missing **core** classes/relations (the ones the builder code needs). Older files are auto-upgraded when a release adds a core item (the previous version is kept in `data/ontology.history/`).

## 1.3 Effective configuration (`catalog.effective`)
`catalog.effective(agent)` is a Python function (`app/catalog.py`), not a file or a part of the graph. The catalog is global and an agent is only a selection of it, so this function merges the two into one working dictionary, the *effective configuration*. The graph builder, the agent tools, the SQL guard, governance and evals all read that dictionary, never the raw files. It decides which catalog items exist for this agent, and so which nodes and edges can be built:

1. Keep the selected tables that exist in the catalog.
2. Per table: drop disabled columns; keep filters (a disabled non-mandatory filter is dropped, a mandatory one never is) plus the agent's own; keep ops metadata.
3. Measures: those whose tables are **all** selected, minus disabled, plus the agent's own.
4. Joins: those with **both** tables selected, minus disabled, plus the agent's own.
5. Glossary: terms tagged to **any** selected table, minus disabled, plus the agent's own.
6. Jobs referenced by the selected tables; security levels and governance rules.

How each of these rules gates an edge is listed per relation in 1.4.

## 1.4 Class structure

### Ontology classes (node types)
Groups drive colour and layout: **data** (indigo), **semantic** (green), **ops** (amber), **gov** (slate).

| Class | Group | Node id | Created from | Main properties |
|---|---|---|---|---|
| Table | data | `t:<table>` | each selected table | fqn, kind, entity, rows, primaryKey, description, classification |
| Column | data | `c:<table>.<column>` | the columns layer, or on demand when a glossary term needs it | table, type, description, synonyms, valueSynonyms, pii |
| Filter | data | `f:<table>.<name>` | catalog filters and the agent's own | table, type (mandatory/semantic), sql, aliases |
| Metric | semantic | `m:<name>` | measures with all tables selected, plus the agent's own | formula, synonyms, description, requiredTables, sql |
| GlossaryTerm | semantic | `g:<term>` | terms tagged to a selected table, plus the agent's own | definition, synonyms |
| SampleQuery | semantic | `sq:<index>` | the agent's samples | question, sql |
| Job | ops | `j:<id>` | jobs referenced by selected tables (or by a live incident) | name, engine, live status |
| Schedule | ops | `s:<cron>\|<tz>` | each job's schedule | cron, timezone |
| Incident | ops | `i:<id>` | live feed, for jobs present in the graph | severity, status, error, ticket, runbook, channel |
| Ticket | ops | `tk:<key>` | live feed | system, summary, status, assigned team |
| Runbook | ops | `rb:<id>` | live feed | url, action summary |
| DomainOwner | gov | `ow:<owner>` | table ops metadata | name |
| PlatformTeam | gov | `pt:<team>` | table ops metadata | |
| NotificationChannel | gov | `ch:<channel>` | table ops metadata and incidents | |
| SecurityClassification | gov | `x:<code>` | table classification; PII columns | rules |

The Ontology page is a **pure schema**: it draws only these classes and the relations between them. It shows no catalog data: no table names, no domain-entity labels (Order, Refund…), no instance counts. Those live in the Catalog and in each agent's Knowledge graph.

### Relations (edge types) and the files they are built from

| Relation | From → To | Built from (file → field) | Created when |
|---|---|---|---|
| `hasColumn` | Table → Column | `tables/<t>.json` → `columns` | a column node is created |
| `hasFilter` | Table → Filter | `tables/<t>.json` → `filters`; agent `extras.filters` | the table has a filter |
| `joinsTo` | Table → Table | `joins.json` (`from`, `to`, `clause`, `type`, `card`); agent `extras.joins` | **both** tables are selected; the edge label is the join's readable name |
| `dependsOn` | Metric → Table | `measures.json` → `tables`; agent `extras.measures` | for every table a measure needs; the measure exists only if **all** its tables are selected |
| `usesTable` | SampleQuery → Table | agent config → `samples[].sql` | a selected table's name appears in the sample's SQL |
| `refersTo` | GlossaryTerm → Column | `glossary.json` → `def` text; agent `extras.glossary` | the definition mentions a column name of a selected table |
| `relatesToTable` | GlossaryTerm → Table | `glossary.json` → `tables`; agent `extras.glossary` | the term is tagged to a selected table (a term is kept if **any** of its tables is selected) |
| `materializedBy` | Table → Job | `tables/<t>.json` → `ops.job`, job from `jobs.json` | the table has a job; also added from the live feed when an incident anchors its job |
| `governedBy` | Job → Schedule | `jobs.json` → `cron`, `tz` | every job |
| `hasExecutionIncident` | Job → Incident | the live feed → `incidents` | the incident's job is in the graph |
| `trackedIn` | Incident → Ticket | the live feed → `tickets` | per incident |
| `mitigatedBy` | Incident → Runbook | the live feed → `runbooks` | per incident |
| `escalatesTo` | Incident → NotificationChannel | the live feed → incident `channel` | the incident has a channel |
| `hasClassification` | Table or Column → SecurityClassification | table: `tables/<t>.json` → `ops.classification` (falls back to `classification`); column: `columns[].pii`; level rules from `settings.json` | the table has a classification; a PII column links to `PII_RESTRICTED` |
| `ownedByBusiness` | Table → DomainOwner | `tables/<t>.json` → `ops.owner` | the table has an owner (else a warning) |
| `maintainedByPlatform` | Table → PlatformTeam | `tables/<t>.json` → `ops.team` | the table has a team (else a warning) |
| `notifiesChannel` | Table → NotificationChannel | `tables/<t>.json` → `ops.slack` | the table has a Slack channel |

In every row, the catalog item is first scoped to the agent by `catalog.effective` (1.3): disabled items are dropped, agent-only `extras` are added, and an edge needs its endpoints to be selected.

The authoritative list is always the ontology (`ontology_versions`).

## 1.5 Build steps (`KnowledgeGraph._build`)
The graph is a NetworkX `MultiDiGraph` (several edges may join the same two nodes). Each node stores `cls`, `label`, `sub`, `props`; each edge stores `rule`, `label` and, for `joinsTo`, the clause, type, cardinality and notes.

1. Table nodes. 2. `joinsTo` edges. 3. Columns. 4. Filters. 5. Metrics, SampleQueries, GlossaryTerms. 6. Jobs and Schedules, then classification, owner, team and channel per table. 7. Incidents, Tickets, Runbooks, plus each job's live status.

The **ops** and **live** layers are independent: a live incident brings its job (and the table→job link) along as an anchor even when the ops layer is off. A *layer* is just a switch in the builder (`cols`, `filters`, `sem`, `ops`, `live`); agents always use the full graph.

## 1.6 Validation (`KnowledgeGraph._validate`)
- **Violations**: a node class or relation not in the ontology, or an edge whose ends do not match the relation's domain and range.
- **Warnings**: a table with no owner or team, a join referencing a table that does not exist for the agent, an agent-only glossary term not tied to any selected table.

## 1.7 When it is (re)built
- **Agents:** `get_agent` caches one compiled agent (with its KG) per agent, keyed by `agent config hash | catalog fingerprint | ontology fingerprint | live-feed fingerprint`. Any change to one of them rebuilds it on the next question.
- **UI:** the Knowledge graph tab and the ontology preview compile fresh on every request.

## 1.8 Code map

| Module | Responsibility |
|---|---|
| `app/ontology.py` | Load, validate, save with history, upgrade; protected core classes and relations |
| `app/catalog.py` | Read/write the catalog; `effective()`; migration |
| `app/graph.py` → `KnowledgeGraph` | `_build`, `_validate`, `to_json`, and the query methods in Part 2 |
| `app/graph.py` → `build_ontology` | The schema-level graph for the Ontology page |
| `app/tools.py` | The agent tools; `make_tools(cfg, kg)` |
| `app/agents.py` | Builds each deep agent with its KG and tools |

---

# Part 2: Query (how the agents use it)

## 2.1 The agent has tools, not the schema
During a question the agent never opens the catalog, the feed or the YAML to explore. It has a system prompt, tool descriptions, and the results of the tools it calls. The class and relation names it learns (`Table —materializedBy→ Job`) arrive inside tool results. **The ontology is not in the agent's prompt** and there is no tool to list it; it acts earlier, shaping and validating the graph.

| Agent | Tools |
|---|---|
| Supervisor | `run_database`, `evaluate_result`, `format_response` (plus delegation and planning). **No KG tools** |
| SQL Architect | `get_sample_queries`, `resolve_term`, `get_table_schema`, `get_metric`, `find_join_path`, `validate_sql` |
| KG Explorer | `list_tables`, `kg_search`, `kg_neighbors`, `get_table_schema`, `get_metric`, `find_join_path` |
| Data Ops | `check_table_health`, `get_table_ops`, `kg_neighbors`, `kg_search` |

## 2.2 What each tool reads

| Tool | Reads |
|---|---|
| `kg_search`, `kg_neighbors`, `resolve_term`, `find_join_path` | the **NetworkX graph** |
| `get_metric` | the effective config (measure definition) + the graph (join paths between its tables) |
| `get_table_schema`, `list_tables`, `get_sample_queries` | the effective config (same JSON data, as dictionaries, not the graph) |
| `check_table_health`, `get_table_ops`, and the health gate inside `run_database` | the effective config **plus the live feed file, re-read on every call**, so health is never stale |
| `validate_sql`, `run_database` | the effective config for guardrails, then **SQLite** for the numbers |

## 2.3 How the graph tools work

- **`kg_search(query)`**: tokenizes the query, scores every node on its label, synonyms/aliases, value synonyms and text fields (name and synonym hits weigh most; a table's description counts extra), returns the top 12 with why they matched. Used for exploratory questions ("what do we have on returns?").
- **`resolve_term(term)`**: maps a business word to schema. Walks the nodes and returns typed matches, exact before partial: a metric, a glossary term, a semantic predicate (`digital` → its SQL), a value synonym (`electronics` → `category = 'Electronics'`), a column, or a table.
- **`find_join_path(a, b)`**: builds an undirected graph of the `joinsTo` edges, takes the shortest path, and for each hop returns the clause, join type and cardinality. It flags a **fan-out** when a hop is traversed against its many-to-one direction (or is one-to-many or many-to-many), with advice to aggregate first.
- **`kg_neighbors(node, depth)`**: finds a node by id, label or search, returns its properties and its relations (up to two hops), e.g. `INC-89211 —hasExecutionIncident← job_refunds_ingest ←materializedBy— gold_refunds_mart`.

## 2.4 Two typical paths

**Exploratory / operational question** ("INC-89211 is impacting which table and which job manages it?"): the supervisor delegates to the KG Explorer, which calls `kg_neighbors` on the incident and reads the relations (incident ← job ← table); Data Ops then checks health and the answer is formatted. No SQL.

**Data question** ("electronics return rate in Thanksgiving week"):
1. SQL Architect: `get_sample_queries`, `resolve_term` for each business word, `get_metric`, `get_table_schema`, `find_join_path`, then `validate_sql`.
2. Data Ops: `check_table_health` on exactly the tables used (reads the live file).
3. Supervisor: `run_database` (SQL guard, mandatory filters injected, SQLite), then `evaluate_result`.
4. `format_response` writes the answer; the server attaches the SQL, rows and a health badge.

---

# Part 3: Display (how the UI draws it)

## 3.1 The rendering stack

**In one sentence:** every node and edge you see on screen is SVG markup generated by our own JavaScript from the JSON the API returns.

| Who | Does what |
|---|---|
| Backend (FastAPI) | Returns JSON only: a list of nodes (id, class, label, properties) and a list of edges (from, to, relation). It draws nothing. |
| Browser JavaScript | Computes where each node goes (layout), filters by the selected classes, and builds the SVG markup: a rounded rectangle plus text per node, a curved path with an arrowhead per edge, then puts it into the page. |
| The browser itself | Draws that SVG natively. Nothing is an image: each node is a real element in the page (`<g class="gnode">`), so you can inspect it in the browser's developer tools (Elements tab). |
| Interaction | Drag, pan, zoom, click-to-select and the class filtering are all our own JavaScript, which regenerates the SVG on each change. |

Details:

- **No graph library.** There is no viz.js, D3, Cytoscape or Graphviz. The whole UI is one file, `ui/index.html`, and the graph is **our own JavaScript that writes SVG markup**.
- **NetworkX is backend-only.** It builds the graph and answers tool queries. It is not used for layout or drawing.
- **The backend only serves data.** FastAPI returns plain JSON; the browser does the layout and the drawing.

```
NetworkX graph ──to_json()──► {nodes:[…], edges:[…], violations, warnings}
        GET /api/agents/{id}/graph          (agent graph)
        GET /api/ontology                   (the schema: classes and relations, a plain dict built by build_ontology)
                         │ HTTP/JSON
                         ▼
 browser:  decorate() → filter by class → layout() → draw() = SVG string → #vp.innerHTML
```

## 3.2 The Knowledge graph tab: ontology selection and filtering
1. **Fetch once.** `initGraph` requests the agent's *full* graph (all layers on) plus `/api/ontology` (for the class list).
2. **Decorate.** `decorate()` assigns each node a colour from its group, a size, and resolves each edge's endpoints to node objects.
3. **Class list.** `renderKgClasses` shows every ontology class as one flat checkbox with its colour dot and instance count. The selection is a Set per agent (`ui.kgSel[agent]`); by default everything except Column is on.
4. **Filter.** `drawKg` keeps the nodes whose class is selected and the edges whose **both ends** are visible, then redraws. This runs entirely in the browser: ticking a box does not call the server, and every box works on its own. *Select all* and *Clear all* just replace the Set.
5. **Positions are remembered.** Each node's position is kept by node id (`ui.pos`), so showing or hiding a class does not shuffle the rest; nodes appearing for the first time are placed next to a visible neighbour. The view re-fits after each selection change.

## 3.3 Layout
- **Agent graph: force-directed (`layout`)**, written by hand: nodes repel each other, edges act as springs (rest length 230 px), a gentle pull towards the centre keeps stragglers in; 300 iterations for a fresh layout, 90 when only new nodes move. Nodes you have dragged stay put.
- **Ontology page: lane layout (`laneLayout`)**: one vertical lane per group (entities, data, semantic, ops, governance), the most connected class in the middle of its lane. Deterministic and tidy, and still draggable.

## 3.4 Drawing (`initGraphModel.draw`)
Each redraw builds one SVG string and assigns it to `#vp` (a `<g>` that carries the pan and zoom transform):
- **Edges** are quadratic curves clipped to the node boxes, coloured by the source node's group, with an arrowhead; parallel edges get a perpendicular offset; self-loops are drawn as a small loop.
- **Nodes** are rounded boxes with the label and sub-label; incidents have a dashed outline.
- **Selection**: clicking a node dims everything except its neighbours and shows the relation labels on its edges; the details panel lists its properties and relations.
- **Edge labels** are off by default (they clutter) and can be turned on.
- **Interaction** is plain pointer events: drag a node, drag the background to pan, mouse wheel to zoom, *Fit to screen* and *Re-layout* buttons.

## 3.5 The Ontology page
A separate, simpler flow, and a **pure schema**: `/api/ontology` returns the YAML text and a graph of the 15 classes and the relations between them (`build_ontology`, a plain structure; NetworkX is not involved). Nothing from the catalog appears on it. Layout is the lane layout (3.3). Editing the YAML posts it to `/api/ontology/preview` on every pause in typing, which returns the validation errors or the new graph plus the per-agent impact (this check does build each agent's KG with the candidate ontology, but only to count violations); the page redraws from that response. *Apply* writes the file.

---

# Part 4: Known limitation: the ontology constrains, the builder decides

The ontology **validates** what the graph contains but does **not generate** it. The mapping from catalog fields to classes and relations is code in `KnowledgeGraph._build`.

- Editing the YAML can rename or describe classes, change groups, tighten or relax a relation's domain and range, and add new classes and relations as vocabulary. Tightening a rule surfaces violations in agents' graphs (the editor previews which agents).
- **Adding a class or relation in the YAML does not create instances.** Nothing in the catalog feeds it until the builder is extended, so it appears on the Ontology page with zero instances.
- Core classes and relations cannot be deleted; saving a YAML without them is rejected.
- A new kind of catalog item (say, a "Data product") needs three things: the class and relations in the YAML, a catalog structure that stores it, and builder code that turns it into nodes and edges.

Possible future direction: a declarative mapping (catalog field → class, relation) so the ontology can drive generation. Not built.

---

# Part 5: Open items

Deliberately left for later (the assistant will keep raising the first one):

1. **Ontology-driven generation** (Part 4): decide whether the ontology should generate graph content through a declarative mapping.
2. **Ontology in the agent's context**: give the agent the class/relation schema (prompt or an `ontology` tool) so it can plan graph queries from it.
3. **Graph database**: the tools sit in front of the graph, so NetworkX could be replaced by Neo4j or similar (one multi-hop Cypher query instead of several tool calls); worth it at larger scale or for sharing.
4. Admin mode is a UI switch only; no authentication or roles yet.
5. No column re-sync when the database schema changes; no "promote an agent-only item to the catalog"; no delete-table in the Catalog UI.
6. Join names (`usedPromo`, `soldAt`…) are free text, not a controlled vocabulary.
7. External MCP servers are stored but not connected; the live feed is simulated.
