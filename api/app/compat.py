"""Vehicle compatibility: compile the rules of shapes/compatibility.ttl and a vehicle profile
into checks, which app2.compat2 evaluates over TripleTrail's values. The checks still carry
1.x's SQL of each comparison (`Check.sql`), unused since 2.0.

Every rule plugs the vehicle's value(s) into a SHACL constraint component that is
applied to the infrastructure values of one or more facets. Per track (or section)
and characteristic the result is 0 = compatible, 1 = unknown (no value indexed),
2 = not compatible. See docs/DESIGN.md for the aggregation to sections of line.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from .query import Validity

OK, UNKNOWN, FAIL = 0, 1, 2
STATUS = {OK: "green", UNKNOWN: "yellow", FAIL: "red"}
RESULT = {OK: "ok", UNKNOWN: "unknown", FAIL: "fail"}

# jsonpath filter that finds an infrastructure value violating the constraint
_VIOLATION = {"minInclusive": "<", "maxInclusive": ">", "minExclusive": "<=", "maxExclusive": ">="}
# the same, as a test on (infrastructure value, vehicle value)
_VIOLATES = {"minInclusive": lambda i, v: i < v, "maxInclusive": lambda i, v: i > v,
             "minExclusive": lambda i, v: i <= v, "maxExclusive": lambda i, v: i >= v}


class TrainVehicle(BaseModel):
    name: str = ""
    count: int = Field(1, ge=1, le=500)
    # leading (its cab leads the train), pantograph (it runs with a pantograph raised)
    roles: list[str] = Field(default_factory=list)
    values: dict[str, Any] = Field(default_factory=dict)


class Train(BaseModel):
    """A train: its vehicles front to back (identical ones grouped with a count) and the
    values entered for the whole train (combine_over "train", or overriding a combination)."""
    name: str = ""
    vehicles: list[TrainVehicle] = Field(min_length=1, max_length=200)
    values: dict[str, Any] = Field(default_factory=dict)


class CompatRequest(BaseModel):
    env: str
    # characteristic key -> value(s); missing, null or empty = not checked
    profile: dict[str, Any] = Field(default_factory=dict)
    # instead of a profile: a train, combined into one (see combine)
    train: Train | None = None
    # the sections of line to give a status (app2/validity2.py)
    validity: Validity = "today"


class CombineRequest(BaseModel):
    train: Train


class ExplainRequest(CompatRequest):
    iri: str | None = None
    id: int | None = None


class ProfileError(ValueError):
    pass


@dataclass
class Check:
    key: str
    applies_to: str
    sql: str
    params: list = field(default_factory=list)
    # The vehicle can do without the system this rule checks (it has the rule's "none"
    # value, e.g. not electrified, here or in its none_from rule): every track is then
    # compatible for this rule, whatever the comparison (sql, kept for the detail) gives.
    bypass: bool = False
    # SQL of the compared values when they are not simply the rule's facets (values of
    # linked features, a record filter), for the detail; with its params.
    values_sql: str | None = None
    values_params: list = field(default_factory=list)

    @property
    def status(self) -> tuple[str, list]:
        """The SQL and params of the result that counts (bypass: always compatible)."""
        return (str(OK), []) if self.bypass else (self.sql, list(self.params))


def effective(check: Check, raw: int) -> int:
    return OK if check.bypass else raw


def _values(fk: str, alias: str, fallback: bool) -> tuple[str, list]:
    """The infrastructure values of facet fk as a jsonb array: the track's, or (fallback)
    its section's when the track has none. The section is alias s in track queries."""
    if fallback and alias == "f":
        return "coalesce(f.facets -> %s, s.facets -> %s, '[]'::jsonb)", [fk, fk]
    return f"coalesce({alias}.facets -> %s, '[]'::jsonb)", [fk]


def _pooled(facets: list[str], alias: str, fallback: set[str] = frozenset()) -> tuple[str, list]:
    parts, params = [], []
    for fk in facets:
        sql, p = _values(fk, alias, fk in fallback)
        parts.append(sql)
        params += p
    return "(" + " || ".join(parts) + ")", params


def _implied(rule: dict, alias: str) -> tuple[str, list]:
    """rule.implied as SQL appended to the pooled values: the value a track counts as
    having when another facet has a given value (e.g. ETCS not applicable -> level N)."""
    parts, params = [], []
    for x in rule.get("implied") or []:
        parts.append(f" || CASE WHEN coalesce({alias}.facets -> %s, '[]'::jsonb) ? %s "
                     f"THEN jsonb_build_array(%s::jsonb) ELSE '[]'::jsonb END")
        params += [x["facet"], x["when"], json.dumps(x["value"])]
    return "".join(parts), params


def implied_values(rule: dict, facets: dict) -> list:
    """The values rule.implied adds for a feature with these facets (as _implied)."""
    return [x["value"] for x in rule.get("implied") or [] if x["when"] in (facets.get(x["facet"]) or [])]


def none_accepted(rule: dict, by_key: dict[str, dict], profile: dict[str, Any]) -> bool:
    """Whether the vehicle runs where the rule's system is absent: it has the "none"
    value (e.g. not electrified) for this rule or for the rule named by none_from."""
    src = by_key.get(rule.get("none_from") or "") or rule
    nv = src.get("none_value")
    v = profile.get(src["key"])
    return bool(nv) and not is_empty(v) and nv in (v if isinstance(v, list) else [v])


def none_rule(rule: dict, by_key: dict[str, dict]) -> dict | None:
    """The rule whose facets tell whether the system is absent on a track (e.g. the
    energy supply rule for the contact line), or None when missing data is just unknown."""
    if rule.get("none_from"):
        return by_key[rule["none_from"]]
    if rule.get("none_value") or rule.get("when_missing") in ("incompatible", "not_applicable"):
        return rule
    return None


def _number(v: Any, key: str) -> float:
    if isinstance(v, list):
        if len(v) != 1:
            raise ProfileError(f"{key}: expected one number")
        v = v[0]
    if isinstance(v, bool):
        raise ProfileError(f"{key}: expected a number")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ProfileError(f"{key}: expected a number, got {v!r}") from None
    if not math.isfinite(f):
        raise ProfileError(f"{key}: expected a finite number")
    return f


def _terms(v: Any, key: str, kind: str) -> list:
    vals = v if isinstance(v, list) else [v]
    out = []
    for x in vals:
        if kind == "boolean" and not isinstance(x, bool):
            raise ProfileError(f"{key}: expected true or false")
        if kind == "terms" and not isinstance(x, str):
            raise ProfileError(f"{key}: expected IRIs or strings")
        if x not in out:
            out.append(x)
    return out


def is_empty(v: Any) -> bool:
    return v is None or v == "" or (isinstance(v, list) and not [x for x in v if x is not None and x != ""])


def stands_for(rule: dict, v: Any) -> list:
    """What a vehicle value is compared as: the values it stands for (atlas:valueAlias), else itself."""
    found = (rule.get("aliases") or {}).get(v) if isinstance(v, str) else None
    return [v] if not found else [found] if isinstance(found, str) else list(found)


def option_sets(rule: dict, picked: list) -> tuple[list[str], list[str]]:
    """The track values the vehicle's option(s) of a rule are compatible with, and those that
    make the result unknown (e.g. "allowed under conditions"). Several options (a train
    whose vehicles picked different ones): a value must suit every one of them."""
    by_value = {o["value"]: o for o in rule.get("options") or []}
    ok: set[str] | None = None
    maybe: set[str] | None = None
    every = {x for o in by_value.values() for x in o["matches"] + o["maybe"]}
    for v in dict.fromkeys(y for v in picked for y in stands_for(rule, v)):  # a saved profile's old value (#188)
        o = by_value.get(v)
        if o is None:
            raise ProfileError(f"{rule['key']}: {v!r} is not one of the options")
        m = every if o.get("any") else set(o["matches"])
        ok = m if ok is None else ok & m
        maybe = m | set(o["maybe"]) if maybe is None else maybe & (m | set(o["maybe"]))
    ok, maybe = ok or set(), maybe or set()
    return sorted(ok), sorted(maybe - ok)


def _linked(rule: dict, fk_sql: str, params: list) -> tuple[str, list]:
    """The values of the features of rule.linked_class linked to track f ("part of", e.g. its
    tunnels), with their implied values, as one jsonb array."""
    imp, imp_p = _implied(rule, "t")
    sql = (f"(SELECT coalesce(jsonb_agg(e.v), '[]'::jsonb) FROM feature_link lk "
           f"JOIN feature t ON t.env = lk.env AND t.iri = lk.iri AND t.class = lk.class "
           f"CROSS JOIN LATERAL jsonb_array_elements({fk_sql}{imp}) e(v) "
           f"WHERE lk.env = f.env AND lk.rule = 'from' AND lk.class = %s AND lk.target = f.iri)")
    return sql, params + imp_p + [rule["linked_class"]]


def _has_linked(rule: dict) -> tuple[str, list]:
    return ("EXISTS (SELECT 1 FROM feature_link lk WHERE lk.env = f.env AND lk.rule = 'from' "
            "AND lk.class = %s AND lk.target = f.iri)", [rule["linked_class"]])


def _num_sql(v: float) -> str:
    """A number for a jsonpath or SQL literal (finite, from _number)."""
    return repr(float(v))


def _record_row_ok(rule: dict, by_key: dict[str, dict], profile: dict[str, Any], alias: str) -> tuple[str, list]:
    """SQL condition on one record row (jsonb alias) that holds when the row's fields satisfy
    the vehicle's values; a field the row or the vehicle lacks is not checked."""
    conds, params = [], []
    for fx in rule["record"]["fields"]:
        v = profile.get(fx["characteristic"])
        if is_empty(v):
            continue
        num = _number(v, fx["characteristic"])
        op = {"minInclusive": ">=", "maxInclusive": "<=", "minExclusive": ">", "maxExclusive": "<"}[fx["constraint"]]
        conds.append(f"({alias} -> %s IS NULL OR ({alias} ->> %s)::numeric {op} {_num_sql(num)})")
        params += [fx["field"], fx["field"]]
    return (" AND ".join(conds) or "true"), params


def check_hits(rule: dict, facets: dict[str, list]) -> list:
    """The track's values on the facets of the rule's specific check (atlas:checkFacet), other
    than the atlas:checkIgnore values: any of them makes a compatible track unknown."""
    chk = rule.get("check")
    if not chk:
        return []
    ignore = {json.dumps(x) for x in chk.get("ignore") or []}
    return [v for fk in chk["facets"] for v in facets.get(fk) or [] if json.dumps(v) not in ignore]


def maybe_message(rule: dict, edge: list, vehicle: Any) -> str:
    """The text of a rule whose vehicle value may work with the track's (atlas:messageWhenMaybe); values
    as <IRI>, for their label. Which vehicle of a train sets it is shown next to it."""
    def names(vals: list) -> str:
        return _join([f"<{x}>" if str(x).startswith("http") else str(x) for x in vals])
    own = [x for x in (vehicle if isinstance(vehicle, list) else [vehicle]) if not is_empty(x)]
    return (rule["maybe_message"].replace(", set by {setBy}", "").replace("{edge}", names(edge))
            .replace("{vehicle}", names(own)))


def check_message(rule: dict, hits: list, labels: dict[str, str] | None = None) -> str:
    """The specific check's message, {check} replaced by the values that call for it."""
    labels = labels or {}
    shown = _join([labels.get(v) or (_local_name(v) if v.startswith("http") else v) if isinstance(v, str) else str(v)
                   for v in dict.fromkeys(hits)])
    msg = (rule.get("check") or {}).get("message") or "Specific check needed ({check})"
    return msg.replace("{check}", shown)


def compile_profile(rules: list[dict], profile: dict[str, Any]) -> tuple[list[Check], list[str]]:
    """SQL CASE expressions (0/1/2) for the filled characteristics, and the ignored keys.
    Track checks read the track as alias f (and its section as s), section checks the
    section as alias s.

    A track without a value is unknown, unless the rule says otherwise: with
    when_missing "incompatible" it fails, and when the vehicle accepts the absence of
    the system (none_value, e.g. not electrified, for this rule or its none_from rule)
    it is compatible. For a rule with none_from the system counts as absent only when
    the none_from rule's facets have no value either (an electrified track without a
    contact wire height is unknown, a track without a contact line is not).

    A vehicle that accepts the absence of the system (e.g. a bi-mode vehicle with "not
    electrified") can run on any track without using it, so for those rules every track
    is compatible (Check.bypass); the comparison is kept to tell why in the detail.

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
    # concepts that satisfy every filled term_values rule, per set of compared facets
    allowed: dict[tuple, set[str]] = {}
    for r in rules:
        if r.get("term_values") and not is_empty(profile.get(r["key"])) and r["constraint"] in _VIOLATES:
            num, bad = _number(profile[r["key"]], r["key"]), _VIOLATES[r["constraint"]]
            ok = {t for t, lim in r["term_values"].items() if not bad(lim, num)}
            g = tuple(sorted(r["facets"]))
            allowed[g] = allowed[g] & ok if g in allowed else ok
    ignored = sorted(k for k in profile if k not in by_key)
    checks: list[Check] = []
    for r in rules:
        v = profile.get(r["key"])
        if r["constraint"] == "input":
            if not is_empty(v):
                _input_value(r, v)
            continue
        if is_empty(v):
            continue
        key, c = r["key"], r["constraint"]
        alias = "f" if r["applies_to"] == "track" else "s"
        fb = set(r.get("section_facets") or [])
        values_sql, values_p = None, []
        if r.get("linked_class"):
            parts, own_p = [], []
            for fk in r["facets"]:
                parts.append("coalesce(t.facets -> %s, '[]'::jsonb)")
                own_p.append(fk)
            own, own_p = _linked(r, "(" + " || ".join(parts) + ")", own_p)
            values_sql, values_p = own, own_p
        else:
            own, own_p = _pooled(r["facets"], alias, fb)
            if r.get("implied"):
                imp, imp_p = _implied(r, alias)
                own, own_p = f"({own}{imp})", own_p + imp_p
        rf = r.get("record_filter")
        if rf and not is_empty(profile.get(rf["select"]["characteristic"])):
            # e.g. only the line categories whose load capability speed is at least the
            # vehicle's maximum speed (a row without a speed applies at any speed)
            spd = _number(profile[rf["select"]["characteristic"]], rf["select"]["characteristic"])
            sel = rf["select"]["field"]
            jp = f"$[*] ? (!exists(@.{sel}) || @.{sel} >= {_num_sql(spd)}).{rf['field']}"
            rec = f"coalesce({alias}.facets -> %s, '[]'::jsonb)"
            own = (f"(CASE WHEN jsonb_array_length({rec}) = 0 THEN {own} "
                   f"ELSE jsonb_path_query_array({rec}, %s::jsonpath) END)")
            own_p = [rf["facet"]] + own_p + [rf["facet"], jp]
            values_sql, values_p = own, own_p
        # what a track without a value gives
        nr = none_rule(r, by_key)
        bypass = nr is not None and bool(nr.get("none_value")) and none_accepted(r, by_key, profile)
        absent = (OK if none_accepted(r, by_key, profile) or r.get("when_missing") == "not_applicable"
                  else FAIL if r.get("when_missing") == "incompatible" else UNKNOWN)
        if r.get("linked_class"):
            # no linked feature (no tunnel): nothing to comply with; linked ones without a value: unknown
            has, has_p = _has_linked(r)
            missing, missing_p = f"CASE WHEN {has} THEN {UNKNOWN} ELSE {OK} END", has_p
        elif nr is None or absent == UNKNOWN:
            missing, missing_p = str(UNKNOWN), []
        elif nr is r:
            missing, missing_p = str(absent), []
        else:
            sys_vals, sys_p = _pooled(nr["facets"], alias, set(nr.get("section_facets") or []))
            missing, missing_p = f"CASE WHEN jsonb_array_length({sys_vals}) = 0 THEN {absent} ELSE {UNKNOWN} END", sys_p
        head = f"CASE WHEN jsonb_array_length({own}) = 0 THEN {missing} "
        head_p = own_p + missing_p

        if not_applicable(r, profile):
            checks.append(Check(key, r["applies_to"], str(OK), []))
            continue

        def add(sql: str, params: list) -> None:
            chk = r.get("check")
            if chk and not r.get("linked_class"):
                # a specific check (atlas:checkFacet): a value there makes a compatible track unknown
                cv, cp = _pooled(chk["facets"], alias, set())
                hit = (f"EXISTS (SELECT 1 FROM jsonb_array_elements({cv}) e(v) "
                       f"WHERE NOT %s::jsonb @> jsonb_build_array(e.v))")
                sql = f"CASE WHEN ({sql}) = {OK} AND {hit} THEN {UNKNOWN} ELSE ({sql}) END"
                params = params + cp + [json.dumps(chk.get("ignore") or [])] + params
            checks.append(Check(key, r["applies_to"], sql, params, bypass, values_sql, values_p))

        if c == "requires":
            # the vehicle has the capability: every track is compatible; else a track that
            # requires it (true) is not
            has_it = any(x is True for x in (v if isinstance(v, list) else [v]))
            if not all(isinstance(x, bool) for x in (v if isinstance(v, list) else [v])):
                raise ProfileError(f"{key}: expected true or false")
            if has_it:
                add(str(OK), [])
            else:
                add(head + f"WHEN {own} @> 'true'::jsonb THEN {FAIL} ELSE {OK} END", head_p + own_p)
            continue
        if c == "record":
            # the row that applies at the vehicle's speed (the lowest speed at least the
            # vehicle's; any row without a select characteristic) must allow the vehicle
            ok_sql, ok_p = _record_row_ok(r, by_key, profile, "e.r")
            sel = r["record"].get("select")
            spd = profile.get(sel["characteristic"]) if sel else None
            if sel and not is_empty(spd):
                n = _number(spd, sel["characteristic"])
                f_ = sel["field"]
                row = (f"(SELECT CASE WHEN {ok_sql} THEN {OK} ELSE {FAIL} END FROM jsonb_array_elements({own}) e(r) "
                       f"WHERE e.r -> %s IS NULL OR (e.r ->> %s)::numeric >= {_num_sql(n)} "
                       f"ORDER BY (e.r ->> %s)::numeric NULLS LAST LIMIT 1)")
                add(head + f"ELSE coalesce({row}, {UNKNOWN}) END", head_p + ok_p + own_p + [f_, f_, f_])
            else:
                agg = (f"(SELECT CASE WHEN bool_and({ok_sql}) THEN {OK} WHEN bool_or({ok_sql}) THEN {UNKNOWN} "
                       f"ELSE {FAIL} END FROM jsonb_array_elements({own}) e(r))")
                add(head + f"ELSE {agg} END", head_p + ok_p + ok_p + own_p)
            continue
        if c == "brakingDistance":
            # distance from min(vehicle speed, highest track speed) at the mean deceleration
            dec = _number(v, key)
            if dec <= 0:
                raise ProfileError(f"{key}: the deceleration must be more than 0")
            b = r["braking"]
            spd_vals, spd_p = _pooled(b["speed_facets"], alias, fb | set(b["speed_facets"]) if alias == "f" else set())
            vmax = (f"(SELECT max((e.x)::numeric) FROM jsonb_array_elements({spd_vals}) e(x) "
                    f"WHERE jsonb_typeof(e.x) = 'number')")
            sv = profile.get(b["speed_from"]) if b.get("speed_from") else None
            speed = f"LEAST({_num_sql(_number(sv, b['speed_from']))}, coalesce({vmax}, 'Infinity'::numeric))" if not is_empty(sv) else vmax
            speed_p = spd_p
            resp = braking_response(r, profile)
            dist = f"(({speed}) / 3.6 * {_num_sql(resp)} + power(({speed}) / 3.6, 2) / (2 * {_num_sql(dec)}))"
            caveat, caveat_p = "false", []
            if b.get("caveat_facets"):
                cv, caveat_p = _pooled(b["caveat_facets"], alias, set())
                caveat = f"{cv} @> 'true'::jsonb"
            sql = (head + f"WHEN {caveat} THEN {UNKNOWN} "
                   f"WHEN {speed} IS NULL OR {speed} = 'Infinity'::numeric THEN {UNKNOWN} "
                   f"WHEN EXISTS (SELECT 1 FROM jsonb_array_elements({own}) e(x) WHERE jsonb_typeof(e.x) = 'number' "
                   f"AND (e.x)::numeric < {dist}) THEN {FAIL} ELSE {OK} END")
            add(sql, head_p + caveat_p + speed_p + speed_p + own_p + speed_p + speed_p)
            continue
        if c in _VIOLATION and r.get("term_values"):
            ok = sorted(allowed[tuple(sorted(r["facets"]))])
            sql = (head + f"WHEN {own} ?| %s::text[] THEN {OK} WHEN {own} ?| %s::text[] THEN {FAIL} ELSE {UNKNOWN} END")
            add(sql, head_p + own_p + [ok] + own_p + [sorted(r["term_values"])])
            continue
        if c in _VIOLATION:
            num = _number(v, key)
            sql = (f"CASE WHEN NOT jsonb_path_exists({own}, '$[*] ? (@.type() == \"number\")') THEN {missing} "
                   f"WHEN jsonb_path_exists({own}, %s::jsonpath) THEN {FAIL} ELSE {OK} END")
            add(sql, own_p + missing_p + own_p + [f"$[*] ? (@ {_VIOLATION[c]} {num!r})"])
            continue
        vals = also_fits(r, _terms(v, key, r["kind"]))
        if r.get("options"):
            ok_vals, maybe_vals = option_sets(r, vals)
            if all(o["any"] for o in r["options"] if o["value"] in vals):
                add(str(OK), [])  # e.g. no magnetic brake: whatever the track allows
                continue
            if c == "in":  # every infrastructure value suits the vehicle
                sql = head + (f"WHEN {own} <@ %s::jsonb THEN {OK} WHEN {own} <@ %s::jsonb THEN {UNKNOWN} "
                              f"ELSE {FAIL} END")
                add(sql, head_p + own_p + [json.dumps(ok_vals)] + own_p + [json.dumps(ok_vals + maybe_vals)])
            else:
                sql = head + (f"WHEN {own} ?| %s::text[] THEN {OK} WHEN {own} ?| %s::text[] THEN {UNKNOWN} "
                              f"ELSE {FAIL} END")
                add(sql, head_p + own_p + [ok_vals] + own_p + [maybe_vals])
            continue
        if r.get("none_value"):
            vals = [x for x in vals if x != r["none_value"]] or [r["none_value"]]
        wv = r.get("without_value")
        if wv and wv in vals:  # "does not have the system": the track values it runs on
            own_vals = [x for x in vals if x != wv]
            vals = own_vals + [x for x in r.get("without_matches") or [] if x not in own_vals]
        if c == "in":  # every infrastructure value is one of the vehicle's
            sql = head + f"WHEN {own} <@ %s::jsonb THEN {OK} ELSE {FAIL} END"
            params = head_p + own_p + [json.dumps(vals)]
        elif all(isinstance(x, str) for x in vals):  # hasValue, string values
            sql = head + f"WHEN {own} ?| %s::text[] THEN {OK} ELSE {FAIL} END"
            params = head_p + own_p + [vals]
        else:  # hasValue, booleans
            sql = head + (f"WHEN EXISTS (SELECT 1 FROM jsonb_array_elements({own}) e(v) WHERE e.v = ANY(%s::jsonb[])) "
                          f"THEN {OK} ELSE {FAIL} END")
            params = head_p + own_p + [[json.dumps(x) for x in vals]]
        add(sql, params)
    return checks, ignored


# --- explaining a rule in words, generated from its annotations ----------------

PREFIXES = {"era": "http://data.europa.eu/949/", "sh": "http://www.w3.org/ns/shacl#",
            "atlas": "https://rinf-atlas.matdata.eu/ns#", "xsd": "http://www.w3.org/2001/XMLSchema#",
            "rdfs": "http://www.w3.org/2000/01/rdf-schema#"}
def braking_distance(speed: float, dec: float, response: float = 0.0) -> float:
    """Metres from `speed` km/h to a stop at a mean deceleration `dec` m/s², the speed kept for
    `response` s while the brakes apply: v·t + v² / 2a."""
    v = speed / 3.6
    return v * response + v * v / (2 * dec)


def braking_speed(dist: float, dec: float, response: float = 0.0) -> float:
    """The highest speed (km/h) that stops within `dist` metres (braking_distance solved for v)."""
    return 3.6 * dec * (math.sqrt(response * response + 2 * dist / dec) - response)


_GRADIENT = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*\(")


def gradients(vals: list) -> list[float]:
    """The gradients (mm/m, as magnitudes) of RINF gradient profiles: numbers, or literals
    "+4.0(+38.115), -2.5(39.200)", each a gradient and the km where it starts (1.1.1.1.3.6)."""
    out: list[float] = []
    for v in vals:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append(abs(float(v)))
        elif isinstance(v, str):
            out += [abs(float(m)) for m in _GRADIENT.findall(v)]
    return out


def steepest_gradient(vals: list) -> float:
    return max(gradients(vals), default=0.0)


def on_gradient(dec: float, steepest: float) -> float:
    """The mean deceleration left on a gradient of `steepest` mm/m: a - g·i/1000."""
    return dec - 9.81 * steepest / 1000


def braking_response(rule: dict, profile: dict[str, Any]) -> float:
    """The brake response time of the profile for a braking rule (its default when not filled in)."""
    b = rule.get("braking") or {}
    rf = b.get("response_from")
    rv = profile.get(rf) if rf else None
    return float(b.get("response_default") or 0.0) if is_empty(rv) else _number(rv, rf)


def declared_stop(rule: dict, profile: dict[str, Any]) -> tuple[float, float, bool] | None:
    """The stopping distance (m) the braking distance uses before the deceleration, the speed
    (km/h) it is from, and whether it was entered: the operator's own (atlas:stoppingDistanceFrom
    with atlas:stoppingSpeedFrom, rinf-routing#349), else the declared emergency stopping distance
    from the maximum speed (atlas:declaredFrom, rinf-routing#316), when the profile has both."""
    b = rule.get("braking") or {}
    ef, es = b.get("stopping_from"), b.get("stopping_speed_from")
    ev = profile.get(ef) if ef else None
    esv = profile.get(es) if es else None
    if not is_empty(ev) or not is_empty(esv):
        if is_empty(ev) or is_empty(esv):
            raise ProfileError(f"{ef or es}: an entered stopping distance needs both the distance (m) and the "
                               "speed it is from (km/h)")
        d, top = _number(ev, ef), _number(esv, es)
        if d > 0 and top > 0:
            return d, top, True
    df, sf = b.get("declared_from"), b.get("speed_from")
    dv = profile.get(df) if df else None
    sv = profile.get(sf) if sf else None
    if is_empty(dv) or is_empty(sv):
        return None
    d, top = _number(dv, df), _number(sv, sf)
    return (d, top, False) if d > 0 and top > 0 else None


def declared_outcome(declared: tuple[float, float, bool], speed: float, steepest: float, response: float,
                     limit: float) -> tuple[int, str]:
    """The braking distance result from a declared stopping distance D from the maximum speed V,
    for a train running at ``speed`` <= V (rinf-routing#316, architect): at V on the level D
    decides; from a lower speed a pass is safe and a fail not proven (unknown); on a gradient the
    deceleration that gives D after the response time, less g·i/1000, gives an estimate that can
    only pass. Mirrors RINF Routing's evaluator."""
    dist, top, entered = declared
    what = "Entered stopping distance" if entered else "Declared emergency stopping distance"
    said = f"{what} from {top:g} km/h: {dist:g} m"
    if speed > top:  # one point: it says nothing for a faster train (rinf-routing#349)
        return UNKNOWN, (f"{said}, but the train runs up to {speed:g} km/h here: enter a stopping distance "
                         "from that speed or more")
    if not steepest:
        if speed >= top:
            return (OK, f"{said}: compatible") if dist <= limit else (FAIL, f"{said}, over the track's {limit:g} m")
        if dist <= limit:
            return OK, f"{said}, so less from {speed:g} km/h: compatible"
        return UNKNOWN, (f"{said}, over the track's {limit:g} m, but the train runs at most {speed:g} km/h here "
                         "and the stopping distance is not given for that speed")
    vt = top / 3.6
    if dist <= vt * response:
        raise ProfileError(f"the {what.lower()} ({dist:g} m) is shorter than the {vt * response:.0f} m "
                           f"the train runs in its {response:g} s response time")
    dec = on_gradient(vt * vt / (2 * (dist - vt * response)), steepest)
    need = braking_distance(speed, dec, response) if dec > 0 else math.inf
    if need <= limit:
        return OK, (f"Estimated braking distance from {speed:g} km/h from the {what.lower()} "
                    f"({dist:g} m from {top:g} km/h): {need:.0f} m ({response:g} s response time, {steepest:g} mm/m "
                    f"gradient): compatible on this estimate")
    return UNKNOWN, (f"{said} on the level; on this track's {steepest:g} mm/m gradient it may exceed the track's "
                     f"{limit:g} m, and the stopping distance is not given for a gradient")


# QUDT unit keys (atlas:unit) as written after a number; mirrors web/src/state.ts
UNITS = {"M": "m", "KiloM": "km", "MilliM": "mm", "CentiM": "cm", "M2": "m²", "KiloM-PER-HR": "km/h",
         "M-PER-SEC": "m/s", "M-PER-SEC2": "m/s²", "MilliM-PER-M": "mm/m", "V": "V", "KiloV": "kV", "A": "A",
         "TONNE": "t", "TONNE-PER-M": "t/m", "KiloGM": "kg", "DEG": "°", "SEC": "s", "HZ": "Hz", "W": "W", "KiloW": "kW", "PERCENT": "%"}
# numeric constraint -> (words, symbol, the infrastructure values that fail), "infra <symbol> vehicle"
_COMPARE = {"minInclusive": ("at least", "≥", "lower"), "maxInclusive": ("at most", "≤", "higher"),
            "minExclusive": ("more than", ">", "equal or lower"), "maxExclusive": ("less than", "<", "equal or higher")}


def compact(iri: str) -> str:
    for p, ns in PREFIXES.items():
        rest = iri[len(ns):]
        if iri.startswith(ns) and rest and all(ch.isalnum() or ch in "-_." for ch in rest):
            return f"{p}:{rest}"
    return f"<{iri}>"


def _join(items: list[str], last: str = "and") -> str:
    items = [x for x in items if x]
    if len(items) < 2:
        return "".join(items)
    return ", ".join(items[:-1]) + f" {last} " + items[-1]


def _num(v: float) -> str:
    return f"{v:g}"


def _local_name(iri: str) -> str:
    return iri.rstrip("/").rsplit("/", 1)[-1]


def _quote(text: str) -> str:
    return f"“{text}”"


def _capped(sel: dict, flabel: dict, where: str) -> str:
    """How atlas:speedFacet caps the select value, for explain_rule."""
    caps = sel.get("cap_facets") or []
    if not caps:
        return ""
    return (f", or the {where}'s highest {_join([_quote(flabel.get(x, x)) for x in caps], 'or')} when that is lower, "
            f"as a train never runs faster than the {where} allows")


def _slower(sel: dict, where: str) -> str:
    """What happens when no row reaches the select value, for explain_rule."""
    f = sel["field"]
    return (f"When no row of the {where} reaches that {f}, the rows for a lower {f} are tried: the {where} is "
            f"unknown, compatible up to the highest {f} at which the vehicle is allowed, or not compatible when "
            f"none allows it (requirements are no looser at a higher {f}).")


def explain_rule(rule: dict, by_key: dict[str, dict], track_classes: list[str], section_class: str,
                 labels: dict[str, str] | None = None, class_labels: dict[str, str] | None = None) -> dict:
    """How a rule is checked, in plain language, built from its annotations only (so it
    works for any rule): the vehicle property it reads and one sentence per step, each
    {topic, text} with topic compare, missing, none, fallback, rollup or empty.

    labels: IRI -> label (for the none value); class_labels: class key -> label."""
    labels, class_labels = labels or {}, class_labels or {}
    own = f"the vehicle's {_quote(rule.get('label') or rule['key'])}"
    unit = UNITS.get(rule.get("unit") or "", rule.get("unit") or "")
    infra = rule.get("infra") or [{"key": fk, "label": fk} for fk in rule["facets"]]
    compared = [f for f in infra if f["key"] in rule["facets"]] or infra
    names = _join([_quote(f.get("label") or f["key"]) for f in compared])
    any_names = _join([_quote(f.get("label") or f["key"]) for f in compared], "or")
    track = rule["applies_to"] == "track"
    where = "track" if track else "section of line"
    steps: list[dict] = []

    def say(topic: str, text: str) -> None:
        steps.append({"topic": topic, "text": text})

    c = rule["constraint"]
    pooled = f" The values of {names} are taken together." if len(compared) > 1 else ""
    linked = class_labels.get(rule.get("linked_class") or "", rule.get("linked_class") or "").lower()
    if linked:
        where_has = f"{linked}s that are part of the track"
        pooled += (f" The values are those of the {where_has} (e.g. the track's {linked}s); a track with no "
                   f"{linked} is compatible.")
    if c == "input":
        users = [x for x in by_key.values() if rule["key"] in _reads(x)]
        say("compare", f"Not compared on its own: {_join([_quote(x.get('label') or x['key']) for x in users]) or 'other characteristics'} "
                       f"{'use' if len(users) > 1 else 'uses'} it.")
        say("empty", "Leave it empty and the checks that use it work without it.")
        return {"vehicle_path": " / ".join(compact(p) for p in rule.get("path") or []), "steps": steps}
    flabel = {f["key"]: f.get("label") or f["key"] for f in infra}
    if rule.get("options"):
        opts = []
        for o in rule["options"]:
            if o.get("any"):
                opts.append(f"{_quote(o['label'])} is compatible with every {where}")
                continue
            ok = _join([_quote(labels.get(x) or _local_name(x)) for x in o["matches"]], "or")
            maybe = _join([_quote(labels.get(x) or _local_name(x)) for x in o["maybe"]], "or")
            opts.append(f"{_quote(o['label'])} is compatible with {ok}" + (f", unknown with {maybe}" if maybe else ""))
        every = "every value" if c == "in" else "one value"
        say("compare", f"The vehicle picks what it does: {'; '.join(opts)}. On the {where}, {every} of {names} must "
                       f"suit that choice; any other value is not compatible. Values that allow it only under "
                       f"conditions make the result unknown.{pooled}")
    elif c == "requires":
        say("compare", f"A {where} whose {names} is true requires it: a vehicle without it is not compatible "
                       f"there, and compatible where the value is false. A vehicle that has it is compatible with "
                       f"every {where}.{pooled}")
    elif c == "record":
        rec = rule["record"]
        fields = []
        for fx in rec["fields"]:
            words = {"minInclusive": "at least", "maxInclusive": "at most", "minExclusive": "more than",
                     "maxExclusive": "less than"}[fx["constraint"]]
            ch = by_key.get(fx["characteristic"]) or {"label": fx["characteristic"]}
            fields.append(f"its {_quote(fx['field'])} must be {words} the vehicle's {_quote(ch.get('label') or fx['characteristic'])}")
        sel = rec.get("select")
        if sel:
            sc = by_key.get(sel["characteristic"]) or {"label": sel["characteristic"]}
            which = (f"The row that applies is the one for the lowest {_quote(sel['field'])} at least the vehicle's "
                     f"{_quote(sc.get('label') or sel['characteristic'])}{_capped(sel, flabel, where)}; a row without "
                     f"one applies at any {sel['field']}. Without that value, every row must allow the vehicle and "
                     f"the result is unknown when only some do. {_slower(sel, where)} ")
        else:
            which = "Every row must allow the vehicle. "
        say("compare", f"{names} holds rows. {which}In that row {_join(fields)}; a value the row or the vehicle "
                       f"lacks is not compared. The {where} is unknown when no row applies.")
    elif c == "brakingDistance":
        b = rule["braking"]
        sf = by_key.get(b.get("speed_from") or "")
        spd = _join([_quote(flabel.get(x, x)) for x in b["speed_facets"]], "or")
        speed = (f"the lower of the vehicle's {_quote(sf.get('label') or sf['key'])} and the {where}'s highest {spd}"
                 if sf else f"the {where}'s highest {spd}")
        cav = _join([_quote(flabel.get(x, x)) for x in b.get("caveat_facets") or []], "or")
        grad = _join([_quote(flabel.get(x, x)) for x in b.get("gradient_facets") or []], "or")
        rf = by_key.get(b.get("response_from") or "")
        dfr = by_key.get(b.get("declared_from") or "")
        resp = (f"plus the distance run during the {_quote(rf.get('label') or rf['key'])} ({b.get('response_default') or 0:g} s "
                f"when not filled in) at that speed, " if rf else "")
        say("compare", f"The braking distance is estimated from {speed} at {own} (speed² / 2 × deceleration, "
                       f"{resp}speed in m/s). Every {names} value on the {where} must be at least that distance. "
                       + (f"The steepest gradient of the {where}'s {grad} lowers the deceleration by g × gradient / 1000. "
                          if grad else "")
                       + "It is an estimate, so a compatible result is compatible on this estimate. Without a "
                       "speed the result is unknown."
                       + (f" When the vehicle has a {_quote(dfr.get('label') or dfr['key'])} and a maximum speed, that "
                          f"distance counts instead: at the maximum speed on a {where} without gradient it decides; "
                          "from a lower speed a distance within the track's passes and one over it is unknown; on a "
                          "gradient the deceleration that gives it makes an estimate that can only pass." if dfr else "") + (f" A {where} whose {cav} is true is unknown: its "
                                                         f"infrastructure manager has more requirements." if cav else ""))
    elif c == "hasValue":
        say("compare", f"The {where} must offer at least one of the vehicle's values (sh:hasValue): it is "
                       f"compatible when one of its {names} values is one of {own}, and "
                       f"not compatible when none is.{pooled}")
    elif c == "in":
        say("compare", f"Every value on the {where} must be one of the vehicle's (sh:in): it is compatible when "
                       f"each of its {names} values is one of {own}, and not compatible "
                       f"as soon as one is not.{pooled}")
    elif c in _COMPARE and rule.get("term_values"):
        words, sym, _ = _COMPARE[c]
        in_unit = f" in {unit}" if unit else ""
        tv = rule["term_values"]
        named = sorted(((labels.get(t) or _local_name(t), v) for t, v in tv.items()), key=lambda x: (x[1], x[0]))
        table = _join([f"{n} {_num(v)}" for n, v in named])
        say("compare", f"Each {names} value on the {where} stands for a number{in_unit}: {table}. The {where} is "
                       f"compatible when at least one of its values stands for a number {words} {own} "
                       f"(sh:{c}: {sym}), and that same value also satisfies the other characteristics compared "
                       f"with {names} this way. It is not compatible when none does, and unknown when none of its "
                       f"values is in this list.{pooled}")
    elif c in _COMPARE:
        words, sym, bad = _COMPARE[c]
        in_unit = f", in {unit}" if unit else ""
        say("compare", f"Every {names} value on the {where} must be {words} {own} "
                       f"(sh:{c}: {where} value {sym} vehicle value{in_unit}). The {where} is not compatible when "
                       f"one of its values is {bad}.{pooled}")
    else:
        say("compare", f"The {where}'s {names} values are compared with the vehicle's using sh:{c}.")

    # a track (or section) without a value
    reason = f", with the reason {_quote(rule['missing_reason'])}" if rule.get("missing_reason") else ""
    src = by_key.get(rule["none_from"]) if rule.get("none_from") else None
    if linked:
        say("missing", f"A {linked} with no {any_names} value makes the track unknown.")
    elif rule.get("when_missing") == "incompatible" and src is not None:
        say("missing", f"A {where} with no {any_names} value is not compatible{reason}, but only when it has no "
                       f"{_quote(src.get('label') or src['key'])} value either. Where it has one, a missing "
                       f"value is unknown.")
    elif rule.get("when_missing") == "incompatible":
        say("missing", f"A {where} with no {any_names} value is not compatible{reason}.")
    elif rule.get("when_missing") == "not_applicable":
        say("missing", f"A {where} with no {any_names} value is compatible{reason}: the rule does not apply there.")
    else:
        say("missing", f"A {where} with no {any_names} value is unknown: the data cannot tell.")

    # the vehicle's "none" option (e.g. not electrified)
    owner = src if src is not None else rule
    if owner.get("none_value"):
        nv = owner["none_value"]
        nl = _quote(labels.get(nv) or nv.rstrip("/").rsplit("/", 1)[-1])
        if owner is rule:
            say("none", f"A vehicle that can also do without it (e.g. bi-mode) adds {nl} to its values. It is "
                        f"then compatible with every {where} for this characteristic: where the {where} has no "
                        f"value, and also where its values do not match (the detail then says: Compatible in "
                        f"{nl} mode). {nl} itself is not compared with the {where}'s values.")
        else:
            say("none", f"When the vehicle's {_quote(owner.get('label') or owner['key'])} includes {nl}, it can "
                        f"do without it: every {where} is then compatible for this characteristic, whatever its "
                        f"values (the detail says: Compatible in {nl} mode).")

    # a track that says it has no such system (e.g. class B "None")
    if rule.get("track_none_values"):
        nl = _join(list(dict.fromkeys(_quote(labels.get(x) or _local_name(x)) for x in rule["track_none_values"])), "or")
        levels = [x for x in by_key.values() if x["key"] != rule["key"] and x.get("without_matches")
                  and rule.get("any_of") and x.get("any_of") == rule["any_of"]]
        name = {x["key"]: _quote(x.get("label") or x["key"]) for x in levels}
        say("trackNone", f"{rule['track_none_reason']}: a {where} whose only value is {nl} does not ask for this "
                         f"system, whatever the vehicle has. Next to another value, that other value counts. "
                         f"{nl} on the vehicle is no system." + "".join(
                             f" The {where} then asks for no protection at all when its {name[x['key']]} is "
                             f"{_join([_quote(labels.get(y) or _local_name(y)) for y in x['without_matches']], 'or')}. "
                             f"Otherwise {name[x['key']]} decides, and the {where} is unknown when the "
                             f"vehicle has no value for it." for x in levels))

    # values implied by another facet (e.g. ETCS not applicable -> level N)
    for x in rule.get("implied") or []:
        val = x["value"]
        vl = (labels.get(val) or _local_name(val)) if isinstance(val, str) else ("true" if val is True else
                                                                                 "false" if val is False else str(val))
        say("implied", f"A {linked or where} whose {_quote(x['facet'])} includes "
                       f"{_quote(labels.get(x['when']) or compact(x['when']))} counts as having {_quote(vl)}.")

    # vehicle values that stand for others (e.g. ERATV's axle counters)
    for a in sorted(rule.get("aliases") or {}):
        say("alias", f"The vehicle's {_quote(labels.get(a) or _local_name(a))} counts as "
                     f"{_join([_quote(labels.get(b) or _local_name(b)) for b in stands_for(rule, a)], 'or')}.")

    # vehicle values that also fit other track values (e.g. gauging GA also fits GB and GC)
    for a, bs in sorted((rule.get("also_fits") or {}).items()):
        more = [_quote(labels.get(b) or _local_name(b)) for b in also_fits(rule, [a])[1:]]
        say("alsoFits", f"A vehicle with {_quote(labels.get(a) or _local_name(a))} also fits "
                        f"{', '.join(more[:-1]) + ' and ' + more[-1] if len(more) > 1 else more[0]}.")

    # vehicle values that fit others in some countries (PZB 90 on INDUSI I60 in Romania)
    def named(vals: list, last: str = "and") -> str:
        return _join([_quote(labels.get(x) or _local_name(x)) for x in vals], last)
    for fc in rule.get("fits_in_country") or []:
        say("alsoFits", f"A vehicle with {named([fc['value']])} also fits {named(fc['fits'])}, but only on a {where} "
                        f"in {_join([labels.get(x) or _local_name(x) for x in fc['countries']], 'or')}.")

    # vehicle values that may work with others (PZB of a version not said on PZB 90)
    if rule.get("may_match"):
        say("mayMatch", f"Some values do not say enough to be sure. A {where} that offers nothing better is then unknown "
                        "instead of not compatible: " + "; ".join(
                            f"{named([a])} on {named(bs, 'or')}" for a, bs in sorted(rule["may_match"].items())) + ".")

    # one raised pantograph is not limited by the rows for two
    alone = next((fx for fx in (rule.get("record") or {}).get("fields", []) if fx.get("no_limit_for") is not None), None)
    if alone:
        n = alone["no_limit_for"]
        say("notApplicable", f"A row with a {_quote(alone['field'])} of more than {n:g} says nothing about a vehicle with "
                             f"{n:g}: such rows are then left out, and the {where} is compatible when none is left.")

    # a row without a speed (RINF: 0)
    sel0 = (rule.get("record") or rule.get("record_filter") or {}).get("select") or {}
    if sel0.get("unknown_values"):
        zero = _join([f"{x:g}" for x in sel0["unknown_values"]], "or")
        say("unknown", f"A row with a {sel0['field']} of {zero} does not say for which {sel0['field']} it holds. When only "
                       f"such a row allows the vehicle, the {where} is unknown, never compatible.")

    # not checked where another rule gives a result (axle load, line category)
    if rule.get("not_applicable_rule"):
        ol = _quote((by_key.get(rule["not_applicable_rule"]) or {}).get("label") or rule["not_applicable_rule"])
        say("notApplicable", f"Where {ol} is filled in for the vehicle and gives a result on the {where}, this is not checked "
                             f"({rule['not_applicable_reason']}). Where it gives none, this is still checked.")

    # rules that do not concern some trains (e.g. the freight length for a passenger train)
    for na in rule.get("not_applicable_when") or []:
        src = by_key.get(na["characteristic"]) or {}
        val = next((o["label"] for o in src.get("options") or [] if o["value"] == na["value"]), None) or str(na["value"])
        why = f" ({rule['not_applicable_reason']})" if rule.get("not_applicable_reason") else ""
        say("notApplicable", f"It does not concern a train whose {_quote(src.get('label') or na['characteristic'])} "
                             f"is {_quote(val)}{why}: every {where} is then compatible.")

    # technical unless the train can switch the brake off
    tu = rule.get("technical_unless")
    if tu:
        tl = _quote((by_key.get(tu) or {}).get("label") or tu)
        say("technical", f"A failure is technical when the train's {tl} is no (a vehicle fitted with it cannot "
                         f"switch it off), operational when yes; only the vehicles fitted with it count.")

    # a specific check (e.g. structure check locations)
    chk = rule.get("check")
    if chk:
        cf = _join([_quote(flabel.get(x, x)) for x in chk["facets"]], "or")
        ign = [labels.get(v) or _local_name(v) if isinstance(v, str) else ("true" if v is True else "false" if v is False
               else str(v)) for v in chk.get("ignore") or []]
        but = f" other than {_join([_quote(x) for x in ign], 'or')}" if ign else ""
        say("check", f"A {where} with a value for {cf}{but} needs a specific check: it is unknown where it would "
                     f"be compatible, and the detail says why.")

    # a record filter (e.g. the load capability speed)
    rf = rule.get("record_filter")
    if rf:
        sc = by_key.get(rf["select"]["characteristic"]) or {"label": rf["select"]["characteristic"]}
        say("filter", f"When the vehicle's {_quote(sc.get('label') or rf['select']['characteristic'])} is filled in, "
                      f"only the {_quote(rf['field'])} values of the rows of {_quote(flabel.get(rf['facet'], rf['facet']))} whose "
                      f"{_quote(rf['select']['field'])} is at least that value{_capped(rf['select'], flabel, where)}, "
                      f"count; a row without one counts at any {rf['select']['field']}. {_slower(rf['select'], where)}")

    # the vehicle's "without" option (e.g. no ETCS installed)
    if rule.get("without_value"):
        wl = _quote(rule.get("without_label") or labels.get(rule["without_value"]) or _local_name(rule["without_value"]))
        ml = _join([_quote(labels.get(x) or _local_name(x)) for x in rule.get("without_matches") or []], "or")
        say("without", f"A vehicle without the system picks {wl}. It is then compatible with a {where} that has "
                       f"{ml}, and not compatible with a {where} whose values are all others: that {where} "
                       f"requires the system.")

    # alternatives (atlas:anyOf), e.g. ETCS or class B train protection; the rules of one
    # alternative (atlas:allOf), e.g. the ETCS level and the ETCS system compatibility
    branch = lambda x: x.get("all_of") or x["key"]  # noqa: E731
    group = [x for x in by_key.values() if rule.get("any_of") and x.get("any_of") == rule["any_of"]]
    partners = [x for x in group if x["key"] != rule["key"] and branch(x) == branch(rule)]
    others = [x for x in group if branch(x) != branch(rule)]
    if partners:
        pl = _join([_quote(x.get("label") or x["key"]) for x in partners], "and")
        say("together", f"Checked together with {pl}: a {where} counts as compatible through this system only "
                        f"when the vehicle matches on all of them.")
    if others:
        ol = _join([_quote(x.get("label") or x["key"]) for x in others], "or")
        say("alternative", f"An alternative to {ol}: a {where} where the vehicle is compatible through {ol} "
                           f"counts as compatible here too, so a vehicle with both systems runs where the {where} "
                           f"has either. Only the characteristics filled in for the vehicle count"
                           + (f", and not {_quote(rule.get('without_label') or 'the without value')}: a vehicle "
                              f"without the system is still checked on it on its own." if rule.get("without_value")
                              else "."))
    if rule.get("unknown_values"):
        ul = _join([_quote(labels.get(x) or _local_name(x)) if isinstance(x, str) else _quote(str(x))
                    for x in rule["unknown_values"]], "or")
        say("unknown", f"A {where} value {ul} says nothing about the {where}: it counts as no value.")

    # where the value is looked up, and how results make the section's colour
    if track:
        if rule.get("section_facets"):
            fb = [_quote(f.get("label") or f["key"]) for f in infra if f["key"] in rule["section_facets"]]
            say("fallback", f"A track with no {_join(fb, 'or')} value of its own takes the value of its section of "
                            f"line, where RINF records it for some lines.")
        cls = _join([class_labels.get(k, k).lower() for k in track_classes], "or")
        say("rollup", f"Every {cls} of a section of line is checked. Per track the worst result of all "
                      f"characteristics counts (not compatible, then compatible with conditions, then unknown, "
                      f"then compatible). The section of line takes the best track: green when at least one "
                      f"track is compatible on every characteristic, yellow when the best track is unknown or no "
                      f"track is linked to it, orange when the best track is compatible with conditions, red when "
                      f"every track is not compatible.")
    else:
        say("rollup", f"This characteristic is checked on the {class_labels.get(section_class, section_class).lower()} "
                      f"itself, not per track. Its result can only make the colour its tracks give worse.")
    # what a failure means (rinf-atlas#163)
    if rule.get("category") == "operational":
        say("category", "Operational: when it fails, the vehicle can still run under a condition the railway "
                        "undertaking handles in its planning, so the track is compatible with conditions (orange), "
                        "not red.")
    elif rule.get("derogable"):
        say("category", "Technical, but the infrastructure manager can accept it on request (an exceptional "
                        "transport): when it fails, the track is compatible with conditions (orange), not red.")
    say("train", f"In a train: {combine_phrase(rule)}.")
    say("empty", "Leave it empty and it is not checked.")
    return {"vehicle_path": " / ".join(compact(p) for p in rule.get("path") or []), "steps": steps}


def _reads(rule: dict) -> set[str]:
    """The other characteristics a rule reads (e.g. the maximum speed)."""
    out = {fx["characteristic"] for fx in (rule.get("record") or {}).get("fields", [])}
    out |= {x["select"]["characteristic"] for x in ((rule.get("record") or {}), rule.get("record_filter") or {})
            if x.get("select")}
    if rule.get("braking") and rule["braking"].get("speed_from"):
        out.add(rule["braking"]["speed_from"])
    if rule.get("combine_by") == "spacing":
        out.add(rule.get("length_from") or "trainLength")
    if rule.get("technical_unless"):
        out.add(rule["technical_unless"])
    if rule.get("not_applicable_rule"):
        out.add(rule["not_applicable_rule"])
    out |= {na["characteristic"] for na in rule.get("not_applicable_when") or []}
    return out - {rule["key"]}


def _input_value(r: dict, v: Any) -> None:
    """Validate an input's value: a number, true/false for a boolean input, or one of its options."""
    if r.get("kind") == "boolean":
        _terms(v, r["key"], "boolean")
    elif r.get("options"):
        known = {o["value"] for o in r["options"]}
        for x in _terms(v, r["key"], "terms"):
            if x not in known:
                raise ProfileError(f"{r['key']}: {x!r} is not one of the options")
    else:
        _number(v, r["key"])


def not_applicable(rule: dict, profile: dict[str, Any]) -> bool:
    """The rule does not concern the train (atlas:notApplicableWhen, e.g. a passenger train for the
    freight length): every track is compatible."""
    for na in rule.get("not_applicable_when") or []:
        v = profile.get(na["characteristic"])
        if not is_empty(v) and na["value"] in (v if isinstance(v, list) else [v]):
            return True
    return False


def fitted_with(rules: list[dict], key: str) -> tuple[str, set[str]] | None:
    """For an input a rule names in technical_unless: that rule's key and its choices that mean
    "not fitted" (atlas:anyTrack options). Only vehicles fitted with the system count."""
    for r in rules:
        if r.get("technical_unless") == key:
            return r["key"], {o["value"] for o in r.get("options") or [] if o.get("any")}
    return None


def brake_note(rule: dict, profile: dict[str, Any], labels: dict[str, str] | None = None) -> str | None:
    """For a failing rule with technical_unless: technical or operational, by the train's input."""
    tu = rule.get("technical_unless")
    if not tu:
        return None
    said = profile.get(tu)
    said = [] if is_empty(said) else (said if isinstance(said, list) else [said])
    name = _quote((labels or {}).get(tu) or tu)
    if said == [False]:
        return f"Technical: a vehicle fitted with it cannot switch it off ({name} is no)"
    if said == [True]:
        return f"Operational: the train can switch it off here ({name} is yes)"
    return ("Brake isolation not stated: whether the vehicles can switch the brake off decides between "
            "operational and technical")


_OVER = {"all": "all vehicles", "pantograph": "the units with a raised pantograph", "leading": "the leading cab",
         "tail": "the last vehicle"}


def combine_phrase(rule: dict) -> str:
    """How a train's value of the characteristic comes from its vehicles, in a few words."""
    over, by = rule.get("combine_over") or "all", combine_by(rule)
    if over == "train":
        return "entered for the whole train"
    who = _OVER.get(over, over)
    if over in ("leading", "tail"):
        return f"the value of {who}"
    return {"sum": f"the sum over {who}" + (" (one each unless filled in)" if rule.get("vehicle_default") else ""),
            "max": f"the highest value among {who}", "min": f"the lowest value among {who}",
            "intersection": f"the values {who} have in common", "union": f"the most demanding choice among {who}",
            "all": f"yes only when {who} have it",
            "spacing": f"the shortest distance between raised pantographs, within a unit or between {who} "
                       f"(their centres, from the vehicles' lengths)"}.get(by, by)


# --- a train: combining its vehicles into one profile ------------------------------

# role names in TrainVehicle.roles
LEADING, PANTOGRAPH = "leading", "pantograph"
NO_COMMON = "urn:rinf-atlas:no-common-value"  # an empty intersection: matches no track value


def combine_by(rule: dict) -> str:
    """How a characteristic of several vehicles makes the train's: the rule's
    combine_by, else what its constraint implies (the most demanding vehicle counts)."""
    if rule.get("combine_by"):
        return rule["combine_by"]
    c = rule["constraint"]
    if rule["kind"] == "boolean":
        return "all"
    if rule.get("options"):
        return "union"
    if rule["kind"] == "terms":
        return "intersection"
    if c in ("minInclusive", "minExclusive"):
        return "max"
    return "min"


def _vehicle_list(train: Train) -> list[tuple[int, TrainVehicle]]:
    """(group index, vehicle) for every vehicle of the train, front to back."""
    return [(i, v) for i, v in enumerate(train.vehicles) for _ in range(v.count)]


def _scope(rule: dict, train: Train) -> list[int]:
    """Indexes of the vehicle groups whose value counts for the rule."""
    over, n = rule.get("combine_over") or "all", len(train.vehicles)
    if over == "leading":
        lead = [i for i, v in enumerate(train.vehicles) if LEADING in v.roles]
        return lead[:1] or [0]
    if over == "tail":
        return [n - 1]
    if over == "pantograph":
        return [i for i, v in enumerate(train.vehicles) if PANTOGRAPH in v.roles]
    if over == "train":
        return []
    return list(range(n))


def also_fits(rule: dict, vals: list) -> list:
    """vals with every value they also fit (atlas:alsoFits, transitive): a vehicle built to
    gauging GA also fits GB and GC lines."""
    fits = rule.get("also_fits") or {}
    out = list(vals)
    for y in out:  # grows while it is walked: the closure
        for z in fits.get(y, []) if isinstance(y, str) else []:
            if z not in out:
                out.append(z)
    return out


def _norm(rule: dict, v: Any) -> Any:
    if rule["kind"] == "number":
        return _number(v, rule["key"])
    vals = _terms(v, rule["key"], rule["kind"])
    # a value that stands for another one (atlas:valueAlias): the train combines the one it stands for
    return also_fits(rule, list(dict.fromkeys(x for y in vals for x in stands_for(rule, y))))


def _apply(by: str, vals: list) -> Any:
    if by == "sum":
        return sum(vals)
    if by == "max":
        return max(vals)
    if by == "min":
        return min(vals)
    if by == "all":
        return [all(x is True for xs in vals for x in xs)]
    if by == "union":
        return sorted({x for xs in vals for x in xs}, key=str)
    common = set(vals[0])
    for xs in vals[1:]:
        common &= set(xs)
    keep = [x for x in vals[0] if x in common]
    return keep or [NO_COMMON]


def _pantograph_spacing(train: Train, own: list[tuple[int, float]], length_key: str) -> float | None:
    """The shortest distance between raised pantographs: the units' own spacing (a unit with
    two raised) and the distance between the centres of consecutive units with a pantograph
    raised, from the vehicles' lengths."""
    vals = [x for _, x in own]
    pos, at = [], 0.0
    lengths_known = True
    for i, v in _vehicle_list(train):
        ln = v.values.get(length_key)
        if is_empty(ln):
            lengths_known = False
            break
        ln = _number(ln, length_key)
        if PANTOGRAPH in v.roles:
            pos.append(at + ln / 2)
        at += ln
    if lengths_known and len(pos) > 1:
        vals.append(min(b - a for a, b in zip(pos, pos[1:])))
    return min(vals) if vals else None


def combine(rules: list[dict], train: Train) -> tuple[dict[str, Any], dict[str, dict]]:
    """A train as one profile: per characteristic the vehicles that count (combine_over:
    all, those with a pantograph raised, the leading cab, the tail, or a value entered for
    the whole train) and how their values make the train's (combine_by: sum, max, min,
    intersection, union, all). Identical vehicles count once per vehicle for a sum.

    A characteristic is not checked when a vehicle that counts has no value for it (the
    train's value is unknown). Returns the profile and, per characteristic, where its
    value comes from: {"by", "over", "from": groups that set it, "missing": groups without
    a value, "entered": true when the train's own value is used}."""
    profile: dict[str, Any] = {}
    sources: dict[str, dict] = {}
    by_key = {r["key"]: r for r in rules}
    for r in rules:
        key = r["key"]
        by, over = combine_by(r), r.get("combine_over") or "all"
        src = {"by": by, "over": over, "from": [], "missing": []}
        entered = train.values.get(key)
        if not is_empty(entered):
            profile[key] = _norm(r, entered)
            sources[key] = {**src, "entered": True}
            continue
        scope = _scope(r, train)
        default = r.get("vehicle_default")
        # the default (e.g. one raised pantograph per unit) only stands in once the train has
        # several units in scope or a value filled in; a single unit left empty is not checked
        if default is not None and sum(train.vehicles[i].count for i in scope) < 2 \
                and all(is_empty(train.vehicles[i].values.get(key)) for i in scope):
            default = None
        fw = fitted_with(rules, key) if r["constraint"] == "input" else None
        if fw:  # only the vehicles fitted with the brake count (rr:technicalUnless)
            scope = [i for i in scope if not is_empty(train.vehicles[i].values.get(fw[0]))
                     and not set(_terms(train.vehicles[i].values[fw[0]], fw[0], "terms")) <= fw[1]]
        have, missing = [], []
        for i in scope:
            v = train.vehicles[i].values.get(key)
            if is_empty(v) and default is not None:
                v = default
            (missing if is_empty(v) else have).append((i, v))
        if by == "spacing":
            own = [(i, _number(v, key)) for i, v in have]
            val = _pantograph_spacing(train, own, r.get("length_from") or "trainLength")
            if val is not None:
                profile[key] = val
                sources[key] = {**src, "from": scope}
            continue
        if not have:
            continue
        if missing:
            sources[key] = {**src, "missing": [i for i, _ in missing]}
            continue
        vals = [_norm(r, v) for _, v in have]
        counts = [train.vehicles[i].count for i, _ in have]
        if by == "sum":
            result = sum(x * n for x, n in zip(vals, counts))
            setters = [i for i, _ in have]
        else:
            result = _apply(by, vals)
            # the groups that set the value: without them it would be different
            setters = [i for k, (i, _) in enumerate(have)
                       if len(have) == 1 or _apply(by, vals[:k] + vals[k + 1:]) != result]
            # tied vehicles (e.g. two with the same highest axle load): each of them sets it
            setters = setters or [i for k, (i, _) in enumerate(have)
                                  if by in ("intersection", "union", "all") or vals[k] == result]
        profile[key] = result
        sources[key] = {**src, "from": setters}
    for key in list(profile):
        if key not in by_key:
            profile.pop(key)
    return profile, sources


def _numbers(vals: list) -> list[float]:
    return [float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]


def check_note(rule: dict, row: dict, profile: dict[str, Any], vals: list, raw: int, rules: dict[str, dict]) -> str | None:
    """A short line for the detail that says what was compared beyond the values: the
    braking distance worked out, the row of a record that applied, a choice allowed only
    under conditions."""
    c = rule["constraint"]
    facets, sec = row.get("facets") or {}, row.get("section_facets") or {}
    hits = check_hits(rule, facets)
    if hits and raw != FAIL:
        return check_message(rule, hits)
    if raw == FAIL and rule.get("technical_unless"):
        return brake_note(rule, profile, {k: r.get("label") or k for k, r in rules.items()})
    if c == "brakingDistance":
        b = rule["braking"]
        if any(True in (facets.get(fk) or []) for fk in b.get("caveat_facets") or []):
            return "The infrastructure manager has more braking requirements for this track"
        speeds = _numbers([v for fk in b["speed_facets"] for v in (facets.get(fk) or sec.get(fk) or [])])
        sv = profile.get(b.get("speed_from") or "")
        cand = ([max(speeds)] if speeds else []) + ([] if is_empty(sv) else [_number(sv, b["speed_from"])])
        if not cand:
            return "No speed to work out the braking distance from"
        v = min(cand)
        t = braking_response(rule, profile)
        steep = steepest_gradient([x for fk in b.get("gradient_facets") or [] for x in facets.get(fk) or []])
        limits = _numbers(vals)
        if (decl := declared_stop(rule, profile)) is not None:
            return declared_outcome(decl, v, steep, t, min(limits))[1] if limits else None
        dec = _number(profile[rule["key"]], rule["key"])
        dec = on_gradient(dec, steep)
        if dec <= 0:
            return f"On a {steep:g} mm/m gradient the train's deceleration does not stop it"
        d = braking_distance(v, dec, t)
        terms = f"{t:g} s response time" + (f", {steep:g} mm/m gradient" if steep else "")
        est = f"Estimated braking distance from {v:g} km/h at a mean deceleration of {_number(profile[rule['key']], rule['key']):g} m/s²: {d:.0f} m ({terms})"
        if limits and min(limits) < d:
            return f"{est}; the track allows {min(limits):g} m, met up to {braking_speed(min(limits), dec, t):.0f} km/h"
        return f"{est}: compatible on this estimate" if limits else est
    if c == "record" and vals:
        sel = rule["record"].get("select")
        spd = profile.get(sel["characteristic"]) if sel else None
        if sel and not is_empty(spd):
            n = _number(spd, sel["characteristic"])
            rows = [x for x in vals if isinstance(x, dict) and (x.get(sel["field"]) is None or x[sel["field"]] >= n)]
            rows.sort(key=lambda x: (x.get(sel["field"]) is None, x.get(sel["field"]) or 0))
            f = sel["field"]
            if not rows:
                return f"No row of the track covers a {f} of {n:g}"
            at = rows[0].get(f)
            return (f"The row without a {f} applies" if at is None
                    else f"The row for a {f} up to {at:g} applies (the vehicle's is {n:g})")
        return None
    if rule.get("options") and raw == UNKNOWN and vals:
        return "Allowed only under conditions"
    return None
