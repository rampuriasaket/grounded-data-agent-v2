"""Paths and environment. The Anthropic key is read from .env and never logged.

GDA_DATA_DIR relocates the whole data folder (the app database, the sample retail.db, the connection-password key). Tests use it to run on a throwaway copy.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.environ.get("GDA_DATA_DIR") or ROOT / "data")
PLATFORM_DIR = DATA_DIR / "platform"      # holds only the key that encrypts saved connection passwords (.secret_key)
RETAIL_DB = DATA_DIR / "retail.db"        # sample retail data the demo agents query (a data source, not app state)
META_DB = DATA_DIR / "agents.db"          # THE app database: catalog, agents, ontology, connections, feedback, live feed, chats, evals
CHECKPOINT_DB = DATA_DIR / "checkpoints.db"  # LangGraph conversation state (managed by LangGraph)
LEGACY_DIR = DATA_DIR / "_legacy_json"    # where the old JSON/YAML files are moved after their one-time import
UI_DIR = ROOT / "ui"

for d in (DATA_DIR, PLATFORM_DIR):
    d.mkdir(parents=True, exist_ok=True)
