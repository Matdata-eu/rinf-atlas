"""The vehicle check for 2.0: 1.x's rules (app/compat.py) evaluated in Python over an index read
from TripleTrail, instead of SQL over `feature.facets`.

  GET  /api/compatibility/rules     the characteristics a vehicle profile can fill, with values
  POST /api/compatibility/combine   a train's vehicles combined into one profile
  POST /api/compatibility           the status of every section of line: IRIs per colour
  POST /api/compatibility/explain   why one section of line has its status

The index holds, per environment, what the rules compare: the facet values of the tracks
(`compat.track_classes`), of the sections of line and of the linked features (e.g. tunnels),
the record rows (e.g. load capability per speed), which tracks are part of which section and
which linked features of which track (the classes' `geometry_from` rules, as 1.x's
`feature_link`). It is read once per data version (the datasets' fingerprints) over SPARQL
with the facet paths of the published shapes (`defs`).

The rules are evaluated per distinct combination of values (most tracks share theirs), so a
check of a whole environment costs a few thousand evaluations, not one per track. The
semantics are in compile_profile's docstring; the explanation, the combination of a
train and the notes are functions of app/compat.py.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sys
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from app import compat as cx
from fastapi import APIRouter, HTTPException
from pydantic import Field

from . import main as m
from . import profile2 as p2
from . import validity2

OP_CLASS = p2.OP_CLASS

router = APIRouter()
log = logging.getLogger("atlas.api2.compat")

OK, UNKNOWN, FAIL = cx.OK, cx.UNKNOWN, cx.FAIL
# Compatible with conditions (rinf-atlas#163): a failed operational rule (the railway undertaking
# handles it in its planning) or a failed derogable one (an exceptional transport the
# infrastructure manager can accept on request). Between unknown and not compatible: RANK orders
# the results, worst last; the 1.x values above keep their numbers.
CONDITIONS = 3
# The track does not ask for this system (atlas:trackNoneValue, class B "None"): the result of the check
# alone, which says nothing about the other systems of its atlas:anyOf group. `alternatives` settles it.
NOT_ASKED = 4
# How the rows of a record were selected, in _compile_rule: only a row that gives no speed (0) allows the
# vehicle, next to rows that do give one, or on a track where no row does.
NO_SPEED, ONLY_NO_SPEED = "no speed", "only no speed"
_NAMED = re.compile(r"<(https?://[^<>\s]+)>")  # a value in a note, replaced by its label
RANK = {OK: 0, UNKNOWN: 1, CONDITIONS: 2, FAIL: 3}
STATUS = {**cx.STATUS, CONDITIONS: "orange"}
RESULT = {**cx.RESULT, CONDITIONS: "conditions"}
COLOURS = ("green", "yellow", "orange", "red")
CODE_OF = {v: k for k, v in STATUS.items()}


def _worst(xs) -> int:
    return max(xs, key=RANK.__getitem__, default=OK)


def _best(xs) -> int:
    return min(xs, key=RANK.__getitem__)
TERMS_LIMIT = 200
_CMP = {"minInclusive": lambda x, v: x < v, "maxInclusive": lambda x, v: x > v,
        "minExclusive": lambda x, v: x <= v, "maxExclusive": lambda x, v: x >= v}  # the track value violates
_ROW_OK = {"minInclusive": lambda x, v: x >= v, "maxInclusive": lambda x, v: x <= v,
           "minExclusive": lambda x, v: x > v, "maxExclusive": lambda x, v: x < v}  # a record row allows


# ---------- values ----------
class Rec(dict):
    """A record facet value ({field: value}), hashable so a track's values can be a key."""

    def __hash__(self):  # type: ignore[override]
        return hash(tuple(sorted(self.items())))


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _key(v):
    """A value as jsonb compares it: true is not 1."""
    return (type(v) is bool, v)


def _typed(b: dict, kind: str):
    """A SPARQL term as 1.x's worker stored it for a facet of this kind (worker/atlas/extract.py _val)."""
    if kind in ("link", "terms"):
        return b["value"] if b["type"] in ("uri", "literal") else None
    if b["type"] != "literal":
        return None
    v = b["value"].strip()
    if kind == "boolean":
        return True if v.lower() in ("true", "1") else False if v.lower() in ("false", "0") else None
    if kind == "range":
        try:
            f = float(v)
        except ValueError:
            return None
        if not math.isfinite(f):
            return None
        return int(f) if f.is_integer() and abs(f) < 2**53 else f
    return v


# ---------- the index ----------
_EMPTY: dict = {}  # the facets of a feature without values (shared; never changed)
_MISSING = object()


@dataclass
class Index:
    version: str
    sections: list[str]
    # facets per feature: {IRI: {facet key: [values]}}; tracks per class
    track: dict[str, dict[str, dict[str, list]]]   # class -> IRI -> facets
    section: dict[str, dict[str, list]]
    linked: dict[str, dict[str, dict[str, list]]]  # linked class -> IRI -> facets
    tracks_of: dict[str, list[tuple[str, str]]]    # section IRI -> [(class, track IRI)]
    links_of: dict[str, dict[str, list[str]]]      # linked class -> track IRI -> [linked IRIs]
    outside: dict[str, str] = field(default_factory=dict)  # features not valid today (validity2.outside)
    uses_section: bool = False                     # a track check reads its section's facets
    broader: set[str] = field(default_factory=set)  # classes with narrower classes (track > running track)
    loaded_s: float = 0.0
    # what the track checks read of each (track, section), deduplicated: most tracks share
    # their values, so a profile is evaluated once per distinct combination
    combos: list = field(default_factory=list)     # [Feat]
    combos_of: dict[str, list[int]] = field(default_factory=dict)  # section IRI -> combo ids
    # the tracks (and sidings) of operational points (rinf-atlas#165): OP IRI -> combo ids
    op_combos_of: dict[str, list[int]] = field(default_factory=dict)
    op_tracks: dict[str, int] = field(default_factory=dict)  # OP IRI -> how many tracks
    distinct: dict[tuple, list] = field(default_factory=dict)      # _distinct, per kind of feature


def _facet_defs(d: dict, keys: set[str], cls: str) -> list[dict]:
    out = []
    for k in sorted(keys):
        f = p2._facet(d, k, [cls])
        if f:
            out.append(f)
    return out


def _class_iri(d: dict, cls: str) -> str | None:
    c = p2._class(d, cls)
    return c["class_iri"] if c else None


def _types(classes: list[str], narrower: dict[str, list[str]]) -> str:
    """The classes and their narrower classes with shapes (1.x indexed a feature under each)."""
    iris = list(dict.fromkeys(x for ci in classes for x in [ci] + narrower.get(ci, [])))
    return "VALUES ?c { " + " ".join(f"<{m.iri_ok(c)}>" for c in iris) + " } ?f a ?c ."


_I = sys.intern


def _load_facets(env: str, d: dict, classes: list[str], keys: set[str],
                 narrower: dict[str, list[str]], only: dict[str, set[str]] | None = None,
                 steepest: set[str] = frozenset()) -> dict[str, dict[str, list]]:
    """{IRI: {key: [values]}} of every feature of these classes, one query per facet (its path in
    the first class that has it), streamed; repeated strings are interned. `only`: the values
    that matter of a facet (IRIs), read alone (era:notApplicable names every property a track
    lacks: 5.3 million values on all of PROD, of which the rules read three)."""
    cis = [ci for ci in (_class_iri(d, c) for c in classes) if ci]
    out: dict[str, dict[str, list]] = {}
    if not cis:
        return out
    types = _types(cis, narrower)
    for k in sorted(keys):
        f = p2._facet(d, k, classes)
        if not f:
            continue
        if f["kind"] == "record":
            for iri, rec in _load_records(env, types, f):
                out.setdefault(_I(iri), {}).setdefault(_I(k), []).append(rec)
            continue
        vals_of = ""
        if only and k in only:
            vals_of = f"VALUES ?v {{ {' '.join(f'<{v}>' for v in sorted(only[k]))} }} "
        kind, key = f["kind"], _I(k)
        typed: dict[str, Any] = {}  # raw TSV term -> value: most values repeat on many features
        rows = m.select_tsv(env, f"SELECT DISTINCT ?f ?v WHERE {{ {vals_of}{types} ?f {f['path']} ?v }}")
        next(rows, None)
        for row in rows:
            if len(row) < 2 or not row[0].startswith("<"):
                continue
            raw = row[1]
            v = typed.get(raw, _MISSING)
            if v is _MISSING:
                b = m._tsv_term(raw)
                v = _typed(b, kind) if b else None
                if k in steepest and v is not None:
                    # a gradient profile: only its steepest gradient is read, and most tracks share it
                    v = cx.steepest_gradient([v])
                typed[raw] = v = _I(v) if isinstance(v, str) else v
            if v is None:
                continue
            fs = out.get(iri := row[0][1:-1])
            if fs is None:
                fs = out[_I(iri)] = {}
            vals = fs.get(key)
            if vals is None:
                fs[key] = [v]
            elif not any(_key(x) == _key(v) for x in vals):
                vals.append(v)
    _code_list_values(env, out, _named(compat_def(env)["rules"]))
    # most features have the same values as many others: they share one dict (never changed)
    same: dict[tuple, dict[str, list]] = {}
    for iri, fs in out.items():
        for vals in fs.values():
            if len(vals) > 1:
                vals.sort(key=lambda v: json.dumps(v, sort_keys=True))
        out[iri] = same.setdefault(tuple(sorted((k, tuple(map(_key, vs))) for k, vs in fs.items())), fs)
    return out


CONCEPTS = "http://data.europa.eu/949/concepts/"
_SKOS = "http://www.w3.org/2004/02/skos/core#"


def _outside(env: str, iris: set[str]) -> dict[str, str | None]:
    """Of these ERA concept IRIs, those that are not a concept of any scheme ("outside the code
    list", e.g. train-detection/N, load-capability-line-categories/C3), with what each counts as:
    the concept of the same list whose skos:notation is its local name (C3 is /50), or None (no
    value). Only lists the data has concepts of are judged, so without the vocabulary nothing changes."""
    by_list: dict[str, set[str]] = defaultdict(set)
    for v in iris:
        if v.startswith(CONCEPTS) and "/" in v[len(CONCEPTS):]:
            by_list[v.rsplit("/", 1)[0] + "/"].add(v)
    if not by_list:
        return {}
    starts = " || ".join(f'STRSTARTS(STR(?c), "{x}")' for x in sorted(by_list) if '"' not in x and "\\" not in x)
    if not starts:
        return {}
    q = (f"SELECT ?c ?n WHERE {{ ?c <{_SKOS}inScheme> ?s . OPTIONAL {{ ?c <{_SKOS}notation> ?n }} "
         f"FILTER({starts}) }}")
    known: set[str] = set()
    notation: dict[tuple[str, str], str] = {}
    try:
        rows = m.select(env, q)
    except HTTPException as e:
        log.warning("vehicle check: code lists not read (%s), values taken as they are", e.detail)
        return {}
    for b in rows:
        c = b["c"]["value"]
        known.add(c)
        if "n" in b:
            notation.setdefault((c.rsplit("/", 1)[0] + "/", b["n"]["value"]), c)
    out: dict[str, str | None] = {}
    for lst, vs in by_list.items():
        if not any(k.startswith(lst) for k in known):
            continue  # the vocabulary of this list is not loaded: judge nothing
        for v in vs - known:
            out[v] = notation.get((lst, v.rsplit("/", 1)[1]))
    return out


def _named(x: Any) -> set[str]:
    """The ERA concept IRIs the rules name themselves (a none or without value, the values it
    matches, implied values, options, aliases, term values)."""
    if isinstance(x, str):
        return {x} if x.startswith(CONCEPTS) else set()
    if isinstance(x, dict):
        return _named(list(x)) | _named(list(x.values()))
    if isinstance(x, (list, tuple, set)):
        return {y for v in x for y in _named(v)}
    return set()


def _code_list_values(env: str, out: dict[str, dict[str, list]], keep: set[str] = frozenset()) -> None:
    """Values outside the code lists (_outside) count as what they stand for, or as no value
    (a track with train-detection/N is unknown, not a train detection no vehicle has). `keep`:
    values left as they are, as a rule names them (_named): etcs-levels/10, "no ETCS", is on
    13,459 tracks and in no code list, and the ETCS rule compares it."""
    iris: set[str] = set()
    for fs in out.values():
        for vals in fs.values():
            for v in vals:
                if isinstance(v, str):
                    iris.add(v)
                elif isinstance(v, dict):
                    iris.update(y for y in v.values() if isinstance(y, str))
    odd = _outside(env, {v for v in iris if v.startswith(CONCEPTS) and v not in keep})
    if not odd:
        return
    log.info("vehicle check: %d values outside the code lists: %s", len(odd),
             ", ".join(f"{k} -> {v or 'no value'}" for k, v in sorted(odd.items(), key=lambda kv: kv[0])[:20]))

    def fix(vals: list) -> list:
        res = []
        for v in vals:
            if isinstance(v, str) and v in odd:
                v = odd[v]
            elif isinstance(v, dict) and any(isinstance(y, str) and y in odd for y in v.values()):
                v = Rec({k: (odd[y] if isinstance(y, str) and y in odd else y) for k, y in v.items()})
                v = Rec({k: y for k, y in v.items() if y is not None})
            if v is not None and not any(_key(x) == _key(v) for x in res):
                res.append(v)
        return res
    for iri, fs in out.items():
        for k in list(fs):
            vals = fs[k]
            if any(isinstance(v, str) and v in odd or isinstance(v, dict) and any(
                    isinstance(y, str) and y in odd for y in v.values()) for v in vals):
                fixed = fix(vals)
                if fixed:
                    fs[k] = fixed
                else:
                    del fs[k]


def _members(env: str, d: dict, cls: str, narrower: dict[str, list[str]]) -> list[str]:
    ci = _class_iri(d, cls)
    if not ci:
        return []
    rows = m.select_tsv(env, f"SELECT DISTINCT ?f WHERE {{ {_types([ci], narrower)} }}")
    next(rows, None)
    return [_I(r[0][1:-1]) for r in rows if r and r[0].startswith("<")]


def _load_records(env: str, types: str, f: dict):
    """(IRI, Rec) per node a record facet's path reaches, its fields' first values (as 1.x)."""
    fields = f.get("fields") or []
    if not fields:
        raise HTTPException(503, f"the published shapes lack the fields of record facet {f['key']}: "
                                 "let the worker install the shapes again")
    opt = " ".join(f"OPTIONAL {{ ?n {x['path']} ?f_{i} }}" for i, x in enumerate(fields))
    found: dict[tuple[str, str], Rec] = {}
    rows = m.select_rows(env, f"SELECT ?f ?n {' '.join(f'?f_{i}' for i in range(len(fields)))} WHERE {{ "
                         f"{types} ?f {f['path']} ?n . {opt} }}")
    for r in rows:
        if "f" not in r or "n" not in r or r["f"]["type"] != "uri":
            continue
        rec = found.setdefault((r["f"]["value"], r["n"]["value"]), Rec())
        for i, x in enumerate(fields):
            b = r.get(f"f_{i}")
            v = _typed(b, x["kind"]) if b else None
            if isinstance(v, str):
                v = _I(v)
            if v is not None and x["name"] not in rec:
                rec[x["name"]] = v
    for (s, _), rec in sorted(found.items(), key=lambda kv: kv[0]):
        if rec:
            yield s, rec


def _from_links(env: str, d: dict, cls: str, target_class: str | None,
                narrower: dict[str, list[str]]) -> list[tuple[str, str]]:
    """(feature, target) pairs of class cls's geometry_from rules (1.x's feature_link 'from')."""
    c = p2._class(d, cls)
    rules = ((c or {}).get("position_rules") or {}).get("geometry_from") or []
    if not c or not rules:
        return []
    path = "|".join(f"({p2._path(p)})" for p in rules)
    tci = _class_iri(d, target_class) if target_class else None
    tgt = (" VALUES ?tc { " + " ".join(f"<{x}>" for x in [tci] + narrower.get(tci, [])) + " } ?t a ?tc .") if tci else ""
    q = f"{p2.PREFIX_SPARQL}SELECT DISTINCT ?f ?t WHERE {{ {_types([c['class_iri']], narrower)} ?f {path} ?t .{tgt} }}"
    rows = m.select_tsv(env, q)
    next(rows, None)
    return [(_I(r[0][1:-1]), _I(r[1][1:-1])) for r in rows
            if len(r) > 1 and r[0].startswith("<") and r[1].startswith("<")]


def _narrower(env: str, d: dict) -> dict[str, list[str]]:
    """{class IRI: the class IRIs with shapes below it} (rdfs:subClassOf+ in the ontology)."""
    shaped = {c["class_iri"] for c in d["classes"]}
    out: dict[str, list[str]] = defaultdict(list)
    q = (f"SELECT DISTINCT ?d ?c WHERE {{ VALUES ?c {{ {' '.join(f'<{c}>' for c in sorted(shaped))} }} "
         f"?d <http://www.w3.org/2000/01/rdf-schema#subClassOf>+ ?c }}")
    for r in m.select(env, q):
        if r["d"]["value"] in shaped and r["d"]["value"] != r["c"]["value"]:
            out[r["c"]["value"]].append(r["d"]["value"])
    return {k: sorted(set(v)) for k, v in out.items()}


def _caps(r: dict) -> list[str]:
    """The facets capping the speed rows are selected at (atlas:selectBy atlas:speedFacet)."""
    sels = [((r.get("record") or {}).get("select")), ((r.get("record_filter") or {}).get("select"))]
    return sorted({fk for x in sels if x for fk in x.get("cap_facets") or []})


def _rule_keys(r: dict, by_key: dict[str, dict]) -> set[str]:
    """Every facet a rule reads, on the feature it applies to."""
    keys = set(r["facets"]) | set(r.get("section_facets") or [])
    b = r.get("braking") or {}
    keys |= set(b.get("speed_facets") or []) | set(b.get("caveat_facets") or []) | set(b.get("gradient_facets") or [])
    keys |= set((r.get("check") or {}).get("facets") or [])
    if r.get("record_filter"):
        keys.add(r["record_filter"]["facet"])
    keys |= set(_caps(r))
    keys |= {x["facet"] for x in [*(r.get("implied") or []), *(r.get("fits_in_country") or [])]}
    nr = cx.none_rule(r, by_key)
    if nr is not None and nr is not r:
        keys |= set(nr["facets"]) | set(nr.get("section_facets") or [])
    return keys


def _implied_only(rules: list[dict], by_key: dict[str, dict]) -> dict[str, set[str]]:
    """Facets the rules read only through `implied` (atlas:impliedValue) or `fits_in_country`
    (atlas:fitsInCountry), with the values they look for (`when`, the countries): reading their
    other values is of no use, and gives more distinct combinations of values to check."""
    direct: set[str] = set()
    whens: dict[str, set[str]] = defaultdict(set)
    for r in rules:
        imp = r.get("implied") or []
        direct |= _rule_keys({**r, "implied": [], "fits_in_country": []}, by_key)
        for x in imp:
            whens[x["facet"]].add(x["when"])
        for x in r.get("fits_in_country") or []:
            whens[x["facet"]] |= set(x["countries"])
    return {k: v for k, v in whens.items()
            if k not in direct and all(isinstance(w, str) and w.startswith(("http://", "https://")) for w in v)}


def compat_def(env: str) -> dict:
    cdef = m.defs(env).get("compat")
    if not cdef or not cdef.get("rules"):
        raise HTTPException(404, "no vehicle compatibility rules are configured (shapes/compatibility.ttl)")
    return cdef


def _build(env: str, version: str) -> Index:
    t0 = time.time()
    d = m.defs(env)
    cdef = compat_def(env)
    by_key = {r["key"]: r for r in cdef["rules"]}
    track_keys: set[str] = set()
    section_keys: set[str] = set()
    linked_keys: dict[str, set[str]] = defaultdict(set)
    for r in cdef["rules"]:
        keys = _rule_keys(r, by_key)
        if r.get("linked_class"):
            linked_keys[r["linked_class"]] |= set(r["facets"]) | {x["facet"] for x in r.get("implied") or []}
        elif r["applies_to"] == "track":
            track_keys |= keys
            section_keys |= set(r.get("section_facets") or [])
            b = r.get("braking") or {}
            section_keys |= set(b.get("speed_facets") or [])  # a track without a speed takes its section's
            section_keys |= set(_caps(r))
        else:
            section_keys |= keys
    sc = cdef["section_class"]
    narrower = _narrower(env, d)
    sections = sorted(set(_members(env, d, sc, narrower)))
    # one facets dict per track, shared by its classes (a running track is a track too)
    only = _implied_only(cdef["rules"], by_key)
    steep = {fk for r in cdef["rules"] for fk in (r.get("braking") or {}).get("gradient_facets") or []}
    tf = _load_facets(env, d, cdef["track_classes"], track_keys, narrower, only, steep)
    track = {cls: {t: tf.get(t, _EMPTY) for t in _members(env, d, cls, narrower)} for cls in cdef["track_classes"]}
    outside = validity2.outside(env)
    tracks_of: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for cls in cdef["track_classes"]:
        for t, s in _from_links(env, d, cls, sc, narrower):
            if t in track[cls] and validity2.belongs(outside, t, s):
                tracks_of[s].append((cls, t))
    section = _load_facets(env, d, [sc], section_keys, narrower, only) if section_keys else {}
    linked: dict[str, dict[str, dict[str, list]]] = {}
    links_of: dict[str, dict[str, list[str]]] = {}
    all_tracks = {t for ts in track.values() for t in ts}
    for lc, keys in linked_keys.items():
        lf = _load_facets(env, d, [lc], keys, narrower, only)
        linked[lc] = {x: lf.get(x, _EMPTY) for x in _members(env, d, lc, narrower)}
        lk: dict[str, list[str]] = defaultdict(list)
        for x, t in _from_links(env, d, lc, None, narrower):
            if t in all_tracks and x in linked[lc] and validity2.belongs(outside, x, t):
                lk[t].append(x)
        links_of[lc] = dict(lk)
    idx = Index(version, sections, track, section, linked, dict(tracks_of), links_of, outside, uses_section=bool(section),
                broader={c["class"] for c in d["classes"] if narrower.get(c["class_iri"])})
    seen: dict[str, int] = {}
    for s, ts in idx.tracks_of.items():
        ts.sort(key=lambda x: (x[1], x[0]))
        ids = []
        for cls, t in ts:
            x = _feat(idx, cls, t, s)
            k = _same(x)
            if k not in seen:
                seen[k] = len(idx.combos)
                idx.combos.append(x)
            ids.append(seen[k])
        idx.combos_of[s] = sorted(set(ids))
    # operational points: their tracks without a section (the section checks are not theirs)
    op_of: dict[str, set[tuple[str, str]]] = defaultdict(set)
    if p2._class(d, OP_CLASS):
        for cls in cdef["track_classes"]:
            for t, op in _from_links(env, d, cls, OP_CLASS, narrower):
                if t in track[cls] and validity2.belongs(outside, t, op):
                    op_of[op].add((cls, t))
    for op, ts in op_of.items():
        ids = []
        for cls, t in sorted(ts, key=lambda x: (x[1], x[0])):
            x = _feat(idx, cls, t, None)
            k = _same(x)
            if k not in seen:
                seen[k] = len(idx.combos)
                idx.combos.append(x)
            ids.append(seen[k])
        idx.op_combos_of[op] = sorted(set(ids))
        idx.op_tracks[op] = len({t for _, t in ts})
    idx.loaded_s = round(time.time() - t0, 2)
    return idx


_indexes: dict[str, Index] = {}
_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
_building: set[str] = set()
_building_lock = threading.Lock()
# Read the index when the api starts and again after each data change, in the background, so
# that no visitor waits for it (all of PROD: about 30 s of CPU per api worker).
WARM = os.environ.get("ATLAS_COMPAT_WARM", "1").strip().lower() not in ("0", "false", "no", "off")
REFRESH_SECONDS = float(os.environ.get("ATLAS_COMPAT_REFRESH_SECONDS", "60"))


def _version(env: str) -> str:
    return p2.data_version(env) + "|" + hashlib.sha1(json.dumps(compat_def(env), sort_keys=True).encode()).hexdigest()


def _load(env: str, version: str) -> Index:
    with _locks[env]:
        hit = _indexes.get(env)
        if hit and hit.version == version:
            return hit
        idx = _build(env, version)
        _indexes[env] = idx
        _results.clear()
        log.info("vehicle check index of %s read in %s s (%d sections)", env, idx.loaded_s, len(idx.sections))
        return idx


def _load_later(env: str, version: str) -> None:
    """Read the index again in a background thread (one at a time per environment)."""
    with _building_lock:
        if env in _building:
            return
        _building.add(env)

    def run():
        try:
            _load(env, version)
        except Exception:
            log.exception("reading the vehicle check index of %s", env)
        finally:
            with _building_lock:
                _building.discard(env)
    threading.Thread(target=run, name=f"compat-index-{env}", daemon=True).start()


def index(env: str) -> Index:
    """The environment's index. When the data (or shapes) changed, the index read before keeps
    answering while the new one is read in the background; only the very first read waits."""
    version = _version(env)
    hit = _indexes.get(env)
    if hit and hit.version == version:
        return hit
    if hit is not None:
        _load_later(env, version)
        return hit
    return _load(env, version)


def warm() -> None:
    """Started with the api: reads each environment's index now and after each data change."""
    if not WARM:
        return

    def loop():
        while True:
            for env in list(m._envs):
                try:
                    version = _version(env)
                    hit = _indexes.get(env)
                    if not hit or hit.version != version:
                        _load(env, version)
                        compatibility_rules(env)  # the pickers' values, counted over the new index
                except HTTPException as e:  # no rules, or the worker has not published the shapes yet
                    log.debug("vehicle check index of %s not read: %s", env, e.detail)
                except Exception:
                    log.exception("reading the vehicle check index of %s", env)
            time.sleep(REFRESH_SECONDS)
    threading.Thread(target=loop, name="compat-index-warm", daemon=True).start()


# ---------- evaluating a profile ----------
@dataclass
class Feat:
    """What a check reads of one track (or section): its facets, its section's (fallback) and
    the facets of its linked features per linked class."""
    facets: dict[str, list]
    section: dict[str, list] = field(default_factory=dict)
    linked: dict[str, list[dict[str, list]]] = field(default_factory=dict)


@dataclass
class PyCheck:
    key: str
    applies_to: str
    run: Callable[[Feat], tuple[int, list | None]]  # raw result, the compared values when not the facets
    bypass: bool = False
    any_of: str | None = None  # the rule's atlas:anyOf: alternatives, the best of them counts
    # the row selection at the train's speed (atlas:selectBy) said in a line, for the detail
    note: Callable[[Feat], str | None] | None = None
    all_of: str | None = None  # its atlas:allOf: the checks of one alternative, the worst of them counts
    # what a failure means (atlas:category, atlas:derogable): "technical" fails, "operational"
    # and derogable ones are compatible with conditions (effective)
    category: str = "technical"
    derogable: bool = False
    # atlas:trackNoneValue: whether a track only says that it has no such system, and whether the
    # vehicle has a value for the systems that decide then (its ETCS level)
    asks_none: Callable[[Feat], bool] | None = None
    others_known: bool = True
    # whether the track's data gave a result, for the rules it replaces (atlas:notApplicableWhen [ atlas:rule ])
    judged: Callable[[Feat], bool] | None = None


def _pooled(x: Feat, keys: list[str], fallback: set[str], track: bool) -> list:
    out: list = []
    for fk in keys:
        vals = x.facets.get(fk) or ((x.section.get(fk) or []) if track and fk in fallback else [])
        out.extend(vals)
    return out


def _implied_of(rule: dict, facets: dict[str, list]) -> list:
    return [i["value"] for i in rule.get("implied") or [] if any(_key(v) == _key(i["when"]) for v in facets.get(i["facet"]) or [])]


def _strs(vals: list) -> set[str]:
    return {v for v in vals if isinstance(v, str)}


def _within(own: list, allowed: list) -> bool:
    """jsonb own <@ allowed: every value of own is one of allowed."""
    ks = {_key(v) for v in allowed if not isinstance(v, dict)}
    return all(not isinstance(v, dict) and _key(v) in ks for v in own)


def compile_profile(rules: list[dict], profile: dict[str, Any]) -> tuple[list[PyCheck], list[str]]:
    """The checks of the filled characteristics, as Python functions of a Feat, and the ignored keys.

    A track without a value is unknown, unless the rule says otherwise: with
    when_missing "incompatible" it fails, and when the vehicle accepts the absence of
    the system (none_value, e.g. not electrified, for this rule or its none_from rule)
    it is compatible. For a rule with none_from the system counts as absent only when
    the none_from rule's facets have no value either (an electrified track without a
    contact wire height is unknown, a track without a contact line is not).

    A vehicle that accepts the absence of the system (e.g. a bi-mode vehicle with "not
    electrified") can run on any track without using it, so for those rules every track
    is compatible (PyCheck.bypass); the comparison is kept to tell why in the detail.

    A vehicle that has the rule's without_value (e.g. no ETCS installed) is compared with
    the without_matches values instead (e.g. no ETCS, level 0, NTC): a track with only
    other values requires the system and is not compatible.

    A numeric rule with term_values compares the number each concept on the track stands
    for (e.g. the axle load limit of a line category): the track is compatible when one
    of its concepts satisfies every filled rule with term_values on the same facets (one
    category must allow both the axle load and the mass per metre), not compatible when
    it only has listed concepts that do not, unknown when none of its concepts is listed.

    The other constraints: requires (a track whose value is true requires what the
    vehicle may lack), options (the vehicle's choice stands for the track values it suits),
    record (the row of a record facet that applies at the vehicle's speed), brakingDistance
    (computed from a deceleration) and linked features (e.g. the track's tunnels). Input
    characteristics (e.g. the maximum speed) are only read by other rules."""
    by_key = {r["key"]: r for r in rules}

    def terms_allowed(but: str | None = None) -> dict[tuple, set[str]]:
        out: dict[tuple, set[str]] = {}
        for r in rules:
            if (r.get("term_values") and r["key"] != but and not cx.is_empty(profile.get(r["key"]))
                    and r["constraint"] in cx._VIOLATES):
                num, bad = cx._number(profile[r["key"]], r["key"]), cx._VIOLATES[r["constraint"]]
                ok = {t for t, lim in r["term_values"].items() if not bad(lim, num)}
                g = tuple(sorted(r["facets"]))
                out[g] = out[g] & ok if g in out else ok
        return out
    allowed = terms_allowed()
    ignored = sorted(k for k in profile if k not in by_key)
    checks: list[PyCheck] = []
    for r in rules:
        v = profile.get(r["key"])
        if r["constraint"] == "input":
            if not cx.is_empty(v):
                cx._input_value(r, v)
            continue
        if cx.is_empty(v) and not (r["constraint"] == "brakingDistance" and cx.declared_stop(r, profile)):
            continue
        if cx.not_applicable(r, profile):  # e.g. the freight length for a passenger train
            reason = r.get("not_applicable_reason") or "Not applicable to this train"
            checks.append(PyCheck(r["key"], r["applies_to"], lambda x: (OK, None), note=lambda x, s=reason: s))
            continue
        c = _compile_rule(r, v, profile, by_key, allowed)
        # rules compared with the same categories, of which another one does not apply on some tracks
        # (the axle load, where the line category is checked): there it does not count for this one either
        for o in rules:
            judged = _judged(o, profile, by_key, allowed)
            if c is not None and judged and o is r:
                c = _with_other_rule(c, r, judged)
            elif c is not None and judged and r.get("term_values") and sorted(o["facets"]) == sorted(r["facets"]):
                c = _either(judged, _compile_rule(r, v, profile, by_key, terms_allowed(but=o["key"])), c)
        if c is not None and r.get("check") and not r.get("linked_class") and not cx.no_check(r, v):
            c = _with_check(c, r)
        ew = r.get("estimate_without")
        if c is not None and ew and r.get("estimate_note") and cx.is_empty(profile.get(ew)):
            c = _with_estimate(c, r["estimate_note"], _judged(r, profile, by_key, allowed))
        if c is not None:
            cat, der = _category(r, profile)
            c = replace(c, category=cat, derogable=der)
        checks.append(c)
    return [c for c in checks if c is not None], ignored


def _judged(r: dict, profile: dict[str, Any], by_key: dict[str, dict], allowed: dict) -> Callable[[Feat], bool] | None:
    """For a rule with atlas:notApplicableWhen [ atlas:rule ]: whether that other rule gives a result on
    a track. None when the train has no value for one of them."""
    other = by_key.get(r.get("not_applicable_rule") or "")
    if other is None or cx.is_empty(profile.get(r["key"])) or cx.is_empty(profile.get(other["key"])):
        return None
    c = _compile_rule(other, profile[other["key"]], profile, by_key, allowed)
    return c.judged


def _with_other_rule(c: PyCheck, r: dict, judged: Callable[[Feat], bool]) -> PyCheck:
    """Where the other rule gives a result, this one does not apply, and the detail says why."""
    run, note = c.run, c.note
    return replace(c, run=lambda x: (OK, None) if judged(x) else run(x),
                   note=lambda x: r["not_applicable_reason"] if judged(x) else note(x) if note else None)


def _either(which: Callable[[Feat], bool], a: PyCheck, b: PyCheck) -> PyCheck:
    """Check a on the tracks where `which` holds, else b (both of one rule)."""
    def note(x: Feat) -> str | None:
        n = (a if which(x) else b).note
        return n(x) if n else None
    return replace(b, run=lambda x: (a if which(x) else b).run(x), note=note)


def _category(r: dict, profile: dict[str, Any]) -> tuple[str, bool]:
    """The rule's category and derogable. With technical_unless (#184) a train that says it cannot
    switch the system off makes a failure technical and not derogable (red); when it says it can,
    or says nothing, the rule's own category stands (operational brakes: compatible with conditions),
    as in PR 205."""
    tu = r.get("technical_unless")
    if tu:
        said = profile.get(tu)
        said = [] if cx.is_empty(said) else (said if isinstance(said, list) else [said])
        if said == [False]:
            return "technical", False
    return r.get("category") or "technical", bool(r.get("derogable"))


def _with_check(c: PyCheck, r: dict) -> PyCheck:
    """A specific check (atlas:checkFacet): a track with a value there is unknown where it
    would be compatible, and the detail gives the rule's message."""
    run, note = c.run, c.note

    def checked(x: Feat) -> tuple[int, list | None]:
        raw, other = run(x)
        return (UNKNOWN, other) if raw == OK and cx.check_hits(r, x.facets) else (raw, other)

    def why(x: Feat) -> str | None:
        hits = cx.check_hits(r, x.facets)
        if hits and run(x)[0] != FAIL:
            return cx.check_message(r, hits)
        return note(x) if note else None
    return replace(c, run=checked, note=why)


def _with_estimate(c: PyCheck, text: str, judged: Callable[[Feat], bool] | None = None) -> PyCheck:
    """atlas:estimateWithout: without the train's value for the other rule the result is an
    estimate, and the detail says so (axle load without mass per metre, rinf-atlas#166). Not where
    another rule is `judged` instead: nothing was estimated there."""
    run, note = c.run, c.note

    def why(x: Feat) -> str | None:
        own = note(x) if note else None
        if run(x)[0] not in (OK, FAIL) or (judged and judged(x)):
            return own
        return f"{own}. {text}" if own else text
    return replace(c, note=why)


def _compile_rule(r: dict, v: Any, profile: dict, by_key: dict, allowed: dict) -> PyCheck:
    key, c = r["key"], r["constraint"]
    track = r["applies_to"] == "track"
    fb = set(r.get("section_facets") or [])
    lc = r.get("linked_class")
    rf = r.get("record_filter")
    # the rows that apply at the train's speed (atlas:selectBy): of a record filter, or of the
    # record facet a record rule compares
    sel = (rf or {}).get("select") or ((r.get("record") or {}).get("select") if c == "record" else None)
    sel_facet = (rf["facet"] if rf else r["facets"][0]) if sel else None
    sel_speed = None
    if sel and not cx.is_empty(profile.get(sel["characteristic"])):
        sel_speed = cx._number(profile[sel["characteristic"]], sel["characteristic"])
    caps = (sel or {}).get("cap_facets") or []
    cap_fb = (fb | set(caps)) if track else set()

    # a speed of 0 is no speed (atlas:unknownValue in atlas:selectBy): for which speed the row holds is unknown
    no_speed = {float(y) for y in (sel or {}).get("unknown_values") or []}

    def speedless(row) -> bool:
        return isinstance(row, dict) and _is_num(row.get(sel["field"])) and float(row[sel["field"]]) in no_speed

    def covers(row, s: float) -> bool:
        return not isinstance(row, dict) or sel["field"] not in row or (_is_num(row[sel["field"]]) and row[sel["field"]] >= s)

    def speed_at(x: Feat) -> tuple[float, bool]:
        """The speed the rows are selected at: the vehicle's, or the track's highest permitted
        speed when lower (a train never runs faster than the track allows); and whether capped."""
        limits = [float(y) for y in _pooled(x, caps, cap_fb, track) if _is_num(y)]
        if limits and max(limits) < sel_speed:
            return max(limits), True
        return sel_speed, False

    def own(x: Feat, s: float | None = None) -> tuple[list, bool]:
        """The compared values, and whether they are not simply the rule's facets;
        with a speed s the rows of the selected record facet that apply at s."""
        if lc:
            vals = []
            for t in x.linked.get(lc) or []:
                vals += [y for fk in r["facets"] for y in t.get(fk) or []] + _implied_of(r, t)
            return vals, True
        vals = _pooled(x, r["facets"], fb, track) + (_implied_of(r, x.facets) if r.get("implied") else [])
        if rf and s is not None:
            rec = x.facets.get(rf["facet"]) or []
            if rec:
                vals = [row[rf["field"]] for row in rec if isinstance(row, dict) and rf["field"] in row and covers(row, s)]
            return vals, True
        if c == "record" and s is not None:
            return [row for row in vals if covers(row, s)], False
        return vals, False

    nr = cx.none_rule(r, by_key)
    accepted = cx.none_accepted(r, by_key, profile)
    bypass = nr is not None and bool(nr.get("none_value")) and accepted
    absent = (OK if accepted or r.get("when_missing") == "not_applicable"
              else FAIL if r.get("when_missing") == "incompatible" else UNKNOWN)

    def missing(x: Feat) -> int:
        if lc:
            return UNKNOWN if x.linked.get(lc) else OK
        if nr is None or absent == UNKNOWN:
            return UNKNOWN
        if nr is r:
            return absent
        return absent if not _pooled(x, nr["facets"], set(nr.get("section_facets") or []), track) else UNKNOWN

    # an alternative only with a system of its own: a vehicle that picked "No ETCS installed"
    # passes the ETCS rule where the track does not require ETCS, which says nothing about
    # its class B systems (that rule stays a check of its own)
    wv0 = r.get("without_value")
    alt = r.get("any_of") if not (wv0 and wv0 in (v if isinstance(v, list) else [v])) else None

    def row_values(row) -> list:
        """What a rule compares of one row of its record facet."""
        return [row] if c == "record" else [row[rf["field"]]] if rf["field"] in row else []

    # track values that say nothing (atlas:unknownValue, e.g. "Not Defined") count as none
    uv = {_key(y) for y in r.get("unknown_values") or []}

    def check(fn: Callable[[list, Feat], int], head: bool = True) -> PyCheck:
        def at(x: Feat, s: float | None) -> tuple[int, list, bool]:
            vals, other = own(x, s)
            if uv:
                vals = [y for y in vals if isinstance(y, dict) or _key(y) not in uv]
            return (missing(x) if head and not vals else fn(vals, x)), vals, other

        def full(x: Feat) -> tuple[int, list | None, tuple | None]:
            """The result, the compared values when not the facets, and how the rows were
            selected: (speed, capped, slower) where slower is the speed of the slower row the
            vehicle is compatible up to (0: none is) when no row reaches the speed, or NO_SPEED or
            ONLY_NO_SPEED when only a row without a speed allows it."""
            if sel_speed is None:
                res, vals, other = at(x, None)
                return res, (vals if other else None), None
            s, capped = speed_at(x)
            rows = x.facets.get(sel_facet) or []
            if not rows or any(covers(row, s) for row in rows):
                res, vals, other = at(x, s)
                if res == FAIL and any(allows(row, x) for row in rows if speedless(row)):
                    return UNKNOWN, (vals if other else None), (s, capped, NO_SPEED)
                return res, (vals if other else None), (s, capped, None)
            # no row reaches the speed: the vehicle may still run there, slower (an operational
            # condition); at a higher speed the requirements are no looser, so when no slower
            # row allows it, it is not compatible
            f = sel["field"]
            results = []
            for sp in sorted({row[f] for row in rows if isinstance(row, dict) and _is_num(row.get(f)) and not speedless(row)},
                             reverse=True):
                res, vals, other = at(x, sp)
                if res == OK:
                    return UNKNOWN, (vals if other else None), (s, capped, sp)
                results.append(res)
            silent = [row for row in rows if speedless(row)]
            if any(allows(row, x) for row in silent):
                return (UNKNOWN, ([row[rf["field"]] for row in silent if rf["field"] in row] if rf else None),
                        (s, capped, ONLY_NO_SPEED if len(silent) == len(rows) else NO_SPEED))
            results += [fn(row_values(row), x) for row in silent if row_values(row)]
            res = FAIL if results and all(y == FAIL for y in results) else UNKNOWN
            return res, ([] if rf or c == "record" else None), (s, capped, 0)

        def allows(row, x: Feat) -> bool:
            vals = row_values(row)
            return bool(vals) and fn(vals, x) == OK

        def judged(x: Feat) -> bool:
            res, _, info = full(x)
            slower = info[2] if info else None
            return res in (OK, FAIL) or slower == ONLY_NO_SPEED or _is_num(slower) and slower > 0

        def note(x: Feat) -> str | None:
            info = full(x)[2]
            if info is None:
                return None
            s, capped, slower = info
            why = " (the track's maximum permitted speed)" if capped else ""
            f = sel["field"]
            if slower in (NO_SPEED, ONLY_NO_SPEED):
                return f"Only a row with a {f} of 0 allows it: RINF does not say for which {f} that row holds"
            if slower == 0:
                return f"No row covers a {f} of {s:g}{why}, and the rows for lower {f}s do not allow it either"
            if slower:
                return f"Compatible up to {slower:g}: no row covers a {f} of {s:g}{why}"
            if c != "record":
                return f"The rows for a {f} of {s:g}{why} apply" if x.facets.get(sel_facet) else None
            rows = sorted((row for row in own(x, s)[0] if isinstance(row, dict)),
                          key=lambda row: (f not in row, row.get(f, 0)))
            if not rows:
                return None
            at_ = rows[0].get(f)
            return (f"The row without a {f} applies" if at_ is None
                    else f"The row for a {f} up to {at_:g} applies (at {s:g}{why})")

        return PyCheck(key, r["applies_to"], lambda x: full(x)[:2], bypass, alt, note if sel_speed is not None else None,
                       (r.get("all_of") or key) if alt else None, judged=judged)

    vl = v if isinstance(v, list) else [v]
    if c == "requires":
        if not all(isinstance(y, bool) for y in vl):
            raise cx.ProfileError(f"{key}: expected true or false")
        if any(y is True for y in vl):
            return check(lambda vals, x: OK, head=False)
        return check(lambda vals, x: FAIL if any(y is True for y in vals) else OK)
    if c == "record":
        conds = []
        for fx in r["record"]["fields"]:
            pv = profile.get(fx["characteristic"])
            if cx.is_empty(pv):
                continue
            conds.append((fx["field"], _ROW_OK[fx["constraint"]], cx._number(pv, fx["characteristic"])))

        def row_ok(row) -> bool:
            row = row if isinstance(row, dict) else {}
            return all(f not in row or (_is_num(row[f]) and op(row[f], n)) for f, op, n in conds)
        own_field = r["record"]["fields"][0]
        limit = own_field.get("no_limit_for")
        alone = limit is not None and cx._number(v, key) == limit

        def rows_checked(pc: PyCheck) -> PyCheck:
            return _without_limits_for_more(pc, r["facets"][0], own_field["field"], limit) if alone else pc
        if sel_speed is not None:
            sf = sel["field"]

            def at_speed(vals, x):
                # vals: the rows that apply at the train's speed (own); the slowest of them counts
                rows = sorted(vals, key=lambda row: (not (isinstance(row, dict) and sf in row),
                                                     row.get(sf, 0) if isinstance(row, dict) else 0))
                return OK if row_ok(rows[0]) else FAIL
            return rows_checked(check(at_speed))

        def every(vals, x):
            oks = [row_ok(row) for row in vals]
            return OK if all(oks) else UNKNOWN if any(oks) else FAIL
        return rows_checked(check(every))
    if c == "brakingDistance":
        b = r["braking"]
        decl = cx.declared_stop(r, profile)  # the declared stopping distance comes first (rinf-routing#316)
        dec = None if decl else cx._number(v, key)
        if dec is not None and dec <= 0:
            raise cx.ProfileError(f"{key}: the deceleration must be more than 0")
        sfb = (fb | set(b["speed_facets"])) if track else set()
        sv = profile.get(b["speed_from"]) if b.get("speed_from") else None
        svn = None if cx.is_empty(sv) else cx._number(sv, b["speed_from"])
        resp = cx.braking_response(r, profile)

        def braking(vals, x):
            if any(y is True for y in _pooled(x, b.get("caveat_facets") or [], set(), track)):
                return UNKNOWN
            speeds = [float(y) for y in _pooled(x, b["speed_facets"], sfb, track) if _is_num(y)]
            vmax = max(speeds) if speeds else None
            speed = min(svn, vmax if vmax is not None else math.inf) if svn is not None else vmax
            if speed is None or speed == math.inf:
                return UNKNOWN
            steep = cx.steepest_gradient(_pooled(x, b.get("gradient_facets") or [], set(), track))
            if decl:
                limits = [y for y in vals if _is_num(y)]
                return cx.declared_outcome(decl, speed, steep, resp, min(limits))[0] if limits else OK
            # the steepest gradient lowers the deceleration (rr:gradientPath, #186)
            d = cx.on_gradient(dec, steep)
            if d <= 0:
                return FAIL
            dist = cx.braking_distance(speed, d, resp)
            return FAIL if any(_is_num(y) and y < dist for y in vals) else OK
        return check(braking)
    if c == "checkOnly":  # the track's value is text: only its specific check says something (_with_check)
        cx._number(v, key)
        return check(lambda vals, x: OK)
    if c in cx._VIOLATES and r.get("term_values"):
        ok = allowed[tuple(sorted(r["facets"]))]
        listed = set(r["term_values"])

        def terms(vals, x):
            s = _strs(vals)
            return OK if s & ok else FAIL if s & listed else UNKNOWN
        return check(terms)
    if c in cx._VIOLATES:
        num = cx._number(v, key)
        bad = _CMP[c]

        def numeric(vals, x):
            nums = [y for y in vals if _is_num(y)]
            if not nums:
                return missing(x)
            return FAIL if any(bad(y, num) for y in nums) else OK
        return check(numeric, head=False)
    vals_ = cx._terms(v, key, r["kind"])
    # a vehicle value that stands for another one (atlas:valueAlias, e.g. ERATV's axle counters)
    vals_ = list(dict.fromkeys(vals_ + [z for y in vals_ for z in cx.stands_for(r, y)]))
    # a vehicle value that also fits other track values (atlas:alsoFits, e.g. gauging GA: GB and GC)
    vals_ = cx.also_fits(r, vals_)
    # and those it may work with (atlas:mayMatch, e.g. PZB of a version not said on PZB 90)
    maybe = {y for x in vals_ for y in (r.get("may_match") or {}).get(x, [])}

    def here(x: Feat) -> set[str]:
        """The track values the vehicle also fits in this track's country (atlas:fitsInCountry)."""
        return {y for fc in r.get("fits_in_country") or [] if fc["value"] in vals_
                and _strs(x.facets.get(fc["facet"]) or []) & set(fc["countries"]) for y in fc["fits"]}

    def compared(vals: list, x: Feat, want: set[str]) -> int:
        there = _strs(vals)
        return OK if there & want or there & here(x) else UNKNOWN if there & maybe else FAIL

    def value_note(x: Feat, want: set[str], but: set[str] = frozenset()) -> str | None:
        """What the detail says where the values alone do not explain the result."""
        there = {y for y in _strs(own(x)[0]) - but if _key(y) not in uv}
        if there & want:
            return None
        if there & here(x):
            country = next(iter(_strs(x.facets.get(r["fits_in_country"][0]["facet"]) or [])))
            return f"The vehicle's system also runs on <{sorted(there & here(x))[0]}> in <{country}>"
        return cx.maybe_message(r, sorted(there), v) if there & maybe else None
    if r.get("options"):
        ok_vals, maybe_vals = cx.option_sets(r, vals_)
        if all(o["any"] for o in r["options"] if o["value"] in vals_):
            return check(lambda vals, x: OK, head=False)
        if c == "in":
            return check(lambda vals, x: OK if _within(vals, ok_vals) else
                         UNKNOWN if _within(vals, ok_vals + maybe_vals) else FAIL)
        oks, maybes = set(ok_vals), set(maybe_vals)
        return check(lambda vals, x: OK if _strs(vals) & oks else UNKNOWN if _strs(vals) & maybes else FAIL)
    if r.get("none_value"):
        vals_ = [y for y in vals_ if y != r["none_value"]] or [r["none_value"]]
    wv = r.get("without_value")
    if wv and wv in vals_:
        own_vals = [y for y in vals_ if y != wv]
        vals_ = own_vals + [y for y in r.get("without_matches") or [] if y not in own_vals]
    if r.get("track_none_values"):
        return _with_track_none(check, r, vals_, by_key, profile, compared, value_note)
    if c == "in":
        return check(lambda vals, x: OK if _within(vals, vals_) else FAIL)
    if all(isinstance(y, str) for y in vals_):
        want = set(vals_)
        pc = check(lambda vals, x: compared(vals, x, want))
        if not maybe and not r.get("fits_in_country"):
            return pc
        return replace(pc, note=lambda x: value_note(x, want) or (pc.note(x) if pc.note else None))
    want_k = {_key(y) for y in vals_}
    return check(lambda vals, x: OK if any(not isinstance(y, dict) and _key(y) in want_k for y in vals) else FAIL)


def _without_limits_for_more(c: PyCheck, facet: str, fld: str, n: float) -> PyCheck:
    """atlas:noLimitFor: the train has n, and a row for more than n says nothing about it (a limit for
    two raised pantographs). Such rows are left out; when none is left, nothing limits the train."""
    def left(vals: list) -> list:
        return [row for row in vals if not (isinstance(row, dict) and _is_num(row.get(fld)) and row[fld] > n)]

    def seen(x: Feat) -> Feat | None:
        rows = [*(x.facets.get(facet) or []), *(x.section.get(facet) or [])]
        kept = left(rows)
        if len(kept) == len(rows):
            return x
        if not kept:
            return None
        return replace(x, facets={**x.facets, facet: left(x.facets.get(facet) or [])},
                       section={**x.section, facet: left(x.section.get(facet) or [])})

    def run(x: Feat) -> tuple[int, list | None]:
        y = seen(x)
        return (OK, None) if y is None else c.run(y)

    def note(x: Feat) -> str | None:
        y = seen(x)
        if y is None:
            return f"The track only has limits for more than {n:g}: they say nothing about this train"
        return c.note(y) if c.note else None
    return replace(c, run=run, note=note)


def _with_track_none(check: Callable, r: dict, picked: list, by_key: dict, profile: dict,
                     compared: Callable[[list, Feat, set[str]], int],
                     value_note: Callable[..., str | None]) -> PyCheck:
    """A rule with atlas:trackNoneValue (class B train protection). A track with a real system is
    compared on it. One that only says "None" does not ask for this system: compatible when it asks
    for no other system of the atlas:anyOf group either (its ETCS level is one a vehicle without ETCS
    runs on), else up to the other systems' rules (NOT_ASKED)."""
    none = set(r["track_none_values"])
    want = {y for y in picked if y not in none}
    others = [x for x in by_key.values() if x["key"] != r["key"] and x.get("without_matches")
              and r.get("any_of") and x.get("any_of") == r["any_of"]]

    def values(rule: dict, x: Feat) -> set[str]:
        vals = _pooled(x, rule["facets"], set(rule.get("section_facets") or []), r["applies_to"] == "track")
        return _strs(vals + _implied_of(rule, x.facets)) - _strs(rule.get("unknown_values") or [])

    def asks_none(x: Feat) -> bool:
        own = values(r, x)
        return bool(own) and own <= none

    def nothing_else(x: Feat) -> bool:
        return all((vs := values(o, x)) and vs <= set(o["without_matches"]) for o in others)

    def compare(vals: list, x: Feat) -> int:
        real = _strs(vals) - none
        if real:
            return compared(sorted(real), x, want)
        return OK if nothing_else(x) else NOT_ASKED

    known = all(not cx.is_empty(profile.get(o["key"])) for o in others)
    ask = " and ".join(o["label"] for o in others if cx.is_empty(profile.get(o["key"])))

    def why(x: Feat) -> str | None:
        if not asks_none(x):
            return value_note(x, want, none)
        more = "" if known or nothing_else(x) else f". Whether it asks for another system is unknown: fill in {ask}"
        return r["track_none_reason"] + more
    return replace(check(compare), note=why, asks_none=asks_none, others_known=known)


def settled(c: PyCheck, res: int) -> int:
    """A check's own result as shown: a system the track does not ask for is fine, unless the
    vehicle has no value for the system that decides then."""
    return res if res != NOT_ASKED else OK if c.others_known else UNKNOWN


def effective(c: PyCheck, raw: int) -> int:
    if c.bypass:
        return OK
    return CONDITIONS if raw == FAIL and conditional(c) else raw


def conditional(c: PyCheck) -> bool:
    """A failure of this check leaves the vehicle compatible with conditions (rinf-atlas#163)."""
    return c.category == "operational" or c.derogable


def condition(c: PyCheck) -> str:
    """What a failed conditional check asks for, in words."""
    if c.category == "operational":
        return "Compatible with conditions: an operational condition the railway undertaking handles in its planning"
    return "Compatible with conditions: needs an exceptional transport request to the infrastructure manager"


def alternatives(checks: list[PyCheck], results: list[int]) -> dict[str, tuple[int, str]]:
    """Per atlas:anyOf group the best result of its alternatives and the check that gave it (e.g.
    ETCS or class B train protection: a track with either system the vehicle has passes). An
    alternative is the checks with the same atlas:allOf key (e.g. the ETCS level and the ETCS
    system compatibility) and counts as the worst of them: that check is the one returned.
    A system the track does not ask for (NOT_ASKED) is no alternative: the others decide, and the
    group is at best unknown when the vehicle has no value for them."""
    branch: dict[tuple[str, str], tuple[int, str]] = {}
    for c, res in zip(checks, results):
        if c.any_of and res != NOT_ASKED:
            k = (c.any_of, c.all_of or c.key)
            if k not in branch or RANK[res] > RANK[branch[k][0]]:
                branch[k] = (res, c.key)
    best: dict[str, tuple[int, str]] = {}
    for (g, _), (res, key) in branch.items():
        if g not in best or RANK[res] < RANK[best[g][0]]:
            best[g] = (res, key)
    for c, res in zip(checks, results):
        if c.any_of and res == NOT_ASKED:
            own = settled(c, res)
            if c.any_of not in best or not c.others_known and RANK[own] > RANK[best[c.any_of][0]]:
                best[c.any_of] = (own, c.key)
    return best


def combined(checks: list[PyCheck], results: list[int]) -> int:
    """The worst of the effective results, each atlas:anyOf group counting as its best check."""
    best = alternatives(checks, results)
    return _worst(best[c.any_of][0] if c.any_of else settled(c, res) for c, res in zip(checks, results))


def result_of(checks: list[PyCheck], x: Feat) -> int:
    return combined(checks, [effective(c, c.run(x)[0]) for c in checks])


# ---------- statuses ----------
def _feat(idx: Index, cls: str, iri: str, sol: str | None) -> Feat:
    return Feat(idx.track.get(cls, {}).get(iri, {}), idx.section.get(sol, {}) if sol and idx.uses_section else {},
                {lc: [idx.linked[lc].get(x, {}) for x in idx.links_of[lc].get(iri, [])] for lc in idx.links_of})


def _same(x: Feat) -> tuple:
    """A key of what a check reads, by identity: _load_facets gives features with the same values
    one shared dict, so the same dicts mean the same values (as _sig, without serialising them;
    two equal dicts that are not the same object only cost an extra evaluation)."""
    def ref(fs: dict) -> int:
        return id(fs) if fs else 0
    return (ref(x.facets), ref(x.section),
            tuple(sorted((lc, tuple(sorted(ref(t) for t in ts))) for lc, ts in x.linked.items() if ts)))


def _sig(x: Feat) -> str:
    """A key of what a check reads (values in a canonical order)."""
    def canon(fs: dict[str, list]):
        return sorted((k, sorted((json.dumps(v, sort_keys=True) for v in vs))) for k, vs in fs.items() if vs)
    return json.dumps([canon(x.facets), canon(x.section),
                       sorted((lc, sorted(json.dumps(canon(t)) for t in ts)) for lc, ts in x.linked.items() if ts)])


def ranges(idx: Index, checks: list[PyCheck], one: str | None = None) -> dict[str, tuple[int, int]]:
    """{section IRI: (status, worst)}: per section the best and the worst of its tracks (each the
    worst of its track checks, alternatives (atlas:anyOf) counting as their best; unknown without
    tracks), each combined with the section checks (the worst of the two). The status is the best:
    a section is as good as its best track. Where the worst differs, only some of its tracks have
    that status (rinf-atlas#165): a train in normal operation uses the track of its direction."""
    track = [c for c in checks if c.applies_to == "track"]
    section = [c for c in checks if c.applies_to == "section"]
    memo: dict[int, int] = {}

    def combo(i: int) -> int:
        w = memo.get(i)
        if w is None:
            x = idx.combos[i]
            w = memo[i] = result_of(track, x)
        return w
    out: dict[str, tuple[int, int]] = {}
    for s in ([one] if one else idx.sections):
        best = worst = OK
        if track:
            ids = idx.combos_of.get(s)
            if ids:
                rs = [combo(i) for i in ids]
                best, worst = _best(rs), _worst(rs)
            else:
                best = worst = UNKNOWN
        if section:
            sr = result_of(section, Feat(idx.section.get(s, {})))
            best, worst = _worst((best, sr)), _worst((worst, sr))
        out[s] = (best, worst)
    return out


def op_ranges(idx: Index, checks: list[PyCheck], ops: list[str]) -> dict[str, tuple[int, int] | None]:
    """{operational point IRI: (best, worst) of its tracks, or None without indexed tracks}
    (rinf-atlas#165). Only the track checks: the section checks are about sections of line."""
    track = [c for c in checks if c.applies_to == "track"]
    memo: dict[int, int] = {}
    out: dict[str, tuple[int, int] | None] = {}
    for op in ops:
        ids = idx.op_combos_of.get(op)
        if not ids or not track:
            out[op] = None
            continue
        rs = []
        for i in ids:
            if i not in memo:
                memo[i] = result_of(track, idx.combos[i])
            rs.append(memo[i])
        out[op] = (_best(rs), _worst(rs))
    return out


def statuses(idx: Index, checks: list[PyCheck], one: str | None = None) -> dict[str, int]:
    """{section IRI: status} (status_sql): the best of its tracks, see ranges."""
    return {s: b for s, (b, _) in ranges(idx, checks, one).items()}


# ---------- endpoints ----------
def _profile_of(cdef: dict, req: cx.CompatRequest) -> tuple[dict, dict | None]:
    if req.train is None:
        return req.profile, None
    try:
        return cx.combine(cdef["rules"], req.train)
    except cx.ProfileError as e:
        raise HTTPException(400, f"bad train: {e}")


def _compile(cdef: dict, profile: dict) -> tuple[list[PyCheck], list[str]]:
    try:
        checks, ignored = compile_profile(cdef["rules"], profile)
    except cx.ProfileError as e:
        raise HTTPException(400, f"bad profile: {e}")
    if not checks:
        raise HTTPException(400, "the profile has no characteristic filled in that a rule checks")
    return checks, ignored


def code_lists(env: str, d: dict, cdef: dict) -> dict[str, list[str]]:
    """Per terms rule, every concept of its facets' code lists (worker compat_code_lists)."""
    def load():
        out = {}
        for r in cdef["rules"]:
            if r["kind"] != "terms" or r.get("options") or r["constraint"] in ("input", "requires", "record",
                                                                                 "brakingDistance"):
                continue
            preds = set()
            for fk in r["facets"]:
                f = next((x for x in d["facets"] if x["key"] == fk and x.get("path")), None)
                last = re.findall(r"<([^<>]+)>", f["path"]) if f else []
                if last and " " not in last[-1]:
                    preds.add(last[-1])
            if not preds:
                continue
            q = f"""SELECT DISTINCT ?c WHERE {{ VALUES ?p {{ {' '.join(f'<{p}>' for p in sorted(preds))} }}
  ?p <http://data.europa.eu/949/inSkosConceptScheme> ?s . ?c <http://www.w3.org/2004/02/skos/core#inScheme> ?s .
  FILTER NOT EXISTS {{ ?c <http://www.w3.org/2002/07/owl#deprecated> true }} }}"""
            iris = sorted({x["c"]["value"] for x in m.select(env, q) if x["c"]["type"] == "uri"})
            if iris:
                out[r["key"]] = iris
        return out
    return m.cached(("code-lists", env, p2.data_version(env)), 3600, load)


def _distinct(idx: Index, cdef: dict, r: dict) -> list[tuple[dict, int]]:
    """The facets dicts of the features valid today a rule compares, each once with how many share
    it (features with the same values share one dict), kept on the index per kind of feature."""
    kind = ("linked", r["linked_class"]) if r.get("linked_class") else ("track",) if r["applies_to"] == "track" else ("section",)
    hit = idx.distinct.get(kind)
    if hit is not None:
        return hit
    if r.get("linked_class"):
        feats = idx.linked.get(r["linked_class"], {})
    elif r["applies_to"] == "track":
        # each track once, also when it is indexed under a broader class too (running track, track)
        feats = {iri: fs for cls in reversed(cdef["track_classes"]) for iri, fs in idx.track.get(cls, {}).items()}
    else:
        feats = {s: idx.section.get(s, _EMPTY) for s in idx.sections}
    by_id: dict[int, list] = {}
    for iri, fs in feats.items():
        if iri in idx.outside:
            continue
        # every dict here lives in the index, so its id stays its own
        e = by_id.get(id(fs))
        if e is None:
            by_id[id(fs)] = [fs, 1]
        else:
            e[1] += 1
    hit = idx.distinct[kind] = [(fs, w) for fs, w in by_id.values()]
    return hit


def _counts(idx: Index, cdef: dict, r: dict) -> tuple[list[dict], int]:
    """[{value, n}] over the features the rule compares (1.x facet_cache) and how many have none."""
    n: dict = defaultdict(int)
    first: dict = {}
    without = 0
    for fs, w in _distinct(idx, cdef, r):
        has = False
        for fk in r["facets"]:
            for v in fs.get(fk) or []:
                has = True
                if isinstance(v, dict):
                    continue
                n[_key(v)] += w
                first.setdefault(_key(v), v)
        without += 0 if has else w
    return [{"value": first[k], "n": c} for k, c in n.items()], without


RULE_FIELDS = ("key", "label", "comment", "path", "constraint", "kind", "datatype", "unit", "facets", "applies_to",
               "when_missing", "none_value", "none_from", "missing_reason", "without_value", "without_label",
               "without_matches", "track_none_values", "track_none_reason", "term_values", "path_factor", "implied", "options", "record", "record_filter",
               "braking", "linked_class", "combine_over", "group", "vehicle_default", "length_from", "any_of",
               "aliases", "also_fits", "fits_in_country", "may_match", "maybe_message", "not_applicable_rule", "all_of", "unknown_values", "check", "category", "derogable",
               "technical_unless", "not_applicable_when", "not_applicable_reason", "estimate_without", "estimate_note")


@router.get("/api/compatibility/rules")
def compatibility_rules(env: str):
    """The characteristics a vehicle profile can fill, with the values the infrastructure has
    for the facets each one is compared with (for pickers). As 1.x. Kept per index (the warm-up
    reads it with the index): counting over every track takes seconds on all of PROD."""
    m._env(env)
    idx = index(env)
    return m.cached(("compat-rules", env, idx.version), 24 * 3600, lambda: _rules(env, idx))


def _rules(env: str, idx: Index) -> dict:
    d = m.defs(env)
    cdef = compat_def(env)
    lists = code_lists(env, d, cdef)
    out, iris = [], set()
    for r in cdef["rules"]:
        classes = ([r["linked_class"]] if r.get("linked_class") else cdef["track_classes"] if r["applies_to"] == "track"
                   else [cdef["section_class"]])
        rows, without = _counts(idx, cdef, r)
        item = json.loads(json.dumps({k: r.get(k) for k in RULE_FIELDS}))
        item["combine_by"] = cx.combine_by(r)
        item["combine_text"] = cx.combine_phrase(r)
        if r.get("options"):
            counts = {_key(x["value"]): x["n"] for x in rows}
            for o in item["options"]:
                o["count"] = sum(counts.values()) if o.get("any") else sum(counts.get(_key(mm), 0) for mm in o["matches"])
            iris |= {mm for o in r["options"] for mm in o["matches"] + o["maybe"] if isinstance(mm, str)}
            out.append(item)
            continue
        if r["constraint"] in ("input", "record", "brakingDistance", "checkOnly"):
            item["range"] = None
            out.append(item)
            continue
        item["section_facets"] = r.get("section_facets") or []
        item["infra"] = r.get("infra") or [{"key": fk, "label": fk, "path": None, "classes": classes} for fk in r["facets"]]
        item["source"] = r.get("source") or None
        if r["kind"] == "number" and r.get("term_values"):
            tv = r["term_values"]
            nums = [tv[x["value"]] for x in rows if isinstance(x["value"], str) and x["value"] in tv]
            item["range"] = {"min": min(nums) if nums else None, "max": max(nums) if nums else None,
                             "count": sum(x["n"] for x in rows if isinstance(x["value"], str) and x["value"] in tv)}
            iris |= set(tv)
        elif r["kind"] == "number":
            nums = [float(x["value"]) for x in rows if _is_num(x["value"])]
            item["range"] = {"min": min(nums) if nums else None, "max": max(nums) if nums else None,
                             "count": sum(x["n"] for x in rows)}
        else:
            vals = sorted(rows, key=lambda x: (-x["n"], str(x["value"])))[:TERMS_LIMIT]
            if r.get("none_value"):
                vals = [{"value": r["none_value"], "n": without, "none": True}] + vals
            if r.get("without_value"):
                wv, wm = r["without_value"], set(r.get("without_matches") or [])
                n = sum(x["n"] for x in rows if isinstance(x["value"], str) and x["value"] in wm)
                vals = [{"value": wv, "n": n, "without": True}] + [x for x in vals if x["value"] != wv]
            seen = {x["value"] for x in vals if not isinstance(x["value"], bool)}
            vals += [{"value": x, "n": 0} for x in lists.get(r["key"], [])
                     if x not in seen and x not in (r.get("aliases") or {})]
            # values that say nothing (atlas:unknownValue) are no choice for a vehicle
            uv = {_key(y) for y in r.get("unknown_values") or []}
            # "None" can be in several code lists: one of them is enough to choose from
            uv |= {_key(y) for y in (r.get("track_none_values") or [])[1:]}
            vals = [x for x in vals if _key(x["value"]) not in uv]
            item["values"] = vals
            iris |= {x["value"] for x in vals if isinstance(x["value"], str)}
        out.append(item)
    labels = p2.labels(env, iris | {r["none_value"] for r in cdef["rules"] if r.get("none_value")}
                       | {x for r in cdef["rules"] for x in (r.get("without_matches") or [])
                          + [y for y in r.get("unknown_values") or [] if isinstance(y, str)]}
                       | {x for r in cdef["rules"] for a in r.get("aliases") or {} for x in [a, *cx.stands_for(r, a)]}
                       | {x for r in cdef["rules"] for x in r.get("track_none_values") or []}
                       | {x for r in cdef["rules"] for a, bs in (r.get("also_fits") or {}).items() for x in [a, *bs]}
                       | {x for r in cdef["rules"] for a, bs in (r.get("may_match") or {}).items() for x in [a, *bs]}
                       | {x for r in cdef["rules"] for f in r.get("fits_in_country") or []
                          for x in [f["value"], *f["fits"], *f["countries"]]})
    class_labels = {c["class"]: c["label"] for c in d["classes"]}
    by_key = {r["key"]: r for r in cdef["rules"]}
    for r, item in zip(cdef["rules"], out):
        for v in item.get("values", []):
            x = v["value"]
            v["label"] = (r["without_label"] if v.get("without") and r.get("without_label")
                          else labels.get(x, m._local(x)) if isinstance(x, str) else ("Yes" if x is True else "No"))
            v["count"] = v.pop("n")
        item["explanation"] = cx.explain_rule(r, by_key, cdef["track_classes"], cdef["section_class"],
                                              labels, class_labels)
    return {"track_classes": cdef["track_classes"], "section_class": cdef["section_class"],
            "class_labels": {k: class_labels.get(k, k) for k in cdef["track_classes"] + [cdef["section_class"]]},
            "rules": out}


@router.post("/api/compatibility/combine")
def compatibility_combine(req: cx.CombineRequest):
    """A train's vehicles combined into one profile, and where each value comes from (as 1.x).
    The rules are those of the first environment (every environment has the same shapes)."""
    cdef = compat_def(next(iter(m._envs)))
    try:
        profile, sources = cx.combine(cdef["rules"], req.train)
    except cx.ProfileError as e:
        raise HTTPException(400, f"bad train: {e}")
    return {"profile": profile, "sources": sources}


_results: dict[str, dict] = {}


@router.post("/api/compatibility")
def compatibility(req: cx.CompatRequest):
    """Status of every section of line for a vehicle profile (or a train): IRIs per colour.
    The ids are the sections' IRIs (TripleTrail tiles carry the `iri`)."""
    m._env(req.env)
    cdef = compat_def(req.env)
    profile, sources = _profile_of(cdef, req)
    checks, ignored = _compile(cdef, profile)
    idx = index(req.env)
    ckey = json.dumps([req.env, idx.version, req.validity, profile], sort_keys=True)
    hit = _results.get(ckey)
    if hit is None:
        ids: dict[str, list[str]] = {c: [] for c in COLOURS}
        # sections where only some tracks have the status, by the colour of their worst track
        some: dict[str, list[str]] = {c: [] for c in COLOURS}
        for s, (st, worst) in ranges(idx, checks).items():
            if not validity2.in_scope(idx.outside, s, req.validity):
                continue
            ids[STATUS[st]].append(s)
            if worst != st:
                some[STATUS[worst]].append(s)
        some = {k: v for k, v in some.items() if v}
        hit = {"env": req.env, "version": hashlib.sha1(idx.version.encode()).hexdigest()[:12],
               "checked": [c.key for c in checks], "ignored": ignored,
               "counts": {k: len(v) for k, v in ids.items()}, **ids,
               "some_tracks": some, "some_tracks_count": sum(len(v) for v in some.values())}
        if len(_results) > 200:
            _results.clear()
        _results[ckey] = hit
    return {**hit, "profile": profile, "sources": sources} if sources is not None else hit


class PointsRequest(cx.CompatRequest):
    iris: list[str] = Field(default_factory=list, max_length=5000)


@router.post("/api/compatibility/points")
def compatibility_points(req: PointsRequest):
    """Status of operational points from their tracks and sidings (rinf-atlas#165), for the
    route view of the line profile: {iri: {status, worst?}} or {iri: null} without indexed tracks."""
    m._env(req.env)
    cdef = compat_def(req.env)
    profile, _ = _profile_of(cdef, req)
    checks, _ = _compile(cdef, profile)
    idx = index(req.env)
    out: dict[str, dict | None] = {}
    for op, rg in op_ranges(idx, checks, list(dict.fromkeys(req.iris))).items():
        if rg is None:
            out[op] = None
            continue
        best, worst = rg
        out[op] = {"status": STATUS[best], "tracks": idx.op_tracks.get(op, 0)}
        if worst != best:
            out[op]["worst"] = STATUS[worst]
    return {"env": req.env, "points": out}


@router.post("/api/compatibility/explain")
def compatibility_explain(req: cx.ExplainRequest):
    """Why one section of line has its status: each characteristic per track (and section)."""
    m._env(req.env)
    env = req.env
    cdef = compat_def(env)
    profile, sources = _profile_of(cdef, req)
    checks, ignored = _compile(cdef, profile)
    iri = req.iri or (str(req.id) if req.id is not None else None)
    if not iri:
        raise HTTPException(400, "iri or id required")
    idx = index(env)
    if iri not in set(idx.sections):
        raise HTTPException(404, f"not an indexed {cdef['section_class']}")
    status, worst_status = ranges(idx, checks, iri)[iri]
    track = [c for c in checks if c.applies_to == "track"]
    section = [c for c in checks if c.applies_to == "section"]
    rules = {r["key"]: r for r in cdef["rules"]}

    def facet_values(x: Feat, rule: dict, keys: list[str]) -> list:
        fb = set(rule.get("section_facets") or [])
        vals = [y for fk in keys for y in (x.facets.get(fk) or (x.section.get(fk, []) if fk in fb else []))]
        if keys != rule["facets"]:
            return vals
        return vals + [y for y in _implied_of(rule, x.facets) if y not in vals]

    def results(x: Feat, cs: list[PyCheck]) -> tuple[list[dict], int]:
        out = []
        row = {"facets": x.facets, "section_facets": x.section}
        runs = [c.run(x) for c in cs]
        effs = [effective(c, raw) for c, (raw, _) in zip(cs, runs)]
        best = alternatives(cs, effs)
        by_check = {c.key: c for c in cs}
        for c, (raw, other), eff in zip(cs, runs, [settled(c, e) for c, e in zip(cs, effs)]):
            rule = rules[c.key]
            vals = other if other is not None else facet_values(x, rule, rule["facets"])
            alt = best.get(c.any_of) if c.any_of else None
            item = {"key": c.key, "result": RESULT[eff], "values": vals, "category": c.category,
                    "derogable": c.derogable}
            nr = cx.none_rule(rule, rules)
            if alt and RANK[alt[0]] < RANK[eff]:
                # another system of the vehicle does it (e.g. class B where it has no ETCS level)
                item["result"], item["own_result"], item["alternative"] = RESULT[alt[0]], RESULT[eff], alt[1]
                al = rules[alt[1]].get("label") or alt[1]
                none = by_check[alt[1]].asks_none
                item["note"] = ("Not needed: the track asks for no train protection" if alt[0] == OK and none and none(x)
                                else f"Not needed: compatible through {al}" if alt[0] == OK
                                else f"Not compatible on its own; {al} is unknown")
            elif not vals and nr and rule.get("missing_reason") and not facet_values(x, nr, nr["facets"]):
                item["note"] = rule["missing_reason"]
            elif c.bypass and raw != OK:
                item["bypass"] = nr["none_value"]
            else:
                note = (c.note(x) if c.note else None) or cx.check_note(rule, row, profile, vals, raw, rules)
                uv = {_key(y) for y in rule.get("unknown_values") or []}
                if not note and vals and uv and all(not isinstance(y, dict) and _key(y) in uv for y in vals):
                    note = "Not defined by the infrastructure manager: counts as no value"
                if note:
                    item["note"] = note
            if eff == CONDITIONS:
                item["condition"] = condition(c)
            src = (sources or {}).get(c.key)
            if src and req.train is not None:
                item["source"] = {"entered": bool(src.get("entered")), "text": cx.combine_phrase(rule),
                                  "from": [req.train.vehicles[g].name or f"vehicle {g + 1}" for g in src["from"]]}
            out.append(item)
        return out, combined(cs, effs)

    tracks = []
    if track:
        # each track once, under its most specific class (a running track is a track too)
        members = idx.tracks_of.get(iri, [])
        broader = idx.broader
        best: dict[str, str] = {}
        for cls, t in members:
            if t not in best or best[t] in broader:
                best[t] = cls
        # the direction a track is run in, where RINF says (rinf-atlas#165): a label only
        d = m.defs(env)
        fd = p2._facet(d, p2.DIRECTION_KEY, cdef["track_classes"])
        dirs = p2.facet_values(env, list(best), [fd]) if fd and best else {}
        dir_of = {t: (v.get(p2.DIRECTION_KEY) or [None])[0] for t, v in dirs.items()}
        lab = p2.labels(env, set(best) | {x for x in dir_of.values() if isinstance(x, str)})
        for t, cls in best.items():
            res, worst = results(_feat(idx, cls, t, iri), track)
            dv = dir_of.get(t)
            tracks.append({"id": t, "iri": t, "label": lab.get(t), "class": cls, "status": STATUS[worst],
                           "direction": (lab.get(dv) or m._local(dv)) if isinstance(dv, str) else None,
                           "results": res})
        tracks.sort(key=lambda x: (x["label"] or "", x["iri"], x["class"]))
    sec = results(Feat(idx.section.get(iri, {})), section)[0] if section else []
    vals = {y for t in tracks for x in t["results"] for y in x["values"] if isinstance(y, str)}
    vals |= {y for x in sec for y in x["values"] if isinstance(y, str)}
    vals |= {x["bypass"] for t in tracks for x in t["results"] if x.get("bypass")}
    vals |= {y for t in tracks for x in t["results"] for r in x["values"] if isinstance(r, dict)
             for y in r.values() if isinstance(y, str)}
    # a note names a value by its IRI, as <IRI>
    vals |= {y for x in [*(x for t in tracks for x in t["results"]), *sec] for y in _NAMED.findall(x.get("note") or "")}
    labels = p2.labels(env, vals)

    def record_label(rec: dict) -> str:
        def one(y):
            if isinstance(y, bool):
                return "yes" if y else "no"
            if isinstance(y, str):
                return labels.get(y) or y
            return f"{y:g}" if isinstance(y, float) else str(y)
        return ", ".join(f"{k} {one(y)}" for k, y in rec.items())

    def lab(res: list[dict]) -> None:
        for x in res:
            if x.get("bypass"):
                x["note"] = f"Compatible in “{labels.get(x['bypass'], m._local(x['bypass']))}” mode"
            if x.get("note"):
                x["note"] = _NAMED.sub(lambda y: labels.get(y[1], m._local(y[1])), x["note"])
            x["values"] = [{"value": dict(y) if isinstance(y, dict) else y,
                            "label": labels.get(y, m._local(y)) if isinstance(y, str)
                            else record_label(y) if isinstance(y, dict)
                            else ("Yes" if y is True else "No" if y is False else str(y))} for y in x["values"]]
    for t in tracks:
        lab(t["results"])
    lab(sec)
    out = {"iri": iri, "id": iri, "status": STATUS[status], "checked": [c.key for c in checks],
           "ignored": ignored, "section": sec, "tracks": tracks}
    if worst_status != status:
        # only some tracks (rinf-atlas#165): how many have the section's status, and the worst
        out["some_tracks"] = {"worst": STATUS[worst_status], "tracks": len(tracks),
                              "with_status": sum(RANK[CODE_OF[t["status"]]] <= RANK[status] for t in tracks)}
    if sources is not None:
        out["profile"] = profile
    return out


@router.get("/api/compatibility/index")
def compatibility_index(env: str):
    """What the vehicle check has read of an environment (for monitoring the load)."""
    m._env(env)
    idx = index(env)
    return {"version": hashlib.sha1(idx.version.encode()).hexdigest()[:12], "load_seconds": idx.loaded_s,
            "sections": len(idx.sections), "tracks": {c: len(v) for c, v in idx.track.items()},
            "linked": {c: len(v) for c, v in idx.linked.items()},
            "section_links": sum(len(v) for v in idx.tracks_of.values()),
            "operational_points": len(idx.op_tracks), "op_links": sum(idx.op_tracks.values())}
