from app.ontology.core import attr, entity

ENTITY = entity("table", "Table", "data",
    "A table or view an agent may query. The kind is whatever the team calls it: fact, dim, mart, raw, view and so on.",
    [attr("fqn", "string", "1", "Full physical name, including schema."),
     attr("kind", "string", "1", "What sort of table it is. Free text chosen by the team."),
     attr("entity", "string", "0..1", "The business entity one row describes, such as Customer."),
     attr("rows", "string", "0..1", "Approximate row count, as shown in the catalog."),
     attr("primaryKey", "string", "0..1"),
     attr("description", "text", "0..1"),
     attr("definingSql", "text", "0..1", "The query behind a view or metric view.")],
    "dcat:Dataset, csvw:Table")
