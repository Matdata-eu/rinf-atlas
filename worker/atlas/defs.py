"""The compiled facet shapes as JSON, for the 2.0 api (what 1.x's `publish_defs` writes to SQL).

The worker compiles shapes/ (`atlas.shapes.load_shapes`) and stores the result in the `atlas`
dataset (`atlas.state`, setting `defs` of each environment) when it installs the shapes in
TripleTrail, so the api serves the same classes, facets, views and compatibility rules as the
map without reading shapes/ itself. Keys and rows are 1.x's `class_def`, `facet_def`,
`view_def` and `compat_def`, so the api's code that reads them carries over.
"""
from __future__ import annotations

import json
from dataclasses import asdict

from .shapes import ShapeSet, position_rules

QUALITY_FACET = "quality"


def defs(shapes: ShapeSet, quality: bool = True) -> dict:
    classes = [{"class": c.key, "class_iri": c.class_iri, "label": c.label, "color": c.color,
                "geometry": c.geometry, "position": c.order, "min_zoom": c.min_zoom, "draw_order": c.draw_order,
                "shape_file": shapes.class_files.get(c.key), "position_rules": position_rules(c)}
               for c in shapes.classes]
    facets, seen = [], set()

    def add(key, cls, label, kind, datatype=None, position=None, path=None, unit=None, color_by=None,
            color_classes=None, fields=None, identifier=False, roll_up=None, unknown_values=None):
        if (key, cls) in seen:
            return
        seen.add((key, cls))
        facets.append({"key": key, "class": cls, "label": label, "kind": kind, "datatype": datatype,
                       "position": position, "path": path, "unit": unit, "color_by": color_by,
                       "color_classes": color_classes or None, "fields": fields or None,
                       **({"identifier": True} if identifier else {}), **({"roll_up": roll_up} if roll_up else {}),
                       **({"unknown_values": unknown_values} if unknown_values else {})})

    for c in shapes.classes:
        shown = {f.path for f in c.facets if f.kind != "text"}
        for f in c.facets:
            if f.kind == "text" and f.path in shown:
                continue  # only makes that other facet searchable: not a value of its own (#283)
            add(f.key, c.key, f.label, f.kind, f.datatype, f.order, f.path, f.unit, f.color_by, f.color_classes,
                f.fields if f.kind == "record" else None, f.identifier, f.roll_up,
                f.unknown_values)
    for f in shapes.shared:
        add(f.key, "*", f.label, f.kind, f.datatype, f.order, f.path, f.unit, f.color_by, f.color_classes,
            f.fields if f.kind == "record" else None, f.identifier)
    if quality:  # atlas.ingest.quality_facet: violation, warning, info, unchecked, ok
        add(QUALITY_FACET, "*", "Data quality (ERA SHACL)", "terms", position=900)
    views = []
    for v in shapes.views:
        views.append(asdict(v))
        keys = ([(v.summary_key, v.summary_label, 0)] if v.summary_key else []) + \
            [(c.key, c.label, c.order) for c in v.checks]
        for key, label, order in keys:
            for cls in v.check_classes + ([v.section_class] if v.section_class else []):
                add(key, cls, label, "terms", position=2000 + order)
    facets.sort(key=lambda f: (f["position"] if f["position"] is not None else 10**6, f["key"]))
    classes.sort(key=lambda c: (c["position"] if c["position"] is not None else 10**6, c["class"]))
    views.sort(key=lambda v: (v.get("order", 100), v["key"]))
    return {"classes": classes, "facets": facets, "views": views,
            "compat": asdict(shapes.compat) if shapes.compat else None,
            "files": {name: len(text.encode()) for name, text in shapes.files.items()}}


def dumps(shapes: ShapeSet, quality: bool = True) -> str:
    return json.dumps(defs(shapes, quality), sort_keys=True, default=str)
