from app.ontology.core import attr, entity

ENTITY = entity("job", "Job", "data", "A scheduled process that reads and writes tables.",
    [attr("schedule", "string", "0..1", "Cron expression."),
     attr("timezone", "string", "0..1"),
     attr("engine", "string", "0..1"),
     attr("lastRunAt", "datetime", "0..1", "Latest run only. History stays in Data Ops storage."),
     attr("lastRunOutcome", "enum", "0..1", "", ("success", "failed", "running"))],
    "prov:Activity, OpenLineage Job")
