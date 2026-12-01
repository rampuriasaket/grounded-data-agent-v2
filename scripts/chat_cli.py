"""Quick CLI: python scripts/chat_cli.py <agent_id> "question" ["follow-up" ...]"""
import sys
import uuid

from app import agents, store

store.init_db()
aid, qs = sys.argv[1], sys.argv[2:]
sid = uuid.uuid4().hex[:8]
store.create_session(aid, "cli")
for q in qs:
    print(f"\n>>> {q}")
    for ev in agents.run(aid, sid, q):
        if ev["type"] == "step":
            print(f"  [{ev['t']:>5}s] {ev['who']:<14} {ev['kind']:<8} {ev['text'][:140]}" + (f"\n{'':32}{str(ev.get('detail'))[:160]}" if ev.get("detail") else ""))
        elif ev["type"] == "final":
            print(f"\n  FINAL ({ev['secs']}s) badge={ev['badge']} sources={len(ev.get('sources', []))}\n{ev['text']}")
            if ev["query"]:
                print("  rows:", ev["query"]["row_count"], ev["query"]["columns"], ev["query"]["rows"][:3])
        else:
            print("  ERROR", ev)
