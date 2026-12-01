"""All relationship types. Each is declared once; the incoming and outgoing views are generated from it.

A pair reads: each source has `out` targets, and each target has `inn` sources. A relationship is stored in one direction and can be followed either way.
"""
from app.ontology.core import Pair, attr, rel
from app.ontology.ids import CLS as C

P = Pair

ALL = [
    rel("HAS_COLUMN", [P(C.TABLE, C.COLUMN, "1..*", "1")], "A column belongs to exactly one table.", [attr("ordinal", "int", "0..1")]),
    rel("GRAIN_COLUMN", [P(C.TABLE, C.COLUMN)], "The columns that make a row unique.", [attr("position", "int", "1")]),
    rel("JOINS_TO", [P(C.TABLE, C.TABLE)],
        "An approved join. Stored one way, traversed both ways. The key columns are two lists of the same length, in order.",
        [attr("name", "string", "1", "Readable name of the join."),
         attr("clause", "text", "1"),
         attr("type", "enum", "1", "", ("inner", "left", "right", "full")),
         attr("card", "enum", "1", "Stated cardinality, checked against the grains.", ("one-to-one", "one-to-many", "many-to-one", "many-to-many")),
         attr("fromColumns", "list<string>", "0..*"),
         attr("toColumns", "list<string>", "0..*"),
         attr("notes", "text", "0..1"),
         attr("pos", "int", "0..1", "Order in which the joins were defined.")]),
    rel("HAS_FILTER", [P(C.TABLE, C.FILTER, "0..*", "1")], "A filter belongs to exactly one table."),
    rel("BUILT_FROM", [P(C.TABLE, C.TABLE)], "Table lineage: this table is made from those tables.", [attr("transform", "text", "0..1")]),
    rel("COLUMN_BUILT_FROM", [P(C.COLUMN, C.COLUMN)], "Column lineage.", [attr("expression", "text", "0..1")]),
    rel("READS", [P(C.JOB, C.TABLE)], "The job takes this table as input."),
    rel("WRITES", [P(C.JOB, C.TABLE)], "The job produces this table."),
    rel("DEPENDS_ON", [P(C.METRIC, C.TABLE, "1..*", "0..*"), P(C.METRIC, C.COLUMN), P(C.METRIC, C.FILTER)], "What a metric needs. At least one table."),
    rel("DERIVED_FROM_METRIC", [P(C.METRIC, C.METRIC)], "A derived metric is built from these metrics."),
    rel("SERVES_METRIC", [P(C.TABLE, C.METRIC)], "Metrics a metric view serves."),
    rel("REFERS_TO", [P(C.GLOSSARY_TERM, C.COLUMN)], "The term's definition mentions this column."),
    rel("RELATES_TO_TABLE", [P(C.GLOSSARY_TERM, C.TABLE)], "The term is tagged to this table."),
    rel("RELATED_TO", [P(C.GLOSSARY_TERM, C.GLOSSARY_TERM)], "Two business terms that are associated.", symmetric=True),
    rel("PART_OF", [P(C.GLOSSARY_TERM, C.GLOSSARY_TERM, "0..1", "0..*")], "A narrower term belongs under a broader one."),
    rel("USES_TABLE", [P(C.SAMPLE_QUERY, C.TABLE, "1..*", "0..*")], "Found by matching table names in the SQL."),
    rel("DEMONSTRATES_METRIC", [P(C.SAMPLE_QUERY, C.METRIC)], "This example shows how to compute that metric."),
    rel("DEMONSTRATES_TERM", [P(C.SAMPLE_QUERY, C.GLOSSARY_TERM)], "This example shows what that business term means in SQL."),
    rel("IN_DOMAIN", [P(C.TABLE, C.DOMAIN), P(C.METRIC, C.DOMAIN), P(C.GLOSSARY_TERM, C.DOMAIN)], "Which subject area it belongs to."),
    rel("OWNED_BY", [P(C.DATA_OPS, C.ORG_UNIT, "0..1", "0..*"), P(C.METRIC, C.ORG_UNIT, "0..1", "0..*"), P(C.INCIDENT, C.ORG_UNIT, "0..1", "0..*")],
        "The team accountable for it. For an incident, the team handling it."),
    rel("STEWARDED_BY", [P(C.DATA_OPS, C.PERSON, "0..1", "0..*"), P(C.METRIC, C.PERSON, "0..1", "0..*")], "The person to ask."),
    rel("DOCUMENTED_BY", [P(C.METRIC, C.KNOWLEDGE_ITEM), P(C.INCIDENT, C.KNOWLEDGE_ITEM)], "Knowledge about a metric. An incident links its postmortem."),
    rel("SUB_UNIT_OF", [P(C.ORG_UNIT, C.ORG_UNIT, "0..1", "0..*")], "A team sits in a department, a department in a business."),
    rel("MEMBER_OF", [P(C.PERSON, C.ORG_UNIT)], "", [attr("role", "string", "0..1")]),
    rel("HAS_DATAOPS", [P(C.TABLE, C.DATA_OPS, "0..1", "1"), P(C.JOB, C.DATA_OPS, "0..1", "1")],
        "Each table and job has at most one DataOps node, and a DataOps node belongs to exactly one of them."),
    rel("HAS_JOB", [P(C.DATA_OPS, C.JOB)], "The jobs behind a table. Created by the builder from WRITES, so it is not maintained by hand."),
    rel("HAS_INCIDENT", [P(C.DATA_OPS, C.INCIDENT, "0..*", "1..*")], "An incident is on at least one DataOps node and can be on several.", [attr("since", "datetime", "0..1")]),
    rel("HAS_KNOWLEDGE", [P(C.DATA_OPS, C.KNOWLEDGE_ITEM)], "Runbooks, documents and contracts that explain how to run it."),
    rel("CONTACT_VIA", [P(C.DATA_OPS, C.COMMUNICATION), P(C.ORG_UNIT, C.COMMUNICATION), P(C.PERSON, C.COMMUNICATION)], "One or more ways to reach them."),
]
