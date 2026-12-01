"""Re-score saved runs with the current scorer (no model calls): python experiments/maturity/rescore.py [docs/maturity_study/runs_q1.json]"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import study  # noqa: E402

p = Path(sys.argv[1] if len(sys.argv) > 1 else study.ROOT / "docs" / "maturity_study" / "runs_q1.json")
d = json.loads(p.read_text())
qid = next(iter({r["question"] for r in d["results"]}))
for r in d["results"]:
    r["score"] = study.score(r["answer"], study.QUESTIONS[qid]["truth"])
    r["score_v1"] = study.score_v1(r["answer"], study.QUESTIONS[qid]["truth"])
    r["headline_share"] = study.headline_share(r["answer"])
    r["points"], r["correct"] = sum(r["score"].values()), all(r["score"].values())
    r["points_v1"] = sum(r["score_v1"].values())
p.write_text(json.dumps(d, indent=1))
print("re-scored", len(d["results"]), "runs")
