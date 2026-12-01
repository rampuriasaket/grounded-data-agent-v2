"""Ontology (schema) + Knowledge Graph (instances), held in memory as NetworkX MultiDiGraphs.

The Knowledge Graph is *compiled from the agent's stored configuration every time it is needed* (plus the Data Ops
platform feed), so settings changes are reflected immediately. It holds metadata only: table rows stay
in SQLite and are fetched with SQL.
"""
import hashlib
import json
import re

import networkx as nx

from app import ontology as onto_mod
from app.ontology import CLS as C, REL as R

ALL_LAYERS = {"cols": True, "filters": True, "sem": True, "ops": True}


def _norm(s) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s).lower()).strip()


def _singular(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


class KnowledgeGraph:
    def __init__(self, cfg: dict, layers: dict | None = None, onto: dict | None = None):
        self.cfg = cfg
        self.onto = onto or onto_mod.load()
        self.layers = {**ALL_LAYERS, **(layers or {})}
        self.G = nx.MultiDiGraph()
        self.warnings: list[str] = []
        self.violations: list[str] = []
        self._ct = {t["name"]: t for t in cfg["tables"] if t.get("enabled")}      # the builder's input; after the build, everything is read from the graph
        self._build()
        self._validate()

    # ───────── build ─────────
    def _n(self, node_id, cls, label, sub="", /, **props):
        if node_id not in self.G:
            self.G.add_node(node_id, cls=cls, label=label, sub=sub, props=props)
        return node_id

    def _e(self, f, t, rule, label=None, **attrs):
        if f in self.G and t in self.G:
            self.G.add_edge(f, t, rel=rule, label=label or "", **attrs)

    def _col(self, t, c):
        id = f"c:{t['name']}.{c['name']}"
        if id not in self.G:
            self._n(id, C.COLUMN, c["name"], f"{t['name']} · {c['type']}", table=t["name"], type=c["type"], description=c.get("desc", ""),
                    synonyms=c.get("synonyms", []), valueSynonyms=c.get("valueSyn", {}))
            self._e(f"t:{t['name']}", id, R.HAS_COLUMN)
        return id

    def _build(self):
        a, L = self.cfg, self.layers
        for t in self._ct.values():
            self._n(f"t:{t['name']}", C.TABLE, t["name"], (t["entity"] + " · " if t.get("entity") else "") + t["kind"], fqn=t["fqn"], kind=t["kind"], entity=t.get("entity", ""),
                    rows=t.get("rows", ""), primaryKey=t.get("pk", ""), description=t.get("desc", ""), definingSql=t.get("defining_sql", ""))
        for pos, j in enumerate(a["joins"]):
            if f"t:{j['from']}" in self.G and f"t:{j['to']}" in self.G:
                self._e(f"t:{j['from']}", f"t:{j['to']}", R.JOINS_TO, j["predicate"], clause=j["clause"], type=j["type"], card=j["card"], notes=j.get("notes", ""), name=j["name"], pos=pos)
            elif any(n not in {t["name"] for t in a["tables"]} for n in (j["from"], j["to"])):
                self.warnings.append(f"Join “{j['name']}” references a table that does not exist for this agent.")
        if L["cols"]:
            for t in self._ct.values():
                for c in t["columns"]:
                    self._col(t, c)
        if L["cols"]:
            for t in self._ct.values():                                  # the columns that make a row unique, in order
                for pos, cn in enumerate(t.get("grain") or []):
                    col = next((c for c in t["columns"] if c["name"] == cn), None)
                    if col:
                        self._e(f"t:{t['name']}", self._col(t, col), R.GRAIN_COLUMN, position=pos)
        for t in self._ct.values():                                      # table lineage: this table is made from those tables
            for up in t.get("built_from") or []:
                self._e(f"t:{t['name']}", f"t:{up}", R.BUILT_FROM)
        if L["filters"]:
            for t in self._ct.values():
                for f in t["filters"]:
                    id = self._n(f"f:{t['name']}.{f['name']}", C.FILTER, f["name"], f["type"], table=t["name"], type=f["type"], sql=f["sql"], aliases=f.get("aliases", []), whenToApply=f.get("description", ""))
                    self._e(f"t:{t['name']}", id, R.HAS_FILTER, f["type"])
        if L["sem"]:
            for m in a["metrics"]["measures"]:
                self._n(f"m:{m['name']}", C.METRIC, m["name"], "measure", formula=m["formula"], synonyms=m.get("synonyms", []), description=m.get("desc", ""), requiredTables=m.get("tables", []), sql=m.get("sql", ""))
                for tn in m.get("tables", []):
                    self._e(f"m:{m['name']}", f"t:{tn}", R.DEPENDS_ON)
            for k, sm in enumerate(a.get("samples", [])):
                if not sm.get("question"):
                    continue
                sid = self._n(f"sq:{k}", C.SAMPLE_QUERY, sm["question"][:42], "sample query", question=sm["question"], sql=sm.get("sql", ""),
                            source=sm.get("source", "catalog"), purpose=sm.get("purpose", ""), **({"entry": sm["entry"]} if sm.get("entry") else {}))
                for tn in self._ct:
                    if re.search(rf"\b{re.escape(tn)}\b", sm.get("sql", "")):
                        self._e(sid, f"t:{tn}", R.USES_TABLE)
            for dm in a.get("domains", []):
                self._n(f"dom:{dm['id']}", C.DOMAIN, dm["name"], "domain", description=dm.get("description", ""))
            for t in self._ct.values():
                for did in t.get("domains") or []:
                    self._e(f"t:{t['name']}", f"dom:{did}", R.IN_DOMAIN)
            for g in a["glossary"]:
                self._n(f"g:{g['term']}", C.GLOSSARY_TERM, g["term"], "glossary", definition=g["def"], synonyms=g.get("synonyms", []))
                tied = [tn for tn in g.get("tables", []) if tn in self._ct]
                for tn in tied:
                    self._e(f"g:{g['term']}", f"t:{tn}", R.RELATES_TO_TABLE)
                if not tied:
                    self.warnings.append(f"Glossary term “{g['term']}” is not tied to any selected table.")
                for t in self._ct.values():
                    for c in t["columns"]:
                        if re.search(rf"\b{re.escape(c['name'])}\b", g["def"]):
                            self._e(f"g:{g['term']}", self._col(t, c), R.REFERS_TO)
        if L["ops"]:
            def dops(key, label, d):
                return self._n(key, C.DATA_OPS, label, d["health"], health=d["health"], healthNote=d.get("note", ""), opsInstructions=d.get("instructions", ""))
            seen_jobs = set()
            for t in self._ct.values():
                o = a["ops"]["tables"].get(t["name"])
                if not o:
                    continue
                d = dops(f"d:{t['name']}", f"Data Ops · {t['name']}", {**o, "health": o.get("own_health", o["health"])})
                self._e(f"t:{t['name']}", d, R.HAS_DATAOPS)
                self._people(d, o)
                for j in o.get("jobs", []):
                    jid = f"j:{j['id']}"
                    if jid not in seen_jobs:
                        seen_jobs.add(jid)
                        self._n(jid, C.JOB, j["name"], j.get("engine") or "Job", schedule=j.get("cron", ""), timezone=j.get("tz", ""), engine=j.get("engine", ""))
                        jd = dops(f"dj:{j['id']}", f"Data Ops · {j['name']}", j)
                        self._e(jid, jd, R.HAS_DATAOPS)
                        self._people(jd, j)
                    self._e(jid, f"t:{t['name']}", R.WRITES)
                    self._e(d, jid, R.HAS_JOB)
            self._extras_of_ops()

    def _extras_of_ops(self):
        """Knowledge items and incidents from the catalog, hung on the DataOps node of each table or job they are about."""
        a = self.cfg
        for k in a.get("knowledge", []):
            kid = self._n(f"k:{k['id']}", C.KNOWLEDGE_ITEM, k.get("title", ""), k.get("kind", "document"), kind=k.get("kind", "document"), store=k.get("store", ""),
                          url=k.get("url", ""), description=k.get("description", ""), updatedAt=k.get("updated_at", ""))
            for tn in k.get("tables") or []:
                self._e(f"d:{tn}", kid, R.HAS_KNOWLEDGE)
            for jid in k.get("jobs") or []:
                self._e(f"dj:{jid}", kid, R.HAS_KNOWLEDGE)
            for mn in k.get("metrics") or []:
                self._e(f"m:{mn}", kid, R.DOCUMENTED_BY)
        for i in a.get("incidents", []):
            iid = self._n(f"i:{i['id']}", C.INCIDENT, i.get("title", ""), i.get("severity", ""), severity=i.get("severity", ""), status=i.get("status", ""),
                          startedAt=i.get("started_at", ""), resolvedAt=i.get("resolved_at", ""), summary=i.get("summary", ""), impact=i.get("impact", ""), externalId=i.get("external_id", ""))
            for tn in i.get("tables") or []:
                self._e(f"d:{tn}", iid, R.HAS_INCIDENT)
            for jid in i.get("jobs") or []:
                self._e(f"dj:{jid}", iid, R.HAS_INCIDENT)
            team = (i.get("team") or "").strip()
            if team:
                self._e(iid, self._n("o:" + _norm(team).replace(" ", "_"), C.ORG_UNIT, team, "team", unitType="team"), R.OWNED_BY)

    def _people(self, dnode, rec):
        """The owning team, the person to ask and the ways to reach them, from a Data Ops record, as nodes of their own."""
        team = (rec.get("team") or "").strip()
        if team:
            oid = self._n("o:" + _norm(team).replace(" ", "_"), C.ORG_UNIT, team, "team", unitType="team")
            self._e(dnode, oid, R.OWNED_BY)
        m = re.match(r"^\s*(.*?)\s*(?:\((.*)\))?\s*$", rec.get("owner") or "")
        if m and m.group(1):
            pid = self._n("p:" + _norm(m.group(1)).replace(" ", "_"), C.PERSON, m.group(1), m.group(2) or "person", title=m.group(2) or "")
            self._e(dnode, pid, R.STEWARDED_BY)
        for ch in rec.get("channels") or []:
            kind = "chat" if ch.startswith("#") else ("email" if "@" in ch else "other")
            cid = self._n("m:" + ch, C.COMMUNICATION, ch, kind, kind=kind, address=ch, purpose="support")
            self._e(dnode, cid, R.CONTACT_VIA)

    def _validate(self):
        """Check the built graph against the ontology. Everything found is recorded and nothing is ever blocked."""
        onto = self.onto
        rules, groups, cn, rn = onto_mod.rules(onto), onto_mod.group_of(onto), onto_mod.class_names(onto), onto_mod.relation_names(onto)
        attrs = {c["id"]: c["attributes"] for c in onto["classes"]}
        found = []
        G = self.G
        for nid, d in G.nodes(data=True):
            if d["cls"] not in groups:
                found.append(f"{nid}: its class {d['cls']} is not in the ontology.")
                continue
            for a in attrs[d["cls"]]:
                if a["card"] in ("1", "1..*") and d["props"].get(a["key"]) in (None, "", []):
                    found.append(f"{cn[d['cls']]} {d['label']}: the required attribute {a['name']} is empty.")
        for f, t, d in G.edges(data=True):
            r = rules.get(d["rel"])
            fc, tc = G.nodes[f]["cls"], G.nodes[t]["cls"]
            if not r:
                found.append(f"Relationship {d['rel']} is not in the ontology.")
            elif not any(p["from"] == fc and p["to"] == tc for p in r["pairs"]):
                found.append(f"{G.nodes[f]['label']} —{r['name']}→ {G.nodes[t]['label']}: the ontology does not allow {cn.get(fc, fc)} to {cn.get(tc, tc)} here.")
        def bounds(card):
            return (1 if card[0] == "1" else 0), (1 if card in ("1", "0..1") else None)

        def check(r, cls_id, counts, card, others, direction):
            lo, hi = bounds(card)
            for nid, d in G.nodes(data=True):
                if d["cls"] == cls_id:
                    n = counts.get(nid, 0)
                    if n < lo or (hi is not None and n > hi):
                        what = " or ".join(cn[o] for o in others)
                        found.append(f"{cn[cls_id]} {d['label']} has {n} {r['name']} {what} {'going out' if direction == 'out' else 'coming in'}; the ontology expects {card}.")

        for r in onto["relations"]:
            edges = [(f, t) for f, t, d in G.edges(data=True) if d["rel"] == r["id"]]
            for p in r["pairs"]:                                   # how many of each target a source has: one check per pair
                out = {}
                for f, t in edges:
                    if G.nodes[f]["cls"] == p["from"] and G.nodes[t]["cls"] == p["to"]:
                        out[f] = out.get(f, 0) + 1
                check(r, p["from"], out, p["out"], [p["to"]], "out")
            for dst in dict.fromkeys(p["to"] for p in r["pairs"]):  # how many sources a target has: counted over every source class the relationship allows
                pairs = [p for p in r["pairs"] if p["to"] == dst]
                srcs = {p["from"] for p in pairs}
                inn = {}
                for f, t in edges:
                    if G.nodes[t]["cls"] == dst and G.nodes[f]["cls"] in srcs:
                        inn[t] = inn.get(t, 0) + 1
                los, his = zip(*(bounds(p["in"]) for p in pairs))
                card = "1" if (min(los), max(his, key=lambda h: 99 if h is None else h)) == (1, 1) else ("0..1" if (min(los), max(his, key=lambda h: 99 if h is None else h)) == (0, 1) else
                        ("1..*" if min(los) == 1 else "0..*"))
                check(r, dst, inn, card, sorted(srcs), "in")
        self.violations.extend(found[:200] + ([f"… and {len(found) - 200} more."] if len(found) > 200 else []))

    # ───────── what the agent reads: derived from the graph, never from the configuration ─────────
    @property
    def tables(self) -> dict:
        return self.__dict__.setdefault("_tables", derive_tables(self.G))

    @property
    def joins(self) -> list:
        return self.__dict__.setdefault("_joins", derive_joins(self.G))

    @property
    def metrics(self) -> list:
        return self.__dict__.setdefault("_metrics", derive_metrics(self.G))

    @property
    def samples(self) -> list:
        return self.__dict__.setdefault("_samples", derive_samples(self.G))

    # ───────── persistence (the saved context graph is the full graph plus the compiled configuration its query methods read) ─────────
    def to_bundle(self) -> dict:
        return {"nodes": [[n, d] for n, d in self.G.nodes(data=True)], "edges": [[f, t, d] for f, t, d in self.G.edges(data=True)],
                "cfg": self.cfg, "warnings": self.warnings, "violations": self.violations}

    @classmethod
    def from_bundle(cls, b: dict, onto: dict | None = None) -> "KnowledgeGraph":
        """A graph loaded from its saved form, with no rebuild. Nothing is validated again here: the violations are the ones found when it was built."""
        kg = cls.__new__(cls)
        kg.cfg, kg.onto, kg.layers = b["cfg"], onto or onto_mod.load(), dict(ALL_LAYERS)
        kg.G = nx.MultiDiGraph()
        kg.G.add_nodes_from((n, d) for n, d in b["nodes"])
        kg.G.add_edges_from((f, t, d) for f, t, d in b["edges"])
        kg.warnings, kg.violations = list(b.get("warnings", [])), list(b.get("violations", []))
        return kg

    # ───────── export for the UI ─────────
    def to_json(self) -> dict:
        groups, cn, rn = onto_mod.group_of(self.onto), onto_mod.class_names(self.onto), onto_mod.relation_names(self.onto)
        nodes = [{"id": n, **{k: v for k, v in d.items()}, "group": groups.get(d["cls"], "data"), "class_name": cn.get(d["cls"], d["cls"])} for n, d in self.G.nodes(data=True)]
        edges = [{"f": f, "t": t, "rel": d["rel"], "rel_name": rn.get(d["rel"], d["rel"]), "label": d["label"],
                  "props": {k: v for k, v in d.items() if k not in ("rel", "label")}} for f, t, d in self.G.edges(data=True)]
        return {"nodes": nodes, "edges": edges, "warnings": self.warnings, "violations": self.violations}

    # ───────── queries used by agent tools ─────────
    def _terms(self, d: dict) -> list[tuple[str, str]]:
        """(field, text) pairs searchable on a node"""
        p = d["props"]
        out = [("name", d["label"])]
        for k in ("synonyms", "aliases"):
            for s in p.get(k, []) or []:
                out.append(("synonym", s))
        for v, syns in (p.get("valueSynonyms") or {}).items():
            out.append(("value", v))
            for s in syns:
                out.append(("value synonym", f"{s}|{v}"))
        for k in ("description", "definition", "formula", "sql", "entity", "source", "question"):
            if p.get(k):
                out.append((k, str(p[k])))
        return out

    def search(self, query: str, limit: int = 12) -> list[dict]:
        words = [_singular(w) for w in _norm(query).split() if len(w) > 2 and w not in {"the", "and", "for", "what", "which", "have", "does", "our", "any", "all", "how", "are", "tables", "table", "data"}]
        if not words:
            return []
        hits = []
        for nid, d in self.G.nodes(data=True):
            if d["cls"] == C.DATA_OPS:
                continue
            score, why = 0, []
            for field, text in self._terms(d):
                raw = text.split("|")[0]
                tl = _norm(raw)
                for w in words:
                    if w == tl or w == _singular(tl):
                        score += 6 if field in ("name", "synonym", "value synonym", "value") else 2
                        why.append(f"{field}: {raw}")
                    elif re.search(rf"\b{re.escape(w)}", tl):
                        score += 3 if field in ("name", "synonym") else (4 if (d["cls"] == C.TABLE and field == "description") else 1)
                        why.append(f"{field}: {raw[:60]}")
            if score:
                hits.append({"id": nid, "class": d["cls"], "label": d["label"], "sub": d["sub"], "score": score, "matched": sorted(set(why))[:3]})
        hits.sort(key=lambda h: -h["score"])
        return hits[:limit]

    def resolve_term(self, term: str) -> list[dict]:
        """Map a business word to concrete schema: columns, value filters, predicates, metrics, glossary, tables."""
        q = _norm(term)
        qs = _singular(q)
        out = []

        def hit(text):
            t = _norm(text)
            if t == q or _singular(t) == qs:
                return "exact"
            if len(q) >= 4 and (re.search(rf"\b{re.escape(qs)}\b", _singular(t)) or (len(t) >= 4 and re.search(rf"\b{re.escape(_singular(t))}\b", qs))):
                return "partial"
            return None

        for nid, d in self.G.nodes(data=True):
            p, cls = d["props"], d["cls"]
            if cls == C.COLUMN:
                m = hit(d["label"]) or next((hit(s) for s in p.get("synonyms", []) if hit(s)), None)
                if m:
                    out.append({"id": nid, "kind": "column", "match": m, "target": f"{p['table']}.{d['label']}", "description": p.get("description", "")})
                for val, syns in (p.get("valueSynonyms") or {}).items():
                    m = hit(val) or next((hit(s) for s in syns if hit(s)), None)
                    if m:
                        out.append({"id": nid, "kind": "value", "match": m, "target": f"{p['table']}.{d['label']} = '{val}'", "sql": f"{p['table']}.{d['label']} = '{val}'", "description": f"Value '{val}' of {p['table']}.{d['label']}"})
            elif cls == C.FILTER:
                m = hit(d["label"]) or next((hit(s) for s in p.get("aliases", []) if hit(s)), None)
                if m and p["type"] == "semantic":
                    out.append({"id": nid, "kind": "predicate", "match": m, "target": f"{p['table']}.{d['label']}", "sql": p["sql"], "table": p["table"]})
            elif cls == C.METRIC:
                m = hit(d["label"]) or next((hit(s) for s in p.get("synonyms", []) if hit(s)), None)
                if m:
                    out.append({"id": nid, "kind": "metric", "match": m, "target": d["label"], "formula": p["formula"], "tables": p.get("requiredTables", []), "description": p.get("description", "")})
            elif cls == C.GLOSSARY_TERM:
                m = hit(d["label"]) or next((hit(s) for s in p.get("synonyms", []) if hit(s)), None)
                if m:
                    out.append({"id": nid, "kind": "glossary", "match": m, "target": d["label"], "definition": p.get("definition", "")})
            elif cls == C.TABLE:
                m = hit(d["label"]) or (p.get("entity") and hit(p["entity"]))
                if m:
                    out.append({"id": nid, "kind": "table", "match": m, "target": d["label"], "entity": p.get("entity", ""), "description": p.get("description", "")})
        out.sort(key=lambda r: (r["match"] != "exact", {"metric": 0, "glossary": 1, "predicate": 2, "value": 3, "column": 4, "table": 5}.get(r["kind"], 9)))
        return out[:10]

    def table_schema(self, name: str) -> dict | None:
        t = self.tables.get(name)
        if not t:
            return None
        return {
            "table": t["name"], "kind": t["kind"], "entity": t.get("entity", ""), "primary_key": t.get("pk", ""), "description": t.get("desc", ""),
            **({"grain": t["grain"]} if t.get("grain") else {}), **({"built_from": t["built_from"]} if t.get("built_from") else {}),
            **({"domains": t["domains"]} if t.get("domains") else {}), **({"defining_sql": t["defining_sql"]} if t.get("defining_sql") else {}),
            "columns": [{"name": c["name"], "type": c["type"], "description": c.get("desc", ""),
                         **({"synonyms": c["synonyms"]} if c.get("synonyms") else {}), **({"values": {k: v for k, v in c["valueSyn"].items()}} if c.get("valueSyn") else {})} for c in t["columns"]],
            "mandatory_filters_auto_injected": [{"name": f["name"], "sql": f["sql"]} for f in t["filters"] if f["type"] == "mandatory"],
            "semantic_predicates": [{"name": f["name"], "sql": f["sql"], "aliases": f.get("aliases", [])} for f in t["filters"] if f["type"] == "semantic"],
            "joins": [{"to": j["to"] if j["from"] == name else j["from"], "predicate": j["predicate"], "clause": j["clause"], "type": j["type"], "cardinality": j["card"]} for j in self.joins if name in (j["from"], j["to"])],
        }

    def metric(self, name: str) -> dict | None:
        q = _norm(name)
        for m in self.metrics:
            if _norm(m["name"]) == q or q in [_norm(s) for s in m.get("synonyms", [])]:
                paths = []
                tabs = [t for t in m.get("tables", []) if t in self.tables]
                for i in range(len(tabs)):
                    for k in range(i + 1, len(tabs)):
                        paths.append(self.join_path(tabs[i], tabs[k]))
                return {"metric": m["name"], "formula": m["formula"], "description": m.get("desc", ""), "required_tables": m.get("tables", []), "canonical_sql_example": m.get("sql", ""), "join_paths": paths,
                        "note": "Mandatory filters are injected automatically by the platform. Respect the grain of each table."}
        return None

    def join_path(self, a: str, b: str) -> dict:
        if a not in self.tables or b not in self.tables:
            return {"from": a, "to": b, "error": "unknown or disabled table"}
        U = nx.Graph()
        for f, t, d in self.G.edges(data=True):
            if d["rel"] == R.JOINS_TO:
                U.add_edge(f, t)
        try:
            path = nx.shortest_path(U, f"t:{a}", f"t:{b}")
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return {"from": a, "to": b, "path": None, "message": "No join path defined between these tables."}
        hops = []
        for x, y in zip(path, path[1:]):
            fwd = list((self.G.get_edge_data(x, y) or {}).values()) if self.G.has_edge(x, y) else []
            rev = list((self.G.get_edge_data(y, x) or {}).values()) if self.G.has_edge(y, x) else []
            d, forward = (fwd[0], True) if fwd else (rev[0], False)
            card = d["card"]
            fanout = card == "many-to-many" or (forward and card == "one-to-many") or (not forward and card == "many-to-one")
            hops.append({"from": self.G.nodes[x]["label"], "to": self.G.nodes[y]["label"], "predicate": d["label"], "clause": d["clause"], "join_type": d["type"], "cardinality": d["card"],
                         "fan_out_when_traversed_this_way": fanout, **({"notes": d["notes"]} if d.get("notes") else {})})
        warn = "At least one hop multiplies rows (fan-out). Aggregate the many-side to the join grain in a CTE before joining, or use COUNT(DISTINCT ...)." if any(h["fan_out_when_traversed_this_way"] for h in hops) else ""
        return {"from": a, "to": b, "hops": hops, **({"warning": warn} if warn else {})}

    def ops_context(self, table: str) -> dict:
        """What the graph knows about running a table: its incidents and knowledge items, and those of the jobs behind it (through DataOps)."""
        G, d = self.G, f"d:{table}"
        if d not in G:
            return {}
        hubs = [d]
        for _, j, x in G.out_edges(d, data=True):
            if x["rel"] == R.HAS_JOB:
                hubs += [t for _, t, y in G.out_edges(j, data=True) if y["rel"] == R.HAS_DATAOPS]
        inc, kn = {}, {}
        for h in hubs:
            for _, t, x in G.out_edges(h, data=True):
                p = G.nodes[t]["props"]
                if x["rel"] == R.HAS_INCIDENT:
                    inc[t] = {"title": G.nodes[t]["label"], "severity": p.get("severity", ""), "status": p.get("status", ""), "started": p.get("startedAt", ""),
                              **({"summary": p["summary"]} if p.get("summary") else {}), **({"impact": p["impact"]} if p.get("impact") else {}), **({"ticket": p["externalId"]} if p.get("externalId") else {})}
                elif x["rel"] == R.HAS_KNOWLEDGE:
                    kn[t] = {"title": G.nodes[t]["label"], "kind": p.get("kind", ""), "url": p.get("url", ""), **({"store": p["store"]} if p.get("store") else {})}
        incidents = sorted(inc.values(), key=lambda i: (i["status"] == "resolved", i["title"]))
        return {**({"incidents": incidents} if incidents else {}), **({"knowledge": sorted(kn.values(), key=lambda k: k["title"])} if kn else {})}

    def neighbors(self, ref: str, depth: int = 1) -> dict:
        nid = ref if ref in self.G else next((n for n, d in self.G.nodes(data=True) if _norm(d["label"]) == _norm(ref)), None)
        if not nid:
            hit = self.search(ref, 1)
            nid = hit[0]["id"] if hit else None
        if not nid:
            return {"error": f"No node matches '{ref}'."}
        seen, frontier, rels = {nid}, {nid}, []
        for _ in range(max(1, min(depth, 2))):
            nxt = set()
            for n in frontier:
                for _, t, d in self.G.out_edges(n, data=True):
                    rels.append(f"{self.G.nodes[n]['label']} —{d['label']}→ {self.G.nodes[t]['label']} ({self.G.nodes[t]['cls']})")
                    nxt.add(t)
                for f, _, d in self.G.in_edges(n, data=True):
                    rels.append(f"{self.G.nodes[f]['label']} —{d['label']}→ {self.G.nodes[n]['label']} ({self.G.nodes[f]['cls']})")
                    nxt.add(f)
            frontier = nxt - seen
            seen |= nxt
        d = self.G.nodes[nid]
        return {"node": {"id": nid, "class": d["cls"], "label": d["label"], "properties": d["props"]}, "relations": sorted(set(rels))[:60]}


def derive_tables(G) -> dict:
    """Each enabled table with its columns and filters, read from the graph's nodes (same shape and order as the configuration's tables)."""
    tables = {}
    for _, d in G.nodes(data=True):
        if d["cls"] == C.TABLE:
            p = d["props"]
            tables[d["label"]] = {"name": d["label"], "enabled": True, "fqn": p.get("fqn", ""), "kind": p.get("kind", ""), "entity": p.get("entity", ""), "pk": p.get("primaryKey", ""),
                                  "rows": p.get("rows", ""), "desc": p.get("description", ""), "columns": [], "filters": [],
                                  "grain": [], "built_from": [], "domains": [], "defining_sql": p.get("definingSql", "")}
    grain = {}
    for f, t, d in G.edges(data=True):
        if d["rel"] == R.GRAIN_COLUMN:
            grain.setdefault(G.nodes[f]["label"], []).append((d.get("position", 0), G.nodes[t]["label"]))
        elif d["rel"] == R.BUILT_FROM and G.nodes[f]["label"] in tables:
            tables[G.nodes[f]["label"]]["built_from"].append(G.nodes[t]["label"])
        elif d["rel"] == R.IN_DOMAIN and G.nodes[f]["label"] in tables:
            tables[G.nodes[f]["label"]]["domains"].append(G.nodes[t]["label"])
    for name, g in grain.items():
        if name in tables:
            tables[name]["grain"] = [c for _, c in sorted(g)]
    for _, d in G.nodes(data=True):
        p = d["props"]
        t = tables.get(p.get("table"))
        if t is None:
            continue
        if d["cls"] == C.COLUMN:
            t["columns"].append({"name": d["label"], "type": p.get("type", ""), "desc": p.get("description", ""), "synonyms": p.get("synonyms", []), "valueSyn": p.get("valueSynonyms", {})})
        elif d["cls"] == C.FILTER:
            t["filters"].append({"name": d["label"], "type": p.get("type", ""), "sql": p.get("sql", ""), "aliases": p.get("aliases", []), "description": p.get("whenToApply", "")})
    return tables


def derive_joins(G) -> list:
    """The approved joins, read from the joinsTo edges, in the order they were defined."""
    rows = [(d.get("pos", 0), {"name": d.get("name", ""), "from": G.nodes[f]["label"], "to": G.nodes[t]["label"], "predicate": d["label"], "clause": d.get("clause", ""),
                               "type": d.get("type", ""), "card": d.get("card", ""), "notes": d.get("notes", "")})
            for f, t, d in G.edges(data=True) if d["rel"] == R.JOINS_TO]
    return [r for _, r in sorted(rows, key=lambda x: x[0])]


def derive_metrics(G) -> list:
    return [{"name": d["label"], "formula": d["props"].get("formula", ""), "synonyms": d["props"].get("synonyms", []), "desc": d["props"].get("description", ""),
             "tables": d["props"].get("requiredTables", []), "sql": d["props"].get("sql", "")} for _, d in G.nodes(data=True) if d["cls"] == C.METRIC]


def derive_samples(G) -> list:
    return [{"question": d["props"].get("question", ""), "sql": d["props"].get("sql", "")} for _, d in G.nodes(data=True) if d["cls"] == C.SAMPLE_QUERY]


def build_ontology(onto: dict) -> dict:
    """The schema as a graph for the Ontology page: one node per entity, one edge per relationship pair. No instances, no catalog data."""
    nodes = [{"id": f"C:{c['id']}", "cls": c["id"], "label": c["name"], "sub": onto["groups"].get(c["group"], c["group"]), "group": c["group"],
              "class_name": c["name"], "props": {"kind": "entity", "id": c["id"], "description": c["description"], "standard": c.get("standard", ""), "attributes": c["attributes"]}}
             for c in onto["classes"]]
    edges = [{"f": f"C:{p['from']}", "t": f"C:{p['to']}", "rel": r["id"], "rel_name": r["name"], "label": "",
              "props": {"kind": "relationship", "id": r["id"], "description": r["description"], "out": p["out"], "in": p["in"], "symmetric": r["symmetric"], "attributes": r["attributes"]}}
             for r in onto["relations"] for p in r["pairs"]]
    return {"nodes": nodes, "edges": edges, "warnings": [], "violations": []}


def sample_queries(src, question: str, k: int = 3) -> list[dict]:
    """Few-shot examples: saved samples ranked by word overlap with the question."""
    stop = {"the", "and", "for", "what", "which", "was", "were", "our", "how", "much", "many", "during", "with", "that", "this", "are", "have", "has", "from", "all"}
    words = lambda t: {_singular(w) for w in _norm(t).split() if len(w) > 2 and w not in stop}  # noqa: E731
    qw = words(question)
    scored = []
    for sm in (src.get("samples", []) if isinstance(src, dict) else src):       # a configuration, or the list of samples read from the graph
        if not (sm.get("question") and sm.get("sql")):
            continue
        sw = words(sm["question"]) | {_singular(w) for w in re.findall(r"[a-z_]{4,}", sm["sql"].lower())}
        score = len(qw & sw) / (len(qw) or 1)
        if score > 0:
            scored.append((score, sm))
    scored.sort(key=lambda x: -x[0])
    return [{"question": sm["question"], "sql": sm["sql"], "similarity": round(sc, 2)} for sc, sm in scored[:k]]
