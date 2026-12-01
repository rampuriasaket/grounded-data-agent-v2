#!/usr/bin/env bash
# Start the app on http://localhost:8787  (first start generates the retail DB and the demo agents)
cd "$(dirname "$0")/.."
exec env PYTHONPATH=. .venv/bin/python -m uvicorn app.main:app --port "${PORT:-8787}" "$@"
