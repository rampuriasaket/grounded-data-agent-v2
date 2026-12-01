"""Maturity levels M1 to M5: the tool ladder, what each level can see, and how the agent is assembled at each level. No model calls."""
import json
import os

import pytest
from fastapi.testclient import TestClient

from app import agents, catalog, maturity, sqlguard, store, tools
from app.graph import KnowledgeGraph
from app.main import app

client = TestClient(app)
AGENT = "thanksgiving_sales"


@pytest.fixture(scope="module")
def full():
    return catalog.effective(store.get_config(AGENT))


def at(full, n, data_ops=False):
    return maturity.apply_level(full, n, data_ops)


def toolset(cfg):
    return tools.make_tools(cfg, KnowledgeGraph(cfg))


def test_the_ladder_is_cumulative_and_m5_is_the_default():
    d = maturity.describe()
    assert d["default"] == 5 and [x["level"] for x in d["levels"]] == [1, 2, 3, 4, 5]
    assert maturity.tools_up_to(1) == ["list_tables", "get_table_schema"]
    assert maturity.tools_up_to(2) == ["list_tables", "get_table_schema", "find_tables", "search_columns"]
    for n in range(1, 5):
        assert set(maturity.tools_up_to(n)) < set(maturity.tools_up_to(n + 1))                     # each level keeps everything below it and adds
    assert maturity.tools_up_to(5)[-4:] == ["kg_search", "kg_neighbors", "find_join_path", "get_metric"]
    assert maturity.clamp(0) == 1 and maturity.clamp(9) == 5 and maturity.clamp("x") == 5          # out-of-range input never breaks a chat


def test_every_tool_a_level_offers_exists(full):
    T = toolset(full)
    for n in range(1, 6):
        assert all(t in T for t in maturity.architect_tools(n)), n


def test_each_level_sees_only_its_own_layers(full):
    m1, m2, m3, m4, m5 = (at(full, n) for n in range(1, 6))
    t = lambda c: next(x for x in c["tables"] if x["name"] == "gold_refunds_mart")   # noqa: E731
    assert not t(m1)["desc"] and not any(c["desc"] for c in t(m1)["columns"]) and t(m1)["kind"] == "table"           # M1: names and types only
    assert t(m2)["desc"] and any(c["desc"] for c in t(m2)["columns"]) and not m2["joins"] and not t(m2)["filters"]      # M2: descriptions, nothing else
    assert m3["joins"] and t(m3)["filters"] and m3["samples"] and not m3["glossary"] and not any(c["synonyms"] or c["valueSyn"] for x in m3["tables"] for c in x["columns"])
    assert m4["glossary"] and any(c["synonyms"] or c["valueSyn"] for x in m4["tables"] for c in x["columns"]) and not m4["metrics"]["measures"]
    assert m5["metrics"]["measures"]
    assert all(v["health"] == "HEALTHY" and not v["jobs"] for v in m5["ops"]["tables"].values())                     # Data Ops stays out unless asked for
    assert at(full, 5, True)["ops"]["tables"]["gold_refunds_mart"]["health"] == "CRITICAL-INC"                       # ... and is the full agent's at M5
    assert full["joins"] and full["glossary"]                                                                          # applying a level never changes the original


def test_new_tools_answer_from_their_own_level(full):
    m1, m2, m3 = (toolset(at(full, n)) for n in (1, 2, 3))
    ft = json.loads(m2["find_tables"].invoke({"query": "refunds returned"}))["matches"]
    assert ft and ft[0]["table"] == "gold_refunds_mart" and ft[0]["description"]                                       # M2: found by what it is described as
    assert not any(h["description"] for h in json.loads(m1["find_tables"].invoke({"query": "refunds"}))["matches"])      # M1 has no descriptions to search
    sc = json.loads(m2["search_columns"].invoke({"query": "refund amount"}))["matches"]
    assert any(c["column"] == "gold_refunds_mart.refund_amount" and c["description"] for c in sc)
    assert json.loads(m2["get_joins"].invoke({}))["joins"] == []                                                       # joins are an M3 layer
    j = json.loads(m3["get_joins"].invoke({"table": "gold_refunds_mart"}))["joins"]
    assert j and all("gold_refunds_mart" in (x["from"], x["to"]) for x in j) and all(x["clause"] for x in j)
    f = json.loads(m3["get_filters"].invoke({"table": "gold_refunds_mart"}))["filters"]
    assert any(x["type"] == "mandatory" and "PROCESSED" in x["sql"] for x in f)


def test_mandatory_filters_are_applied_by_the_platform_from_m3(full):
    sql = "SELECT COUNT(*) FROM gold_orders_mart"
    assert sqlguard.prepare(at(full, 2), sql).injected == []                       # M2: nothing to inject
    assert len(sqlguard.prepare(at(full, 3), sql).injected) >= 3                   # M3: the platform adds them


def test_prompts_match_the_tools_each_level_has(full):
    for n in range(1, 6):
        names = maturity.architect_tools(n)
        text = agents.ARCHITECT_LITE.format(tool_lines="\n".join("- " + agents.TOOL_LINES[t] for t in names))
        assert all(t in text for t in names)
        assert not [t for t in set(sum((m["tools"] for m in maturity.LEVELS.values()), [])) - set(names) if t + "(" in text]   # it never mentions a tool the level lacks
    lite = agents.SUPERVISOR_LITE.format(name="x", desc="", as_of="now")
    assert "data_ops" not in lite and "kg_explorer" not in lite and "sql_architect" in lite
    assert "data_ops" not in agents.SUPERVISOR_NO_OPS.replace("{gov_step}", "") and "kg_explorer" in agents.SUPERVISOR_NO_OPS        # the full prompt, minus Data Ops
    assert "data_ops" in agents.SUPERVISOR_PROMPT                                                                                   # the default is untouched


def test_how_a_run_is_assembled():
    p = {n: maturity.profile(n) for n in range(1, 6)}
    assert all(not p[n]["full"] and not p[n]["data_ops"] and not p[n]["instructions"] for n in range(1, 5))
    assert p[5] == {"level": 5, "full": True, "data_ops": True, "instructions": True, "kg_explorer": True}                        # chat M5 = the full agent
    e = maturity.profile(5, experiment=True)
    assert not e["full"] and not e["data_ops"] and not e["instructions"]                                                          # an experiment is the plain ladder at every level


@pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="building a deep agent needs the model client configured (no call is made)")
def test_agents_build_at_every_level_and_are_cached_per_chat():
    built = {}
    for n in range(1, 6):
        for exp in (False, True):
            agent, cfg, kg, build, _ = agents.chat_agent(AGENT, "chatA", n, exp)
            built[(n, exp)] = agent
            assert (not cfg["instructions"]) == (n < 5 or exp)
    assert len({id(a) for a in built.values()}) >= 9                                           # distinct agents (the chat's M5 is its own; experiments' M1-M5 and the chat's M1-M4 are separate builds)
    assert agents.chat_agent(AGENT, "chatA", 3, False)[0] is built[(3, False)]                 # the same chat, same build: nothing is reloaded
    assert agents.chat_agent(AGENT, "chatA")[0] is built[(5, False)] and agents.chat_agent(AGENT, "chatA", 99)[0] is built[(5, False)]   # default and out-of-range are the full agent
    assert agents.chat_agent(AGENT, "chatB", 3, False)[0] is not built[(3, False)]             # another chat has its own agent and its own copy of the graph
    assert agents.chat_agent(AGENT, "chatB", 3, False)[2] is not agents.chat_agent(AGENT, "chatA", 3, False)[2]
    agents.invalidate(AGENT)
    assert agents.chat_agent(AGENT, "chatA", 3, False)[0] is not built[(3, False)]             # invalidation clears every chat and level


def test_the_picker_api():
    d = client.get("/api/maturity").json()
    assert d["default"] == 5 and len(d["levels"]) == 5 and all(l["name"] and l["adds"] and l["can"] and l["tools"] for l in d["levels"])
    assert d["levels"][0]["label"] == "M1" and d["levels"][4]["tools_total"] == 12


def test_each_level_has_its_own_conversation_memory_inside_a_chat():
    t = lambda lvl, exp=False: agents.thread_id("chat1", lvl, exp)   # noqa: E731
    assert t(5) == "chat1" and t(maturity.DEFAULT_LEVEL) == "chat1"          # the full agent keeps the chat's memory exactly as before
    assert len({t(1), t(2), t(3), t(4), t(5)}) == 5                           # a follow-up stays at its level; nothing leaks between levels
    assert t(3) == t(3) and t(5, True) != t(5)                                # the same level in the same chat is the same memory; experiments are separate from the chat
