"""Ontology for Data Agent: the schema (entities, attributes, relationships) defined in code, with permanent IDs.

Structure changes by pull request. What people read (labels, descriptions) can be overridden by an admin and is stored by ID (labels.py). Every
graph is validated against this schema when it is built; a violation is flagged and never blocks the build.
"""
import hashlib
import json
from pathlib import Path

from app.ontology import labels
from app.ontology.core import CARDS, GROUPS, TYPES
from app.ontology.entities import ALL as _ENTITIES
from app.ontology.ids import CLS, REL
from app.ontology.relationships import ALL as _RELS

SCHEMA_VERSION = 1
LOCK = Path(__file__).with_name("ids.lock.json")
ENTITIES = {e.id: e for e in _ENTITIES}
RELATIONSHIPS = {r.id: r for r in _RELS}
__all__ = ["CLS", "REL", "GROUPS", "ENTITIES", "RELATIONSHIPS", "SCHEMA_VERSION", "load", "fingerprint", "group_of", "rules", "all_ids", "check_registry", "labels"]


def all_ids() -> dict:
    """Every ID in the schema with its kind and key."""
    out = {}
    for e in _ENTITIES:
        out[e.id] = {"kind": "entity", "key": e.short}
        for a in e.attrs:
            out[a.id] = {"kind": "attribute", "key": a.key}
    for r in _RELS:
        out[r.id] = {"kind": "relationship", "key": r.type}
        for a in r.attrs:
            out[a.id] = {"kind": "relationship attribute", "key": a.key}
    return out


def check_registry() -> list[str]:
    """Problems in the schema itself (empty when it is sound)."""
    errs, seen = [], set()
    for e in _ENTITIES:
        if e.group not in GROUPS:
            errs.append(f"{e.id}: unknown group {e.group}")
        for i in [e.id, *[a.id for a in e.attrs]]:
            if i in seen:
                errs.append(f"duplicate id {i}")
            seen.add(i)
        for a in e.attrs:
            if a.type not in TYPES or a.card not in CARDS or (a.type == "enum") != bool(a.values):
                errs.append(f"{a.id}: bad type, cardinality or values")
    for r in _RELS:
        for i in [r.id, *[a.id for a in r.attrs]]:
            if i in seen:
                errs.append(f"duplicate id {i}")
            seen.add(i)
        for p in r.pairs:
            if p.src not in ENTITIES or p.dst not in ENTITIES:
                errs.append(f"{r.id}: unknown entity in a pair")
            if p.out not in CARDS or p.inn not in CARDS:
                errs.append(f"{r.id}: bad cardinality")
        for a in r.attrs:
            if a.type not in TYPES or a.card not in CARDS or (a.type == "enum") != bool(a.values):
                errs.append(f"{a.id}: bad type, cardinality or values")
    return errs


def fingerprint() -> str:
    """A short version of the schema's structure. Labels and descriptions are not part of it, so renaming never marks a graph out of date."""
    d = {"entities": [[e.id, e.group, [[a.id, a.type, a.card, list(a.values)] for a in e.attrs]] for e in _ENTITIES],
         "relationships": [[r.id, r.symmetric, [[p.src, p.dst, p.out, p.inn] for p in r.pairs], [[a.id, a.type, a.card, list(a.values)] for a in r.attrs]] for r in _RELS]}
    return hashlib.sha1(json.dumps(d, sort_keys=True).encode()).hexdigest()[:12]


def _attr(a, ov):
    o = ov.get(a.id, {})
    return {"id": a.id, "key": a.key, "name": o.get("label") or a.label, "default_name": a.label, "type": a.type, "card": a.card, "values": list(a.values),
            "description": o.get("description") or a.description, "default_description": a.description}


def load() -> dict:
    """The schema as the app uses it, with labels and descriptions resolved (an admin's override, else the default)."""
    ov = labels.overrides()
    classes = []
    for e in _ENTITIES:
        o = ov.get(e.id, {})
        classes.append({"id": e.id, "name": o.get("label") or e.label, "default_name": e.label, "group": e.group, "standard": e.standard,
                        "description": o.get("description") or e.description, "default_description": e.description, "attributes": [_attr(a, ov) for a in e.attrs]})
    relations = []
    for r in _RELS:
        o = ov.get(r.id, {})
        relations.append({"id": r.id, "name": o.get("label") or r.type, "default_name": r.type, "description": o.get("description") or r.description,
                          "default_description": r.description, "symmetric": r.symmetric, "attributes": [_attr(a, ov) for a in r.attrs],
                          "pairs": [{"from": p.src, "to": p.dst, "out": p.out, "in": p.inn} for p in r.pairs],
                          "domain": list(dict.fromkeys(p.src for p in r.pairs)), "range": list(dict.fromkeys(p.dst for p in r.pairs))})
    return {"version": SCHEMA_VERSION, "fingerprint": fingerprint(), "groups": GROUPS, "classes": classes, "relations": relations}


def group_of(onto: dict) -> dict:
    return {c["id"]: c["group"] for c in onto["classes"]}


def rules(onto: dict) -> dict:
    return {r["id"]: r for r in onto["relations"]}


def class_names(onto: dict) -> dict:
    return {c["id"]: c["name"] for c in onto["classes"]}


def relation_names(onto: dict) -> dict:
    return {r["id"]: r["name"] for r in onto["relations"]}


def known_label_ids() -> set:
    return set(all_ids())
