from app.ontology.core import attr, entity

ENTITY = entity("filter", "Filter", "data", "A named condition on one table. Mandatory filters are applied by the platform; semantic ones turn business words into SQL.",
    [attr("table", "string", "1", "Name of the table it applies to."),
     attr("type", "enum", "1", "Mandatory filters cannot be disabled.", ("mandatory", "semantic")),
     attr("sql", "text", "1"),
     attr("aliases", "list<string>", "0..*", "Business words that mean this filter, such as Cyber Week."),
     attr("whenToApply", "text", "0..1")])
