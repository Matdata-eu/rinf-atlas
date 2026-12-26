"""The query state of the web app (classes, filters, search, datasets), shared by the api's routes."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

# In a list of filter values: the elements without a value ("Not given in RINF"), next to those that have
# one of the other values (web/src/tt.ts NODATA).
NODATA = "__nodata__"

# Elements by their era:validity period (app2/validity2.py): valid today or without a period, not
# valid yet, no longer valid, or every one.
Validity = Literal["today", "not_yet", "no_longer", "all"]


class Range(BaseModel):
    min: float | None = None
    max: float | None = None


def split_key(key: str) -> tuple[str | None, str]:
    """'operational-point/opType' -> ('operational-point', 'opType'): a filter or facet
    scoped to one class. A plain key applies to every class that has the facet."""
    if "/" in key:
        cls, fkey = key.split("/", 1)
        return cls, fkey
    return None, key


class QueryState(BaseModel):
    env: str
    classes: list[str] = Field(default_factory=list)
    filters: dict[str, list[Any] | Range] = Field(default_factory=dict)
    q: str | None = None
    bbox: list[float] | None = None
    # Restrict to features from these provider graphs (the UI's "show dataset on map").
    graphs: list[str] = Field(default_factory=list)
    validity: Validity = "today"
    # Optional: only compute these facets (default: shared + selected classes' facets).
    facets: list[str] | None = None
    # Tiles only: classes drawn at every zoom, below their own min_zoom.
    all_zoom: list[str] = Field(default_factory=list)
