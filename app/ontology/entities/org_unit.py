from app.ontology.core import attr, entity

ENTITY = entity("org_unit", "OrgUnit", "org", "A business, a department or a team, linked to its parent.",
    [attr("unitType", "enum", "1", "", ("business", "department", "team")),
     attr("description", "text", "0..1")],
    "org:OrganizationalUnit")
