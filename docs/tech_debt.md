# Tech debt

Known shortcuts and improvements we chose to defer. Add new items at the top with the date.

## 2. A few readers still use the compiled config instead of the graph (2026-11-12)

**Done:** the agent's knowledge tools (`list_tables`, `get_table_schema`, `get_metric`, `get_joins`, `get_filters`, `get_sample_queries`, `find_join_path`,
`resolve_term`, `kg_search`, `find_tables`, `search_columns`) and the SQL guard's tables, columns and mandatory filters now read only the graph
(`KnowledgeGraph.tables`, `.joins`, `.metrics`, `.samples`, derived from the nodes and edges). Outputs were checked identical on 2,261 recorded calls across
all agents and levels, and `tests/test_cgstore.py` keeps proving the tools work with the knowledge removed from the config.

**Still reads the config:**
- Data Ops tools (`check_table_health`, `get_table_ops`) and `governance.py` read `cfg["ops"]` instead of the DataOps nodes.
- `provenance.py` reads `cfg["samples"]` (by position) to describe an answer's sources.
- The agent's settings (name, instructions, guard, hidden columns) come from the config. That is intended: they are settings, not knowledge.

**Consequence:** `kg.json` still stores a full copy of the config next to the graph. Once Data Ops and provenance read the graph, the copy can go.

## 1. Context graph rebuilds every agent on any catalog change (2026-11-12)

**What happens now:** any catalog change (a table, join, filter, measure, glossary term, job or Data Ops status) schedules a rebuild of every agent's
saved context graph and updates each `meta.json` and `cg_builds` pointer. The staleness check compares one global catalog version, so every agent looks
out of date, including agents that do not use the changed item. Those agents get an identical graph with a new build number, and open chats reload
and show the "context graph was refreshed" notice for no real reason.

**Wanted:** rebuild only the agents affected by the change.

**Fix:** compare a fingerprint of each agent's own compiled configuration (the result of `catalog.effective` for its tables and what they inherit)
instead of the global catalog version. If an agent's fingerprint is unchanged, skip the rebuild and keep its build number.

**Where:** `app/cgstore.py` (`sources`, `ensure`, `_on_change`).

**Cost of leaving it:** extra rebuilds (milliseconds each at current size) and occasional needless reload notices. No wrong answers.


## Resolved: the ontology and the graph builder shared relation names by convention
The builder, tools, maturity filter and UI used class and relation names as literal strings, so a core relation could not be renamed or removed.
Now the ontology is defined in code (`app/ontology/`) with permanent IDs for every entity, attribute and relationship; graphs store IDs; labels are data
that an admin can change on the Admin page without a rebuild. `ids.lock.json` plus `tests/test_ontology_schema.py` fail a change that removes, changes or
reuses an ID.

## Open: derived Data Ops nodes
Teams, people and channels are derived from the free-text `owner`, `team` and `channels` fields of the Data Ops record ("Name (Title)" is split by a pattern).
Incident, KnowledgeItem, Domain, grain and table lineage now come from the catalog. Column lineage and metric views have no catalog source yet.
