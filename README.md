# Grounded Data Agents

Multiple LangChain **deep agents** that answer retail analytics questions with numbers grounded in a real SQLite database, a semantic ontology and a live-governance gate. Everything an agent knows (tables, columns, filters, joins, metrics, glossary, ops metadata, instructions) is configurable in the UI and stored as JSON.

## Run (any machine)

Prerequisites: Python 3.11+, git, and an Anthropic API key. [`uv`](https://docs.astral.sh/uv/) is optional (plain `python3 -m venv` works too).

```bash
git clone <repo-url> grounded-data-agent-v2 && cd grounded-data-agent-v2

# 1. virtualenv + dependencies
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt          # or: uv venv .venv && VIRTUAL_ENV=.venv uv pip install -r requirements.txt

# 2. your API key
cp .env.example .env && $EDITOR .env                # set ANTHROPIC_API_KEY=...

# 3. start
scripts/run.sh                                      # http://localhost:8787  (PORT=9000 scripts/run.sh to change the port)
```

On Windows, use `.venv\Scripts\pip` and `.venv\Scripts\python -m uvicorn app.main:app --port 8787` with `PYTHONPATH=.` set.

**What you get out of the box.** The repo ships the app database (`data/agents.db`) and the sample data (`data/retail.db`), so a fresh clone already has the agents, the catalog, the ontology labels, Data Ops, the saved connection ("Local SQLite" → `data/retail.db`), and the chat/eval history. Nothing needs to be seeded or configured besides the API key. If the saved SQLite path does not exist on your machine, it is re-pointed at this clone's `data/retail.db` on startup.

**What is not shipped.** `.env` (your API key), `data/checkpoints.db` (LangGraph conversation state, created on first chat) and `data/platform/.secret_key` (created on first use; it encrypts connection passwords). Passwords for connections you add later are encrypted with your machine's key, so they stay on your machine. Do not commit them: if you add a Postgres connection with a password, either keep `data/agents.db` out of your commits or treat the repo as private.

**Starting from a clean database.** Delete `data/agents.db` and restart: the app recreates it, regenerates `data/retail.db` and loads the sample setup from `app/seed/demo_bundle.json`. Refresh that bundle from a running instance with `GDA_DATA_DIR=<data folder> python -m app.demo_bundle export`; regenerate the sample data with `python -m app.seed.generate_retail_data`.

Tests: `.venv/bin/python -m pytest tests -q` (no API key needed). CLI chat: `PYTHONPATH=. .venv/bin/python scripts/chat_cli.py <agent_id> "question"`.

## Layout

| Path | What |
|---|---|
| `app/main.py` | FastAPI: agent CRUD, graphs, chat over SSE, live-feed controls, serves the UI |
| `app/agents.py` | deep agent (supervisor + `sql_architect` + `kg_explorer` + `data_ops` subagents) and the streaming runner |
| `app/tools.py` | tools: ontology/KG lookups, health checks, `validate_sql`, `run_database`, `evaluate_result` |
| `app/ontology/` | **Ontology for Data Agent**: one file per entity in `entities/`, all relationships in `relationships.py`, permanent IDs in `ids.py` and `ids.lock.json`, label overrides in `labels.py` |
| `app/cypher_export.py` | export of any agent graph, or the ontology, as an openCypher script |
| `app/catalog.py` | the global catalog, `effective()` (agent selection → working config), migration |
| `app/graph.py` | Knowledge Graph (NetworkX), compiled on demand and validated against the ontology |
| `app/governance.py` | table health, metric trust, simulated-incident controls |
| `app/sqlguard.py` | SQL enforcement: read-only, allowed tables, PII block, mandatory-filter injection, row cap |
| `app/db.py` | the app database: connection, numbered migrations, key/value helpers |
| `app/store.py` | agents (registry + configuration), chat history and eval history |
| `app/importer.py`, `app/bootstrap.py` | one-time import of the old files; what runs at startup |
| `app/evals.py` | agent-level evals: ground-truth SQL vs the live agent, confidence and drift |
| `app/seed/` | retail data generator, semantic catalog, the four demo agents |
| `data/agents.db` | **the app database** (SQLite): catalog, agents, ontology labels, connections, feedback corpus, live feed, chats, evals, onboarding |
| `data/retail.db` | sample raw, dim, fact and mart tables the demo agents query (a data source, not app state) |
| `data/platform/.secret_key` | the key that encrypts saved connection passwords (kept outside the database on purpose) |
| `data/checkpoints.db` | LangGraph conversation state |
| `ui/index.html` | single-file UI |
| `docs/` | planning docs and `implementation.md` |

See `docs/implementation.md` for architecture, the data model and design decisions, and `docs/knowledge_graph_construction.md` for how an agent's Knowledge Graph is built from the ontology and its selected tables.
