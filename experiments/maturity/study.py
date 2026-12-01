"""Maturity study: the SAME question, the SAME model and the SAME real chat agent (the deep agent) at five maturity levels.

The levels, their tools and what each can see are defined once in app/maturity.py and are exactly what the chat's picker offers:
  M1 names and types · M2 + descriptions · M3 + joins, filters, samples · M4 + glossary, synonyms · M5 + metrics and the knowledge-graph tools
Each run goes through agents.run(level=N, experiment=True): the plain ladder (supervisor + SQL architect with only that level's tools, one shared set of prompts),
no agent instructions and no Data Ops, so the only thing that changes between levels is the tool set and the knowledge those tools can read.
Data Ops (M6 in the maturity model) is not part of this experiment. The study runs on a throwaway data folder.

usage: python experiments/maturity/study.py [--runs 3] [--levels 1,2,3,4,5] [--question q1] [--out docs/maturity_study]
"""
import argparse
import concurrent.futures as cf
import json
import os
import re
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("GDA_DATA_DIR", tempfile.mkdtemp(prefix="gda-maturity-"))      # a throwaway data folder: nothing real is touched

from app import agents, bootstrap, maturity  # noqa: E402

MODEL = "claude-sonnet-5-5"
AGENT = "thanksgiving_sales"          # eight tables: the three marts, dim_date, stores, products, promotions, customers
LEVELS = {n: m["name"] for n, m in maturity.LEVELS.items()}

QUESTIONS = {
    "q1": {"text": "What are the top 5 refund reasons by refund amount, and what share of net revenue was refunded in Cyber Week?",
           # ground truth under the pinned definitions (docs/use_case_definition_drift.md): Cyber Week 2026-11-30..2026-12-04 by campaign_phase,
           # refunds attributed to the ORDER date, processed refunds only, valid orders only, net revenue = sales after refunds
           "truth": {"refunds": "16,924.18", "net": "293,820.69", "share": ["5.76", "5.8"],
                     "top5": [("BUYERS_REMORSE", "7,264"), ("DEFECTIVE_ITEM", "4,992"), ("NOT_AS_DESCRIBED", "1,674"), ("WRONG_SIZE", "1,313"), ("LATE_DELIVERY", "998")],
                     "top5_exact": {"BUYERS_REMORSE": 7264.16, "DEFECTIVE_ITEM": 4992.55, "NOT_AS_DESCRIBED": 1674.06, "WRONG_SIZE": 1313.86, "LATE_DELIVERY": 998.05}}},
}

def _num(x: str) -> float:
    return float(x.replace(",", ""))


def _near(text: str, target: float, tol: float = 1.0) -> bool:
    return any(abs(_num(m) - target) <= tol for m in re.findall(r"\d[\d,]*(?:\.\d+)?", text))


def headline_share(text: str) -> float | None:
    """The refund share the answer LEADS with: the first percentage whose nearby words are about refunds, the share or net revenue (a figure mentioned only
    as an alternative later in the answer does not count)."""
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*%", text):
        ctx = text[max(0, m.start() - 90):m.end() + 60].lower()
        if re.search(r"share|refund|net (revenue|sales)|of (net|sales)", ctx):
            return float(m.group(1))
    return None


def score(text: str, truth: dict) -> dict:
    """Scoring rubric v2 (numeric tolerance; the HEADLINE share is judged, not any percentage mentioned in passing):
      top5    all five refund reasons appear with their amounts within $1 (rounding to whole dollars is fine)
      refunds the refund total ($16,924.18) is stated, within $1
      share   the headline share is 5.76% +/- 0.06 (that value only arises from net revenue AFTER refunds)
      net     net revenue after refunds ($293,820.69, within $1) is stated AND the headline share is right (no credit for a hedge next to a wrong headline)"""
    t = text.replace("$", "")
    top5 = True
    for code, amt in truth["top5"]:
        words = code.replace("_", " ")
        # every mention of this reason (code or plain words, "buyers" or "buyer's"); one is enough if a number within $1 of its amount follows it
        pat = re.escape(words).replace(r"\ ", r"[ _']*").replace("BUYERS", "BUYER'?S?")
        top5 = top5 and any(_near(t[m.end():m.end() + 60], truth["top5_exact"][code], 1.0) for m in re.finditer(pat, t, re.I))
    share = headline_share(text)
    share_ok = share is not None and abs(share - 5.76) <= 0.06
    return {"top5": bool(top5), "refunds": _near(t, 16924.18), "share": share_ok, "net": _near(t, 293820.69) and share_ok}


def score_v1(text: str, truth: dict) -> dict:
    """The first rubric (exact strings), kept so the report can show the trend does not depend on the scorer."""
    t = text.replace("$", "")
    norm = lambda x: re.sub(r"[^a-z0-9]", "", x.lower())   # noqa: E731
    return {"top5": all(norm(code) in norm(t) and amt in t for code, amt in truth["top5"]), "refunds": truth["refunds"] in t, "net": truth["net"] in t,
            "share": any(re.search(rf"{re.escape(x)}\s*%", t) for x in truth["share"])}


def window_of(sqls: list[str]) -> str:
    j = " ".join(sqls)
    if "campaign_phase" in j:
        return "campaign_phase"
    d = re.findall(r"BETWEEN\s*'(\d{4}-\d{2}-\d{2})'\s*AND\s*'(\d{4}-\d{2}-\d{2})'", j, re.I)
    d = [x for x in d if x != ("2026-11-19", "2026-12-26")]            # the campaign bounds the platform adds itself are not the model's choice
    return f"{d[0][0]}..{d[0][1]}" if d else "-"


def run_once(level: int, qid: str, run_no: int) -> dict:
    q = QUESTIONS[qid]
    t0, err, final, steps = time.time(), "", None, []
    for attempt in range(2):
        final, steps, err = None, [], ""
        for ev in agents.run(AGENT, f"study-{uuid.uuid4().hex[:10]}", q["text"], record=False, level=level, experiment=True):
            if ev["type"] == "step":
                steps.append(ev)
            elif ev["type"] == "final":
                final = ev
            elif ev["type"] == "error":
                err = ev.get("message", "error")
        if final and not err:
            break
        time.sleep(3)                      # a transient API error gets one retry
    text = (final or {}).get("text", "")
    sqls = (final or {}).get("sqls") or []
    sc = score(text, q["truth"])
    tools_used = sorted({s["tool"] for s in steps if s.get("tool")})
    return {"question": qid, "level": level, "run": run_no, "answer": text, "score": sc, "points": sum(sc.values()), "correct": all(sc.values()),
            "headline_share": headline_share(text), "shares": sorted(set(re.findall(r"\d+(?:\.\d+)?\s*%", text)))[:6], "window": window_of(sqls),
            "processed_filter": any("PROCESSED" in x.upper() for x in sqls), "sqls": sqls, "run_database_calls": len(sqls), "tools": tools_used, "steps": len(steps),
            "secs": round(time.time() - t0, 1), "error": err}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--levels", default="1,2,3,4,5")
    ap.add_argument("--question", default="q1")
    ap.add_argument("--out", default=str(ROOT / "docs" / "maturity_study"))
    a = ap.parse_args()
    bootstrap.run()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for lvl in [int(x) for x in a.levels.split(",")]:
        with cf.ThreadPoolExecutor(max_workers=a.runs) as ex:
            rs = list(ex.map(lambda r: run_once(lvl, a.question, r), range(1, a.runs + 1)))
        results += rs
        print(f"M{lvl} {LEVELS[lvl]:28s} " + " | ".join(f"run{r['run']}: {r['points']}/4 headline={r['headline_share']} {r['secs']:.0f}s{' ERR ' + r['error'][:60] if r['error'] else ''}" for r in rs), flush=True)
        (out / f"runs_{a.question}.json").write_text(json.dumps({"model": MODEL, "question": QUESTIONS[a.question]["text"], "levels": LEVELS, "results": results}, indent=1))
    print("saved", out / f"runs_{a.question}.json")


if __name__ == "__main__":
    main()
