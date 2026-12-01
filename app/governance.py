"""Governance: table health from the declared Data Ops (app/dataops.py).

Status per table:  HEALTHY | DEGRADED-DQ | CRITICAL-INC   (declared by people over REST; the table's own status or its jobs', whichever is worse)
Metric trust (ImpactPropagation, always on): UNTRUSTED if any required table is CRITICAL-INC, CAVEAT if DEGRADED-DQ, otherwise TRUSTED.
Who to contact (owner, team, channels, instructions) is included ONLY when something is not HEALTHY. If it is not HEALTHY, freshness is assumed degraded.
"""
from app import dataops

RANK = dataops.RANK
TRUST = {"HEALTHY": "TRUSTED", "DEGRADED-DQ": "CAVEAT", "CRITICAL-INC": "UNTRUSTED"}


def _ops_block(d: dict) -> dict:
    return {k: d.get(k) for k in ("owner", "team", "channels", "instructions") if d.get(k)}


def table_health(cfg: dict, table: str, _unused=None) -> dict:
    o = cfg["ops"]["tables"].get(table) or dataops.empty_view(table)
    st = o["health"]
    out = {"table": table, "status": st, "own_status": o.get("own_health", st), "freshness": o.get("freshness", "assumed fresh"),
           "reasons": o.get("reasons") or ["Declared HEALTHY."], "note": o.get("note") or "", "note_by": o.get("note_by") or "", "note_at": o.get("note_at"),
           "updated_at": o.get("updated_at"),
           "jobs": [{"name": j["name"], "schedule": " ".join(x for x in (j.get("cron"), f"({j['tz']})" if j.get("tz") else "") if x), "health": j["health"],
                     **({"note": j["note"], "contact": _ops_block(j)} if j["health"] != "HEALTHY" else {})} for j in o.get("jobs", [])]}
    if st != "HEALTHY":
        out["contact"] = _ops_block(o)
    return out


def overall(statuses) -> str:
    return max(list(statuses) or ["HEALTHY"], key=lambda s: RANK[s])


def metric_trust(cfg: dict, metric: dict, health_by_table: dict) -> dict:
    tabs = metric.get("tables", [])
    worst = overall([health_by_table[t]["status"] for t in tabs if t in health_by_table])
    return {"metric": metric["name"], "trust": TRUST[worst], "blocked_by": [t for t in tabs if health_by_table.get(t, {}).get("status") == "CRITICAL-INC"]}


def check(cfg: dict, tables: list[str], metrics: list[str] | None = None) -> dict:
    hs = {t: table_health(cfg, t) for t in tables if any(x["name"] == t for x in cfg["tables"])}
    unknown = [t for t in tables if t not in hs]
    mt = []
    for name in metrics or []:
        m = next((x for x in cfg["metrics"]["measures"] if x["name"] == name), None)
        if m:
            for t in m.get("tables", []):
                if t not in hs and any(x["name"] == t for x in cfg["tables"]):
                    hs[t] = table_health(cfg, t)
            mt.append(metric_trust(cfg, m, hs))
    return {"as_of": dataops.as_of(), "overall_status": overall([h["status"] for h in hs.values()]), "tables": hs, "metrics": mt, "unknown_tables": unknown}


def tables_in_call(cfg: dict, tool: str, args: dict) -> set[str]:
    """Tables an answer is about, judged from one tool call (list_tables / searches do not count: they only look around)."""
    known = {t["name"] for t in cfg["tables"] if t.get("enabled", True)}
    args = args or {}
    if tool == "get_table_schema":
        names = [args.get("table")]
    elif tool == "find_join_path":
        names = [args.get("from_table"), args.get("to_table")]
    elif tool == "kg_neighbors":
        names = [str(args.get("node") or "").removeprefix("t:")]
    elif tool == "get_metric":
        key = str(args.get("name") or "").lower()
        m = next((x for x in cfg["metrics"]["measures"] if x["name"].lower() == key or key in [s.lower() for s in x.get("synonyms", [])]), None)
        names = (m or {}).get("tables", [])
    else:
        return set()
    return {n for n in names if n in known}


def uncovered_check(cfg: dict, touched: set[str], covered: set[str]) -> dict | None:
    """Health for tables the answer used but nobody checked (code-level safety net: governance is never skipped)."""
    missing = sorted(touched - covered)
    return check(cfg, missing) if missing else None
