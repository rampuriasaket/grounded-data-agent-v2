"""Convert the OLD Data Ops / security model into the current one. Used by the one-time import of old files (app/importer.py) and by the demo seed.

Old: per-table `ops` {owner, team, slack, pagerduty, sla, job, notes[]} + `classification`; column `pii`; a catalog list of jobs; `settings` (axioms, security
levels); a live feed (job runs, incidents, tickets, runbooks) that health was calculated from.
New: platform-defined Data Ops records (app/dataops.py). The old live feed is folded into declared health once, so nothing the demo relied on is lost:
  an OPEN P1/P2 incident on a job  -> the job is CRITICAL-INC (note carries the incident, ticket and runbook summary)
  other open incident, failed run, or data older than the table's SLA -> DEGRADED-DQ
"""
from datetime import datetime, timezone

import json

from app import catalog, dataops, db


def _ts(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None
    except (ValueError, AttributeError):
        return None


def _job_health(job: dict, live: dict | None, slas: list[int]) -> tuple[str, str]:
    """(health, note) for one old job, from the old live feed."""
    if not live:
        return "HEALTHY", ""
    jid = job["id"]
    incs = [i for i in live.get("incidents", []) if i.get("job") == jid and i.get("status") == "OPEN"]
    if incs:
        i = sorted(incs, key=lambda x: x.get("severity", "P9"))[0]
        tk = live.get("tickets", {}).get(i.get("ticket"), {})
        rb = live.get("runbooks", {}).get(i.get("runbook"), {})
        note = f"{i.get('severity')} incident {i['id']}: {i.get('error_type', '')}. {i.get('error_message', '')}".strip()
        if i.get("ticket"):
            note += f" Ticket {i['ticket']}" + (f" ({tk.get('status', '').lower().replace('_', ' ')}, {tk.get('assigned_team', '')})" if tk else "") + "."
        if rb.get("action_summary"):
            note += f" Mitigation: {rb['action_summary']}"
        return ("CRITICAL-INC" if i.get("severity") in ("P1", "P2") else "DEGRADED-DQ"), note
    js = live.get("jobs", {}).get(jid) or {}
    if js.get("last_run_status") == "FAILED":
        return "DEGRADED-DQ", f"Last run FAILED at {js.get('last_run_ts')}."
    as_of, last = _ts(live.get("as_of")), _ts(js.get("last_success_ts"))
    sla = min(slas) if slas else None
    if as_of and last and sla and (as_of - last).total_seconds() / 60 > sla:
        age = int((as_of - last).total_seconds() // 60)
        return "DEGRADED-DQ", f"Data is {age} min old (last successful run {js.get('last_success_ts')}); the expected freshness was {sla} min."
    return "HEALTHY", ""


def apply(tables: dict, jobs: list, live: dict | None = None) -> dict:
    """Store an OLD-shaped catalog (tables dict by name, jobs list) as the current model. Re-runnable: tables and jobs are replaced/updated by name."""
    n = {"tables": 0, "jobs": 0}
    slas: dict[str, list[int]] = {}
    for t in tables.values():
        o = t.get("ops") or {}
        if o.get("job") and isinstance(o.get("sla"), (int, float)):
            slas.setdefault(o["job"], []).append(int(o["sla"]))
    have_jobs = {j["name"].lower(): j["id"] for j in dataops.list_jobs()}
    job_ids = {}
    for j in jobs:
        health, note = _job_health(j, live, slas.get(j["id"], []))
        jid = have_jobs.get(j["name"].lower())
        if jid is None:
            dataops.create_job({"name": j["name"], "cron": j.get("cron", ""), "tz": j.get("tz", ""), "engine": j.get("engine", ""), "health": health, "note": note,
                                "source": "migrated from the old live feed" if note else ""}, job_id=j["id"])
            jid = j["id"]
        job_ids[j["id"]] = jid
        n["jobs"] += 1
    for name, t in tables.items():
        t = dict(t)
        o = t.get("ops") or {}
        catalog.save_table(t)                               # retired keys (ops, classification, column pii) are dropped by save_table
        tid = catalog.table_id(name)
        fields = {"owner": o.get("owner") or "", "team": o.get("team") or "", "channels": [x for x in [o.get("slack")] if x],
                  "instructions": "\n".join(o.get("notes") or [])[:dataops.LIMITS["instructions"]]}
        links = [job_ids[o["job"]]] if o.get("job") in job_ids else []
        dataops.update_table(tid, {**fields, "jobs": links}, "migrated from the old operations metadata")
        n["tables"] += 1
    if live and live.get("as_of"):
        db.meta_set("as_of", live["as_of"])
    return n


def migrate_db(con) -> dict:
    """Convert, inside the upgrade migration, the old ops/live structures already stored in the database (same logic as apply(), but on the caller's connection)."""
    has = lambda t: con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone() is not None   # noqa: E731
    live = None
    if has("platform_state"):
        r = con.execute("SELECT value FROM platform_state WHERE key='live'").fetchone()
        live = db.loads(r[0], None) if r else None
    jobs = [{"id": r[0], "name": r[1], "engine": r[2] or "", "cron": r[3] or "", "tz": r[4] or ""}
            for r in con.execute("SELECT id, name, engine, cron, tz FROM catalog_jobs ORDER BY position")] if has("catalog_jobs") else []
    tables = []
    if has("catalog_tables") and any(r[1] == "ops" for r in con.execute("PRAGMA table_info(catalog_tables)")):
        tables = [(r[0], r[1], db.loads(r[2], {}) or {}) for r in con.execute("SELECT id, name, ops FROM catalog_tables")]
    slas: dict[str, list[int]] = {}
    for _, _, o in tables:
        if o.get("job") and isinstance(o.get("sla"), (int, float)):
            slas.setdefault(o["job"], []).append(int(o["sla"]))
    for j in jobs:
        con.execute("INSERT OR IGNORE INTO jobs(id, name, cron, tz, engine) VALUES(?,?,?,?,?)", (j["id"], j["name"], j["cron"], j["tz"], j["engine"]))
        health, note = _job_health(j, live, slas.get(j["id"], []))
        dataops._write(con, "job", j["id"], {"health": health, "note": note}, "migrated from the old live feed" if note else "")
    job_ids = {j["id"] for j in jobs}
    for tid, _, o in tables:
        fields = {"owner": o.get("owner") or "", "team": o.get("team") or "", "channels": [x for x in [o.get("slack")] if x],
                  "instructions": "\n".join(o.get("notes") or [])[:dataops.LIMITS["instructions"]]}
        dataops._write(con, "table", tid, fields, "migrated from the old operations metadata")
        if o.get("job") in job_ids:
            dataops.set_table_jobs(con, tid, [o["job"]])
    if live and live.get("as_of"):
        db.meta_set("as_of", live["as_of"], con)
    return {"jobs": len(jobs), "tables": len(tables)}
