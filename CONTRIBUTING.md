# Contributing

Pull requests are welcome. Run the tests first: `.venv/bin/python -m pytest tests -q` (no API key needed; tests use a throwaway data folder).

## The model is fixed on purpose

The core (table, column, filter, join, metric, glossary term, sample query, domain) and Data Ops (health, jobs, incidents, knowledge items, owners and contacts) are defined in code, in `app/schema.py` and `app/graph.py`. There is no ontology file or label editor. Changing the model is a pull request, so every install shares one model.

## Adding or changing a node or edge type

1. `app/schema.py`: add the constant (and for a node type its display name and group in `NODES`).
2. `app/graph.py`: create the nodes and edges in `KnowledgeGraph._build` (Data Ops: `_build_ops`). If an agent tool should return it, extend `table_schema`, `metric` or `search`.
3. Data: add the field to the catalog (unknown keys are stored in the row's `extra` column, so usually no migration) and to the catalog page in `ui/index.html`. A real schema change is a numbered migration in `app/db.py`.
4. Bump `FORMAT` in `app/cgstore.py` so saved graphs are rebuilt.
5. Add a test (`tests/test_dimensions.py` is a small example) and describe it in `docs/context_graph.md`.

## Keep it lean

No new dependency or file unless it earns its place. Prefer a small change to the existing builder over a new layer.
