"""Maturity levels (M1 to M5): what a chat agent is given, level by level. The picker in the chat and the maturity study use exactly this.

A level is a TOOL SET plus the knowledge those tools can read. Levels are cumulative: each keeps everything below it.
  M1 names and types            list_tables, get_table_schema
  M2 + descriptions             find_tables, search_columns
  M3 + joins, filters, samples  get_joins, get_filters, get_sample_queries   (the platform also adds the mandatory filters when SQL runs)
  M4 + glossary and synonyms    resolve_term
  M5 + metrics, knowledge graph kg_search, kg_neighbors, find_join_path, get_metric
Every level also has the platform's own run_database and validate_sql. M5 in the chat is the FULL agent (its own instructions, the knowledge-graph explorer and
Data Ops health warnings), which is the product's default. Experiments run M5 "pure" (no instructions, no Data Ops), so that only the ladder differs.
"""
import copy

from app import dataops
from app.ontology import CLS as C, REL as R

DEFAULT_LEVEL = 5

LEVELS = {
    1: {"label": "M1", "short": "Table and column names only.", "name": "Names and types", "adds": "Table and column names and types.",
        "can": "Reads the schema and writes SQL when the question uses the schema's own words.", "tools": ["list_tables", "get_table_schema"]},
    2: {"label": "M2", "short": "Adds descriptions: finds tables and columns by meaning.", "name": "Descriptions", "adds": "Table and column descriptions.",
        "can": "Finds the right tables and columns when the wording differs from the schema.", "tools": ["find_tables", "search_columns"]},
    3: {"label": "M3", "short": "Adds approved joins, filters and sample queries.", "name": "Joins, filters, samples", "adds": "Approved joins, business filters (mandatory ones are applied by the platform) and sample question-to-SQL pairs.",
        "can": "Gets join paths and conventions right and imitates verified patterns.", "tools": ["get_joins", "get_filters", "get_sample_queries"]},
    4: {"label": "M4", "short": "Adds the business glossary and synonyms.", "name": "Glossary and synonyms", "adds": "A business glossary, synonyms and value synonyms.",
        "can": "Maps business language the model cannot infer from the schema.", "tools": ["resolve_term"]},
    5: {"label": "M5", "short": "Adds governed metrics and the knowledge graph. Full agent.", "name": "Metrics and knowledge graph", "adds": "Governed metrics and the knowledge graph. In the chat this is the full agent: its instructions, graph exploration and Data Ops health warnings.",
        "can": "Uses governed definitions, reasons over entities and relationships, and warns when data is not healthy.", "tools": ["kg_search", "kg_neighbors", "find_join_path", "get_metric"]},
}
PLATFORM_TOOLS = ["validate_sql"]          # the SQL architect always has the dry-run; run_database belongs to the supervisor


def clamp(level) -> int:
    try:
        return min(5, max(1, int(level)))
    except (TypeError, ValueError):
        return DEFAULT_LEVEL


def tools_up_to(level: int) -> list[str]:
    return [t for n in range(1, clamp(level) + 1) for t in LEVELS[n]["tools"]]


def profile(level: int, experiment: bool = False) -> dict:
    """How a run is assembled. The chat at M5 is the full agent; M1 to M4, and any experiment, use the plain ladder with one shared set of prompts."""
    level = clamp(level)
    full = level >= 5 and not experiment
    return {"level": level, "full": full, "data_ops": full, "instructions": full, "kg_explorer": full}


def architect_tools(level: int) -> list[str]:
    return tools_up_to(level) + PLATFORM_TOOLS


def apply_level(cfg: dict, level: int, data_ops: bool = False) -> dict:
    """The compiled agent configuration, with everything above `level` removed (in memory only: nothing stored changes)."""
    n = clamp(level)
    cfg = copy.deepcopy(cfg)
    for t in cfg["tables"]:
        if n < 2:
            t["desc"], t["entity"], t["kind"] = "", "", "table"
        if n < 3:
            t["filters"], t["grain"], t["built_from"], t["domains"] = [], [], [], []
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
    if n < 3:
        cfg["domains"] = []
    if not (n >= 5 and data_ops):
        cfg["knowledge"], cfg["incidents"] = [], []
        cfg["ops"] = {"tables": {t["name"]: dataops.empty_view(t["name"]) for t in cfg["tables"]}, "jobs": []}
    return cfg


def mask_graph(kg, level: int, data_ops: bool = False):
    """The maturity level as a FILTER over the full context graph: which node classes and which properties the agent may see. The graph itself is always
    built whole; this returns a read-only view for traversal (nothing is rebuilt, and the saved graph is untouched). Equivalent to building the graph
    from apply_level(cfg), which the tests check level by level."""
    from app.graph import KnowledgeGraph
    n = clamp(level)
    view = KnowledgeGraph.__new__(KnowledgeGraph)
    view.cfg, view.onto, view.layers = apply_level(kg.cfg, n, data_ops), kg.onto, dict(kg.layers)
    view.violations = list(kg.violations)
    view.warnings = list(kg.warnings) if n >= 5 else []
    G = view.G = kg.G.copy()
    hide = set()
    if n < 3:
        hide |= {C.FILTER, C.SAMPLE_QUERY, C.DOMAIN}
    if n < 4:
        hide |= {C.GLOSSARY_TERM}
    if n < 5:
        hide |= {C.METRIC}
    ops_on = n >= 5 and data_ops
    if not ops_on:
        hide |= {C.JOB, C.ORG_UNIT, C.PERSON, C.COMMUNICATION, C.KNOWLEDGE_ITEM, C.INCIDENT}
    G.remove_nodes_from([x for x, d in G.nodes(data=True) if d["cls"] in hide or (not ops_on and x.startswith("dj:"))])
    for f, t, k, d in list(G.edges(keys=True, data=True)):
        if n < 3 and d["rel"] in (R.JOINS_TO, R.GRAIN_COLUMN, R.BUILT_FROM):
            G.remove_edge(f, t, k)
    # properties: copied so the saved graph is never changed
    for x, d in G.nodes(data=True):
        d["props"] = dict(d["props"])
        p = d["props"]
        if d["cls"] == C.TABLE and n < 2:
            p.update(entity="", kind="table", description="")
            d["sub"] = "table"
        elif d["cls"] == C.COLUMN:
            if n < 2:
                p["description"] = ""
            if n < 4:
                p["synonyms"], p["valueSynonyms"] = [], {}
        elif d["cls"] == C.DATA_OPS and x.startswith("d:") and not ops_on:
            o = view.cfg["ops"]["tables"].get(x[2:])
            if o:
                o = {**o, "health": o.get("own_health", o["health"])}
                p.update(health=o["health"], healthNote=o.get("note", ""), opsInstructions=o.get("instructions", ""))
                d["sub"] = o["health"]
    return view


def describe() -> dict:
    """What the picker shows."""
    return {"default": DEFAULT_LEVEL, "levels": [{"level": n, **{k: v for k, v in m.items()}, "tools_total": len(tools_up_to(n))} for n, m in LEVELS.items()]}
