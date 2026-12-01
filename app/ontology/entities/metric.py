from app.ontology.core import attr, entity

ENTITY = entity("metric", "Metric", "semantic", "A governed business number with one agreed formula.",
    [attr("formula", "text", "1", "Human-readable."),
     attr("sql", "text", "0..1", "The approved SQL example."),
     attr("description", "text", "0..1"),
     attr("synonyms", "list<string>", "0..*"),
     attr("requiredTables", "list<string>", "0..*", "Names of the tables the metric needs."),
     attr("kind", "enum", "0..1", "A derived metric is built from other metrics.", ("measure", "derived")),
     attr("additivity", "enum", "0..1", "Whether the value may be summed over time or groups.", ("additive", "semi_additive", "non_additive"))],
    "qb:MeasureProperty")
