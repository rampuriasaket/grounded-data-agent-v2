from app.ontology.core import attr, entity

ENTITY = entity("person", "Person", "org", "A person who stewards data or belongs to a team.",
    [attr("title", "string", "0..1", "Role or job title.")],
    "foaf:Person")
