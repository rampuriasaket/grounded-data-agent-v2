from app.ontology.core import attr, entity

ENTITY = entity("sample_query", "SampleQuery", "semantic", "A question with approved SQL, used as an example.",
    [attr("question", "text", "1"),
     attr("sql", "text", "1"),
     attr("purpose", "text", "0..1", "One line on what the query answers."),
     attr("source", "enum", "1", "Feedback means it came from an approved thumbs-up.", ("catalog", "feedback")),
     attr("entry", "string", "0..1", "The feedback entry it came from.")])
