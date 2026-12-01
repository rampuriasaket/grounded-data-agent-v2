# Our setup vs NVIDIA Auto Ontology: a like-for-like comparison

One question, one database, the same Claude model behind both systems, and the same business definitions given to both. Five runs each. This is a pattern, not a benchmark (see Caveats).

> **Correction (2026-11-08): this comparison was not a best-effort setup for Auto Ontology.** After the runs below, we found two inputs in its Settings that are applied to **every** question and that we did not use: **Custom prompts** (injected verbatim into the SQL agent's system prompt) and the **Glossary** under Semantic input (every definition is offered to the model as a domain rule). We put our definitions only in term descriptions and SQL attributes, which the tool finds by similarity search. The misses reported below (the Cyber Week window, ignored rules) may therefore reflect where we put the knowledge, not a limit of the tool. A re-test using the Glossary and a custom prompt is pending; until then, read the Auto Ontology scores as a lower bound.

## The question and the ground truth
Agent `Test123` question:

> What are the top 5 refund reasons by refund amount, and what share of net revenue was refunded in Cyber Week?

Ground truth under our pinned definitions (see [`use_case_definition_drift.md`](use_case_definition_drift.md)): Cyber Week = `campaign_phase = 'CYBER_WEEK'` (2026-11-30 to 2026-12-04); refunds attributed to the **order date**; only processed refunds and valid orders (completed, shipped, delivered; no test orders); net revenue = sales after refunds.
Result: refunds **$16,924.18**, net revenue **$293,820.69**, share **5.76%**; top 5: BUYERS_REMORSE $7,264.16, DEFECTIVE_ITEM $4,992.55, NOT_AS_DESCRIBED $1,674.06, WRONG_SIZE $1,313.86, LATE_DELIVERY $998.05.

## How the test was set up
- **Ours:** Test123 with the definitions pinned in the catalog.
- **Auto Ontology** v1.2.0 (open source, Apache 2.0), run locally with Docker. It built its ontology from our SQLite tables, which carry **declared primary and foreign keys**, so it had no joins to guess. SQLite has no query history, so nothing was learned from past queries.
- **Same definitions:** we gave Auto Ontology the same definitions we pinned in our catalog, through its own edit APIs: term descriptions and two SQL attributes. It has no way to enforce rules, so these are advisory.
- **Same model:** Claude Sonnet 5.5 and Haiku 5.5 behind both, through a small local gateway for Auto Ontology.

## Scorecard (runs out of 5 that got it right)
The Example column shows the SQL lines each system produced for that area, copied from the runs (trimmed to the relevant lines).

| Area | Ours | Auto Ontology | Why one shines or degrades | Example (SQL snippets) |
|---|---|---|---|---|
| **Processed refunds, valid order statuses, test orders excluded** | 5 | 5 | Ours injects these into the SQL **in code**, so they cannot be skipped. Auto Ontology followed the plain-text rule in every run, but a text rule is only advice: nothing stops a run from leaving it out. | **Ours** (the table-qualified lines were added by the guard; the refund filter was already present, so it was not added twice):<br>`AND gold_sales_mart.is_test_transaction = 0`<br>`AND gold_sales_mart.order_status IN ('COMPLETED', 'SHIPPED', 'DELIVERED')`<br>`WHERE refund_status = 'PROCESSED'`<br>**Auto Ontology** (run 4, written by the model):<br>`AND s.is_test_transaction = 0 AND s.order_status IN ('COMPLETED', 'SHIPPED', 'DELIVERED')`<br>`WHERE r.refund_status = 'PROCESSED'` |
| **Refunds attributed to the order date** | 5 | 5 | Tie. Both followed the pinned rule: refunds join to the sales line, and the period filter sits on the sales order date. | **Ours:**<br>`JOIN s ON s.order_item_id = r.order_item_id`<br>`WHERE order_date BETWEEN '2026-11-30' AND '2026-12-04'` (on the sales CTE)<br>**Auto Ontology** (run 2):<br>`INNER JOIN cw_sales AS cs ON r.order_item_id = cs.order_item_id`<br>`JOIN dim_date AS d ON s.order_date = d.date_key` |
| **Cyber Week window** | 5 | 3 | Ours resolves each business term with a **lookup tool** that returns the glossary entry, so the dates are always found. Auto Ontology retrieves by **similarity**, then the model writes free SQL. Our Cyber Week definition never surfaced in any of its runs; it found the right column in three runs and made up dates in two (its words in runs 1 and 5: "Cyber Week isn't defined in the data. I assumed Thanksgiving through Cyber Monday"). | **Ours** (dates from the glossary):<br>`WHERE order_date BETWEEN '2026-11-30' AND '2026-12-04'`<br>**Auto Ontology, runs 2 to 4** (right):<br>`WHERE d.campaign_phase = 'CYBER_WEEK'`<br>**Auto Ontology, runs 1 and 5** (made-up dates):<br>`AND s.order_date BETWEEN '2026-11-26' AND '2026-11-30'` |
| **Net revenue = after refunds** | 5 | 3 | Ours matches "net revenue" to the governed `net_sales` metric by synonym and returns its canonical SQL. Auto Ontology keeps the definition in a SQL attribute and a description, and follows it inconsistently. | **Ours:**<br>`tot.gross_sales - tot.total_refunds AS cyber_week_net_revenue`<br>`100.0 * tot.total_refunds / NULLIF(tot.gross_sales - tot.total_refunds, 0)`<br>**Auto Ontology, run 4** (after refunds, right):<br>`CAST(t.total_refunds AS REAL) / NULLIF(t.total_net_sales - t.total_refunds, 0)`<br>**Auto Ontology, runs 2 and 3** (before refunds, wrong):<br>`/ (SELECT SUM(net_amt) FROM cw_sales)` |
| **Top 5 refund reasons correct** | 5 | 3 | A consequence of the window. The top-5 clause is the same in every run; what changes is which rows feed it. | **Ours:**<br>`GROUP BY refund_reason_code ORDER BY refund_amount DESC LIMIT 5`<br>**Auto Ontology, runs 1 and 5** (same clause, wrong window, so top reason $18,878 instead of $7,264 and GIFT_RETURN in, LATE_DELIVERY out):<br>`ORDER BY rf.refund_amount DESC, rf.refund_reason_code LIMIT 5`<br>`... AND s.order_date BETWEEN '2026-11-26' AND '2026-11-30'` |
| **Exact ground-truth answer** | 5 | 1 | Needs every row above to be right at once. | **Auto Ontology, run 4 only** (right window, right filters, right denominator):<br>`WHERE d.campaign_phase = 'CYBER_WEEK'`<br>`WHERE r.refund_status = 'PROCESSED'`<br>`/ NULLIF(t.total_net_sales - t.total_refunds, 0)`<br>**Ours:** the same three choices in every run (see the rows above). |
| **Same answer every run** | 5 | 2 | The score is the largest group of identical runs. Ours always gave one answer shape. Auto Ontology gave three: the two wrong-window runs, the two before-refunds runs, and the one exact run. Shares across its five runs: 7.24%, 5.45%, 5.45%, 5.76%, 7.24%. | **Auto Ontology varied in the window and the denominator between runs:**<br>run 1: `BETWEEN '2026-11-26' AND '2026-11-30'` with `/ (t.total_sales - t.total_refunds)`<br>run 2: `d.campaign_phase = 'CYBER_WEEK'` with `/ (SELECT SUM(net_amt) FROM cw_sales)`<br>run 4: `d.campaign_phase = 'CYBER_WEEK'` with `/ NULLIF(t.total_net_sales - t.total_refunds, 0)`<br>**Ours:** the same window and denominator logic in every run. |

### Auto Ontology, run by run

| Run | Cyber Week window | Denominator | Share | Top 5 correct |
|---|---|---|---|---|
| 1 | hand-typed Nov 26 to 30 (wrong) | after refunds | 7.24% | no |
| 2 | `campaign_phase` (right) | before refunds | 5.45% | yes |
| 3 | `campaign_phase` (right) | before refunds | 5.45% | yes |
| 4 | `campaign_phase` (right) | after refunds | **5.76%** | yes |
| 5 | hand-typed Nov 26 to 30 (wrong) | after refunds | 7.24% | no |

## Where our setup adds value (the call-out)
Shown by the scores above:
- **Term resolution is a tool call, not a search.** Every business word is looked up, so a definition cannot be missed. Cyber Week right 5 of 5 against 3 of 5.
- **Governed metrics return their canonical SQL.** "Net revenue" resolves to one metric and one formula. 5 of 5 against 3 of 5.
- **Consistency.** One answer shape against three.

By design, not separated by this test:
- **Mandatory rules are enforced in code,** so they do not depend on the model reading a sentence. Both systems scored 5 of 5 here, but Auto Ontology can only ask for these rules in text, so the risk stays with it.

Exists in our system but **not compared in this test:** the Data Ops health check that attaches incident warnings, the per-answer Sources panel, Evals that flag drift, and the feedback corpus. Auto Ontology has certification and an answerability check, which we did not exercise either.

## Where Auto Ontology is stronger
- **It builds a first draft from the database alone**, with no hand-built catalog. Ours was built and curated by hand.
- **Joins:** from the declared keys it produced exactly our two joins and invented none.
- **It found the right date column unaided** in 3 of 5 runs.
- **It states its assumptions plainly** in each answer.
- **Reach:** ten database engines, a web UI, a read-only MCP server and REST API, and import and export of Apache Ossie semantic models.

## Caveats
- **Five runs per system,** one question, one three-table database. A pattern, not proof.
- **Embeddings:** Auto Ontology ran on Gemini embeddings, not its default NVIDIA ones, so some of its retrieval misses may come from that.
- **Where the knowledge was placed:** we used term descriptions and SQL attributes (found by similarity), not the always-applied Glossary and Custom prompt (see the correction above). The tool still cannot enforce a rule in code; the Glossary and a custom prompt would only make it more likely to be read.
- **Why it misses:** the retrieval explanation comes from reading the run traces. I did not test it in isolation.
- **Our own earlier runs** (before pinning) drifted too, so "ours" is consistent here because the definitions were pinned, which is the point of the use case.

## Reproduce
Everything is in `experiments/auto_ontology/`: `retail_declared.db` (the declared-keys copy), `embed_shim.py` (the local gateway), `docker-compose.override.yml`, `apply_definitions.py` (the definitions added to Auto Ontology), `run_benchmark.py`, `analyze.py` and `results/` (all runs). The Auto Ontology clone is at `/Users/saketjain/Documents/projects/auto-ontology`.
