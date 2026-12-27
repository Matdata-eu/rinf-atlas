"""What the results list says about a feature besides its name (rinf-atlas#297).

  POST /api/places   the country and the infrastructure manager of the features of a page of results
  POST /api/labels   the names of filter values that came with a link, which TripleTrail does not count

TripleTrail's `/tiles/features` gives a feature's name and position only.
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from . import main as m
from . import profile2

router = APIRouter()

KEYS = ("country", "infrastructureManager")  # shared facets (shapes/shared.ttl)


class PlacesRequest(BaseModel):
    env: str
    iris: list[str] = Field(default_factory=list, max_length=500)  # a page of /tiles/features at most


@router.post("/api/places")
def places(req: PlacesRequest):
    m._env(req.env)
    facets = [f for f in m.defs(req.env)["facets"] if f["class"] == "*" and f["key"] in KEYS]
    values = profile2.facet_values(req.env, req.iris, facets)
    names = profile2.labels(req.env, {v for x in values.values() for vs in x.values() for v in vs})
    return {"env": req.env, "features": {
        iri: {k: [profile2._value_label(v, names) for v in values.get(iri, {}).get(k, [])] for k in KEYS}
        for iri in req.iris}}


class LabelsRequest(BaseModel):
    env: str
    iris: list[str] = Field(default_factory=list, max_length=500)


@router.post("/api/labels")
def labels(req: LabelsRequest):
    m._env(req.env)
    names = profile2.labels(req.env, set(req.iris))
    return {"env": req.env, "labels": {i: x.strip() for i, x in names.items() if x.strip()}}
