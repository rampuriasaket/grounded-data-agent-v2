"""The context graph lifecycle: build from the config tables, validate against the ontology (flag, never block), persist, keep in step, load per chat."""
import copy
import json
import threading

import pytest
import yaml
from fastapi.testclient import TestClient

from app import agents, catalog, cgstore, dataops, db, maturity, ontology, store
from app.ontology import CLS, REL
from app.graph import KnowledgeGraph
from app.main import app

AGENT = "thanksgiving_sales"
client = TestClient(app)


def canon(kg):
    nodes = {n: (d["cls"], d["label"], d["sub"], json.dumps(d["props"], sort_keys=True, default=str)) for n, d in kg.G.nodes(data=True)}
    edges = sorted((f, t, d["rel"], d["label"], json.dumps({k: v for k, v in d.items() if k not in ("rel", "label")}, sort_keys=True, default=str)) for f, t, d in kg.G.edges(data=True))
    return nodes, edges


def full_cfg():
    return catalog.effective(store.get_config(AGENT))


def change_catalog():
    with db.tx() as c:
        db.bump(c, "catalog_version")


def change_agent():
    cfg = store.get_config(AGENT)
    store.save_config(AGENT, {**cfg, "instructions": (cfg.get("instructions") or "") + " (edited)"})


def change_dataops():
    tid = dataops.snapshot()["tables"]["gold_refunds_mart"]["table_id"]
    dataops.update_table(tid, {"health": "DEGRADED-DQ", "note": "late"}, "test")


def onto_with(mutate):
    """A copy of the schema, changed by `mutate` (the code's own schema is never touched)."""
    d = copy.deepcopy(ontology.load())
    mutate(d)
    return d


# ───────────── build, files, pointer ─────────────
def test_a_build_writes_the_files_and_the_pointer_and_all_three_agree():
    st = cgstore.ensure(AGENT)
    assert st["rebuilt"] and st["build"] == 1 and st["reason"] == "first build"
    meta = json.loads((cgstore.graph_dir(AGENT) / "meta.json").read_text())
    kgf = json.loads((cgstore.graph_dir(AGENT) / "kg.json").read_text())
    ptr = cgstore.pointer(AGENT)
    assert ptr["build"] == meta["build"] == kgf["build"] == 1
    assert meta["nodes"] == len(kgf["nodes"]) == ptr["nodes"] and meta["edges"] == len(kgf["edges"]) == ptr["edges"]
    assert set(meta["sources"]) == {"agent", "catalog", "schema", "feedback", "format"} and meta["ontology_version"] == ontology.load()["version"]
    assert not list(cgstore.graph_dir(AGENT).glob("*.tmp"))             # written atomically: no half files left behind


def test_a_fresh_graph_is_not_rebuilt_and_each_kind_of_change_rebuilds_it_once(monkeypatch):
    cgstore.ensure(AGENT)
    assert cgstore.ensure(AGENT)["rebuilt"] is False and cgstore.pointer(AGENT)["build"] == 1
    for n, (change, why) in enumerate([(change_agent, "settings"), (change_catalog, "catalog"), (change_dataops, "Data Ops"),
                                       (lambda: monkeypatch.setattr(ontology, "fingerprint", lambda: "a-new-schema"), "ontology")], start=2):
        change()
        st = cgstore.ensure(AGENT)
        assert st["rebuilt"] and st["build"] == n and why in st["reason"], (why, st)
        assert cgstore.ensure(AGENT)["rebuilt"] is False and cgstore.pointer(AGENT)["build"] == n


def test_missing_or_out_of_step_files_are_rebuilt():
    cgstore.ensure(AGENT)
    (cgstore.graph_dir(AGENT) / "kg.json").unlink()
    st = cgstore.ensure(AGENT)
    assert st["rebuilt"] and "out of step" in st["reason"]
    (cgstore.graph_dir(AGENT) / "meta.json").write_text(json.dumps({"build": 99}))      # the file says another build than the database pointer
    assert cgstore.ensure(AGENT)["rebuilt"]


def test_a_failed_rebuild_keeps_the_last_good_graph(monkeypatch):
    cgstore.ensure(AGENT)
    change_catalog()
    monkeypatch.setattr(cgstore, "_build", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bad config")))
    st = cgstore.ensure(AGENT)
    assert st["stale"] and "bad config" in st["error"] and st["build"] == 1
    kg, build = cgstore.load(AGENT)
    assert build == 1 and kg.G.number_of_nodes() > 0                      # still usable
    assert "bad config" in cgstore.pointer(AGENT)["error"]
    monkeypatch.undo()
    assert cgstore.ensure(AGENT)["rebuilt"] and cgstore.pointer(AGENT)["error"] is None    # the next good build clears it


def test_a_failed_first_build_raises(monkeypatch):
    monkeypatch.setattr(cgstore, "_build", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("nothing to fall back to")))
    with pytest.raises(RuntimeError):
        cgstore.ensure(AGENT)


def test_concurrent_users_cause_one_rebuild():
    cgstore.ensure(AGENT)
    change_catalog()
    out = []
    ts = [threading.Thread(target=lambda: out.append(cgstore.ensure(AGENT))) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert cgstore.pointer(AGENT)["build"] == 2 and sum(1 for o in out if o["rebuilt"]) == 1    # the first builds, the rest find it done


# ───────────── the saved graph is the graph ─────────────
def test_the_saved_graph_loads_back_identical_and_answers_the_same():
    cfg = full_cfg()
    fresh = KnowledgeGraph(cfg)
    loaded, build = cgstore.load(AGENT)
    assert build == 1 and canon(loaded) == canon(fresh)
    assert loaded.violations == fresh.violations and loaded.warnings == fresh.warnings
    assert loaded.resolve_term("electronics") == fresh.resolve_term("electronics")
    assert loaded.table_schema("gold_refunds_mart") == fresh.table_schema("gold_refunds_mart")
    assert loaded.metric("gross_sales") == fresh.metric("gross_sales")
    assert loaded.join_path("gold_orders_mart", "dim_customers") == fresh.join_path("gold_orders_mart", "dim_customers")


@pytest.mark.parametrize("data_ops", [False, True])
@pytest.mark.parametrize("level", [1, 2, 3, 4, 5])
def test_the_maturity_level_is_a_filter_over_the_full_graph_and_equals_building_at_that_level(level, data_ops):
    cfg = full_cfg()
    full, _ = cgstore.load(AGENT)
    view = maturity.mask_graph(full, level, data_ops)
    assert canon(view) == canon(KnowledgeGraph(maturity.apply_level(cfg, level, data_ops)))
    assert view.cfg == maturity.apply_level(cfg, level, data_ops)
    assert full.G.number_of_nodes() == KnowledgeGraph(cfg).G.number_of_nodes()      # the saved graph itself is untouched by filtering


# ───────────── validation: the ontology flags, it never blocks ─────────────
def test_new_things_in_the_ontology_do_not_touch_any_graph():                      # declared in the schema, but the builder does not create them
    cfg = full_cfg()
    base = KnowledgeGraph(cfg)

    def add(d):
        d["classes"].append({"id": "cls.dashboard", "name": "Dashboard", "default_name": "Dashboard", "group": "semantic", "description": "", "default_description": "", "attributes": []})
        d["relations"].append({"id": "rel.shows", "name": "SHOWS", "default_name": "SHOWS", "description": "", "default_description": "", "symmetric": False, "attributes": [],
                               "pairs": [{"from": "cls.dashboard", "to": CLS.METRIC, "out": "0..*", "in": "0..*"}], "domain": ["cls.dashboard"], "range": [CLS.METRIC]})
    kg = KnowledgeGraph(cfg, onto=onto_with(add))
    assert kg.violations == base.violations and canon(kg) == canon(base)


def test_something_the_builder_creates_but_the_ontology_lacks_is_flagged_and_still_built():
    cfg = full_cfg()
    onto = onto_with(lambda d: None)
    onto["classes"] = [c for c in onto["classes"] if c["id"] != CLS.METRIC]                         # the builder emits Metric nodes; the ontology no longer defines them
    onto["relations"] = [r for r in onto["relations"] if r["id"] != REL.DEPENDS_ON]
    kg = KnowledgeGraph(cfg, onto=onto)
    assert any(f"its class {CLS.METRIC} is not in the ontology" in v for v in kg.violations)
    assert any(f"Relationship {REL.DEPENDS_ON} is not in the ontology" in v for v in kg.violations)
    assert any(d["cls"] == CLS.METRIC for _, d in kg.G.nodes(data=True))                             # flagged, but built all the same


def test_an_existing_rule_changed_flags_every_graph_and_the_violations_are_recorded_with_the_build(monkeypatch):
    cgstore.ensure(AGENT)
    base_violations = cgstore.pointer(AGENT)["violations"]
    narrowed = onto_with(lambda d: [r.update(pairs=[p for p in r["pairs"] if p["to"] != CLS.TABLE], range=[x for x in r["range"] if x != CLS.TABLE])
                                    for r in d["relations"] if r["id"] == REL.DEPENDS_ON])           # a metric may no longer depend on a table
    monkeypatch.setattr(ontology, "load", lambda: narrowed)
    monkeypatch.setattr(ontology, "fingerprint", lambda: "narrowed")
    st = cgstore.ensure(AGENT)
    assert st["rebuilt"] and st["violations"] > base_violations and "ontology" in st["reason"]
    kg, _ = cgstore.load(AGENT)
    assert kg.violations and kg.G.number_of_nodes() > 0                                              # flagged and built


# ───────────── each chat holds its own copy ─────────────
def test_a_chat_keeps_its_graph_until_the_build_changes_then_reloads_and_says_so():
    kg1, b1, n1 = cgstore.chat_graph("chat1", AGENT)
    assert b1 == 1 and n1 and "rebuilt before your first question" in n1          # the first chat of a fresh agent triggered the build
    kg2, b2, n2 = cgstore.chat_graph("chat1", AGENT)
    assert kg2 is kg1 and b2 == 1 and n2 is None                                 # same build: nothing is reloaded, nothing is said
    change_dataops()
    kg3, b3, n3 = cgstore.chat_graph("chat1", AGENT)
    assert b3 == 2 and kg3 is not kg1 and "build 1 to 2" in n3 and "Data Ops" in n3
    assert cgstore.chat_graph("chat1", AGENT)[0] is kg3                          # and it settles again


def test_chats_never_share_a_graph():
    cgstore.ensure(AGENT)
    a, _, _ = cgstore.chat_graph("alice", AGENT)
    b, _, nb = cgstore.chat_graph("bob", AGENT)
    assert a is not b and nb is None                                             # bob finds a graph that is already current: loaded for him alone, no notice
    change_catalog()
    a2, _, na = cgstore.chat_graph("alice", AGENT)
    assert na and a2 is not a and cgstore._mem[("bob", AGENT)][1] is b           # alice reloaded; bob's chat is untouched until his next question
    b2, _, nb2 = cgstore.chat_graph("bob", AGENT)
    assert nb2 and b2 is not b and b2 is not a2


def test_the_build_a_chat_last_saw_survives_a_restart():
    s = store.create_session(AGENT)["id"]
    _, b1, _ = cgstore.chat_graph(s, AGENT)
    store.add_message(s, "assistant", {"steps": [], "answer": {}, "cg_build": b1})
    change_catalog()
    cgstore._mem.clear()                                                          # what a restart does to memory
    _, b2, notice = cgstore.chat_graph(s, AGENT)
    assert b2 == b1 + 1 and f"build {b1} to {b2}" in notice


# ───────────── triggers ─────────────
def test_changes_schedule_a_rebuild_and_running_it_brings_the_graph_up_to_date():
    cgstore.ensure(AGENT)
    for change in (change_agent, change_catalog, change_dataops):
        before = cgstore.pointer(AGENT)["build"]
        change()
        assert cgstore._all or AGENT in cgstore._pending                         # the commit scheduled it (a timer does the work in the running app)
        assert AGENT in cgstore.run_pending() and cgstore.pointer(AGENT)["build"] == before + 1
        assert cgstore.ensure(AGENT)["rebuilt"] is False                          # already current: a chat finds nothing to rebuild
        assert not cgstore._pending and not cgstore._all


def test_other_agents_are_rebuilt_only_for_changes_that_concern_them():
    other = [a for a in store.list_agent_ids() if a != AGENT]
    assert other
    for a in store.list_agent_ids():
        cgstore.ensure(a)
    change_agent()                                                                # one agent's own settings
    assert cgstore.run_pending() == [AGENT]


def test_startup_verifies_every_agent():
    out = cgstore.verify_all()
    assert set(out) == set(store.list_agent_ids()) and all(isinstance(v, int) for v in out.values())
    assert all(cgstore.pointer(a)["build"] == out[a] for a in out)


def test_deleting_an_agent_removes_its_graph():
    cgstore.ensure(AGENT)
    assert cgstore.graph_dir(AGENT).exists()
    store.delete_agent(AGENT)
    assert not cgstore.graph_dir(AGENT).exists() and cgstore.pointer(AGENT) is None


# ───────────── the Context graph page ─────────────
def test_loading_the_page_refreshes_the_graph_only_when_it_is_stale():
    r1 = client.get(f"/api/agents/{AGENT}/graph?cols=false").json()
    r2 = client.get(f"/api/agents/{AGENT}/graph?cols=false").json()
    assert r1["build"]["build"] == r2["build"]["build"] == 1 and r1["build"]["rebuilt"] and not r2["build"]["rebuilt"]
    change_dataops()
    r3 = client.get(f"/api/agents/{AGENT}/graph?cols=false").json()
    assert r3["build"]["build"] == 2 and "Data Ops" in r3["build"]["reason"]
    assert CLS.COLUMN not in {n["cls"] for n in r3["nodes"]}                          # layer switches still filter what is shown
    assert {CLS.TABLE, CLS.METRIC, CLS.DATA_OPS} <= {n["cls"] for n in r3["nodes"]}
    assert CLS.COLUMN in {n["cls"] for n in client.get(f"/api/agents/{AGENT}/graph?cols=true").json()["nodes"]}
    assert cgstore.ensure(AGENT)["rebuilt"] is False                                # asking for a different filter never rebuilds, nor touches the saved graph
    assert any(d["cls"] == CLS.COLUMN for _, d in cgstore.load(AGENT)[0].G.nodes(data=True))


# ───────────── the agent's tools read the graph, not the configuration ─────────────
@pytest.mark.parametrize("level", [1, 2, 3, 4, 5])
def test_the_knowledge_tools_read_only_the_graph(level):
    from app import tools
    full, _ = cgstore.load(AGENT)
    view = maturity.mask_graph(full, level, level >= 5)
    knowledge = ("tables", "joins", "metrics", "glossary", "samples")
    settings_only = {k: v for k, v in view.cfg.items() if k not in knowledge}      # the agent's settings (name, guard, Data Ops...), none of the knowledge
    full_t, bare_t = tools.make_tools(view.cfg, view), tools.make_tools(settings_only, view)
    names = list(view.tables)
    calls = [("list_tables", {}), ("get_joins", {"table": ""}), ("get_filters", {"table": ""}), ("get_metric", {"name": "no such metric"}),
             ("get_sample_queries", {"question": "orders by region"}), ("resolve_term", {"term": "electronics"}), ("kg_search", {"query": "refund"})]
    calls += [("get_table_schema", {"table": n}) for n in names] + [("get_joins", {"table": n}) for n in names] + [("get_filters", {"table": n}) for n in names]
    calls += [("get_metric", {"name": m["name"]}) for m in view.metrics] + [("find_join_path", {"from_table": a, "to_table": b}) for a in names for b in names if a < b]
    calls += [("validate_sql", {"sql": f"SELECT * FROM {names[0]} LIMIT 1"}), ("validate_sql", {"sql": "SELECT * FROM nope"})]
    for tool, args in calls:
        if tool in full_t:
            assert bare_t[tool].invoke(args) == full_t[tool].invoke(args), (tool, args)     # with the knowledge removed from the configuration, the answers are the same


def test_the_graph_gives_back_what_the_configuration_says():
    cfg = full_cfg()
    kg, _ = cgstore.load(AGENT)
    assert list(kg.tables) == [t["name"] for t in cfg["tables"] if t.get("enabled")]
    for t in cfg["tables"]:
        d = kg.tables[t["name"]]
        assert [c["name"] for c in d["columns"]] == [c["name"] for c in t["columns"]]
        assert [(f["name"], f["type"], f["sql"], f.get("description", "")) for f in d["filters"]] == [(f["name"], f["type"], f["sql"], f.get("description", "")) for f in t["filters"]]
    assert [(j["from"], j["to"], j["clause"], j["card"], j["predicate"]) for j in kg.joins] == [(j["from"], j["to"], j["clause"], j["card"], j["predicate"]) for j in cfg["joins"]]
    assert [m["name"] for m in kg.metrics] == [m["name"] for m in cfg["metrics"]["measures"]]
    assert [s["question"] for s in kg.samples] == [s["question"] for s in cfg.get("samples", []) if s.get("question")]


def test_graphs_saved_before_a_format_change_are_rebuilt():
    cgstore.ensure(AGENT)
    with db.tx() as c:                                                              # make the pointer look like it was written by the older builder
        old = db.loads(c.execute("SELECT sources FROM cg_builds WHERE agent_id=?", (AGENT,)).fetchone()["sources"])
        old.pop("format")
        c.execute("UPDATE cg_builds SET sources=? WHERE agent_id=?", (db.dumps(old), AGENT))
    st = cgstore.ensure(AGENT)
    assert st["rebuilt"] and "format was upgraded" in st["reason"]
