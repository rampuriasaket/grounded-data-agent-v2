# Grounded Data Agents

Multiple LangChain **deep agents** that answer retail analytics questions with numbers grounded in a real SQLite database, a semantic layer and a live-governance gate. Everything an agent knows (tables, columns, dimensions, filters, joins, metrics, glossary, Data Ops, instructions) is configurable in the UI and stored in one SQLite database.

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

**What you get out of the box.** The repo ships the app database (`data/agents.db`) and the sample data (`data/retail.db`), so a fresh clone already has the agents, the catalog, Data Ops, the saved context graphs, the saved connection ("Local SQLite" → `data/retail.db`), and the chat/eval history. Nothing needs to be seeded or configured besides the API key. If the saved SQLite path does not exist on your machine, it is re-pointed at this clone's `data/retail.db` on startup.

**Where state lives.** Everything the app manages is in the one database file: the catalog, agents, connections, context graphs, chats, evals, and the model's conversation memory (LangGraph's `checkpoints` and `writes` tables). The only other files are the optional sample `data/retail.db` and, when `GDA_SECRET_KEY` is not set, a generated key file `data/platform/.secret_key`.

**Configuration (environment variables or `.env`).**

| Variable | |
|---|---|
| `ANTHROPIC_API_KEY` | required |
| `GDA_SECRET_KEY` | encrypts saved connection passwords. Set it in production (make one with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`). If it is not set, a key file is generated under `data/platform/` and a new one makes older saved passwords unreadable. |
| `GDA_DATA_DIR` | the data folder (default `./data`) |
| `GDA_DATABASE` | the app database file (default `<data folder>/agents.db`) |

Passwords for connections you add are encrypted with your key and stay in your database, so do not commit `data/agents.db` after adding a connection with a password unless the repo is private. Set the `chat_retention_days` value in the `app_meta` table to forget the model's memory of chats unused for that many days (the chat history shown in the UI stays).

**Starting from a clean database.** Delete `data/agents.db` and restart: the app recreates it, regenerates `data/retail.db` and loads the sample setup from `app/seed/demo_bundle.json`. Refresh that bundle from a running instance with `GDA_DATA_DIR=<data folder> python -m app.demo_bundle export`; regenerate the sample data with `python -m app.seed.generate_retail_data`.

Tests: `.venv/bin/python -m pytest tests -q` (no API key needed). CLI chat: `PYTHONPATH=. .venv/bin/python scripts/chat_cli.py <agent_id> "question"`.

## Layout

| Path | What |
|---|---|
| `app/main.py` | FastAPI: agent CRUD, graphs, chat over SSE, live-feed controls, serves the UI |
| `app/agents.py` | deep agent (supervisor + `sql_architect` + `kg_explorer` + `data_ops` subagents) and the streaming runner |
| `app/tools.py` | tools: context-graph lookups, health checks, `validate_sql`, `run_database`, `evaluate_result` |
| `app/schema.py` | the context graph's node and edge types (fixed in code; see `CONTRIBUTING.md`) |
| `app/cypher_export.py` | export of an agent's graph as an openCypher script |
| `app/catalog.py` | the global catalog, `effective()` (agent selection → working config) |
| `app/graph.py` | the context graph (NetworkX), compiled from the catalog on demand; term search and join paths |
| `app/governance.py` | table health, metric trust, simulated-incident controls |
| `app/sqlguard.py` | SQL enforcement: read-only, allowed tables, PII block, mandatory-filter injection, row cap |
| `app/db.py` | the app database: connection, numbered migrations, key/value helpers |
| `app/store.py` | agents (registry + configuration), chat history and eval history |
| `app/importer.py`, `app/bootstrap.py` | one-time import of the old files; what runs at startup |
| `app/evals.py` | agent-level evals: ground-truth SQL vs the live agent, confidence and drift |
| `app/seed/` | retail data generator, semantic catalog, the four demo agents |
| `data/agents.db` | **the app database** (SQLite): catalog, agents, connections, feedback corpus, live feed, chats, evals, onboarding |
| `data/retail.db` | sample raw, dim, fact and mart tables the demo agents query (a data source, not app state) |
| `data/platform/.secret_key` | generated key file, only when `GDA_SECRET_KEY` is not set (the key is kept outside the database on purpose) |
| `ui/index.html` | single-file UI |
| `docs/` | planning docs and `implementation.md` |

See `docs/implementation.md` for architecture and design decisions, and `docs/context_graph.md` for how an agent's context graph is built and extended.
