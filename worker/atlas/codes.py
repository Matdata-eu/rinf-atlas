"""Names for ERA codes that no graph names (#280: the legend of the ETCS level said 0, 1, 2, "10" and "40").

Datasets use codes that ERA's vocabulary no longer has, or never had. TripleTrail has no label
for those, so the app showed the end of the IRI: a bare "10" between real levels. A sync writes
one graph (`CODES_GRAPH`) with an `rdfs:label` for each such code that a facet uses, so the map,
the filters, the details, the vehicle check and the exports all show the same name:

- the name in `RETIRED`, for a code whose meaning ERA documented before it was retired;
- else the code with its list, `gsmr-versions/30`. No name is guessed.

Only codes without a label in any other graph are written, so a name in ERA's vocabulary wins,
also when ERA brings one back.
"""
from __future__ import annotations

import re

from .orgs import RDFS_LABEL, digest
from .shapes import ShapeSet

CODES_GRAPH = "https://rinf-atlas.matdata.eu/graph/code-names"
CONCEPTS = "http://data.europa.eu/949/concepts/"
SKOS_PREF = "http://www.w3.org/2004/02/skos/core#prefLabel"
RETIRED = {
    "etcs-levels/10": "No ETCS (retired code 10)",
    "etcs-levels/40": "3 (retired code 40)",
}


def properties(shapes: ShapeSet) -> list[str]:
    """The properties on the paths of the facets that have values with a name."""
    paths = [f.path for c in shapes.classes for f in c.facets if f.kind == "terms"]
    paths += [f.path for f in shapes.shared if f.kind == "terms"]
    paths += [x["path"] for c in shapes.classes for f in c.facets for x in f.fields if x["kind"] == "terms"]
    return sorted({iri for p in paths for iri in re.findall(r"<([^<>]+)>", p)})


def fingerprint(props: list[str]) -> str:
    """Changes when the codes have to be looked for again although no graph changed."""
    return digest({**{p: "" for p in props}, **RETIRED})


def name_of(iri: str) -> str:
    code = iri[len(CONCEPTS):]
    return RETIRED.get(code, code)


def unnamed(tt, props: list[str], batch: int = 200) -> dict[str, str]:
    """The names of the codes that `props` point to and that no other graph gives a label."""
    used: set[str] = set()
    for p in props:  # one by one: TripleTrail answers each from its index
        rows = tt.select(f'SELECT DISTINCT ?o WHERE {{ ?s <{p}> ?o FILTER(STRSTARTS(STR(?o), "{CONCEPTS}")) }}')
        used |= {r["o"]["value"] for r in rows if r["o"]["type"] == "uri"}
    todo = sorted(i for i in used if len(i) > len(CONCEPTS))
    named: set[str] = set()
    for i in range(0, len(todo), batch):
        rows = tt.select(f"""SELECT DISTINCT ?o WHERE {{ VALUES ?o {{ {" ".join(f"<{x}>" for x in todo[i:i + batch])} }}
  GRAPH ?g {{ ?o <{RDFS_LABEL}>|<{SKOS_PREF}> ?l }} FILTER(?g != <{CODES_GRAPH}>) }}""")
        named |= {r["o"]["value"] for r in rows}
    return {i: name_of(i) for i in todo if i not in named}
