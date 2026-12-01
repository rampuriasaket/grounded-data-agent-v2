from app.ontology.core import attr, entity

ENTITY = entity("incident", "Incident", "ops", "Something that went wrong, from detection to resolution. History is kept as separate incidents.",
    [attr("severity", "enum", "1", "", ("low", "medium", "high", "critical")),
     attr("status", "enum", "1", "", ("open", "investigating", "mitigated", "resolved")),
     attr("startedAt", "datetime", "1"),
     attr("resolvedAt", "datetime", "0..1"),
     attr("summary", "text", "0..1", "What happened."),
     attr("impact", "text", "0..1", "Who and what is affected."),
     attr("externalId", "string", "0..1", "The ticket or page in your incident tool.")])
