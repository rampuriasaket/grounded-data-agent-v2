"""Export an agent's context graph as an openCypher script (plain CREATE and MATCH ... CREATE statements, no vendor syntax).

Every node carries its `classId` and every relationship its `relId`. Cypher cannot store maps as properties, so a dict is written as JSON text.
"""
import json
import math
import re

from app.schema import EDGES, NODES

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*$")


def ident(name: str) -> str:
    """A label, relationship type or property name that is valid in Cypher (backticks when it contains anything but letters, digits and underscores)."""
    name = str(name)
    return name if _IDENT.match(name) else "`" + name.replace("`", "``") + "`"


def string(s: str) -> str:
    out = str(s).replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    return "'" + out + "'"


def value(v):
    """A Cypher literal, or None when the value cannot be stored (the property is left out)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return None if math.isnan(v) or math.isinf(v) else repr(v)
    if isinstance(v, (list, tuple)):
        items = [x for x in (value(x if isinstance(x, (str, int, float, bool)) else json.dumps(x, sort_keys=True, default=str)) for x in v) if x is not None]
        return "[" + ", ".join(items) + "]"
    if isinstance(v, dict):
        return string(json.dumps(v, sort_keys=True, ensure_ascii=False, default=str))
    return string(v)


def props(d: dict) -> str:
    items = [(k, value(v)) for k, v in d.items()]
    return "{" + ", ".join(f"{ident(k)}: {lit}" for k, lit in items if lit is not None) + "}"


def graph_to_cypher(kg, title: str = "") -> str:
    G = kg.G
    lines = [f"// Context graph{(' of ' + title) if title else ''}: {G.number_of_nodes()} nodes, {G.number_of_edges()} relationships.",
             "// openCypher. Every node has `id` (unique) and `classId`; every relationship has `relId`. ", ""]
    label = {n: ident(NODES.get(d["cls"], (d["cls"],))[0]) for n, d in G.nodes(data=True)}
    for n, d in sorted(G.nodes(data=True), key=lambda x: x[0]):
        lines.append(f"CREATE (:{label[n]} {props({'id': n, 'classId': d['cls'], 'name': d['label'], 'summary': d.get('sub', ''), **d['props']})});")
    lines.append("")
    for f, t, d in sorted(G.edges(data=True), key=lambda x: (x[0], x[1], x[2]["rel"], x[2].get("label", ""))):
        extra = {k: v for k, v in d.items() if k not in ("rel", "label")}
        p = props({"relId": d["rel"], **({"label": d["label"]} if d.get("label") else {}), **extra})
        lines.append(f"MATCH (a:{label[f]} {{id: {string(f)}}}), (b:{label[t]} {{id: {string(t)}}}) CREATE (a)-[:{ident(EDGES.get(d['rel'], d['rel']).upper().replace(' ', '_'))} {p}]->(b);")
    return "\n".join(lines) + "\n"
