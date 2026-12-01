"""Tests run on a throwaway data folder, never on real data.

The data folder is set BEFORE the app is imported (GDA_DATA_DIR). A session-wide pristine database is built once by importing
tests/fixtures/legacy (a snapshot of the catalog, agents, ontology and live feed in the old file layout, which also exercises the
importer); every test then starts from a fresh copy of it.
"""
import os
import shutil
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="gda-test-"))
os.environ["GDA_DATA_DIR"] = str(_TMP)
os.environ["GDA_CG_AUTOSYNC"] = "0"        # tests run the scheduled context graph rebuilds themselves (cgstore.run_pending), never on a background timer

import pytest  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "legacy"
PRISTINE = _TMP / "pristine.db"


@pytest.fixture(scope="session", autouse=True)
def _pristine_db():
    from app import bootstrap, db, importer
    from app.config import META_DB
    from app.seed import generate_retail_data
    generate_retail_data.main()
    db.migrate()
    importer.import_legacy(FIXTURE)
    db.meta_set("legacy_imported", "test")
    bootstrap.link_retail_connection()
    import sqlite3
    con = sqlite3.connect(META_DB)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    shutil.copy(META_DB, PRISTINE)
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


def _reset():
    from app.config import META_DB
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(META_DB) + suffix)
        if p.exists():
            p.unlink()
    shutil.copy(PRISTINE, META_DB)
    shutil.rmtree(_TMP / "graphs", ignore_errors=True)       # saved context graphs and what chats hold in memory belong to the database being replaced
    from app import agents, cgstore
    cgstore._mem.clear()
    cgstore._pending.clear()
    cgstore._all = False
    agents._chats.clear()


@pytest.fixture(autouse=True)
def _fresh_db(_pristine_db):
    """Every test starts from the pristine database."""
    _reset()
    yield


@pytest.fixture(scope="module", autouse=True)
def _fresh_db_for_module_fixtures(_pristine_db):
    """Module-scoped fixtures (which read the catalog once) must not see what the previous module's last test left behind."""
    _reset()
    yield
