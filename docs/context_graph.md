# The context graph

Each agent has one **context graph** (NetworkX, metadata only; rows stay in the database). It is compiled from the agent's effective configuration (`catalog.effective`) by `KnowledgeGraph._build` in `app/graph.py`, saved as one row per agent in the `cg_builds` table (`app/cgstore.py`: the build number, what it was built from, and the graph as JSON), and loaded per chat. The agent's tools read only this graph.

## Node and edge types (`app/schema.py`)

| Group | Node types |
|---|---|
| data | Table, Column (with `role`), Filter, Job |
| semantic | Metric (with `dimensions`, `timeDimension`), GlossaryTerm, SampleQuery |
| org | Domain, OrgUnit, Person |
| ops (Data Ops) | DataOps, Incident, KnowledgeItem, Communication |

Edges: has column, grain column, joins to, has filter, built from, in domain, depends on, by dimension, time dimension, refers to, relates to table, uses table, has dataops, has job, writes, has incident, has knowledge, documented by, owned by, stewarded by, contact via.

The model is fixed in code. There is no ontology file, no label overrides and no schema validation: the builder is the only thing that creates nodes and edges.

## When it is rebuilt

Every use compares what the saved graph was built from (agent settings, catalog version, approved feedback, builder `FORMAT`) with now and rebuilds if they differ; changes also schedule a debounced background rebuild. A failed build keeps the last good graph. Bump `FORMAT` in `app/cgstore.py` when the builder starts recording something new.

## Adding a node or edge type (pull request)

1. `app/schema.py`: add the constant, and its display name and group in `NODES` (edges: just the constant).
2. `app/graph.py`: create the nodes and edges in `KnowledgeGraph._build` (Data Ops: `_build_ops`). If an agent tool should return it, extend `table_schema`, `metric` or `search`.
3. Where the data lives: a catalog field (unknown keys are kept in the row's `extra` column, so no migration is needed) and the catalog page in `ui/index.html`.
4. Bump `FORMAT` in `app/cgstore.py` and add a test (see `tests/test_dimensions.py`).

## Dimensions

A column's `role` is `dimension` or `time`; a table has an optional `default_time` (a `time` column); a measure may list `dimensions` (`table.column`) and a `time_dimension`. See `docs/implementation.md`.
