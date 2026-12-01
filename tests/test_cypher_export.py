"""The export to openCypher: every node and relationship once, safe quoting, no maps as properties."""
import json
import re

from fastapi.testclient import TestClient

from app import cgstore, cypher_export as cx, ontology
from app.main import app
from app.ontology import CLS, REL

client = TestClient(app)
AGENT = "thanksgiving_sales"


def statements(text):
    return [l for l in text.splitlines() if l and not l.startswith("//")]


def test_every_node_and_relationship_appears_exactly_once():
    kg, _ = cgstore.load(AGENT)
    out = cx.graph_to_cypher(kg, "Thanksgiving")
    st = statements(out)
    creates, matches = [s for s in st if s.startswith("CREATE (:")], [s for s in st if s.startswith("MATCH ")]
    assert len(creates) == kg.G.number_of_nodes() and len(matches) == kg.G.number_of_edges() and len(creates) + len(matches) == len(st)
    ids = [re.search(r"\{id: '((?:[^'\\]|\\.)*)'", s).group(1) for s in creates]
    assert len(set(ids)) == len(ids)                                                   # every node id once
    assert all(s.endswith(";") for s in st)
    assert out == cx.graph_to_cypher(kg, "Thanksgiving")                              # the same graph always gives the same file


def test_labels_ids_and_relationship_ids_are_in_the_file():
    kg, _ = cgstore.load(AGENT)
    out = cx.graph_to_cypher(kg)
    assert "CREATE (:Table {id: 't:gold_orders_mart', classId: 'cls.table'" in out
    assert f"relId: '{REL.HAS_COLUMN}'" in out and "-[:HAS_COLUMN {" in out and "-[:JOINS_TO {" in out
    ontology.labels.set_override(CLS.TABLE, "Data set", None)                           # a label with a space is quoted, the permanent ID is unchanged
    out = cx.graph_to_cypher(cgstore.load(AGENT)[0])
    assert "CREATE (:`Data set` {id: 't:gold_orders_mart', classId: 'cls.table'" in out


def test_strings_are_escaped_and_values_are_safe_cypher():
    assert cx.string("it's a \"test\"\\ back\nnew\ttab") == "'it\\'s a \"test\"\\\\ back\\nnew\\ttab'"
    assert cx.value(True) == "true" and cx.value(3) == "3" and cx.value(float("nan")) is None and cx.value(None) is None
    assert cx.value(["a", "b'c"]) == "['a', 'b\\'c']" and cx.value([]) == "[]"
    assert cx.value({"gadgets": ["Electronics"]}) == "'{\"gadgets\": [\"Electronics\"]}'"      # a map becomes JSON text: Cypher properties cannot hold maps
    assert cx.ident("OK_name1") == "OK_name1" and cx.ident("two words") == "`two words`" and cx.ident("a`b") == "`a``b`"
    assert cx.props({"a": 1, "skip": None, "b": "x"}) == "{a: 1, b: 'x'}"


def test_no_property_holds_a_map():
    kg, _ = cgstore.load(AGENT)
    for line in statements(cx.graph_to_cypher(kg)):
        stripped = re.sub(r"'(?:[^'\\]|\\.)*'", "''", line)                           # drop string contents
        braces = re.findall(r"\{[^{}]*\}", stripped)
        assert not re.search(r"\{[^{}]*\{", stripped.replace("{id: ''}", "")), line     # no nested braces left once the id lookups are removed
        assert braces


def test_the_ontology_exports_with_cardinality_and_all_ids():
    out = cx.ontology_to_cypher()
    st = statements(out)
    onto = ontology.load()
    n_attr = sum(len(c["attributes"]) for c in onto["classes"])
    assert len([s for s in st if s.startswith("CREATE (:Entity")]) == 14 and len([s for s in st if s.startswith("CREATE (:Attribute")]) == n_attr
    assert len([s for s in st if "-[:ALLOWS" in s]) == sum(len(r["pairs"]) for r in onto["relations"])
    assert "relId: 'rel.has_column', name: 'HAS_COLUMN', outCard: '1..*', inCard: '1'" in out
    assert all(i in out for i in (CLS.TABLE, CLS.INCIDENT, REL.HAS_DATAOPS, "attr.table.fqn"))


def test_the_download_endpoints():
    r = client.get(f"/api/agents/{AGENT}/graph.cypher")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain") and "attachment" in r.headers["content-disposition"] and r.text.startswith("// Context graph")
    r = client.get("/api/ontology.cypher")
    assert r.status_code == 200 and r.text.startswith("// Ontology for Data Agent")
    assert client.get("/api/agents/nope/graph.cypher").status_code == 404
