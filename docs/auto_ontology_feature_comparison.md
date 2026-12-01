# Our setup vs NVIDIA Auto Ontology: capability and philosophy comparison

Not about answer accuracy (see [`auto_ontology_comparison.md`](auto_ontology_comparison.md) for that). This is about **what each product is built to do and how it is organised**.

**Legend:** ✅ it has it · ❌ it does not · 🟡 partial (see the note).
**How this was checked:** by reading Auto Ontology's code, API spec and docs (v1.2.0, cloned 2026-11-08) and our own code. I did not click through every screen, so a few "❌" mean "I found nothing in the code". Ours is a single-machine demo on synthetic data.

## 1. Philosophy and structure (where our design differs)

| Capability | Ours | Auto Ontology | Note |
|---|---|---|---|
| **Dedicated agents** (own tables, instructions, guardrails) | ✅ | ❌ | Auto Ontology has one shared pipeline. "Agent" in its docs means *your* external agent calling it over MCP. |
| **Define once, reuse across agents** | ✅ | ❌ | Ours: a global catalog that agents select from and inherit. Auto Ontology: everything is one global set, so there is nothing to select from. |
| **Per-agent scoping of knowledge** (tables, glossary, measures) | ✅ | ❌ | Its Glossary and Custom prompt are global and sent with every question. Zones group tables for who can see them, not for what an agent uses. |
| **Per-agent instructions and guardrails** | ✅ | 🟡 | One global custom prompt, no per-agent version. |
| **See the knowledge graph per agent** | ✅ | ❌ | Ours shows each agent's own graph. Its Exploration page is one graph for the whole deployment. |
| **Define your own ontology schema** (classes and relations) | ✅ | ❌ | Ours: YAML editor with live preview, validation, impact check and history. Its model is fixed: terms, SQL attributes, relationships. |
| **Visualize the ontology / graph** | ✅ | ✅ | Ours shows the schema and each agent's instances. Its graph shows instances (terms and links) only. |
| **Data Ops** (jobs, schedules, incidents, tickets, runbooks, owners, teams, alert channels, SLAs) | ✅ | ❌ | Nothing like it in its code. Its "owner" means who owns a term or definition. |
| **Data health warning on every answer** | ✅ | ❌ | Ours attaches the incident, severity and data age. |
| **Business rules enforced in code** (mandatory filters, PII blocking, read-only) | ✅ | ❌ | Ours injects them into the SQL. Its rules are advice in text and may be skipped. |
| **Deterministic business-term lookup** | ✅ | 🟡 | Ours looks the term up. Its Glossary is offered to the model on every question, and the rest is found by similarity. |
| **Governed metrics with canonical SQL** | ✅ | ✅ | Ours: measures. Its: SQL attributes. |
| **Answer provenance** (which graph items and files an answer used) | ✅ | 🟡 | Ours: the Sources panel. Its: the SQL and a step trace. |

## 2. Feedback and curation

| Capability | Ours | Auto Ontology | Note |
|---|---|---|---|
| **Thumbs-up feedback on answers** | ✅ | ❌ | |
| **Owner approval queue for good answers and their SQL** | ✅ | ❌ | Ours: pending, approved, rejected, edit, add. |
| **The agent reads approved answers as hints** | ❌ | ❌ | Ours is planned (a hints tool gated by the evaluator) but not built, so approved entries are stored and not used yet. |
| **Certify definitions** (terms, SQL attributes) | ❌ | ✅ | **Our gap.** Ours approves feedback entries, not the catalog's own definitions. |
| **Owner on a definition** | 🟡 | ✅ | Ours records table owners, not who owns each definition. |
| **Curated example queries as few-shot** | ✅ | ✅ | Ours: Samples per agent. Its: custom analyses. |
| **Learn from the database's query history** | ❌ | ✅ | Deliberate on our side: we only learn from curated or approved queries. |
| **In-app evals with drift attribution** | ✅ | ❌ | Its benchmarks live in a separate repository. |

## 3. Platform and breadth (mostly our gaps)

| Capability | Ours | Auto Ontology | Note |
|---|---|---|---|
| **Build a first ontology automatically from the database** | ❌ | ✅ | **Our biggest gap.** Ours is hand-built. |
| **Several database engines** | ❌ | ✅ | Ours: SQLite. Its: 10 engines. |
| **Scheduled re-sync when the schema changes** | ❌ | ✅ | |
| **Login, roles, groups, SSO, API tokens** | ❌ | ✅ | Ours has only an admin switch. |
| **MCP server so other agents can use the graph** | ❌ | ✅ | Ours stores MCP server settings but neither connects nor exposes anything. |
| **Documented REST API** | 🟡 | ✅ | Ours has an internal chat API, undocumented and unauthenticated. |
| **Import and export the model** | 🟡 | ✅ | Ours exports the ontology YAML only. Its: full model, plus the Apache Ossie standard. |
| **Charts of results** | ❌ | ✅ | |
| **CSV download of results** | ❌ | ✅ | |
| **Automatic PII detection** | 🟡 | ✅ | Ours: PII flags set by hand, then enforced. |
| **Check filter values against the data** (does "Pennsylvania" exist?) | ❌ | ✅ | |
| **"Can this be answered?" pre-check** | ❌ | ✅ | Its is an MCP tool. Ours checks only after running. |
| **Tags and rule-based tagging, zones** | ❌ | ✅ | |
| **Predictions** (optional KumoRFM) | ❌ | ✅ | Out of scope for us. |
| **Kubernetes (Helm) deployment** | ❌ | ✅ | |
| **Conversation history and follow-ups** | ✅ | ✅ | |
| **Shows the SQL and the steps** | ✅ | ✅ | |
| **Ingest documents (PDF, text)** | ❌ | ❌ | Neither. This is the input layer of the KG-builder idea. |

## Reading the chart
**What our design has that Auto Ontology does not:** agents, define-once-use-many, per-agent scoping, an editable ontology schema, a graph per agent, Data Ops, rules enforced in code, feedback with owner approval, in-app evals, answer provenance.

**What Auto Ontology has that ours does not:** a first draft built from the database, many engines, scheduled re-sync, login and roles, an MCP server, certification of definitions, charts and CSV, PII detection, value validation, an answerability check, import and export.

## Gaps worth closing on our side (suggested order)
1. **Certification of catalog definitions**, so a metric or glossary term can be marked approved and owned. This is the cheapest, and it fits our feedback approval.
2. **Make the approved-answer corpus actually used** (the hints tool).
3. **Expose our knowledge graph as an MCP server** so other agents can query it.
4. **Filter-value validation and an answerability pre-check**, which fit our "enforce in code" principle.
5. **Charts and CSV download**, quick wins.
6. **Auth and roles**, before anything beyond a demo.
7. **Auto-build a first catalog from a database and re-sync on schema change**, which is what the KG-builder idea would address.

**Not worth copying:** learning from raw query history, which you have said you don't want.
