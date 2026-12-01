from app.ontology.core import attr, entity

ENTITY = entity("communication", "Communication", "ops", "One way to reach someone or something: a chat channel, an email list, a pager.",
    [attr("kind", "enum", "1", "", ("chat", "email", "pager", "phone", "other")),
     attr("address", "string", "1", "Channel name, address or number."),
     attr("purpose", "enum", "1", "What it is for.", ("support", "alerts", "escalation", "oncall", "general")),
     attr("description", "text", "0..1")],
    "vcard:Kind")
