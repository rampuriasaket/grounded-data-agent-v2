from app.ontology.core import attr, entity

ENTITY = entity("domain", "Domain", "org", "A business subject area such as Sales or Supply Chain.",
    [attr("description", "text", "0..1")],
    "skos:Concept")
