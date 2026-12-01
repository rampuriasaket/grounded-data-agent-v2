"""Evidence for the maturity study: from the saved runs, what each level got right, what it picked but got wrong, and what it was missing.
Static analysis of the exact SQL (including the filters the platform adds itself) and the answer text. No model calls.
usage: python experiments/maturity/evidence.py [docs/maturity_study/runs_q1.json]   -> writes evidence_q1.json next to it
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import study  # noqa: E402  (sets the throwaway data folder before the app is imported)

from app import bootstrap, catalog, maturity, sqlguard, store  # noqa: E402

KEYWORDS = re.compile(r"campaign_phase|refund_date|order_date|BETWEEN|PROCESSED|refund_status|is_test|order_status|net_line_amount|order_total|JOIN|WITH |SUM\(", re.I)


def final_sql(cfg, sql):
    """The runs store the SQL as the platform ran it (mandatory filters already added); passing it through the guard again is idempotent."""
    p = sqlguard.prepare(cfg, sql)
    return (p.sql, p.injected) if p.ok else (sql, [])


def platform_filters(cfg, sqls):
    """The mandatory filters this level's platform applies to the tables the answer's SQL used (the model never has to write them)."""
    used = {t["name"] for t in cfg["tables"] if any(re.search(rf"\b{re.escape(t['name'])}\b", q) for q in sqls)}
    return sorted(f"{t['name']}: {f['name']}" for t in cfg["tables"] if t["name"] in used for f in t["filters"] if f.get("type") == "mandatory")


def features(cfg, sqls, answer):
    finals = [final_sql(cfg, s) for s in sqls]
    allsql = "\n".join(f[0] for f in finals)
    typed = "\n".join(sqls)
    by_refund_date = bool(re.search(r"refund_date\s+(BETWEEN|>=|=|>)", typed, re.I))
    dates = [x for x in re.findall(r"BETWEEN\s*'(\d{4}-\d{2}-\d{2})'\s*AND\s*'(\d{4}-\d{2}-\d{2})'", typed, re.I) if x != ("2026-11-19", "2026-12-26")]
    if "campaign_phase" in typed:
        window = "dim_date.campaign_phase"
    elif dates:
        window = f"{dates[0][0]} to {dates[0][1]}"
    else:
        window = "none in the SQL"
    return {
        "window": window,
        "refunds_attributed_to": "refund date (wrong)" if by_refund_date else ("order date" if re.search(r"order_date|campaign_phase|order_item_id|original_order_id", typed, re.I) else "unclear"),
        "processed_refunds_only": "PROCESSED" in allsql.upper(),
        "test_orders_excluded": bool(re.search(r"is_test_transaction\s*=\s*0", allsql, re.I)),
        "valid_statuses_only": bool(re.search(r"order_status\s+IN", allsql, re.I)),
        "injected_by_platform": sorted({i for f in finals for i in f[1]}),
        "denominator": "after refunds (right)" if "293,820.69" in answer else ("before refunds (wrong)" if "310,744.87" in answer else "other / not shown"),
        "headline_share": study.headline_share(answer),
        "right_figure_only_as_a_hedge": (study.headline_share(answer) is not None and abs(study.headline_share(answer) - 5.76) > 0.06 and bool(re.search(r"5\.7\d?\s*%|5\.8\s*%|293,8\d\d", answer))),
    }


def snippet(sqls):
    """The few lines of SQL that carry the choices (window, refund filter, denominator), trimmed."""
    out = []
    for s in sqls[-3:]:
        for ln in s.replace(" JOIN ", "\nJOIN ").replace(" WHERE ", "\nWHERE ").replace(" FROM ", "\nFROM ").splitlines():
            ln = ln.strip()
            if KEYWORDS.search(ln) and ln not in out:
                out.append(ln[:150])
    return out[:9]


def key_sql(sqls):
    """The query that produced the answer's refund figures: the last one that sums refunds, pretty-printed (SQLite dialect)."""
    import sqlglot
    cands = [q for q in sqls if re.search(r"refund_amount", q, re.I) and re.search(r"SUM\(", q, re.I)] or sqls[-1:]
    q = cands[-1]
    try:
        q = sqlglot.parse_one(q, read="sqlite").sql(dialect="sqlite", pretty=True)
    except Exception:  # noqa: BLE001
        pass
    return q


MARK = [("window", r"campaign_phase|BETWEEN|date_key|order_date\s*(>=|=)"), ("refund attribution", r"refund_date|order_item_id|original_order_id"),
        ("refund filter", r"PROCESSED|refund_status"), ("denominator", r"order_total|net_line_amount|net_sales|sales_before|\bnet\b")]


def main():
    p = Path(sys.argv[1] if len(sys.argv) > 1 else study.ROOT / "docs" / "maturity_study" / "runs_q1.json")
    d = json.loads(p.read_text())
    bootstrap.run()
    base = catalog.effective(store.get_config(study.AGENT))
    levels = []
    for lvl in range(1, 6):
        cfg = maturity.apply_level(base, lvl, False)
        runs = sorted([r for r in d["results"] if r["level"] == lvl], key=lambda r: r["run"])
        feats = [features(cfg, r["sqls"], r["answer"]) for r in runs]
        pts = sorted(r["points"] for r in runs)
        rep = sorted(runs, key=lambda r: (abs(r["points"] - pts[1]), r["run"]))[0]                      # the median run: typical, not cherry-picked
        levels.append({"level": lvl, "name": study.LEVELS[lvl], "mean_points": round(sum(r["points"] for r in runs) / len(runs), 2), "fully_correct": sum(r["correct"] for r in runs),
                       "runs": [{"run": r["run"], "points": r["points"], "points_v1": r.get("points_v1"), "score": r["score"], "shares": r["shares"], "features": f} for r, f in zip(runs, feats)],
                       "representative_run": rep["run"], "snippet": snippet(rep["sqls"]), "key_sql": key_sql(rep["sqls"]),
                       "platform_added": platform_filters(cfg, sum((r["sqls"] for r in runs), [])), "representative_answer": rep["answer"][:900]})
    (p.parent / "evidence_q1.json").write_text(json.dumps({"question": d["question"], "model": d["model"], "levels": levels}, indent=1))
    for L in levels:
        print(f"\nM{L['level']} {L['name']} (mean {L['mean_points']}/4, {L['fully_correct']}/3 fully correct) rep run {L['representative_run']}")
        for r in L["runs"]:
            f = r["features"]
            print(f"   run{r['run']}: window={f['window']:24s} refunds by {f['refunds_attributed_to']:19s} processed={str(f['processed_refunds_only']):5s} test_excl={str(f['test_orders_excluded']):5s} valid_status={str(f['valid_statuses_only']):5s} denom={f['denominator']}")


if __name__ == "__main__":
    main()
