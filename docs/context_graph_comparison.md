# Context graph: normal AI agent vs our data agent (draft)

Status: draft for comparison. The "Normal agent" column follows Neo4j's definition
(https://neo4j.com/blog/agentic-ai/what-is-context-graph/, paraphrased; check the page before quoting).
The "Our data agent" column describes what this project builds. The "Grok / other harness" column is empty on purpose and
should be filled from each harness's own documentation, not from memory.

| Dimension | Normal agent context graph | Our data agent | Grok / other harness |
|---|---|---|---|
| Goal | Remember enough to complete a task across a conversation | Form the best SQL for one question | to verify |
| Long-term memory | Durable business knowledge (policies, accounts, rules) | Knowledge graph: tables, columns, joins, filters, metrics, glossary, sample queries, Data Ops health | to verify |
| Short-term memory | Current interaction, earlier sessions, actions taken | Per-chat memory, one per maturity level. Not part of the graph | to verify |
| Reasoning memory | Decision traces: reasoning path, tool calls, evidence, outcome | Stored steps, SQL, feedback and evals. Kept in separate tables | to verify |
| Links between layers | Connected, so the agent can move from facts to conversation to past decisions | Not built | to verify |
| Retrieval | Traverse memory for related context | Pull the relevant subgraph for this question (find tables, joins, filters, metric, samples) | to verify |
| Freshness | Updated as the agent acts | Definitions change slowly. Data Ops health is read at question time | to verify |
| Guardrails | Permissions as part of memory | Platform-enforced: mandatory filters added automatically, SQL validated, PII rules | to verify |
| Measured by | Task success | Evals plus the maturity study: answer correctness as context is added | to verify |

## Reading the gap

- Ours covers long-term memory in depth. Short-term and reasoning memory live outside the graph, because a data question is mostly self-contained.
- For a text or research agent the context graph is mostly memory. For a data agent it is the part of the knowledge graph relevant to this question,
  plus whether the data is healthy now. Agent memory (preferences, follow-ups, corrections) is a separate design concern on top.

## To do

- Fill the third column for Grok and any other harness from primary documentation (for example Claude Code, LangChain Deep Agents).
- Decide whether to fold this into `docs/domain_agent_maturity_model.md` and the talk slide.
