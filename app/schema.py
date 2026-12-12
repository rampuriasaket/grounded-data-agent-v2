"""The context graph's vocabulary: its node types (C) and edge types (R). Fixed in code; changes by pull request.

To add a node type: add a constant and a NODES entry here, then create its nodes in `KnowledgeGraph._build` (app/graph.py).
The string values are stored in saved graphs and used by the UI, so they never change once released.
"""


class C:                       # node types
    TABLE = "cls.table"
    COLUMN = "cls.column"
    FILTER = "cls.filter"
    METRIC = "cls.metric"
    GLOSSARY_TERM = "cls.glossary_term"
    SAMPLE_QUERY = "cls.sample_query"
    DOMAIN = "cls.domain"
    # Data Ops: the one extension area (health, jobs, incidents, knowledge, and who to contact)
    DATA_OPS = "cls.data_ops"
    JOB = "cls.job"
    INCIDENT = "cls.incident"
    KNOWLEDGE_ITEM = "cls.knowledge_item"
    ORG_UNIT = "cls.org_unit"
    PERSON = "cls.person"
    COMMUNICATION = "cls.communication"


class R:                       # edge types
    HAS_COLUMN = "rel.has_column"
    GRAIN_COLUMN = "rel.grain_column"
    JOINS_TO = "rel.joins_to"
    HAS_FILTER = "rel.has_filter"
    BUILT_FROM = "rel.built_from"
    IN_DOMAIN = "rel.in_domain"
    DEPENDS_ON = "rel.depends_on"
    BY_DIMENSION = "rel.by_dimension"        # metric -> a dimension column it can be sliced by
    TIME_DIMENSION = "rel.time_dimension"    # metric -> the date column it is measured over (a table's default when not set)
    REFERS_TO = "rel.refers_to"
    RELATES_TO_TABLE = "rel.relates_to_table"
    USES_TABLE = "rel.uses_table"
    HAS_DATAOPS = "rel.has_dataops"
    HAS_JOB = "rel.has_job"
    WRITES = "rel.writes"
    HAS_INCIDENT = "rel.has_incident"
    HAS_KNOWLEDGE = "rel.has_knowledge"
    DOCUMENTED_BY = "rel.documented_by"
    OWNED_BY = "rel.owned_by"
    STEWARDED_BY = "rel.stewarded_by"
    CONTACT_VIA = "rel.contact_via"


# Display names and the group each node type is drawn under (the UI colours by group).
NODES = {
    C.TABLE: ("Table", "data"), C.COLUMN: ("Column", "data"), C.FILTER: ("Filter", "data"), C.JOB: ("Job", "data"),
    C.METRIC: ("Metric", "semantic"), C.GLOSSARY_TERM: ("GlossaryTerm", "semantic"), C.SAMPLE_QUERY: ("SampleQuery", "semantic"),
    C.DATA_OPS: ("DataOps", "ops"), C.INCIDENT: ("Incident", "ops"), C.KNOWLEDGE_ITEM: ("KnowledgeItem", "ops"), C.COMMUNICATION: ("Communication", "ops"),
    C.DOMAIN: ("Domain", "org"), C.ORG_UNIT: ("OrgUnit", "org"), C.PERSON: ("Person", "org"),
}
EDGES = {v: k.lower().replace("_", " ") for k, v in vars(R).items() if k.isupper()}      # "rel.joins_to" -> "joins to"
