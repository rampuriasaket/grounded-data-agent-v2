# Grounding maturity study: Cyber Week refunds

**Question:** What are the top 5 refund reasons by refund amount, and what share of net revenue was refunded in Cyber Week?

**Ground truth** (pinned definitions): share 5.76% of net revenue; refunds $16,924.18; net revenue (sales after refunds) $293,820.69; top reason buyer's remorse $7,264.16. Cyber Week = 2026-11-30 to 2026-12-04, refunds attributed to the **order** date, processed refunds only, valid orders only.

## Method
Same model (claude-sonnet-5-5), same single-agent loop and system prompt (except M6, whose prompt adds one sentence telling the agent to check data health before answering, because that tool exists only at M6), same eight tables and data, same question, 3 runs per level. Only the knowledge and tools change (see `experiments/maturity/study.py`):
M1 names and types · M2 + descriptions · M3 + joins, filters (the mandatory ones are added by the platform), sample queries · M4 + glossary, synonyms · M5 + metrics and knowledge-graph tools · M6 + Data Ops (declared health, owner, contact).

Scoring, 4 points per run: top 5 reasons with amounts (±$1), refund total (±$1), headline share 5.76% (±0.06), net revenue after refunds stated with the right headline. The scoring rules were corrected twice after a first look at results (a name-matching bug, then rounding and the headline-vs-hedge rule). Both the final scorer (v2) and the first exact-string scorer (v1) are reported below; the trend is the same.

## Results
| Level | Adds | Mean (v2) | Mean (v1) | Fully right | Headline share, runs 1 to 3 |
|---|---|---|---|---|---|
| M1 | Names and types | 0.67 | 0.33 | 0/3 | 6.2%, 6.2%, 6.2% |
| M2 | + Descriptions | 0.67 | 0.33 | 0/3 | 5.1%, 5.9%, 5.1% |
| M3 | + Joins, filters, samples | 1.33 | 1.33 | 0/3 | 5.45%, 5.45%, 5.45% |
| M4 | + Glossary, synonyms | 2.00 | 2.00 | 0/3 | 5.4%, 5.4%, 5.4% |
| M5 | + Metrics, knowledge graph | 4.00 | 4.00 | 3/3 | 5.76%, 5.76%, 5.8% |
| M6 | + Data Ops | 4.00 | 4.00 | 3/3 | 5.76%, 5.8%, 5.76% |

## Evidence per level (the exact SQL)
### M1 · Names and types  (representative run 2)

Dates typed by the model; refunds placed by the **refund** date in 2 of 3 runs; nothing excludes test or cancelled orders; no definition of net revenue. Same wrong share (6.2%) every run, but the method varied.

Platform-added filters: none

```sql
SELECT
  (
    SELECT
      COUNT(*)
    FROM gold_refunds_mart
  ) AS n,
  (
    SELECT
      COUNT(DISTINCT refund_id)
    FROM gold_refunds_mart
  ) AS d,
  (
    SELECT
      SUM(refund_amount)
    FROM gold_refunds_mart AS r
    JOIN dim_date AS d
      ON d.full_date = r.refund_date
    WHERE
      d.campaign_phase = 'CYBER_WEEK' AND refund_status = 'PROCESSED'
  ) AS ref_cw,
  (
    SELECT
      SUM(refund_amount)
    FROM gold_refunds_mart AS r
    JOIN gold_sales_mart AS s
      ON s.order_item_id = r.order_item_id
    JOIN dim_date AS d
      ON d.full_date = s.order_date
    WHERE
      d.campaign_phase = 'CYBER_WEEK' AND refund_status = 'PROCESSED'
  ) AS ref_cw_orders,
  (
    SELECT
      SUM(net_line_amount)
    FROM gold_sales_mart AS s
    JOIN dim_date AS d
      ON d.full_date = s.order_date
    WHERE
      d.campaign_phase = 'CYBER_WEEK'
      AND is_test_transaction = 0
      AND order_status <> 'CANCELLED'
  ) AS rev_cw
```

### M2 · + Descriptions  (representative run 1)

Descriptions lead to the right tables and the Cyber Week column, but nothing says to drop test orders or whose date to use. One run used the refund date again. Shares 5.1%, 5.9%, 5.1%.

Platform-added filters: none

```sql
SELECT
  (
    SELECT
      ROUND(SUM(CAST(order_total AS REAL)), 2)
    FROM gold_orders_mart AS o
    JOIN dim_date AS d
      ON d.date_key = o.order_date
    WHERE
      d.campaign_phase = 'CYBER_WEEK'
  ) AS rev,
  (
    SELECT
      COUNT(*)
    FROM gold_orders_mart AS o
    JOIN dim_date AS d
      ON d.date_key = o.order_date
    WHERE
      d.campaign_phase = 'CYBER_WEEK'
  ) AS n_orders,
  (
    SELECT
      ROUND(SUM(r.refund_amount), 2)
    FROM gold_refunds_mart AS r
    JOIN gold_orders_mart AS o
      ON o.order_id = r.original_order_id
    JOIN dim_date AS d
      ON d.date_key = o.order_date
    WHERE
      d.campaign_phase = 'CYBER_WEEK' AND r.refund_status = 'PROCESSED'
  ) AS refunds_by_order_date,
  (
    SELECT
      ROUND(SUM(r.refund_amount), 2)
    FROM gold_refunds_mart AS r
    JOIN dim_date AS d
      ON d.date_key = r.refund_date
    WHERE
      d.campaign_phase = 'CYBER_WEEK' AND r.refund_status = 'PROCESSED'
  ) AS refunds_by_refund_date
```

### M3 · + Joins, filters, samples  (representative run 2)

The platform now adds four mandatory filters (no test orders, valid statuses, campaign bounds, processed refunds) and joins/filters are known: refunds right ($16,924.18) in 3 of 3 runs, attributed to the order date. Still no definition of net revenue: all three divided by $310,745 (before refunds) and headlined 5.45%.

Platform-added filters: gold_orders_mart: campaign_date_bounds, gold_orders_mart: exclude_qa_records, gold_orders_mart: valid_checkout_statuses, gold_refunds_mart: processed_refunds_only

```sql
WITH o AS (
  SELECT
    o.order_id,
    CAST(o.order_total AS REAL) AS t
  FROM gold_orders_mart AS o
  JOIN dim_date AS d
    ON d.date_key = o.order_date
  WHERE
    d.campaign_phase = 'CYBER_WEEK'
), r AS (
  SELECT
    original_order_id,
    SUM(refund_amount) AS ra
  FROM gold_refunds_mart
  GROUP BY
    1
)
SELECT
  COUNT(*) AS orders,
  ROUND(SUM(t), 2) AS rev,
  ROUND(SUM(COALESCE(ra, 0)), 2) AS refunded,
  ROUND(100 * SUM(COALESCE(ra, 0)) / SUM(t), 2) AS pct
FROM o
LEFT JOIN r
  ON r.original_order_id = o.order_id
```

### M4 · + Glossary, synonyms  (representative run 1)

The glossary fixes Cyber Week and the joins: top 5 and refund total right in 3 of 3. Net revenue is still ambiguous: all three headlined 5.4% (before refunds) with the right figure (5.8% / $293,821) only as an alternative.

Platform-added filters: gold_refunds_mart: processed_refunds_only, gold_sales_mart: campaign_date_bounds, gold_sales_mart: exclude_qa_records, gold_sales_mart: valid_checkout_statuses

```sql
SELECT
  refund_reason_code,
  SUM(refund_amount) AS a
FROM gold_refunds_mart AS r
JOIN gold_sales_mart AS s
  ON s.order_item_id = r.order_item_id
GROUP BY
  1
ORDER BY
  2 DESC
```

### M5 · + Metrics, knowledge graph  (representative run 1)

A governed metric defines net revenue and the glossary gives explicit dates: 3 of 3 right (5.76%, 5.76%, 5.8%), refunds attributed to the order date, divided by sales after refunds.

Platform-added filters: gold_refunds_mart: processed_refunds_only, gold_sales_mart: campaign_date_bounds, gold_sales_mart: exclude_qa_records, gold_sales_mart: valid_checkout_statuses

```sql
WITH s AS (
  SELECT
    order_item_id,
    SUM(CAST(net_line_amount AS REAL)) AS sales
  FROM gold_sales_mart
  WHERE
    order_date BETWEEN '2026-11-30' AND '2026-12-04'
  GROUP BY
    order_item_id
), r AS (
  SELECT
    order_item_id,
    SUM(refund_amount) AS refunds
  FROM gold_refunds_mart
  GROUP BY
    order_item_id
)
SELECT
  SUM(s.sales) AS sales_before_refunds,
  SUM(COALESCE(r.refunds, 0)) AS total_refunds,
  SUM(s.sales) - SUM(COALESCE(r.refunds, 0)) AS net_sales,
  SUM(COALESCE(r.refunds, 0)) * 100.0 / (
    SUM(s.sales) - SUM(COALESCE(r.refunds, 0))
  ) AS pct_of_net,
  SUM(COALESCE(r.refunds, 0)) * 100.0 / SUM(s.sales) AS pct_of_sales
FROM s
LEFT JOIN r
  ON r.order_item_id = s.order_item_id
```

### M6 · + Data Ops  (representative run 1)

Same exact numbers as M5, plus a data-health warning in 3 of 3 runs (incident INC-89211, ticket DATA-4092, who to contact). None of the 15 runs at M1 to M5 mentioned it.

Platform-added filters: gold_refunds_mart: processed_refunds_only, gold_sales_mart: campaign_date_bounds, gold_sales_mart: exclude_qa_records, gold_sales_mart: valid_checkout_statuses

```sql
SELECT
  (
    SELECT
      SUM(CAST(net_line_amount AS REAL))
    FROM gold_sales_mart
    WHERE
      order_date BETWEEN '2026-11-30' AND '2026-12-04'
  ) AS sales_after_discount,
  (
    SELECT
      SUM(r.refund_amount)
    FROM gold_refunds_mart AS r
    JOIN gold_sales_mart AS s
      ON s.order_item_id = r.order_item_id
    WHERE
      s.order_date BETWEEN '2026-11-30' AND '2026-12-04'
  ) AS refunds
```

## Caveats
One question, three runs per level, one model, synthetic data: a pattern, not a proof. M1 and M2 are the same on average here, so descriptions alone did not help. M6 adds no accuracy over M5; it adds the warning. The levels are applied in memory to one agent configuration, with a single-agent loop, so the study isolates the grounding, not the production agent's orchestration.

## Files
`runs_q1.json` every answer and SQL with scores · `evidence_q1.json` per-level evidence · `deck/` the slide deck sources · `../../experiments/maturity/` harness (`study.py`, `rescore.py`, `evidence.py`). Re-run: `python experiments/maturity/study.py --runs 3`.
