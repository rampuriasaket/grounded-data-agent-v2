"""Export a graph, or the ontology itself, as an openCypher script (plain CREATE and MATCH ... CREATE statements, no vendor syntax).

Node labels and relationship types are the current labels (an admin's override, else the default), made into valid Cypher names. Every node also
carries its permanent `classId` and every relationship its `relId`, so a load can always be matched back to the ontology. Cypher cannot store maps as
properties, so a json attribute is written as JSON text. Cardinality is not something Cypher can enforce; the ontology export lists it as properties.
"""
import json
import math
import re

from app import ontology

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
    onto = kg.onto
    cn, rn = ontology.class_names(onto), ontology.relation_names(onto)
    G = kg.G
    lines = [f"// Context graph{(' of ' + title) if title else ''}: {G.number_of_nodes()} nodes, {G.number_of_edges()} relationships.",
             "// openCypher. Every node has `id` (unique) and `classId`; every relationship has `relId`. Labels and types are the current ontology labels.", ""]
    label = {n: ident(cn.get(d["cls"], d["cls"])) for n, d in G.nodes(data=True)}
    for n, d in sorted(G.nodes(data=True), key=lambda x: x[0]):
        lines.append(f"CREATE (:{label[n]} {props({'id': n, 'classId': d['cls'], 'name': d['label'], 'summary': d.get('sub', ''), **d['props']})});")
    lines.append("")
    for f, t, d in sorted(G.edges(data=True), key=lambda x: (x[0], x[1], x[2]["rel"], x[2].get("label", ""))):
        extra = {k: v for k, v in d.items() if k not in ("rel", "label")}
        p = props({"relId": d["rel"], **({"label": d["label"]} if d.get("label") else {}), **extra})
        lines.append(f"MATCH (a:{label[f]} {{id: {string(f)}}}), (b:{label[t]} {{id: {string(t)}}}) CREATE (a)-[:{ident(rn.get(d['rel'], d['rel']))} {p}]->(b);")
    return "\n".join(lines) + "\n"


def ontology_to_cypher(onto: dict | None = None) -> str:
    """The schema as a graph: Entity nodes with their Attribute nodes, and one ALLOWS relationship for each pair a relationship type may connect."""
    onto = onto or ontology.load()
    lines = [f"// Ontology for Data Agent, schema version {onto['version']} ({len(onto['classes'])} entities, {len(onto['relations'])} relationship types).",
             "// openCypher. Cardinality is written as properties: outCard is how many targets each source has, inCard how many sources each target has.", ""]
    for c in onto["classes"]:
        lines.append(f"CREATE (:Entity {props({'id': c['id'], 'name': c['name'], 'group': c['group'], 'description': c['description'], 'standard': c.get('standard', '')})});")
        for a in c["attributes"]:
            lines.append(f"CREATE (:Attribute {props({'id': a['id'], 'key': a['key'], 'name': a['name'], 'type': a['type'], 'card': a['card'], 'values': a['values'], 'description': a['description']})});")
    lines.append("")
    for c in onto["classes"]:
        for a in c["attributes"]:
            lines.append(f"MATCH (e:Entity {{id: {string(c['id'])}}}), (a:Attribute {{id: {string(a['id'])}}}) CREATE (e)-[:HAS_ATTRIBUTE]->(a);")
    lines.append("")
    for r in onto["relations"]:
        rattrs = [{k: a[k] for k in ("id", "key", "type", "card", "values")} for a in r["attributes"]]
        for p in r["pairs"]:
            body = props({"relId": r["id"], "name": r["name"], "outCard": p["out"], "inCard": p["in"], "symmetric": r["symmetric"], "description": r["description"], "attributes": json.dumps(rattrs, sort_keys=True)})
            lines.append(f"MATCH (a:Entity {{id: {string(p['from'])}}}), (b:Entity {{id: {string(p['to'])}}}) CREATE (a)-[:ALLOWS {body}]->(b);")
    return "\n".join(lines) + "\n"
