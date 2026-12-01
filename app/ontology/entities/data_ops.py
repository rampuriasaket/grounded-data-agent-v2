from app.ontology.core import attr, entity

ENTITY = entity("data_ops", "DataOps", "ops",
    "The operational profile of one table or one job. Its health, incidents, knowledge, contacts and owner all hang off this node.",
    [attr("health", "enum", "1", "Declared by people through Data Ops, never calculated.", ("HEALTHY", "DEGRADED-DQ", "CRITICAL-INC")),
     attr("healthNote", "text", "0..1"),
     attr("healthUpdatedAt", "datetime", "0..1"),
     attr("opsInstructions", "text", "0..1", "What to do when it is not healthy. Shown to agents and users only then.")])
