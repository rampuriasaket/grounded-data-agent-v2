"""Building blocks of the Ontology for Data Agent.

Everything is identified by a permanent ID: entities `cls.table`, attributes `attr.table.primary_key`, relationships `rel.has_column`, relationship
attributes `rattr.joins_to.clause`. The key of an attribute (`primaryKey`) is what a graph node stores its value under, and it is the last part
of the ID, so it never changes. What people read (labels, descriptions) can change at any time: see labels.py.
"""
import re
from dataclasses import dataclass, replace

CARDS = ("1", "0..1", "1..*", "0..*")
TYPES = ("string", "text", "int", "bool", "datetime", "enum", "list<string>", "json")
GROUPS = {"data": "Data", "semantic": "Semantic layer", "ops": "Data Ops", "org": "Organization"}


def snake(s: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", s).lower()


_LABELS = {"fqn": "Full name", "sql": "SQL", "definingSql": "Defining SQL", "card": "Cardinality", "pos": "Order", "url": "URL", "rows": "Rows"}


def humanize(key: str) -> str:
    """The default label of an attribute: 'whenToApply' reads 'When to apply'. An admin can override it."""
    if key in _LABELS:
        return _LABELS[key]
    s = re.sub(r"(?<!^)(?=[A-Z])", " ", key).lower()
    return s[:1].upper() + s[1:]


@dataclass(frozen=True)
class Attr:
    key: str
    type: str = "string"
    card: str = "0..1"
    description: str = ""
    values: tuple = ()
    owner: str = ""
    kind: str = "attr"            # attr: on an entity; rattr: on a relationship

    @property
    def id(self) -> str:
        return f"{self.kind}.{self.owner}.{snake(self.key)}"

    @property
    def label(self) -> str:
        return humanize(self.key)


def attr(key: str, type: str = "string", card: str = "0..1", description: str = "", values: tuple = ()) -> Attr:
    return Attr(key, type, card, description, tuple(values))


@dataclass(frozen=True)
class Entity:
    short: str
    label: str
    group: str
    description: str
    standard: str
    attrs: tuple

    @property
    def id(self) -> str:
        return f"cls.{self.short}"


def entity(short: str, label: str, group: str, description: str, attrs=(), standard: str = "") -> Entity:
    return Entity(short, label, group, description, standard, tuple(replace(a, owner=short, kind="attr") for a in attrs))


@dataclass(frozen=True)
class Pair:
    src: str          # entity id
    dst: str          # entity id
    out: str = "0..*"  # how many targets each source has
    inn: str = "0..*"  # how many sources each target has


@dataclass(frozen=True)
class Relationship:
    type: str
    pairs: tuple
    description: str = ""
    attrs: tuple = ()
    symmetric: bool = False

    @property
    def short(self) -> str:
        return self.type.lower()

    @property
    def id(self) -> str:
        return f"rel.{self.short}"


def rel(type: str, pairs, description: str = "", attrs=(), symmetric: bool = False) -> Relationship:
    r = Relationship(type, tuple(pairs), description, (), symmetric)
    return replace(r, attrs=tuple(replace(a, owner=r.short, kind="rattr") for a in attrs))
