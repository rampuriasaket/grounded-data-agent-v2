# To do

Goal: publish this project as open source. Nothing here is ordered by right or wrong; items are grouped, the first group is what an OSS release needs.

## Publish as OSS
- [ ] Choose a license (MIT or Apache-2.0) and add LICENSE
- [ ] Check that no secrets, keys, personal paths or real data are in the repo or its history (`.env`, `data/`, `agents.db`, backups); add `.env.example` and a `.gitignore`
- [ ] Confirm all bundled data is synthetic and say so in the README
- [ ] Rewrite the README for newcomers: what it is, a screenshot, a 5-minute quick start, requirements (Python version, `ANTHROPIC_API_KEY`)
- [ ] Refresh stale docs (the README and the docs written before the context graph lifecycle) and link them from the README
- [ ] CONTRIBUTING.md, CODE_OF_CONDUCT.md and a short SECURITY.md (how to report a problem)
- [ ] Add CI that runs the test suite on every push
- [ ] Decide the project name, repo name and one-line description
- [ ] Review the install path on a clean machine (fresh clone, `scripts/run.sh`)
- [ ] Do a security pass: the SQL guard, admin mode, connection passwords stored encrypted, no PII in logs
- [ ] Add the talk deck and the maturity study (method, scorer, disclosed corrections) under `docs/` or `experiments/`
- [ ] Tag a first release (v0.1.0) and write release notes

## Ontology for Data Agent (design in the ontology page, version 1 draft)
- [ ] Sign off the entity and relationship list (14 entities, 29 relationship types)
- [x] Define the schema in code with permanent IDs (entities, attributes, relationships) and a snapshot test that fails a PR if an ID is removed or changed
- [x] Store IDs in the saved graph and look up labels when shown (catalog field to attribute ID mapping: not yet, attribute keys are the IDs' last part)
- [x] Cardinality and required-attribute checks as build-time flags (rules by kind: only partly, kind is free text)
- [x] Export any agent graph and the ontology graph to an openCypher-compatible `.cypher` file (download button and API done; command line not yet; not yet loaded into a real database)
- [ ] Verify the standard-vocabulary mappings (DCAT, PROV-O, OpenLineage, DQV, ORG, SKOS)
- [x] Ontology page is read-only, with the same filter and graph view as the Context Graph page; labels are edited on the Admin page
- [x] Clean break: the new schema replaces v5, with no migration path.
- [ ] Expansion rules, written down: a rename changes only a label; adding an entity, attribute or relationship is additive and leaves existing graphs valid; changing what an ID means needs a new ID
- [ ] Document how to expand the Ontology for Data Agent (when the schema is in code)

- [x] Catalog screens for Domains, Knowledge and Incidents, and table grain, built-from, domains and defining SQL (table kind is free text). They reach every agent graph; the Data Ops tool returns incidents and knowledge.
- [ ] Column lineage, metric views and derived metrics: schema only, no catalog fields yet
- [ ] Teams, people and channels as real catalog entities (today derived from the Data Ops text)
- [ ] Rules by kind: view needs defining SQL, join cardinality vs grain, health inheritance, incident rules
- [ ] Command-line export of the openCypher files, and load the export into a real openCypher database to prove it

## Setup and agent lifecycle (next)
- [x] (SQLite tested; Postgres queries written but not run against a real database) Registering a table copies everything the database knows: table and column comments, types, nullability, primary key, view definition (as defining SQL), unique keys (grain suggestion), foreign keys (suggested joins with cardinality), row estimate, table or view kind. Only fills empty fields; never overwrites what a person wrote.

## AI-assisted setup (plan in docs/setup_agent_plan.md)
- [x] Plan-only build (docs/setup_agent_plan.md): the Setup page, table analysts, joins, measures and definitions planners, probes with limits and the personal-data gate, back-and-forth edits, saved drafts. Tested on SQLite and the demo database; Postgres untested.
- [ ] Setup agent: apply the approved plan to the catalog and create the agent (disabled on purpose), then the verify loop, revert a run, and Postgres testing
- [ ] Security, APIs, Docker (listed by the user as the next area)

## Product
- [ ] Try the feedback loop in the live app: approve, check the graph, ask a similar question, disable, delete
- [ ] Read the Data Ops health tools, governance and provenance through the graph (today they read config)
- [ ] Remove the ontology-vs-builder coupling: look relations up by role, so core relations can be renamed (see `docs/tech_debt.md`)
- [ ] Test the Postgres connection and sample data against a real database
- [ ] Run a connection test on startup or first use, so the badge is not "not tested"
- [ ] Rebuild-all-agents on catalog or ontology change (tech debt)
- [ ] Rename "Move to pending" on the Feedbacks page to say "Disable"

## Study
- [ ] Widen the maturity study beyond one question and three runs per level
- [ ] Refresh the gap-view page with the newest numbers

## Talk deck
- [ ] Clearer "Explorer" label for E1 to E3 on slide 9
- [ ] Make the title slide title match the contact card ("Principal Data & AI Engineer")
