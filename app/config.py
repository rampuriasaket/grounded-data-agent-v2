"""Paths and environment. Secrets (the Anthropic key, GDA_SECRET_KEY) are read from the environment or .env and never logged.

GDA_DATA_DIR  the data folder (default ./data): the app database, the sample retail.db and, only when GDA_SECRET_KEY is not set, the generated key file.
GDA_DATABASE  the app database file, when it should not be <data folder>/agents.db.
GDA_SECRET_KEY  the key that encrypts saved connection passwords (see app/connections.py).
Tests use GDA_DATA_DIR to run on a throwaway copy.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.environ.get("GDA_DATA_DIR") or ROOT / "data")
PLATFORM_DIR = DATA_DIR / "platform"                                 # only holds the generated key file (.secret_key) when GDA_SECRET_KEY is not set
RETAIL_DB = DATA_DIR / "retail.db"                                   # sample retail data the demo agents query (a data source, not app state)
META_DB = Path(os.environ.get("GDA_DATABASE") or DATA_DIR / "agents.db")   # THE app database: catalog, agents, connections, graphs, chats, conversation memory, evals
UI_DIR = ROOT / "ui"

DATA_DIR.mkdir(parents=True, exist_ok=True)
META_DB.parent.mkdir(parents=True, exist_ok=True)
