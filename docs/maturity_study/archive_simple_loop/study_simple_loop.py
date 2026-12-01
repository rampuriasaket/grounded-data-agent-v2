"""Maturity study: the SAME question, the SAME model and the SAME agent loop at six levels of grounding (docs/domain_agent_maturity_model.md).

Only what the agent is told about the data, and which tools it may use, changes from level to level:
  M1 table and column names and types          M2 + table and column descriptions          M3 + joins, filters (incl. the mandatory ones), sample queries
  M4 + glossary, synonyms and value synonyms   M5 + metrics and the knowledge-graph tools    M6 + Data Ops (declared health, owner, who to contact)
The levels are applied in memory to the compiled agent configuration (nothing in any database is changed). The study runs on a throwaway data folder.

usage: python experiments/maturity/study.py [--runs 3] [--levels 1,2,3,4,5,6] [--question q1] [--out docs/maturity_study]
"""
import argparse
import concurrent.futures as cf
import copy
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

from langchain_anthropic import ChatAnthropic  # noqa: E402
from langchain_core.messages import AIMessage, ToolMessage  # noqa: E402
from langgraph.prebuilt import create_react_agent  # noqa: E402

from app import bootstrap, catalog, dataops, store, tools  # noqa: E402
from app.graph import KnowledgeGraph  # noqa: E402

MODEL = "claude-sonnet-5-5"
AGENT = "thanksgiving_sales"          # eight tables: the three marts, dim_date, stores, products, promotions, customers
LEVELS = {1: "Names and types", 2: "+ Descriptions", 3: "+ Joins, filters, samples", 4: "+ Glossary, synonyms", 5: "+ Metrics, knowledge graph", 6: "+ Data Ops"}
TOOLS = {1: ["list_tables", "get_table_schema", "run_database"], 3: ["get_sample_queries"], 4: ["resolve_term"],
         5: ["kg_search", "kg_neighbors", "find_join_path", "get_metric"], 6: ["check_table_health", "get_table_ops"]}

QUESTIONS = {
    "q1": {"text": "What are the top 5 refund reasons by refund amount, and what share of net revenue was refunded in Cyber Week?",
           # ground truth under the pinned definitions (docs/use_case_definition_drift.md): Cyber Week 2026-11-30..2026-12-04 by campaign_phase,
           # refunds attributed to the ORDER date, processed refunds only, valid orders only, net revenue = sales after refunds
           "truth": {"refunds": "16,924.18", "net": "293,820.69", "share": ["5.76", "5.8"],
                     "top5": [("BUYERS_REMORSE", "7,264"), ("DEFECTIVE_ITEM", "4,992"), ("NOT_AS_DESCRIBED", "1,674"), ("WRONG_SIZE", "1,313"), ("LATE_DELIVERY", "998")],
                     "top5_exact": {"BUYERS_REMORSE": 7264.16, "DEFECTIVE_ITEM": 4992.55, "NOT_AS_DESCRIBED": 1674.06, "WRONG_SIZE": 1313.86, "LATE_DELIVERY": 998.05}}},
}

SYSTEM = ("You are a data analyst agent for a retail company. Answer the user's question using your tools and the database they give access to. "
          "Run SQL with run_database (read-only SQLite) and base every figure on query results. State the period, population and assumptions you used. Keep the answer under 200 words.")
SYSTEM_M6 = SYSTEM + " Before answering, check the health of the data you used with check_table_health. If a source table is not HEALTHY, say so clearly and tell the user who to contact."


def apply_level(cfg: dict, n: int) -> dict:
    """What the agent is allowed to know at level n (M1..M6). Everything above n is removed from the compiled configuration."""
    cfg = copy.deepcopy(cfg)
    cfg["instructions"] = ""
    for t in cfg["tables"]:
        if n < 2:
            t["desc"], t["entity"], t["kind"] = "", "", "table"
        if n < 3:
            t["filters"] = []
        for c in t["columns"]:
            if n < 2:
                c["desc"] = ""
            if n < 4:
                c["synonyms"], c["valueSyn"] = [], {}
    if n < 3:
        cfg["joins"], cfg["samples"] = [], []
    if n < 4:
        cfg["glossary"] = []
    if n < 5:
        cfg["metrics"] = {"measures": []}
    if n < 6:
        cfg["ops"] = {"tables": {t["name"]: dataops.empty_view(t["name"]) for t in cfg["tables"]}, "jobs": []}
    return cfg


def tool_names(n: int) -> list[str]:
    return [t for lvl, names in TOOLS.items() if lvl <= n for t in names]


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
    norm = lambda x: re.sub(r"[^a-z0-9]", "", x.lower())   # noqa: E731   ("Buyer's remorse" and BUYERS_REMORSE are the same reason)
    t, nt = text.replace("$", ""), norm(text)
    top5 = True
    for code, amt in truth["top5"]:
        i = nt.find(norm(code))
        top5 = top5 and i >= 0
        if i >= 0:
            # find this reason in the original text (case/punctuation-insensitive) and read the first number after it
            pos = next((m.end() for m in re.finditer(re.escape(code.replace("_", " ")).replace(r"\ ", r"[ _']*").replace("BUYERS", "BUYERS?'?S?"), t, re.I)), None)
            top5 = top5 and pos is not None and _near(t[pos:pos + 60], truth["top5_exact"][code], 1.0)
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


def run_once(level: int, base_cfg: dict, qid: str, run_no: int) -> dict:
    q = QUESTIONS[qid]
    cfg = apply_level(base_cfg, level)
    T = tools.make_tools(cfg, KnowledgeGraph(cfg))
    chosen = [T[n] for n in tool_names(level) if n in T]
    agent = create_react_agent(ChatAnthropic(model=MODEL, max_tokens=8192), chosen, prompt=SYSTEM_M6 if level == 6 else SYSTEM)
    t0, err, msgs = time.time(), "", []
    for attempt in range(2):
        try:
            msgs = agent.invoke({"messages": [("user", q["text"])]}, config={"configurable": {"thread_id": uuid.uuid4().hex}, "recursion_limit": 80})["messages"]
            err = ""
            break
        except Exception as e:  # noqa: BLE001   (a transient API error gets one retry)
            err = f"{type(e).__name__}: {str(e)[:200]}"
            time.sleep(3)
    text = next((m.content if isinstance(m.content, str) else "".join(b.get("text", "") for b in m.content if isinstance(b, dict)) for m in reversed(msgs) if isinstance(m, AIMessage) and m.content and not m.tool_calls), "")
    calls = [tc for m in msgs if isinstance(m, AIMessage) for tc in m.tool_calls]
    sqls = [tc["args"].get("sql", "") for tc in calls if tc["name"] == "run_database"]
    rejected = sum(1 for m in msgs if isinstance(m, ToolMessage) and m.name == "run_database" and '"ok": false' in str(m.content)[:40].lower())
    sc = score(text, q["truth"])
    return {"question": qid, "level": level, "run": run_no, "answer": text, "score": sc, "points": sum(sc.values()), "correct": all(sc.values()),
            "shares": sorted(set(re.findall(r"\d+(?:\.\d+)?\s*%", text)))[:6], "window": window_of(sqls), "processed_filter": any("PROCESSED" in s.upper() for s in sqls),
            "flags_data_health": bool(re.search(r"CRITICAL-INC|DEGRADED-DQ|INC-89211|incident", text, re.I)), "sqls": sqls, "run_database_calls": len(sqls), "rejected_queries": rejected,
            "tools": sorted({tc["name"] for tc in calls}), "steps": len(calls), "secs": round(time.time() - t0, 1), "error": err}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--levels", default="1,2,3,4,5,6")
    ap.add_argument("--question", default="q1")
    ap.add_argument("--out", default=str(ROOT / "docs" / "maturity_study"))
    a = ap.parse_args()
    bootstrap.run()
    base = catalog.effective(store.get_config(AGENT))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for lvl in [int(x) for x in a.levels.split(",")]:
        with cf.ThreadPoolExecutor(max_workers=a.runs) as ex:
            rs = list(ex.map(lambda r: run_once(lvl, base, a.question, r), range(1, a.runs + 1)))
        results += rs
        print(f"M{lvl} {LEVELS[lvl]:28s} " + " | ".join(f"run{r['run']}: {r['points']}/4 win={r['window']} shares={','.join(r['shares']) or '-'}{' ERR' if r['error'] else ''}" for r in rs), flush=True)
        (out / f"runs_{a.question}.json").write_text(json.dumps({"model": MODEL, "question": QUESTIONS[a.question]["text"], "levels": LEVELS, "results": results}, indent=1))
    print("saved", out / f"runs_{a.question}.json")


if __name__ == "__main__":
    main()
