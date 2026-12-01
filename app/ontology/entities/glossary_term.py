from app.ontology.core import attr, entity

ENTITY = entity("glossary_term", "GlossaryTerm", "semantic", "A business word and its definition.",
    [attr("definition", "text", "1"),
     attr("synonyms", "list<string>", "0..*")],
    "skos:Concept")
