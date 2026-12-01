"""One file per entity. The order here is the order shown on the Ontology page."""
from app.ontology.entities import (column, communication, data_ops, domain, filter, glossary_term, incident, job, knowledge_item, metric,
                                   org_unit, person, sample_query, table)

ALL = [m.ENTITY for m in (table, column, filter, metric, glossary_term, sample_query, job, data_ops, incident, knowledge_item, communication, org_unit, person, domain)]
