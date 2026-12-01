"""Data Ops: how healthy is the data an agent is about to use, and who to talk to when it is not.

Platform-defined and deliberately small. A table and a job (jobs are global; a table points to one or more) each have ONE record:
  health        HEALTHY | DEGRADED-DQ | CRITICAL-INC   (declared by people over REST, never calculated)
  note          free text published by the owner (who and when are kept)
  owner, team, channels, instructions   the ops block: shown to agents and users only when health is not HEALTHY
A job also has a schedule (cron + time zone). A table's EFFECTIVE health is the worst of its own and its jobs'. If it is not HEALTHY,
freshness is assumed degraded (there is no staleness arithmetic).
Every table has an id (tbl_…) and every job an id (job_…); the REST endpoints address them by id (see app/main.py).
"""
import time
import uuid

from app import db

HEALTH = ("HEALTHY", "DEGRADED-DQ", "CRITICAL-INC")
RANK = {h: i for i, h in enumerate(HEALTH)}
LIMITS = {"note": 2000, "owner": 200, "team": 200, "instructions": 2000, "channel": 120, "channels": 12, "name": 120}


class DataOpsError(ValueError):
    """A request that is not valid (bad status, text too long...). The message is meant for the caller."""


def worst(statuses) -> str:
    return max(list(statuses) or ["HEALTHY"], key=lambda s: RANK.get(s, 0))


def default_record() -> dict:
    return {"health": "HEALTHY", "note": "", "note_by": "", "note_at": None, "owner": "", "team": "", "channels": [], "instructions": "", "updated_at": None, "updated_by": ""}


def _rec(r) -> dict:
    d = default_record()
    if r:
        d.update(health=r["health"], note=r["note"] or "", note_by=r["note_by"] or "", note_at=r["note_at"], owner=r["owner"] or "", team=r["team"] or "",
                 channels=db.loads(r["channels"], []) or [], instructions=r["instructions"] or "", updated_at=r["updated_at"], updated_by=r["updated_by"] or "")
    return d


def _clean(patch: dict) -> dict:
    """Validate a partial update. Only the platform-defined fields are accepted."""
    allowed = {"health", "note", "owner", "team", "channels", "instructions"}
    unknown = sorted(set(patch) - allowed - {"source"})
    if unknown:
        raise DataOpsError(f"Unknown field(s): {', '.join(unknown)}. Allowed: {', '.join(sorted(allowed))}.")
    out = {}
    if "health" in patch:
        if patch["health"] not in HEALTH:
            raise DataOpsError(f"health must be one of {', '.join(HEALTH)}.")
        out["health"] = patch["health"]
    for k in ("note", "owner", "team", "instructions"):
        if k in patch:
            v = patch[k]
            if not isinstance(v, str):
                raise DataOpsError(f"{k} must be text.")
            if len(v) > LIMITS[k]:
                raise DataOpsError(f"{k} is too long ({len(v)} characters; the limit is {LIMITS[k]}).")
            out[k] = v.strip()
    if "channels" in patch:
        ch = patch["channels"]
        if not isinstance(ch, list) or not all(isinstance(x, str) for x in ch):
            raise DataOpsError("channels must be a list of text values, e.g. [\"#data-ops\", \"teams: Data Platform\"].")
        ch = [x.strip() for x in ch if x.strip()]
        if len(ch) > LIMITS["channels"] or any(len(x) > LIMITS["channel"] for x in ch):
            raise DataOpsError(f"At most {LIMITS['channels']} channels of {LIMITS['channel']} characters each.")
        out["channels"] = ch
    return out


def _write(c, etype: str, eid: str, fields: dict, source: str = ""):
    now = time.time()
    cur = c.execute("SELECT * FROM dataops WHERE entity_type=? AND entity_id=?", (etype, eid)).fetchone()
    rec = _rec(cur)
    rec.update(fields)
    if "note" in fields and fields["note"] != _rec(cur)["note"]:
        rec["note_at"], rec["note_by"] = now, source or ""
    c.execute("""INSERT INTO dataops(entity_type, entity_id, health, note, note_by, note_at, owner, team, channels, instructions, updated_at, updated_by)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                 ON CONFLICT(entity_type, entity_id) DO UPDATE SET health=excluded.health, note=excluded.note, note_by=excluded.note_by, note_at=excluded.note_at,
                 owner=excluded.owner, team=excluded.team, channels=excluded.channels, instructions=excluded.instructions, updated_at=excluded.updated_at, updated_by=excluded.updated_by""",
              (etype, eid, rec["health"], rec["note"], rec["note_by"], rec["note_at"], rec["owner"], rec["team"], db.dumps(rec["channels"]), rec["instructions"], now, source or ""))
    db.bump(c, "catalog_version")            # agents cache their compiled graph against this


# ───────────── ids ─────────────
def table_by_id(c, table_id: str):
    return c.execute("SELECT id, name FROM catalog_tables WHERE id=?", (table_id,)).fetchone()


def _job_ref(c, job_id: str):
    return c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()


# ───────────── jobs ─────────────
def _job_dict(c, r) -> dict:
    d = {"id": r["id"], "name": r["name"], "cron": r["cron"] or "", "tz": r["tz"] or "", "engine": r["engine"] or ""}
    d.update(_rec(c.execute("SELECT * FROM dataops WHERE entity_type='job' AND entity_id=?", (r["id"],)).fetchone()))
    d["tables"] = [x["name"] for x in c.execute("SELECT t.name FROM table_jobs l JOIN catalog_tables t ON t.id=l.table_id WHERE l.job_id=? ORDER BY t.name", (r["id"],))]
    return d


def list_jobs() -> list[dict]:
    with db.tx() as c:
        return [_job_dict(c, r) for r in c.execute("SELECT * FROM jobs ORDER BY name")]


def get_job(job_id: str) -> dict | None:
    with db.tx() as c:
        r = _job_ref(c, job_id)
        return _job_dict(c, r) if r else None


def _job_fields(body: dict) -> tuple[dict, dict]:
    own = {}
    for k in ("name", "cron", "tz", "engine"):
        if k in body:
            if not isinstance(body[k], str):
                raise DataOpsError(f"{k} must be text.")
            own[k] = body[k].strip()
    if "schedule" in body:                                  # {"cron": "...", "tz": "..."} is accepted as a convenience
        sch = body["schedule"] or {}
        own.update(cron=str(sch.get("cron", "")).strip(), tz=str(sch.get("tz", "")).strip())
    rest = {k: v for k, v in body.items() if k not in ("name", "cron", "tz", "engine", "schedule", "source")}
    return own, _clean(rest)


def create_job(body: dict, source: str = "", job_id: str | None = None) -> dict:
    own, ops = _job_fields(body)
    if not own.get("name"):
        raise DataOpsError("A job needs a name.")
    if len(own["name"]) > LIMITS["name"]:
        raise DataOpsError("Job name is too long.")
    jid = job_id or "job_" + uuid.uuid4().hex[:8]
    with db.tx() as c:
        if c.execute("SELECT 1 FROM jobs WHERE name=?", (own["name"],)).fetchone():
            raise DataOpsError(f"A job named '{own['name']}' already exists.")
        c.execute("INSERT INTO jobs(id, name, cron, tz, engine) VALUES(?,?,?,?,?)", (jid, own["name"], own.get("cron", ""), own.get("tz", ""), own.get("engine", "")))
        _write(c, "job", jid, ops, source or body.get("source", ""))
    return get_job(jid)


def update_job(job_id: str, body: dict, source: str = "") -> dict:
    own, ops = _job_fields(body)
    with db.tx() as c:
        if not _job_ref(c, job_id):
            raise KeyError(job_id)
        if own:
            if "name" in own and (not own["name"] or c.execute("SELECT 1 FROM jobs WHERE name=? AND id<>?", (own["name"], job_id)).fetchone()):
                raise DataOpsError("A job needs a unique name.")
            c.execute(f"UPDATE jobs SET {', '.join(k + '=?' for k in own)} WHERE id=?", (*own.values(), job_id))
        _write(c, "job", job_id, ops, source or body.get("source", ""))
    return get_job(job_id)


def delete_job(job_id: str, force: bool = False) -> dict:
    with db.tx() as c:
        if not _job_ref(c, job_id):
            raise KeyError(job_id)
        used = [r["name"] for r in c.execute("SELECT t.name FROM table_jobs l JOIN catalog_tables t ON t.id=l.table_id WHERE l.job_id=?", (job_id,))]
        if used and not force:
            raise DataOpsError(f"Used by {len(used)} table(s): {', '.join(used[:5])}{'…' if len(used) > 5 else ''}. Unlink it first, or delete with force=true.")
        c.execute("DELETE FROM table_jobs WHERE job_id=?", (job_id,))
        c.execute("DELETE FROM dataops WHERE entity_type='job' AND entity_id=?", (job_id,))
        c.execute("DELETE FROM jobs WHERE id=?", (job_id,))
        db.bump(c, "catalog_version")
    return {"deleted": job_id, "unlinked_from": used}


# ───────────── tables ─────────────
def set_table_jobs(c, table_id: str, job_ids: list[str]):
    ids = list(dict.fromkeys(job_ids))
    missing = [j for j in ids if not _job_ref(c, j)]
    if missing:
        raise DataOpsError(f"Unknown job id(s): {', '.join(missing)}.")
    c.execute("DELETE FROM table_jobs WHERE table_id=?", (table_id,))
    for i, j in enumerate(ids):
        c.execute("INSERT INTO table_jobs(table_id, job_id, position) VALUES(?,?,?)", (table_id, j, i))


def update_table(table_id: str, body: dict, source: str = "") -> dict:
    """Partial update of a table's data-ops record (and, with 'jobs': [job ids], which jobs it points to)."""
    body = dict(body)
    jobs = body.pop("jobs", None)
    if jobs is not None and (not isinstance(jobs, list) or not all(isinstance(j, str) for j in jobs)):
        raise DataOpsError("jobs must be a list of job ids.")
    fields = _clean(body)
    with db.tx() as c:
        if not table_by_id(c, table_id):
            raise KeyError(table_id)
        if jobs is not None:
            set_table_jobs(c, table_id, jobs)
        _write(c, "table", table_id, fields, source or body.get("source", ""))
    return get_table(table_id)


def _table_view(c, tid: str, name: str) -> dict:
    d = _rec(c.execute("SELECT * FROM dataops WHERE entity_type='table' AND entity_id=?", (tid,)).fetchone())
    jobs = [_job_dict(c, r) for r in c.execute("SELECT j.* FROM table_jobs l JOIN jobs j ON j.id=l.job_id WHERE l.table_id=? ORDER BY l.position", (tid,))]
    eff = worst([d["health"]] + [j["health"] for j in jobs])
    return {"table_id": tid, "table": name, **d, "own_health": d["health"], "health": eff, "jobs": jobs,
            "freshness": "assumed fresh" if eff == "HEALTHY" else "assumed degraded",
            "reasons": ([f"Table is {d['health']}."] if d["health"] != "HEALTHY" else []) + [f"Job '{j['name']}' is {j['health']}." for j in jobs if j["health"] != "HEALTHY"]}


def get_table(table_id: str) -> dict | None:
    with db.tx() as c:
        r = table_by_id(c, table_id)
        return _table_view(c, r["id"], r["name"]) if r else None


def snapshot() -> dict:
    """Everything, by table name: what catalog.load() carries and agents are compiled from."""
    with db.tx() as c:
        return {"tables": {r["name"]: _table_view(c, r["id"], r["name"]) for r in c.execute("SELECT id, name FROM catalog_tables ORDER BY name")},
                "jobs": [_job_dict(c, r) for r in c.execute("SELECT * FROM jobs ORDER BY name")]}


def empty_view(name: str) -> dict:
    return {"table_id": None, "table": name, **default_record(), "own_health": "HEALTHY", "health": "HEALTHY", "jobs": [], "freshness": "assumed fresh", "reasons": []}


def on_table_deleted(c, table_id: str):
    c.execute("DELETE FROM dataops WHERE entity_type='table' AND entity_id=?", (table_id,))
    c.execute("DELETE FROM table_jobs WHERE table_id=?", (table_id,))     # (the foreign key does this too; explicit for clarity)


def as_of() -> str:
    """The platform's 'now' for resolving relative dates. Demo data is dated, so it can be pinned (app_meta.as_of); otherwise real time."""
    return db.meta_get("as_of") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
