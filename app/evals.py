"""Agent-level evals: ground-truth SQL vs. what the live agent answers.

Separate from the in-run `evaluate_result` gate. Its job is to monitor drift: re-run the same questions after
data, instruction, ontology or model changes and see which answers moved, and why:
  * ground truth changed  -> the data moved
  * model output changed while truth is the same -> instructions / ontology / model drift
Comparison is on result sets (not wording), so it is deterministic and cheap.
"""
import hashlib
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from app import agents, database, sqlguard, store

MAX_PARALLEL = 3
SCALES = ((1.0, ""), (100.0, "×100"), (0.01, "÷100"))   # model reports a % where the truth is a fraction, or the reverse


def _isnum(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _sortkey(v):
    return (0, 0.0, "") if v is None else (1, float(v), "") if _isnum(v) else (2, 0.0, str(v).strip().lower())


def _cell_eq(t, m) -> bool:
    """truth cell vs (already scaled) model cell"""
    if t is None or m is None:
        return t is None and m is None
    if _isnum(t) and _isnum(m):
        if math.isclose(t, m, rel_tol=1e-6, abs_tol=0.005):
            return True
        # either side may be a rounded version of the other (the truth query or the model answer rounded to d decimals)
        return any(math.isclose(round(t, d), m, rel_tol=1e-9, abs_tol=1e-9) or math.isclose(t, round(m, d), rel_tol=1e-9, abs_tol=1e-9) for d in range(0, 7))
    return str(t).strip().lower() == str(m).strip().lower()


def _lists_eq(a: list, b: list) -> bool:
    if len(a) != len(b):
        return False
    return all(_cell_eq(x, y) for x, y in zip(sorted(a, key=_sortkey), sorted(b, key=_sortkey)))


def _scaled(v, scale):
    return v * scale if _isnum(v) and scale != 1.0 else v


def compare(t_cols, t_rows, m_cols, m_rows) -> dict:
    """Return how well the model result reproduces the ground truth."""
    notes, matched, used = [], {}, set()
    for j, tc in enumerate(t_cols):
        tv = [r[j] for r in t_rows]
        cands = []
        for i, mc in enumerate(m_cols):
            if i in used:
                continue
            for scale, label in SCALES:
                if _lists_eq(tv, [_scaled(r[i], scale) for r in m_rows]):
                    cands.append((scale != 1.0, str(mc).lower() != str(tc).lower(), i, scale, label))
                    break
        if cands:
            cands.sort(key=lambda c: (c[0], c[1]))
            _, _, i, scale, label = cands[0]
            matched[j] = (i, scale)
            used.add(i)
            if label:
                notes.append(f"'{m_cols[i]}' matches '{tc}' after {label} (percent vs fraction)")
    nt, nm = len(t_rows), len(m_rows)
    frac = len(matched) / len(t_cols) if t_cols else 1.0
    rowsim = 1.0 if nt == nm == 0 else min(nt, nm) / max(nt, nm)
    rows_match = False
    if len(matched) == len(t_cols) and nt == nm:
        tt = sorted([tuple(r[j] for j in range(len(t_cols))) for r in t_rows], key=lambda r: [_sortkey(x) for x in r])
        mm = sorted([tuple(_scaled(r[matched[j][0]], matched[j][1]) for j in range(len(t_cols))) for r in m_rows], key=lambda r: [_sortkey(x) for x in r])
        rows_match = all(all(_cell_eq(a, b) for a, b in zip(x, y)) for x, y in zip(tt, mm))
    if not rows_match:
        missing = [t_cols[j] for j in range(len(t_cols)) if j not in matched]
        if missing:
            notes.append("ground-truth column(s) not reproduced: " + ", ".join(missing))
        if nt != nm:
            notes.append(f"row count differs: truth {nt}, model {nm}")
        elif not missing:
            notes.append("columns match individually but rows do not line up")
    extra = len(m_cols) - len(used)
    if rows_match and extra > 0:
        notes.append(f"model returned {extra} extra column(s)")
    result = 1.0 if rows_match else round(frac * rowsim * 0.8, 3)
    aligned = [[_scaled(r[matched[j][0]], matched[j][1]) for j in sorted(matched)] for r in m_rows] if matched else None
    return {"rows_match": rows_match, "result_score": result, "columns_matched": len(matched), "columns_expected": len(t_cols), "notes": notes, "aligned_rows": aligned, "aligned_cols": [t_cols[j] for j in sorted(matched)]}


def _hash(cols, rows, nd: int = 4) -> str:
    norm = sorted([[(round(v, nd) if _isnum(v) else v) for v in r] for r in rows], key=lambda r: [_sortkey(x) for x in r])
    return hashlib.sha1(json.dumps([list(cols), norm], default=str).encode()).hexdigest()[:12]


def _run_truth(cfg: dict, sql: str) -> dict:
    p = sqlguard.prepare(cfg, sql)
    if not p.ok:
        return {"ok": False, "error": p.error}
    try:
        r = database.execute(p.sql, max_rows=int(cfg.get("guard", {}).get("maxRows", 1000) or 1000))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
    return {"ok": True, "sql": p.sql, "tables": p.tables, "columns": r["columns"], "rows": r["rows"], "row_count": r["row_count"], "hash": _hash(r["columns"], r["rows"])}


def _run_model(agent_id: str, cfg: dict, case: dict, run_id: str) -> dict:
    t0, steps, final, err = time.time(), 0, None, None
    for ev in agents.run(agent_id, f"eval-{run_id}-{case['id']}", case["question"], record=False):
        if ev["type"] == "step":
            steps += 1
        elif ev["type"] == "final":
            final = ev
        elif ev["type"] == "error":
            err = ev.get("message")
    secs = round(time.time() - t0, 1)
    if final is None:
        return {"ok": False, "error": err or "agent returned nothing", "secs": secs, "steps": steps}
    q = final.get("query")
    if not q:
        return {"ok": False, "error": "the agent answered without running a query", "text": final["text"], "secs": secs, "steps": steps}
    return {"ok": True, "sql": q["final_sql"], "columns": q["columns"], "rows": q["rows"], "row_count": q["row_count"], "tables": [t for t in (q.get("tables") or [])] or [],
            "text": final["text"], "secs": secs, "steps": steps, "warnings": [w["incidents"][0]["id"] for w in (q.get("warnings") or []) if w.get("incidents")], "hash": _hash(q["columns"], q["rows"])}


def run_case(agent_id: str, cfg: dict, case: dict, run_id: str) -> dict:
    t0 = time.time()
    truth = _run_truth(cfg, case["sql"])
    model = _run_model(agent_id, cfg, case, run_id)
    res = {"eval_id": case["id"], "run_id": run_id, "question": case["question"], "created_at": time.time()}
    if not truth["ok"]:
        res.update(verdict="ERROR", confidence=0, notes=[f"ground-truth SQL failed: {truth['error']}"])
    elif not model["ok"]:
        res.update(verdict="ERROR", confidence=0, notes=[f"agent: {model['error']}"])
    if "verdict" not in res:
        cmp_ = compare(truth["columns"], truth["rows"], model["columns"], model["rows"])
        if cmp_["aligned_rows"] is not None:   # fingerprint only what answers the question, so extra columns / rounding don't look like drift
            model["hash"] = _hash(cmp_["aligned_cols"], cmp_["aligned_rows"], 2)
        t_tabs, m_tabs = set(truth["tables"]), set(model["tables"])
        tables_score = len(t_tabs & m_tabs) / len(t_tabs) if t_tabs else 1.0   # extra tables are fine; missing ground-truth tables are not
        verdict = "PASS" if cmp_["rows_match"] else "PARTIAL" if cmp_["result_score"] >= 0.5 else "FAIL"
        conf = round(100 * (0.8 * cmp_["result_score"] + 0.2 * tables_score))
        notes = list(cmp_["notes"])
        if t_tabs - m_tabs:
            notes.append(f"agent did not use ground-truth table(s): {', '.join(sorted(t_tabs - m_tabs))}")
        if model.get("warnings"):
            notes.append("answered while source data had open incident(s): " + ", ".join(model["warnings"]))
        res.update(verdict=verdict, confidence=conf, result_score=cmp_["result_score"], tables_score=round(tables_score, 2), rows_match=cmp_["rows_match"],
                   columns_matched=cmp_["columns_matched"], columns_expected=cmp_["columns_expected"], notes=notes,
                   sql_identical=(" ".join(truth["sql"].split()).lower() == " ".join(model["sql"].split()).lower()))
    prev = store.previous_eval_result(agent_id, case["id"])
    if prev:
        res["drift"] = {"prev_verdict": prev.get("verdict"), "prev_confidence": prev.get("confidence"), "verdict_changed": prev.get("verdict") != res["verdict"],
                        "truth_changed": bool(prev.get("truth", {}).get("hash") and truth.get("hash") and prev["truth"]["hash"] != truth["hash"]),
                        "model_changed": bool(prev.get("model", {}).get("hash") and model.get("hash") and prev["model"]["hash"] != model["hash"])}
    trim = lambda d: {**{k: v for k, v in d.items() if k not in ("rows",)}, "rows": (d.get("rows") or [])[:50]}  # noqa: E731
    res["truth"], res["model"] = trim(truth), trim(model)
    res["duration_s"] = round(time.time() - t0, 1)
    store.save_eval_result(run_id, agent_id, case["id"], res)
    return res


def run(agent_id: str, ids: list[str] | None = None):
    """Yield start / case / done events (cases run in parallel)."""
    from app import catalog
    cfg = catalog.effective(store.get_config(agent_id))
    cases = [c for c in cfg.get("evals", []) if c.get("question") and c.get("sql") and (not ids or c["id"] in ids)]
    run_id = store.create_eval_run(agent_id, len(cases))
    yield {"type": "start", "run_id": run_id, "total": len(cases), "ids": [c["id"] for c in cases]}
    results, t0 = [], time.time()
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as ex:
        futs = {ex.submit(run_case, agent_id, cfg, c, run_id): c for c in cases}
        for f in as_completed(futs):
            c = futs[f]
            try:
                r = f.result()
            except Exception as e:  # noqa: BLE001
                r = {"eval_id": c["id"], "run_id": run_id, "question": c["question"], "verdict": "ERROR", "confidence": 0, "notes": [f"{type(e).__name__}: {str(e)[:200]}"], "created_at": time.time()}
                store.save_eval_result(run_id, agent_id, c["id"], r)
            results.append(r)
            yield {"type": "case", "result": r}
    summary = {"total": len(results), **{v.lower(): sum(r["verdict"] == v for r in results) for v in ("PASS", "PARTIAL", "FAIL", "ERROR")},
               "avg_confidence": round(sum(r["confidence"] for r in results) / len(results)) if results else 0, "duration_s": round(time.time() - t0, 1)}
    store.finish_eval_run(run_id, summary)
    yield {"type": "done", "run_id": run_id, "summary": summary}
