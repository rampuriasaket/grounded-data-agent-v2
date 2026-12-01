# From the ontology to the context graph: life cycle

How an agent's context graph (CG) is built from the config tables, validated against the ontology, saved, kept in step, and loaded by a chat.
This replaces the earlier in-memory, per-server cache. Terms are defined in `docs/domain_agent_maturity_model.md`.

## The idea in one paragraph

The **builder** (code) turns an agent's configuration into a graph. The **ontology** is a contract the graph is checked against: it flags drift and
never blocks a build. The graph is built **once, in full**, and saved. Every **chat** loads that saved graph into its own memory. The **maturity
level** is a filter over the loaded graph, not a different build.

## Flow

```
SQLite config tables ─► compile (catalog.effective) ─► BUILD (KnowledgeGraph) ─► VALIDATE (ontology) ─► SAVE
 catalog, joins, metrics,   the tables this agent        fixed code: nodes and      flag, never block        data/graphs/<agent>/kg.json
 glossary, samples,         selected + its additions     edges from the config      violations recorded      data/graphs/<agent>/meta.json
 Data Ops, agent settings   + Data Ops snapshot                                                             SQLite cg_builds (pointer)

chat start ─► ensure graph is current ─► load kg.json into THIS chat's memory ─► apply maturity level as a filter ─► agent traverses
each question ─► same build as last time? yes: change nothing.  no: reload the latest graph and tell the user.
```

## 1. Build

- Input: the agent's full compiled configuration. The maturity level is not applied here.
- The builder is code. It creates nodes (Table, Column, Filter, Metric, GlossaryTerm, SampleQuery, DataOps, Job) and edges (hasColumn, hasFilter,
  joinsTo, dependsOn, usesTable, refersTo, relatesToTable, materializedBy, hasDataOps) from that configuration.
- Output: the full graph, warnings (for example a glossary term not tied to a table) and violations.

## 2. Validate against the ontology

The ontology is stored in the app database (`ontology_versions`, current version 5). Joins are `joinsTo` edges between tables, each carrying the clause, type and cardinality, so there is no separate Join class. Validation runs at build time and only reports.

| Situation | Result |
|---|---|
| Something already in the ontology is changed (a rule narrowed, a name changed) | The graphs that use it get violations. Nothing is rebuilt or altered by the ontology. |
| Something new is added to the ontology | No impact. The builder does not create it. |
| The ontology defines something the builder does not create yet | No impact. |
| The builder creates something the ontology does not define (a class, a relation, or a wrong domain and range) | A violation is flagged. The graph is still built. |

Rules that remain: core classes and relations cannot be removed when the ontology is saved, and the save preview shows which agents' graphs would be
flagged. The ontology never drives the builder. Adding a new entity class means a change to the builder code and to the ontology together.

Violations are saved with each build (`meta.json`, `cg_builds.violations`) and shown on the Context graph page.

## 3. Save

Each agent has one saved graph:

- `data/graphs/<agent>/kg.json`: the full graph plus the compiled configuration its query methods read.
- `data/graphs/<agent>/meta.json`: build number, time, what it was built from, ontology version, node, edge and violation counts, and the reason for the build.
- SQLite table `cg_builds`: the pointer to the current build, with the same facts.

Files are written first, atomically (temporary file then rename), and the pointer moves last. The pointer, `meta.json` and `kg.json` always name the
same build. If they do not (a missing or out-of-step file), the graph is rebuilt.

## 4. Keeping it current

**Trigger.** Any committed change to the catalog, an agent's settings, Data Ops, or the ontology schedules a rebuild. It runs shortly afterwards in
the background, and quick consecutive edits become one rebuild. A change to the catalog, Data Ops or the ontology rebuilds every agent. A change to one
agent's settings rebuilds that agent.

**Check.** Every use (a chat question, a Context graph page load, app start) compares what the saved graph was built from with what is current:
the agent's settings, the catalog version, and the ontology fingerprint. If they differ, it rebuilds first. A missed trigger, such as a restore or a
crash, cannot leave an agent answering from an old graph.

**Concurrency.** One build per agent at a time (a thread lock and a file lock). Whoever arrives first builds, and everyone else finds it done.

**Failure.** If a rebuild fails, the last good graph stays in use, the error is recorded, and the next successful build clears it. A first build that
fails is an error, since there is nothing to fall back to.

## 5. A chat loads its own copy

- When a chat asks its first question, the saved graph is loaded into that chat's memory. Nothing is shared between chats or users.
- Before every question the chat compares the build it holds with the agent's current build.
  - Same build: nothing changes and nothing is said.
  - Different build: the latest graph is loaded and the user is told first: "The context graph was refreshed (build 1 to 2) because the catalog or
    Data Ops changed."
  - A brand new chat that found the graph out of date says it was rebuilt before the first question.
- The build a chat last answered from is saved with its last answer, so it survives a server restart.
- Memory holds at most 200 chats' graphs. The least recently used are dropped and simply reload on the next question.

## 5b. What the agent's tools read

The knowledge tools read only the loaded graph (nodes and edges), not the agent's configuration. `find_join_path` follows `joinsTo` edges, `resolve_term` scans
node labels and synonyms, and `get_table_schema`, `get_metric`, `get_joins`, `get_filters` and `get_sample_queries` read the table, metric, join and sample
data held on the nodes and edges. The configuration supplies only the agent's settings. See `docs/tech_debt.md` for the few readers that still use it.

## 6. Maturity is a filter

The saved graph is always full. `maturity.mask_graph(graph, level, data_ops)` returns a read-only view for the agent to traverse: it hides whole
classes (filters and samples below M3, glossary below M4, metrics below M5, jobs and Data Ops detail unless the full agent) and properties inside
nodes (descriptions below M2, synonyms below M4). The tests check that this view is identical to building the graph from the level-reduced
configuration, for every level with and without Data Ops, so the maturity study's ladder is unchanged.

## 7. The Context graph page

Loading the page makes sure the graph is current (rebuilding only if stale) and shows the saved graph. The layer switches filter what is displayed and
never rebuild or change the saved graph. The response includes the build number, time and reason. A refresh button is a later UI change.

## Code map

| Piece | Where |
|---|---|
| Builder, validation, save and load of a graph | `app/graph.py` (`KnowledgeGraph`, `to_bundle`, `from_bundle`) |
| Saved graphs, pointer, triggers, checks, per-chat loading | `app/cgstore.py` |
| Maturity filter | `app/maturity.py` (`mask_graph`) |
| Per-chat agents and the notice | `app/agents.py` (`chat_agent`, `run`) |
| Change notes after a commit | `app/db.py` (`note_change`, `CHANGE_HOOKS`), migration 3 (`cg_builds`) |
| Ontology and its versions | `app/ontology.py` |
| Tests | `tests/test_cgstore.py` |

## Not part of this change

A refresh button on the Context graph page, ontology templates and cloning, choosing an ontology version per agent, an ID-based ontology, a workflow
builder for ontology authoring, YAML export, and database views are parked.
