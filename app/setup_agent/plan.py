"""The plan draft: one dict that grows as agents work and as the user edits it. All changes go through Draft, which is thread-safe (table analysts run in
parallel), bumps a version number and records which items changed, so the screen can highlight them."""
import copy
import json
import re
import threading
import time

MAX_TABLES = 10
SECTIONS = ("joins", "measures", "filters", "glossary", "samples", "questions")
ID_PREFIX = {"joins": "j", "measures": "m", "filters": "f", "glossary": "g", "samples": "s", "questions": "q"}
KINDS = {"join": "joins", "measure": "measures", "filter": "filters", "glossary": "glossary", "sample": "samples", "question": "questions"}


def new_plan(connection_id: str, tables: list[dict], brief: str, model: str = "claude-sonnet-5-5") -> dict:
    """`tables`: [{schema, name}] chosen by the user. More than MAX_TABLES is refused here, which is the one place the limit lives."""
    if not tables:
        raise ValueError("Choose at least one table.")
    if len(tables) > MAX_TABLES:
        raise ValueError(f"Choose at most {MAX_TABLES} tables at a time (you chose {len(tables)}).")
    names = [t["name"] for t in tables]
    if len(set(names)) != len(names):
        raise ValueError("A table was chosen twice.")
    return {"version": 0, "connection_id": connection_id, "brief": brief or "", "seq": 0, "changed": [],
            "agent": {"name": "", "purpose": "", "instructions": "", "model": model, "tables": names},
            "tables": {t["name"]: {"name": t["name"], "schema": t.get("schema") or "main", "status": "studying", "description": "", "entity": "", "kind": "",
                                   "grain": [], "grain_check": None, "columns": [], "evidence": [], "profile": None, "source": "agent"} for t in tables},
            **{s: [] for s in SECTIONS}, "dropped": []}


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_")


class Draft:
    """Thread-safe access to a plan. Readers get copies; writers use the methods below."""

    def __init__(self, plan: dict):
        self.plan = plan
        self.lock = threading.RLock()
        self._changes: set = set()

    # ───────── reading ─────────
    def snapshot(self) -> dict:
        with self.lock:
            return copy.deepcopy(self.plan)

    def table(self, name: str) -> dict:
        t = self.plan["tables"].get(name)
        if t is None:
            raise KeyError(f"'{name}' is not one of the tables in this plan: {', '.join(self.plan['tables'])}.")
        return t

    def column(self, table: str, column: str) -> dict:
        for c in self.table(table)["columns"]:
            if c["name"].lower() == str(column).lower():
                return c
        raise KeyError(f"'{table}' has no column '{column}'.")

    def compact(self) -> dict:
        """What the agents read with get_plan: everything except bulky profiles."""
        with self.lock:
            p = copy.deepcopy(self.plan)
        for t in p["tables"].values():
            t.pop("profile", None)
            t["columns"] = [{k: v for k, v in c.items() if k in ("name", "type", "desc", "synonyms", "valueSyn", "pii", "important")} for c in t["columns"]]
        return p

    # ───────── writing ─────────
    def mutate(self, fn, *ids: str):
        """Run `fn(plan)` under the lock, then bump the version and note the changed ids."""
        with self.lock:
            out = fn(self.plan)
            self.plan["version"] += 1
            self.plan["changed"] = [i for i in ids if i]
            self._changes.update(self.plan["changed"])
            return out

    def add_tables(self, tables: list[dict]) -> list[str]:
        """Add tables to a plan that already exists. The limit counts the tables that are not dropped, so dropping one makes room."""
        def go(plan):
            have = set(plan["tables"])
            active = [t for t in plan["tables"] if t not in plan["dropped"]]
            new = [t for t in tables if t["name"] not in have]
            if not new:
                raise ValueError("Those tables are already in the plan.")
            if len(active) + len(new) > MAX_TABLES:
                raise ValueError(f"A plan can have at most {MAX_TABLES} tables. It has {len(active)}; drop one to make room, or add fewer.")
            for t in new:
                plan["tables"][t["name"]] = {"name": t["name"], "schema": t.get("schema") or "main", "status": "studying", "description": "", "entity": "", "kind": "", "grain": [],
                                             "grain_check": None, "columns": [], "evidence": [], "profile": None, "source": "agent"}
                plan["agent"]["tables"].append(t["name"])
            return [t["name"] for t in new]
        names = self.mutate(go)
        with self.lock:
            self.plan["changed"] = ["t:" + n for n in names]
            self._changes.update(self.plan["changed"])
        return names

    def drain_changes(self) -> list[str]:
        """Everything that changed since the last call, even if several agents changed things at the same time."""
        with self.lock:
            out, self._changes = sorted(self._changes), set()
        return out

    def next_id(self, section: str) -> str:
        self.plan["seq"] += 1
        return f"{ID_PREFIX[section]}{self.plan['seq']}"

    def upsert(self, section: str, key_fn, item: dict, source: str = "agent") -> dict:
        """Add an item, or replace the one with the same key. Returns the stored item."""
        def go(plan):
            rows = plan[section]
            k = key_fn(item)
            for i, r in enumerate(rows):
                if key_fn(r) == k:
                    rows[i] = {**r, **item, "id": r["id"], "source": source}
                    return rows[i]
            row = {**item, "id": self.next_id(section), "source": source}
            rows.append(row)
            return row
        row = self.mutate(go)
        with self.lock:
            self.plan["changed"] = [row["id"]]
            self._changes.add(row["id"])
        return row

    def drop(self, section: str, item_id: str, dropped: bool = True):
        def go(plan):
            ids = {r["id"] for r in plan[section]} | set(plan["tables"])
            if item_id not in ids:
                raise KeyError(f"No {section[:-1]} with id '{item_id}'.")
            d = set(plan["dropped"])
            d.add(item_id) if dropped else d.discard(item_id)
            plan["dropped"] = sorted(d)
        self.mutate(go, item_id)


def apply_edit(draft: Draft, edit: dict):
    """A direct edit made by the user on the screen (not by an agent). Only these edits exist, so nothing else in the plan can be changed this way."""
    op = edit.get("op")
    if op in ("drop", "restore") and edit.get("kind") == "table":
        name = edit.get("id")
        draft.table(name)
        draft.mutate(lambda p: p.__setitem__("dropped", sorted((set(p["dropped"]) | {name}) if op == "drop" else (set(p["dropped"]) - {name}))), "t:" + str(name))
        return
    if op in ("drop", "restore"):
        section = KINDS.get(edit.get("kind"))
        if not section:
            raise ValueError("Unknown kind of item.")
        draft.drop(section, edit["id"], op == "drop")
        return
    if op == "set":
        parts = str(edit.get("path", "")).split(".")
        val = edit.get("value")
        if parts[0] == "agent" and len(parts) == 2 and parts[1] in ("name", "purpose", "instructions"):
            draft.mutate(lambda p: p["agent"].__setitem__(parts[1], str(val)[:4000]), "agent")
            return
        if parts[0] == "tables" and len(parts) == 3 and parts[2] in ("description", "entity", "kind"):
            t = draft.table(parts[1])
            draft.mutate(lambda p: t.update({parts[2]: str(val)[:2000], "source": "user"}), "t:" + parts[1])
            return
        if parts[0] == "tables" and len(parts) == 5 and parts[2] == "columns" and parts[4] in ("desc", "synonyms"):
            c = draft.column(parts[1], parts[3])
            v = [str(x).strip() for x in val if str(x).strip()][:20] if parts[4] == "synonyms" else str(val)[:1000]
            draft.mutate(lambda p: c.update({parts[4]: v}), f"c:{parts[1]}.{c['name']}")
            return
    raise ValueError("That edit is not allowed.")


SECTION_OF = {"join": "joins", "measure": "measures", "filter": "filters", "glossary": "glossary", "sample": "samples", "question": "questions"}
MAX_REFS = 6


def describe_ref(plan: dict, kind: str, rid: str) -> dict | None:
    """The current content of a plan item the user wants to talk about, or None if it no longer exists."""
    if kind == "agent":
        return dict(plan["agent"])
    if kind == "table":
        t = plan["tables"].get(rid)
        if not t:
            return None
        return {"table": rid, "description": t["description"], "entity": t["entity"], "kind": t["kind"], "grain": t["grain"], "status": t["status"],
                "columns": [{"name": c["name"], "desc": c.get("desc", ""), "synonyms": c.get("synonyms", [])} for c in t["columns"][:40]]}
    if kind == "column":
        tn, _, cn = str(rid).partition(".")
        t = plan["tables"].get(tn)
        c = next((x for x in (t or {}).get("columns", []) if x["name"] == cn), None)
        return {"table": tn, **{k: c.get(k) for k in ("name", "type", "desc", "synonyms", "valueSyn", "important", "pii")}} if c else None
    sec = SECTION_OF.get(kind)
    if sec:
        it = next((x for x in plan[sec] if x["id"] == rid), None)
        return dict(it) if it else None
    return None


def compose(plan: dict, message: str, refs: list[dict] | None) -> str:
    """What the agent receives: the items the user is replying about (id and current content), then the user's own words."""
    lines = []
    for r in (refs or [])[:MAX_REFS]:
        d = describe_ref(plan, r.get("kind"), str(r.get("id", "")))
        if d is not None:
            lines.append(f"- {r['kind']} {r['id']}: {json.dumps(d, ensure_ascii=False, default=str)[:1500]}")
    if not lines:
        return message
    return "The user is replying about these items in the plan (their current content). Apply the change the user asks for to exactly these items (the items listed ARE the ones; never ask which item they mean). If the change has no side effects on other parts of the plan, apply it now and say in one line what changed. If it would make other items inconsistent, first give a short impact assessment (what changes, which items are affected, your recommendation) and ask them to confirm; once they confirm or repeat the request, apply it at once without warning again. Re-run what must run:\n" + "\n".join(lines) + "\n\nThe user says: " + message


def clean_refs(refs) -> list[dict]:
    """References as the screen sent them, trimmed to what is needed to show them again."""
    out = []
    for r in (refs or [])[:MAX_REFS]:
        if isinstance(r, dict) and r.get("kind") in ("table", "column", "agent", *SECTION_OF) and r.get("id") is not None:
            out.append({"kind": r["kind"], "id": str(r["id"])[:200], "label": str(r.get("label", r["id"]))[:120]})
    return out


def now() -> float:
    return time.time()
