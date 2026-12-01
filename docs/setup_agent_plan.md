# Setup agent: plan (draft, nothing built yet)

## Goal
A user says "I want an agent over these tables". The setup agent studies the tables, then hands back **one full plan**. The user reviews and edits it, approves,
and the system creates the catalog entries and the agent. Data Ops (health, owners, jobs, incidents) is out of scope: it is left empty with a prompt to fill it in.

## What went wrong last time (from the parked Onboarding Guide)
- A chat that changed things while you talked, one table at a time. Too busy, and the user was "reacting to every change".
- A hand-rolled tool loop where the model did work that code can do.
- No evidence shown for a suggestion, and no check that suggested joins or SQL actually work.

## Principles
1. **Plan, then apply.** Nothing is written to the catalog until the user approves. Chat is only for revising the plan.
2. **Code for facts, model for judgment.** Schema, comments, keys, foreign keys, counts, null rates, distinct values, uniqueness and join match rates are measured by code. The model writes descriptions, synonyms, names, definitions and proposals.
3. **Every item carries evidence and a confidence.** "Join orders to customers: 99.8% of customer_id values match, many-to-one." Low confidence becomes a question for the user, not a guess.
4. **Everything executable is executed.** A metric, a filter or a sample query enters the plan only after it passes the SQL guard, EXPLAIN and a small real run.
5. **Safe by construction.** Read-only connection. Row and time limits. Values of suspected PII columns never go to the model; only statistics do. PII is confirmed by the user.
6. **Undoable.** Every apply is a recorded run. Items it created are tagged with the run, so a run can be reverted.
7. **Measured.** On the demo retail database we already have a hand-built catalog. The setup agent is scored against it before we ship it.

## Pipeline
| Step | Who | What |
|---|---|---|
| 0. Intake | user | Purpose in a sentence, the connection, the tables (or "find the relevant ones"), optional pasted business notes. |
| 1. Profile | code | Per table: comments, types, keys, foreign keys, view definitions and lineage, row estimate, null %, distinct counts, min and max, top values of low-cardinality columns, date ranges, candidate grain (checked by a uniqueness query). Builds on the copy-over we already have. |
| 2. Understand | model, one subagent per table, in parallel | Description, business entity, kind, important columns, column descriptions, synonyms and value synonyms, PII suspects (to ask), test or cancelled-record flags (filter candidates). Structured output with evidence. |
| 3. Relate | code, then model | Joins from foreign keys, plus inferred joins from names, types and measured value overlap. Cardinality and fan-out measured by queries. The model only names them. |
| 4. Define | model, then code validates | Metrics with SQL, mandatory and semantic filters, glossary terms, domains, sample questions with SQL. Anything that does not run is dropped or flagged. |
| 5. Agent | model | Name, instructions, selected tables, guard settings, starter questions, and an eval set of question and SQL pairs that were verified in step 4. |
| 6. Plan | code | One structured plan: items grouped by kind, each with status (ready or needs an answer), evidence and confidence. Open questions listed first. |
| 7. Review | user | One page. Accept, edit or reject each item. Accept all high-confidence items in bulk. A chat box to revise the plan ("make order_id the grain"). |
| 8. Apply | code | In one transaction: tables, columns, joins, filters, metrics, glossary, domains, the agent and the eval cases. Then build the graph, check violations, and run the sample queries. |
| 9. Verify | code | Run the eval set at M5, show the results, offer fixes. |

## Shape of the build
- A LangChain deep agent: a planner with one table-analyst subagent per table and a definitions subagent. Tools are read-only and write only to a draft: `profile_table`, `sample_values` (guarded, no PII), `find_join_candidates`, `check_join`, `validate_sql`, `run_check`, `propose_item`.
- A `setup_runs` table holds the plan, its status and what was applied. It is never the catalog.
- Reuse: `connectors` (profiling), `sqlguard`, `catalog.save_*`, the evals module, and graph validation for the apply check.
- API first (`/api/setup/runs`), then the UI, then an MCP tool so a harness can start a setup.

## Milestones
1. **Profile only, no model.** Profile and foreign-key joins and comments become a plan page you can approve. This is mostly the copy-over, plus the review page and the run record.
2. **Understand.** Descriptions, synonyms, kinds, grain, PII questions.
3. **Define.** Metrics, filters, glossary, samples, all validated by running them.
4. **Agent and verify.** Agent config, eval set, the verify loop, scoring against the demo catalog.
5. **Revise by chat,** and revert a run.

## Open decisions
- Entry point: a short form (purpose and tables) that leads to the plan page, with chat only for revisions. Recommended.
- Limits: how many tables per setup, rows sampled per table, a cost ceiling per run.
- PII: ask about suspected columns before step 2, as the old guide did.
- Whether "find the relevant tables" is in the first version or the user always picks.
