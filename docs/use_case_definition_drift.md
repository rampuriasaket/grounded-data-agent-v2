# Use case: the same question, four different answers

**One line:** an agent gave different numbers for the identical question on identical code. The cause was two business terms that nothing in the catalog defined. Pinning them there made the answer identical on five out of five runs.

The goal here is consistency, not the "right" business definition. A consistent answer can be corrected once; a drifting one cannot.

## The question
Agent `Test123` (tables: `dim_date`, `gold_sales_mart`, `gold_refunds_mart`):

> What are the top 5 refund reasons by refund amount, and what share of net revenue was refunded in Cyber Week?

## How it drifted (the data)
Six runs on identical code (the server started at 09:17, the last code edit was at 09:09):

| Run | Refunds counted by | Refund total | "Net revenue" used | Headline share |
|---|---|---|---|---|
| 1 | order date | $16,924.18 | $310,744.87 (before refunds) | 5.5% |
| 2 | refund date | $19,287.15 | $291,457.72 (after refunds) | 6.6% |
| 3 | refund date | $19,287.15 | $291,457.72 | 6.6% |
| 4 | refund date | $19,287.15 | $310,744.87 | 6.2% |
| 5 | order date | $16,924.18 | $310,744.87 | 5.4% |
| 6 | order date | $16,924.18 | $293,820.69 (after refunds) | 5.8% |

- The share ranged from **5.4% to 6.6%**.
- The refund total flipped between **$16,924.18 and $19,287.15**.
- Even the top-5 list changed: LATE_DELIVERY was in it in some runs, GIFT_RETURN in others.
- Every run was internally correct and disclosed its assumptions in the "Scope" section. They were just not the same assumptions twice.

## Why it drifted
Two business terms were undefined for this agent, so the model chose a meaning each time:

1. **"Refunds in Cyber Week"** could mean refunds on orders *placed* in Cyber Week, or refunds *processed* in Cyber Week. Nothing said which.
2. **"Net revenue"** could be sales before or after refunds. A governed metric already existed (`net_sales`, synonym "net revenue"), but it required `gold_orders_mart`, which this agent does not select. The definition was in the catalog and out of the agent's reach, so the Architect reported "no governed metric" and improvised.

It was not a code bug. The code was identical across runs, tool results were deterministic, and each answer matched its own SQL rows. Two binary choices produced four of the four possible combinations.

## What we did
We pinned both decisions in the shared catalog. No prompt, code, model setting or agent configuration changed.

| Decision | Where it now lives |
|---|---|
| Refunds are attributed to the **order date** of the refunded line, never the refund date | `refund_amount` metric (description and canonical SQL); new glossary term **Refund attribution** |
| **Net revenue = sales after refunds**, on the same order lines | `net_sales` metric: now defined on `gold_sales_mart` + `gold_refunds_mart` so line-level agents can see it, with a canonical SQL |
| One definition of "share of net revenue refunded" | new metric `refund_share_of_net_sales` with a canonical SQL |

A regression test now checks that "net revenue" resolves to exactly one metric and that refunds state how they attach to a period.

## The outcome
Five fresh runs of the same question, after the change:

| Run | Top 5 reasons (amount) | Refunds | Net revenue | Share |
|---|---|---|---|---|
| 7 to 11 | BUYERS_REMORSE $7,264.16 · DEFECTIVE_ITEM $4,992.55 · NOT_AS_DESCRIBED $1,674.06 · WRONG_SIZE $1,313.86 · LATE_DELIVERY $998.05 | $16,924.18 | $293,820.69 | 5.76% |

- **Identical on all five runs**, including the incident warning (P1 INC-89211) and the health badge.
- All five used the same governed metrics (`net_sales`, `refund_amount`, `refund_share_of_net_sales`), visible in each answer's Sources panel.
- The result also matches the figures computed directly from the database for the agreed definition.
- The only variation was cosmetic: the formatter wrote the share as "5.8%" in four runs and "5.76%" in one.

## Why this matters
- **Inconsistency came from business language, not SQL generation.** The model wrote valid SQL every time. What it could not do was guess which of two reasonable meanings the business intended.
- **The fix belongs in governed knowledge, not in the prompt.** A definition in the catalog applies to every agent that selects those tables and is visible, editable and testable.
- **It was found because the system leaves evidence:** chat history, the Sources panel and per-answer SQL made the drift traceable to its cause within minutes.
- **It maps to the maturity model:** this is the M4 gap (glossary and definitions the model cannot infer), caught and closed.

## Caveats
- Five runs show consistency, not a guarantee.
- Consistency is not correctness: the two definitions are a decision, and the business may choose differently.
- The catalog is global. `net_sales` and `refund_amount` now carry these definitions for every agent that selects those tables, so `thanksgiving_sales` should be re-checked (its Evals can do this); I did not re-run them. For Cyber Week the line-level and the old order-level sales totals are identical ($310,744.87), so the grain change did not move this number.

## Guarding against it coming back
The question is saved as an Eval case on the `Test123` agent (Evals tab), with ground-truth SQL under the same pinned definitions. The eval runner asks the real agent the question in a fresh thread and compares its result set with the ground truth, so a future change to the data, the catalog, the instructions or the model that moves the answer is flagged as drift. First run: **PASS, confidence 100**.
