from app.ontology.core import attr, entity

ENTITY = entity("column", "Column", "data", "One column of a table.",
    [attr("table", "string", "1", "Name of the table it belongs to, kept on the node for fast lookup."),
     attr("type", "string", "1", "Data type as reported by the database."),
     attr("description", "text", "0..1"),
     attr("synonyms", "list<string>", "0..*", "Business words that mean this column."),
     attr("valueSynonyms", "json", "0..1", "Words that mean a particular value of the column, as value to list of words.")],
    "csvw:Column")
