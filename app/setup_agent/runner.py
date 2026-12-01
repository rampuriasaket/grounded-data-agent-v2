"""Runs the setup agents for one saved draft and streams what happens as events:
  step    {who, kind: call|result|think|report, text}        what an agent is doing
  plan    {plan, changed}                                   the whole plan after a change, and which items changed
  message {text}                                            the setup agent's reply to the user
  error   {message}   done {}
The draft is saved after every change, so a closed tab or a restart loses nothing."""
import json
import threading
import time
from typing import Iterator

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app import agents
from app.setup_agent import agent as team
from app.setup_agent import store
from app.setup_agent.plan import Draft, clean_refs, compose

MAX_TOOL_CALLS, MAX_SECONDS = 400, 1200
QUIET = {"get_plan", "list_tables"}
EDITS = {"set_column", "add_synonym", "add_value_synonym", "set_table_field", "finish_table", "set_agent", "add_glossary", "drop_item"}      # their call line says it all; only a refusal is worth a second line          # reading the plan is not worth a line in the activity list
_states: dict[str, dict] = {}
_lock = threading.Lock()

ROLE_OF = {"profile_table": "table analyst", "sample_rows": "table analyst", "distinct_values": "table analyst", "set_grain": "table analyst", "set_column": "table analyst",
           "add_synonym": "table analyst", "add_value_synonym": "table analyst", "set_table_field": "table analyst", "finish_table": "table analyst",
           "check_join": "joins planner", "add_join": "joins planner", "add_measure": "measures planner", "add_glossary": "definitions planner",
           "add_sample": "definitions planner", "set_agent": "definitions planner"}


def state(run_id: str) -> dict:
    """The draft and the agent for a run, built once and kept while the server runs."""
    with _lock:
        st = _states.get(run_id)
        if st is None:
            r = store.get(run_id)
            if not r:
                raise KeyError("Unknown setup run")
            draft = Draft(r["plan"])
            st = _states[run_id] = {"draft": draft, "agent": None, "busy": False}
        return st


def forget(run_id: str):
    with _lock:
        _states.pop(run_id, None)


def who_of(name: str, args: dict) -> str:
    role = ROLE_OF.get(name)
    if role == "table analyst" and (args or {}).get("table"):
        return f"table analyst · {args['table']}"
    return role or "Setup agent"


def describe_call(name: str, a: dict) -> str:
    a = a or {}
    t = a.get("table") or a.get("from_table") or ""
    return {
        "task": lambda: f"Handing work to {a.get('subagent_type', 'a subagent').replace('_', ' ')}",
        "profile_table": lambda: f"Profiling {t}", "sample_rows": lambda: f"Looking at a few rows of {t}",
        "distinct_values": lambda: f"Looking at the values of {t}.{a.get('column')}", "check_join": lambda: f"Testing the join {a.get('from_table')} to {a.get('to_table')}",
        "add_join": lambda: f"Adding the join {a.get('from_table')} to {a.get('to_table')}", "run_check": lambda: "Running a check query",
        "set_table_field": lambda: f"Writing the {a.get('field')} of {t}", "set_grain": lambda: f"Checking the grain of {t}: {', '.join(a.get('columns') or [])}",
        "set_column": lambda: f"Describing {t}.{a.get('column')}", "add_synonym": lambda: f"Adding the synonym '{a.get('synonym')}' to {t}.{a.get('column')}",
        "add_value_synonym": lambda: f"Adding '{a.get('synonym')}' for the value '{a.get('value')}'", "add_measure": lambda: f"Testing the measure {a.get('name')}",
        "add_filter": lambda: f"Testing the filter {a.get('name')} on {t}", "add_glossary": lambda: f"Adding the term {a.get('term')}", "add_sample": lambda: f"Testing a sample question",
        "set_agent": lambda: "Drafting the agent", "ask_question": lambda: f"Asking you: {a.get('text')}", "finish_table": lambda: f"Finished {t}", "get_plan": lambda: "Reading the plan",
        "list_tables": lambda: "Listing the tables", "list_available_tables": lambda: "Looking for tables that are not in the plan yet", "add_tables": lambda: f"Adding tables: {', '.join(a.get('tables') or [])}", "drop_item": lambda: f"Dropping {a.get('kind')} {a.get('item_id')}",
    }.get(name, lambda: f"Using {name}")()


def describe_result(name: str, content: str) -> str:
    try:
        d = json.loads(content)
    except ValueError:
        return agents._short(content, 200)
    if isinstance(d, dict) and d.get("error"):
        return "Could not: " + agents._short(str(d["error"]), 240)
    if name == "profile_table":
        return f"{d.get('rows')} rows, {len(d.get('columns', []))} columns" + (f", primary key {', '.join(d['primary_key'])}" if d.get("primary_key") else "")
    if name == "check_join":
        return f"{round((d.get('match_rate') or 0) * 100, 1)}% match, {d.get('cardinality')}"
    if name == "run_check":
        return f"{d.get('row_count')} row(s) in {d.get('ms')} ms"
    if name in ("add_measure", "add_sample", "add_filter", "add_join"):
        return "Added: " + agents._short(d.get("evidence") or str(d.get("result_preview") or d.get("rows") or "ran"), 160)
    if name == "get_plan":
        return "Read the plan"
    return "Done"


def run(run_id: str, message: str, refs: list[dict] | None = None) -> Iterator[dict]:
    st = state(run_id)
    draft: Draft = st["draft"]
    t0 = time.time()
    saved = store.get(run_id)
    refs = clean_refs(refs)
    messages = list(saved["messages"]) + [{"role": "user", "text": message, **({"refs": refs} if refs else {})}]
    sent = compose(draft.snapshot(), message, refs)
    steps, calls, final_text = [], 0, ""
    yield {"type": "plan", "plan": draft.snapshot(), "changed": []}
    try:
        if st["agent"] is None:
            st["agent"] = team.build(draft)
        stream = st["agent"].stream({"messages": [HumanMessage(sent)]}, {"configurable": {"thread_id": run_id}, "recursion_limit": 160}, stream_mode="updates", subgraphs=True)
        pending: dict[str, tuple[str, dict]] = {}
        version = draft.plan["version"]
        for ns, chunk in stream:
            if time.time() - t0 > MAX_SECONDS or calls > MAX_TOOL_CALLS:
                raise RuntimeError("This run used up its time or tool budget. Ask again to continue where it stopped.")
            for _node, upd in (chunk or {}).items():
                if not isinstance(upd, dict):
                    continue
                msgs = upd.get("messages") or []
                if hasattr(msgs, "value"):
                    msgs = msgs.value
                for m in msgs:
                    if isinstance(m, AIMessage):
                        txt = agents._text(m.content).strip()
                        if m.tool_calls:
                            for tc in m.tool_calls:
                                calls += 1
                                pending[tc["id"]] = (tc["name"], tc["args"] or {})
                                if tc["name"] in QUIET:
                                    continue
                                step = {"who": who_of(tc["name"], tc["args"]) if tc["name"] != "task" else "Setup agent", "kind": "call", "text": describe_call(tc["name"], tc["args"]), "t": round(time.time() - t0, 1)}
                                steps.append(step)
                                yield {"type": "step", **step}
                        elif txt:
                            if not ns:
                                final_text = txt
                            else:
                                step = {"who": "Subagent", "kind": "report", "text": agents._short(txt, 450), "t": round(time.time() - t0, 1)}
                                steps.append(step)
                                yield {"type": "step", **step}
                    elif isinstance(m, ToolMessage):
                        name, args = pending.get(m.tool_call_id, (m.name or "", {}))
                        if name == "task" or name in QUIET:
                            continue
                        content = agents._text(m.content)
                        if name in EDITS and '"error"' not in content[:20]:
                            if draft.plan["version"] != version:
                                version = draft.plan["version"]
                                store.save(run_id, plan=draft.snapshot())
                                yield {"type": "plan", "plan": draft.snapshot(), "changed": draft.drain_changes()}
                            continue
                        step = {"who": who_of(name, args), "kind": "result", "text": describe_result(name, content), "t": round(time.time() - t0, 1)}
                        steps.append(step)
                        yield {"type": "step", **step}
                        if draft.plan["version"] != version:
                            version = draft.plan["version"]
                            store.save(run_id, plan=draft.snapshot())
                            yield {"type": "plan", "plan": draft.snapshot(), "changed": draft.drain_changes()}
    except Exception as e:  # noqa: BLE001
        store.save(run_id, plan=draft.snapshot(), messages=messages + [{"role": "assistant", "text": f"Stopped: {type(e).__name__}: {str(e)[:300]}", "error": True}])
        yield {"type": "plan", "plan": draft.snapshot(), "changed": draft.drain_changes()}
        yield {"type": "error", "message": f"{type(e).__name__}: {str(e)[:400]}"}
        return
    store.save(run_id, plan=draft.snapshot(), messages=messages + [{"role": "assistant", "text": final_text, "steps": steps[-300:], "secs": round(time.time() - t0, 1)}])
    yield {"type": "plan", "plan": draft.snapshot(), "changed": draft.drain_changes()}
    yield {"type": "message", "text": final_text, "secs": round(time.time() - t0, 1)}
