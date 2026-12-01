from app.ontology.core import attr, entity

ENTITY = entity("knowledge_item", "KnowledgeItem", "ops",
    "One item in the knowledge store: a document, runbook, data dictionary, contract or FAQ. The content stays where it is kept.",
    [attr("kind", "enum", "1", "", ("document", "runbook", "dictionary", "contract", "faq", "postmortem", "other")),
     attr("store", "string", "0..1", "Where it is kept, such as Confluence, Notion or Drive."),
     attr("url", "string", "1"),
     attr("description", "text", "0..1"),
     attr("updatedAt", "datetime", "0..1")],
    "foaf:Document")
