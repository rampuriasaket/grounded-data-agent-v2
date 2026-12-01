"""The ID lock: every ID ever issued, with the key it stands for. A pull request that removes an ID, changes what it stands for, or reuses a
retired one fails the test. New IDs are added by running `python -m app.ontology.lock`; an ID that is no longer wanted is marked retired by hand."""
import json
import sys

from app import ontology


def read() -> dict:
    return json.loads(ontology.LOCK.read_text()) if ontology.LOCK.exists() else {"ids": {}}


def problems() -> list[str]:
    lock, now, errs = read()["ids"], ontology.all_ids(), []
    for i, v in lock.items():
        if v.get("status") == "retired":
            if i in now:
                errs.append(f"{i} is retired and must not be used again")
        elif i not in now:
            errs.append(f"{i} was removed from the schema. Mark it retired in ids.lock.json instead of deleting it")
        elif now[i]["key"] != v["key"]:
            errs.append(f"{i} used to stand for '{v['key']}' and now stands for '{now[i]['key']}'. Give the new meaning a new ID")
        elif now[i]["kind"] != v["kind"]:
            errs.append(f"{i} changed kind from {v['kind']} to {now[i]['kind']}")
    for i in now:
        if i not in lock:
            errs.append(f"{i} is new: run `python -m app.ontology.lock` to record it")
    return errs


def write() -> int:
    """Record new IDs. Existing entries are never changed."""
    lock, now = read(), ontology.all_ids()
    added = 0
    for i, v in now.items():
        if i not in lock["ids"]:
            lock["ids"][i] = {**v, "status": "active"}
            added += 1
    ontology.LOCK.write_text(json.dumps(lock, indent=1, sort_keys=True) + "\n")
    return added


if __name__ == "__main__":
    n = write()
    print(f"{n} new ids recorded")
    errs = problems()
    print("\n".join(errs) or "lock is consistent")
    sys.exit(1 if errs else 0)
