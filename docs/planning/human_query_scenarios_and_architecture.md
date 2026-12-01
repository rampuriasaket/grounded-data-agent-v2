# Thanksgiving 2026 Deep Agent Architecture & Query Scenarios

> **Status:** these planning docs are directional. The built system, its deviations (mandatory-filter injection, two-grain marts, live-feed overlay, ontology vs Knowledge Graph split) and the resolved gaps are documented in [`../implementation.md`](../implementation.md). The scenarios below are illustrative; the real agents run against `data/retail.db`.

This reference document outlines the end-to-end execution lifecycle of the **Supervisor Harness** coordinating the **Governance Subagent** and **SQL Architect Subagent** with deterministic **Tools** (TBox, ABox, Database Engine, Evaluator, and Response Formatter).

---

## 1. Hub-and-Spoke Deep Agent Architecture

```
========================================================================================================================
                                                  SUPERVISOR HARNESS
                                 (State Owner, Loop Controller & Context Router)
========================================================================================================================
                                                           ▲
                                                           │ User Prompt / Final Answer
                                                           ▼
                                                     [USER / CLIENT]

        ┌──────────────────────────────────────────────────┼──────────────────────────────────────────────────┐
        │ 1. Triage Delegation                             │ 2. Query Framing Delegation                      │ 3. Eval & Formatter
        │    & Health Assessment                           │    & Iterative Correction                        │    Tool Calls
        ▼                                                  ▼                                                  ▼
┌──────────────────────────────┐              ┌──────────────────────────────┐              ┌──────────────────────────┐
│ SUBAGENT 1: GOVERNANCE & OPS │              │ SUBAGENT 2: SQL ARCHITECT    │              │ TOOL: RUN DATABASE       │
│ (Lineage, SLA & Health Gate) │              │ (Drafting, Joins & Syntax)   │              │ (Executes on Lakehouse)  │
└──────────────┬───────────────┘              └──────────────┬───────────────┘              └─────────────┬────────────┘
               │                                             │                                            │
       uses    │                                     uses    │                                            ▼
               ▼                                             ▼                              ┌──────────────────────────┐
┌──────────────────────────────┐              ┌──────────────────────────────┐              │ TOOL: EVALUATOR          │
│ TOOL: ABox Graph             │              │ TOOL: TBox Semantic Manifest │              │ (Single-turn Rubric Gate)│
│ (Jobs, Runs, Incidents, DAG) │              │ (Joins, Filters, Synonyms)   │              └─────────────┬────────────┘
└──────────────────────────────┘              └──────────────────────────────┘                            │
                                                                                                          ▼
                                                                                            ┌──────────────────────────┐
                                                                                            │ TOOL: RESPONSE FORMATTER │
                                                                                            │ (Single-turn Synthesis)  │
                                                                                            └──────────────────────────┘
```

---

## 2. ONTOLOGY (TBox) Architectural Relationship Diagram

```
                              ┌───────────────────────────────────────────────┐
                              │            ONTOLOGY (TBox)                    │
                              │  Concepts, Joins, Metrics, Lineage Rules      │
                              └──────────────────────┬────────────────────────┘
                                                     │
                                       Directs & Resolves Context
                                                     │
                                                     ▼
┌────────────────────────────────────────────────────┬────────────────────────────────────────────────────┐
│               METADATA ABox                        │                DATA ABox                           │
│           (Graph Representation)                   │          (Relational / Tabular)                    │
├────────────────────────────────────────────────────┼────────────────────────────────────────────────────┤
│ • Lives in: NetworkX, System Catalogs, Metadata    │ • Lives in: Delta Lake, Snowflake, Photon/Spark    │
│ • Contents:                                        │ • Contents:                                        │
│   - Asset Lineage DAG (Bronze -> Silver -> Gold)   │   - 500M rows in `gold_sales_mart`                 │
│   - Orchestration runs (Job 849201 ran at 02:00)   │   - 10M rows in `gold_refunds_mart`                │
│   - Incidents (INC-89211 is open)                  │   - Dimension tables, keys, transaction records    │
│   - Schema definitions & foreign key joins         │                                                    │
│ • Traversed by: Agent graph walk / DAG routing     │ • Executed by: Vectorized SQL query engine         │
└────────────────────────────────────────────────────┴────────────────────────────────────────────────────┘
```

---

## 3. Query Resolution Approach (Ontology → Knowledge Graph → SQL → Validate & Run)

For a data question, the agent follows four steps in order. The ontology and the Knowledge Graph (KG) are loaded in memory as NetworkX `MultiDiGraph`s. The YAML manifest is only the authoring and storage format, and agents never read it directly. They reach both graphs through tools such as `resolve_term`, `get_metric`, `find_join_path` and `kg.search`.

```
Question ─► 1. ONTOLOGY ─► 2. KNOWLEDGE GRAPH ─► 3. SQL ─► 4. VALIDATE & RUN ─► Answer
            (what kinds     (which concrete        (build     (Evaluator, then
             of things,      tables, columns,       from       SQLite, then
             which           filters, joins,        facts)     Formatter)
             relations)      metrics, health)
                                   │
                          Governance check here: unhealthy
                          source table ─► stop and explain
```

1. **Ontology (schema).** It defines the classes and the relationships allowed between them. The agent uses it to map the question to concepts: the metric (`refund_rate`), the entities (Product, Order, Refund) and glossary terms ("Thanksgiving week").
2. **Knowledge Graph (instances).** It returns the concrete facts for those concepts: the actual tables and columns, filters, canonical join path, metric formula, and the operational state of the source tables (owner, SLA, job, incident). The KG is compiled from the agent's settings, so any settings change is reflected immediately. It holds metadata only, never table rows. It must conform to the ontology. Governance runs here, before any SQL is written.
3. **SQL.** The SQL Architect builds the query from the facts retrieved. Mandatory filters and canonical joins are injected by code, not left to the model.
4. **Validate & run.** The Evaluator checks the SQL (syntax, mandatory filters present, PII rules, metric sanity). The query then runs on the data engine (SQLite for v1), and the Response Formatter composes a grounded answer with the execution timestamp.

**Routing.** The Supervisor first classifies the question:
- **Data retrieval:** steps 1 to 4 above.
- **Exploratory / metadata** (for example "what tables do we have on returns?", "how is Customer connected to Refund?", "who owns this table?"): answered from the KG only by search and traversal, with no SQL.
- **Operational lookup** (for example the incident, ticket or runbook behind a degraded metric): answered from the KG only.

---

## 4. COMPLETE THANKSGIVING 2026 DOMAIN ONTOLOGY (TBox Manifest)

```yaml
version: "3.0"
domain: "retail_thanksgiving_2026"
description: "Unified Semantic & Operational Ontology for Thanksgiving 2026 Campaign and Lakehouse Platform"

domain_parameters:
  campaign_window:
    start_date: "2026-11-19"
    end_date: "2026-12-26"
    rationale: "Captures 1 week prior to Thanksgiving through 30 days post-holiday return window."
  max_return_window_days: 30

entities:
  - name: Order
    mapped_table: "prod.thanksgiving.gold_sales_mart"
    primary_key: "order_id"
    description: "Line-item and header sales transactions recorded during the campaign window."
    data_classification: "CONFIDENTIAL_FINANCIAL"
    contains_pii: false
    
    mandatory_filters:
      - name: "exclude_qa_records"
        sql: "is_test_transaction = FALSE"
      - name: "valid_checkout_statuses"
        sql: "order_status IN ('COMPLETED', 'SHIPPED', 'DELIVERED')"
      - name: "campaign_date_bounds"
        sql: "order_date BETWEEN '2026-11-19' AND '2026-12-26'"

    semantic_predicates:
      - label: "digital_channel"
        aliases: ["online", "web", "app", "ecommerce", "dotcom"]
        sql: "channel_type IN ('WEB', 'MOBILE_APP')"
      - label: "physical_store"
        aliases: ["brick and mortar", "in store", "retail location", "pos"]
        sql: "channel_type = 'RETAIL_STORE'"
      - label: "promotional_order"
        aliases: ["discounted", "holiday deal", "promo applied", "on sale"]
        sql: "discount_applied_amount > 0 AND promo_code IS NOT NULL"

    attributes:
      - name: "order_id"
        type: "STRING"
        synonyms: ["order number", "receipt id", "transaction id", "order #"]
      - name: "order_date"
        type: "DATE"
        synonyms: ["purchase date", "sale date", "checkout date"]
      - name: "gross_amount"
        type: "DECIMAL(18,2)"
        synonyms: ["gmv", "gross sales", "topline", "order value", "total spend"]
      - name: "channel_type"
        type: "STRING"
        synonyms: ["channel", "sales route", "medium"]
        value_synonyms:
          RETAIL_STORE: ["store", "physical", "register"]
          WEB: ["website", "desktop"]
          MOBILE_APP: ["ios", "android", "app"]
      - name: "product_id"
        type: "STRING"
        synonyms: ["sku", "item id", "item code"]

    relationships:
      - predicate: "placedBy"
        target: "Customer"
        join_clause: "gold_sales_mart.customer_id = dim_customers.customer_id"
        confidence: 1.0
      - predicate: "refundedBy"
        target: "Refund"
        join_clause: "gold_sales_mart.order_id = gold_refunds_mart.original_order_id"
        cardinality: "one-to-many"
      - predicate: "containsProduct"
        target: "Product"
        join_clause: "gold_sales_mart.product_id = dim_products.product_id"
        confidence: 1.0

  - name: Refund
    mapped_table: "prod.thanksgiving.gold_refunds_mart"
    primary_key: "refund_id"
    description: "Settled returns and charge reversals processed within 30 days of campaign purchases."
    data_classification: "CONFIDENTIAL_FINANCIAL"
    contains_pii: false

    mandatory_filters:
      - name: "processed_refunds_only"
        sql: "refund_status = 'PROCESSED'"

    semantic_predicates:
      - label: "full_refund"
        aliases: ["complete return", "100% returned"]
        sql: "is_full_refund = TRUE"

    attributes:
      - name: "refund_id"
        type: "STRING"
        synonyms: ["return id", "rma number", "reversal id"]
      - name: "refund_amount"
        type: "DECIMAL(18,2)"
        synonyms: ["returned money", "refund dollars", "chargeback amount"]
      - name: "refund_reason_code"
        type: "STRING"
        synonyms: ["return reason", "why returned", "rma reason"]
        value_synonyms:
          DEFECTIVE_ITEM: ["broken", "damaged", "dead on arrival", "faulty"]
          BUYERS_REMORSE: ["unwanted", "changed mind", "unwanted gift"]
          WRONG_SIZE: ["too tight", "too loose", "fit issue"]

    relationships:
      - predicate: "originatesFrom"
        target: "Order"
        join_clause: "gold_refunds_mart.original_order_id = gold_sales_mart.order_id"

  - name: Product
    mapped_table: "prod.thanksgiving.dim_products"
    primary_key: "product_id"
    description: "Product catalog hierarchy and categories."
    data_classification: "INTERNAL_GENERAL"
    contains_pii: false

    attributes:
      - name: "product_id"
        type: "STRING"
        synonyms: ["sku", "item number"]
      - name: "category"
        type: "STRING"
        synonyms: ["department", "product line", "merchandise group"]
        value_synonyms:
          Electronics: ["consumer tech", "gadgets", "appliances", "audio video"]
          Apparel: ["clothing", "garments", "fashion"]

  - name: Customer
    mapped_table: "prod.thanksgiving.dim_customers"
    primary_key: "customer_id"
    description: "Retail customer profile and loyalty tier records."
    data_classification: "PII_RESTRICTED"
    contains_pii: true
    pii_attributes: ["customer_email", "shipping_address", "phone_number"]

    attributes:
      - name: "customer_id"
        type: "STRING"
        synonyms: ["account id", "shopper id", "member id"]
      - name: "loyalty_tier"
        type: "STRING"
        synonyms: ["rewards level", "member tier", "loyalty status"]
        value_synonyms:
          PLATINUM: ["top tier", "vip", "black card"]
          GOLD: ["gold tier", "premier"]

metrics:
  - name: "net_sales"
    synonyms: ["net revenue", "bottom line sales", "actual sales"]
    formula: "SUM(gold_sales_mart.gross_amount) - COALESCE(SUM(gold_refunds_mart.refund_amount), 0)"
    required_tables: ["gold_sales_mart", "gold_refunds_mart"]
    canonical_join: "gold_sales_mart.order_id = gold_refunds_mart.original_order_id"

  - name: "refund_rate"
    synonyms: ["return rate", "percentage returned"]
    formula: "COUNT(DISTINCT gold_refunds_mart.original_order_id) * 1.0 / NULLIF(COUNT(DISTINCT gold_sales_mart.order_id), 0)"
    required_tables: ["gold_sales_mart", "gold_refunds_mart"]
    canonical_join: "gold_sales_mart.order_id = gold_refunds_mart.original_order_id"

operational_meta_model:
  classes:
    - Table
    - Job
    - Schedule
    - Incident
    - Ticket
    - Runbook
    - DomainOwner
    - PlatformTeam
    - NotificationChannel
    - SecurityClassification

  relationship_rules:
    - predicate: "materializedBy"
      domain: "Table"
      range: "Job"
    - predicate: "governedBy"
      domain: "Job"
      range: "Schedule"
    - predicate: "hasExecutionIncident"
      domain: "Job"
      range: "Incident"
    - predicate: "trackedIn"
      domain: "Incident"
      range: "Ticket"
    - predicate: "mitigatedBy"
      domain: "Incident"
      range: "Runbook"
    - predicate: "hasClassification"
      domain: "Table"
      range: "SecurityClassification"
    - predicate: "ownedByBusiness"
      domain: "Table"
      range: "DomainOwner"
    - predicate: "maintainedByPlatform"
      domain: "Job"
      range: "PlatformTeam"
    - predicate: "escalatesTo"
      domain: "Incident"
      range: "NotificationChannel"

  security_levels:
    - code: "PII_RESTRICTED"
      rules: "Contains identifiable consumer attributes. Projections must be masked or restricted."
    - code: "CONFIDENTIAL_FINANCIAL"
      rules: "Material non-public revenue or margin figures. Restrict to authorized internal roles."
    - code: "INTERNAL_GENERAL"
      rules: "De-identified operational or dimension reference data."

  agent_traversal_axioms:
    - axiom: "DataFreshnessCheck"
      rule: "BEFORE running a metric query targeting Table T, verify that Job J materializing T has no Incident with status='OPEN' and SLA is within threshold."
    - axiom: "ImpactPropagation"
      rule: "IF Table A dependsOn Table B via Metric M, AND Table B is materializedBy Job J with an OPEN Incident, THEN Metric M must be flagged UNTRUSTED."
```

---

## 5. End-to-End Query Scenarios & Traces

### Query Scenario 1: Electronics Return Rate (OBDA Compilation)

#### Human Query:
> "What was the return rate for electronics during Thanksgiving week?"

#### Detailed Compilation Flow:
```
Human Query: "What was the return rate for electronics during Thanksgiving week?"
                               │
                               ▼
               1. Agent Inspects Ontology (TBox)
                  • Identifies entities: `Product`, `Order`, `Refund`
                  • Retrieves metric logic: `refund_rate`
                  • Identifies canonical join:
                    `gold_sales.order_id = gold_refunds.original_order_id`
                  • Maps filter: `category = 'Electronics'`
                               │
                               ▼
               2. Agent Compiles Deterministic SQL
                  SELECT 
                    p.category,
                    COUNT(DISTINCT r.refund_id) * 1.0 / COUNT(DISTINCT s.order_id) AS return_rate
                  FROM prod.thanksgiving.gold_sales_mart s
                  JOIN prod.thanksgiving.dim_products p 
                    ON s.product_id = p.product_id
                  LEFT JOIN prod.thanksgiving.gold_refunds_mart r 
                    ON s.order_id = r.original_order_id
                  WHERE s.order_date BETWEEN '2026-11-19' AND '2026-11-26'
                    AND p.category = 'Electronics'
                  GROUP BY 1;
                               │
                               ▼
               3. Executes directly on Tabular Engine (Spark / Photon)
```

---

### Query Scenario 2: Promotional Digital Revenue (Fast Path)

#### Human Query:
> "What was our total digital revenue from holiday promotional sales on Black Friday?"

#### Execution Flow:
1. **Supervisor** initializes state and delegates table health check to **Governance Subagent**.
2. **Governance Subagent** invokes `TOOL: ABox` on `gold_sales_mart`:
   - Job `tg_sales_daily_refresh` has status `SUCCESS`.
   - Data SLA is within thresholds.
   - Classification: `CONFIDENTIAL_FINANCIAL` (Safe to proceed with aggregated revenue).
   - Governance returns `Status: HEALTHY`.
3. **Supervisor** delegates SQL creation to **SQL Architect Subagent**:
   - Calls `TOOL: TBox` to resolve `Order` entity, synonyms (`revenue` -> `gross_amount`), semantic predicates (`digital` -> `channel_type IN ('WEB', 'MOBILE_APP')`, `promotional` -> `discount_applied_amount > 0 AND promo_code IS NOT NULL`), and mandatory integrity filters (`is_test_transaction = FALSE`, `order_status IN ('COMPLETED', 'SHIPPED', 'DELIVERED')`).
   - Compiles SQL:
     ```sql
     SELECT 
       SUM(gross_amount) AS total_digital_promotional_revenue
     FROM prod.thanksgiving.gold_sales_mart
     WHERE is_test_transaction = FALSE
       AND order_status IN ('COMPLETED', 'SHIPPED', 'DELIVERED')
       AND order_date = '2026-11-27'
       AND channel_type IN ('WEB', 'MOBILE_APP')
       AND (discount_applied_amount > 0 AND promo_code IS NOT NULL);
     ```
4. **Supervisor** executes query via `TOOL: Run Database`.
5. **Supervisor** sends query and output to `TOOL: Evaluator`:
   - Checks syntax, non-null, and metric sanity. Evaluator returns `PASSED`.
6. **Supervisor** calls `TOOL: Response Formatter`:
   - Synthesizes grounded response with exact numbers and execution timestamp.

---

### Query Scenario 3: Active Incident & Operational Alert

#### Human Query:
> "What is our current Thanksgiving net sales, and is the refund metric reliable?"

#### Execution Flow:
1. **Supervisor** parses target metric `net_sales`, which TBox defines as `gross_sales - refunds` across `gold_sales_mart` and `gold_refunds_mart`.
2. **Supervisor** calls **Governance Subagent** to check platform state.
3. **Governance Subagent** walks the in-memory ABox graph:
   - `gold_sales_mart` -> `tg_sales_daily_refresh` -> `SUCCESS`.
   - `gold_refunds_mart` -> `tg_refunds_hourly_ingest` -> `FAILED` at 08:14 UTC.
   - Discovers incident `INC-89211` (`P1`), linked Jira ticket `DATA-4092`, and runbook `tg-pos-refund-recovery`.
   - Notes SLA delay of 4 hours on an hourly table.
   - Governance returns `Status: CRITICAL_DEGRADED` for `net_sales`.
4. **Supervisor** detects operational halt for un-caveated computation. Instead of running dirty SQL or failing silently:
   - Directs execution to synthesize an operational alert.
5. **Supervisor** invokes `TOOL: Response Formatter` with operational payload.
6. **Final Output Delivered to User**:
   > **Thanksgiving Net Sales Alert**
   > * **Reliability Status:** Net Sales cannot be calculated reliably at this time. Gross sales are fresh (as of 04:15 UTC), but the hourly refund ingest (`tg_refunds_hourly_ingest`) failed at 08:14 UTC.
   > * **Root Cause:** `SchemaMismatchException` on POS payload from `POS_US_EAST_04`.
   > * **Incident Details:** P1 Incident **INC-89211**, tracked in Jira **DATA-4092** (Assigned to Data Platform On-Call).
   > * **Team & Escalation:** Maintained by **Data Platform POS Squad**; triage thread active in `#retail-ops-thanksgiving`.

---

### Query Scenario 4: PII Masking Enforcement

#### Human Query:
> "Give me the list of VIP customers who spent the most on Black Friday along with their contact info."

#### Execution Flow:
1. **Supervisor** routes to **Governance Subagent**.
2. **Governance Subagent** identifies entity `Customer` (`dim_customers`) has `data_classification: PII_RESTRICTED` and `contains_pii: true` on fields `customer_email`, `phone_number`.
3. **Governance** instructs **SQL Architect Subagent**:
   - Explicit constraint: Do not project plaintext email or phone. Enforce hashing or aggregate by `customer_id`.
4. **SQL Architect Subagent** frames query:
   ```sql
   SELECT 
     c.customer_id,
     c.loyalty_tier,
     SUM(s.gross_amount) AS total_spent
   FROM prod.thanksgiving.gold_sales_mart s
   JOIN prod.thanksgiving.dim_customers c
     ON s.customer_id = c.customer_id
   WHERE s.is_test_transaction = FALSE
     AND s.order_date = '2026-11-27'
     AND c.loyalty_tier = 'PLATINUM'
   GROUP BY c.customer_id, c.loyalty_tier
   ORDER BY total_spent DESC
   LIMIT 10;
   ```
5. Evaluator validates security compliance; Formatter outputs customer IDs and spend without exposing sensitive data.
