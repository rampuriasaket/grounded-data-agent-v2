# Domain Agent Maturity Model (working draft)

## Thesis

A data agent answers questions about data. A domain agent is accountable for a domain.
It knows what the data means (ontology and knowledge graph) and whether the data can be
trusted and who is responsible for it (operational context: jobs, infrastructure, owners,
freshness, escalation paths).

The proposal: a **single ontology layer that combines semantics and operations** gives the
agent one plane for a holistic view of what is happening around the data.

- The theory is platform-agnostic.
- A natural implementation is a managed service (not a claim that one exists).

## Maturity model

This is a maturity model, not a history. Each level is justified by what it adds over the previous one.
**Evals/benchmarking apply at every level**; they are a cross-cutting practice, not a rung.

| Level | Adds | What the agent can do that it couldn't before |
|---|---|---|
| M1 | Table and column names, types | Write SQL when the question uses the schema's own words |
| M2 | Table/column descriptions, vector search over them | Find the right tables when the wording differs from the schema |
| M3 | Joins, filters, sample question-to-SQL pairs | Get join paths and conventions right; imitate verified patterns |
| M4 | Glossary, synonyms (added selectively) | Map business language the model can't infer to the data |
| M5 | Ontology and knowledge graph (semantics) | Reason over entities and relationships across tables |
| M6 | Operations in the same ontology: jobs, IaC, owners, freshness, escalation | Answer trust and accountability questions |

**Test for M6:** "The revenue number looks wrong this morning. Why, and who do I tell?"
M1 to M5 know what revenue means but not whether the pipeline ran or who owns it.

## Design notes

- **Ontology vs KG:** the ontology is the schema (classes, relations, rules); the KG is the instances.
  Operational concepts (Job, Owner, SLA, EscalationPolicy, ...) are additional classes in the same ontology.
- **Payoff is traversal:** business question, concept, table, producing job, owner, escalation path, in one graph.
- **Volatility:** semantics change slowly; freshness and job status change constantly. The graph holds structure
  (job X produces table Y, owned by Z, SLA 6h); live state is read from the source of truth when needed.
- **Sync is an implementation detail,** not part of the claim. Avoid verbs that imply a mechanism
  ("generates"); prefer "defines", "grounds", "describes".
- **Synonyms (M4):** add only where a term is ambiguous or organization-specific. Snowflake's guidance
  is similar (avoid blanket synonyms). Don't imply more synonyms means more accuracy.

## Context layer, knowledge graph and context graph

Terms used in the talk, and how they relate. "Context graph" has no single agreed definition, so state which one you mean.

- **Context layer** is the concept: everything that grounds an agent in business meaning and keeps its answers safe.
- **Ontology** is the model of meaning: the classes (Table, Column, Metric, Filter, GlossaryTerm, SampleQuery, DataOps, Job), their relations and rules.
- **Knowledge graph** is the ontology filled with the real catalog. In this app it holds tables, columns, joins, filters, metrics, glossary terms,
  sample queries and Data Ops health. Joins appear as edges between tables.
- **Context graph**, in this project's usage, is that same graph seen as "what the agent can reach when it answers a question".
- Around the graph, and part of the layer but not of the graph: guardrails (mandatory filters the platform adds, SQL validation, PII rules),
  the agent's instructions, and feedback and evals.

### How this differs from Neo4j's definition

Neo4j describes a context graph as a connected record of what an agent needs for a task, with three kinds of memory:
long-term (durable business knowledge, essentially a knowledge graph), short-term (the current interaction and earlier sessions)
and reasoning (decision traces: the reasoning path, tool calls, evidence and outcome), plus the links between them.
Source: https://neo4j.com/blog/agentic-ai/what-is-context-graph/ (paraphrased; check the page before quoting).

| Neo4j layer | This project |
|---|---|
| Long-term memory | The knowledge graph above. Covered in full. |
| Short-term memory | Per-chat memory (each maturity level keeps its own inside a chat). Not linked into the graph. |
| Reasoning memory | Stored answer steps, SQL, feedback and evals. Kept in separate tables, not linked into the graph. |
| Links between layers | Not built. |

### Why a data agent weights it differently

- A text or research agent needs long conversations and memory to know what the conversation is about, so its context graph is mostly memory.
- A data agent mostly needs to **know**: for this question, which tables, joins, filters, metric definition and sample queries apply,
  and whether the data is healthy right now. What matters is how well that context helps form the best SQL.
- The maturity study supports this at small scale: every run was a single question with no conversation memory, and the answer moved from
  wrong to right as long-term context was added (see `docs/maturity_study/`). One question, one model, synthetic data: a pattern, not proof.
- Memory still has a smaller role. Follow-ups ("what about last week?") need the previous question and its SQL, and corrections
  ("exclude test orders") are worth keeping. That is agent memory design (user preferences, session state), a separate concern from the context graph,
  and it adds context on top of it.
- Verified sample queries are the useful part of reasoning memory for a data agent: past decisions distilled into the graph.

**One-line framing for the talk:** for a text agent, the context graph is mostly memory; for a data agent, it is the part of the knowledge graph
relevant to this question, plus whether the data is healthy now. The context layer is the concept that holds both, with agent memory as an add-on.

Note: the ladder table above predates the product's tool ladder. In the product, M1 to M5 are names, descriptions, joins/filters/samples, glossary,
and metrics plus knowledge graph. Data Ops (the old M6) is not part of the experiment.

## Claims discipline (for the article)

- Present as a concept with a reference implementation on synthetic data.
- No performance, accuracy, or adoption claims.
- Don't claim vendors lack this. Say "to my knowledge" and cite their docs.
- Precedents to cite for modeling: OpenLineage (jobs, runs, datasets), W3C PROV-O, DCAT.

## Open items

- Decide whether M6 alone is the "domain agent" or everything from M5 up.
- Write one example question per level (only M6 is drafted).
- Verify vendor claims against primary docs before quoting (Snowflake semantic views, Databricks Genie, Palantir ontology).
- Reference implementation caveat: the ontology validates the KG; the mapping lives in the application layer.
