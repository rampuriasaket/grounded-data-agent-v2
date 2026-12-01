"""Labels and descriptions are data, not structure: the code defines the default, an admin can override it. The override is stored by permanent ID, so
changing it never touches a graph and never triggers a rebuild."""
import sqlite3
import time

from app import db


def overrides() -> dict:
    try:
        with db.tx() as c:
            rows = c.execute("SELECT id, label, description FROM ontology_labels").fetchall()
    except sqlite3.OperationalError:          # before the first start there is no database yet: everything has its default label
        return {}
    return {r["id"]: {"label": r["label"], "description": r["description"]} for r in rows}


def set_override(item_id: str, label: str | None, description: str | None):
    """Keep only what differs; an empty label or description means 'use the default'."""
    label, description = (label or "").strip() or None, (description or "").strip() or None
    with db.tx() as c:
        if label is None and description is None:
            c.execute("DELETE FROM ontology_labels WHERE id=?", (item_id,))
        else:
            c.execute("""INSERT INTO ontology_labels(id,label,description,updated_at) VALUES(?,?,?,?)
                         ON CONFLICT(id) DO UPDATE SET label=excluded.label, description=excluded.description, updated_at=excluded.updated_at""",
                      (item_id, label, description, time.time()))


def reset(item_id: str):
    set_override(item_id, None, None)
