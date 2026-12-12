"""Names of the infrastructure managers (issue #239: the facet showed "IM role of the body with an organisation code ..." or IRIs).

RINF links every element to the IM *role* of a body (`era:infrastructureManager
<.../organisationRole/0084_IM>`), and the role's only label in ERA's data is a generic
"IM role of the body with an organisation code 0084", or none at all. The body itself has no
name either. The names are in ERA's Organisation Code register (OCR), which teleref publishes
as a spreadsheet of every organisation code.

Each sync writes one graph (`NAMES_GRAPH`) with an `rdfs:label` per IM role that the data
references, and deletes the role's other `rdfs:label`s from ERA's graphs: TripleTrail shows one
label per IRI and would otherwise pick any of them.

The name of a role, first hit wins:
1. the register: the organisation whose code, second code or a revoked code it is;
2. the dataset explorer's name of the publisher with that code;
3. a label that the data gives the role or its body, other than the generic one or the code;
4. the register's list of revoked codes, as "<name> (revoked code)";
5. "Organisation code <code>", with the publisher whose data uses it when that is one.
"""
from __future__ import annotations

import hashlib
import logging
import re
import time
import zipfile
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET

import httpx

from . import era

log = logging.getLogger(__name__)

REGISTER_URL = "https://teleref.era.europa.eu/DownloadOrganizationCodes.aspx"
NAMES_GRAPH = "https://rinf-atlas.matdata.eu/graph/organisation-names"
RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"
GENERIC = re.compile(r"^\s*IM role of the body with an organisation code\b", re.I)
ROLE_CODE = re.compile(r"/([^/]+?)_IM$")

_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
       "p": "http://schemas.openxmlformats.org/package/2006/relationships"}


@dataclass
class Register:
    """ERA's Organisation Code register: name per code."""
    names: dict[str, str] = field(default_factory=dict)      # code / second code -> name
    moved: dict[str, str] = field(default_factory=dict)      # revoked code of a listed organisation -> its name
    revoked: dict[str, str] = field(default_factory=dict)    # revoked code (sheet RevokedCodes) -> name

    def __bool__(self) -> bool:
        return bool(self.names)


def _col(ref: str) -> int:
    n = 0
    for ch in ref:
        if not ch.isalpha():
            break
        n = n * 26 + (ord(ch.upper()) - 64)
    return n - 1


def read_xlsx(data: bytes) -> dict[str, list[list[str]]]:
    """Every sheet of an .xlsx as rows of strings (no styles, dates as their raw value)."""
    with zipfile.ZipFile(BytesIO(data)) as z:
        def xml(name: str):
            return ET.fromstring(z.read(name.lstrip("/")))
        strings = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in xml("xl/sharedStrings.xml").findall("m:si", _NS):
                strings.append("".join(t.text or "" for t in si.iter(f"{{{_NS['m']}}}t")))
        rels = {r.get("Id"): r.get("Target") for r in xml("xl/_rels/workbook.xml.rels").findall("p:Relationship", _NS)}
        out: dict[str, list[list[str]]] = {}
        for sh in xml("xl/workbook.xml").find("m:sheets", _NS):
            target = rels.get(sh.get(f"{{{_NS['r']}}}id"), "")
            target = target.lstrip("/") if target.startswith("/") else "xl/" + target
            rows = []
            for row in xml(target).iter(f"{{{_NS['m']}}}row"):
                cells: list[str] = []
                for c in row.findall("m:c", _NS):
                    i = _col(c.get("r", "")) if c.get("r") else len(cells)
                    v = c.find("m:v", _NS)
                    if c.get("t") == "s" and v is not None:
                        text = strings[int(v.text)]
                    elif c.get("t") == "inlineStr":
                        text = "".join(t.text or "" for t in c.iter(f"{{{_NS['m']}}}t"))
                    else:
                        text = v.text if v is not None and v.text else ""
                    cells.extend([""] * (i + 1 - len(cells)))
                    cells[i] = text
                rows.append(cells)
            out[sh.get("name", "")] = rows
        return out


def parse_register(data: bytes) -> Register:
    reg = Register()
    for name, rows in read_xlsx(data).items():
        if not rows:
            continue
        head = [h.strip().lower() for h in rows[0]]

        def get(row, col):
            i = head.index(col) if col in head else -1
            return " ".join(row[i].split()) if 0 <= i < len(row) else ""
        if "revoked code" in head:  # sheet RevokedCodes: Organisation Name, Revoked Code, Revocation Date
            for row in rows[1:]:
                if (code := get(row, "revoked code")) and (org := get(row, "organisation name")):
                    reg.revoked.setdefault(code, org)
        elif "code" in head and "organisation name" in head:
            for row in rows[1:]:
                org = get(row, "organisation name")
                if not org:
                    continue
                for code in (get(row, "code"), get(row, "second code")):
                    if code:
                        reg.names.setdefault(code, org)
                for code in re.split(r"[\s,;]+", row[head.index("revoked codes")] if "revoked codes" in head
                                     and head.index("revoked codes") < len(row) else ""):
                    if code:
                        reg.moved.setdefault(code, org)
    return reg


def load_register(url: str | None, cache: Path | None, max_age_hours: float = 24) -> Register:
    """The register, downloaded at most once per `max_age_hours` (kept in `cache`). An old cached
    copy is used when the download fails; an empty Register when there is neither."""
    if not url:
        return Register()
    fresh = cache is not None and cache.exists() and time.time() - cache.stat().st_mtime < max_age_hours * 3600
    data = None
    if not fresh:
        try:
            with httpx.Client(timeout=httpx.Timeout(120, connect=30), headers=era.UA, follow_redirects=True) as c:
                r = c.get(url)
                r.raise_for_status()
                data = r.content
            reg = parse_register(data)
            if not reg:
                raise ValueError("no organisation codes in the download")
            if cache is not None:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_bytes(data)
            return reg
        except (httpx.HTTPError, zipfile.BadZipFile, ET.ParseError, ValueError, KeyError) as e:
            log.warning("organisation code register %s unavailable: %s", url, e)
    if cache is not None and cache.exists():
        try:
            return parse_register(cache.read_bytes())
        except (zipfile.BadZipFile, ET.ParseError, KeyError) as e:
            log.warning("cached organisation code register %s unreadable: %s", cache, e)
    return Register()


ROLES_QUERY = """PREFIX era: <http://data.europa.eu/949/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?role ?g ?code ?label WHERE {
  { SELECT DISTINCT ?role ?g WHERE { GRAPH ?g { ?x era:infrastructureManager ?role } FILTER(isIRI(?role)) } }
  OPTIONAL { ?role era:roleOf ?body . ?body era:organisationCode ?code }
  OPTIONAL { { ?role rdfs:label ?label } UNION { ?role era:roleOf/rdfs:label ?label } }
}"""


@dataclass
class Role:
    iri: str
    codes: set[str] = field(default_factory=set)
    labels: set[str] = field(default_factory=set)
    graphs: set[str] = field(default_factory=set)

    @property
    def code(self) -> str | None:
        m = ROLE_CODE.search(self.iri)
        if m:
            return m.group(1)
        return min(self.codes) if self.codes else None


def roles_from_bindings(rows: list[dict]) -> dict[str, Role]:
    out: dict[str, Role] = {}
    for b in rows:
        iri = b["role"]["value"]
        r = out.setdefault(iri, Role(iri))
        if "code" in b:
            r.codes.add(b["code"]["value"].strip())
        if "label" in b:
            r.labels.add(b["label"]["value"].strip())
        if "g" in b:
            r.graphs.add(b["g"]["value"])
    return out


def name_of(role: Role, reg: Register, publishers: dict[str, str]) -> str:
    codes = [c for c in [role.code, *sorted(role.codes)] if c]
    for c in codes:
        if c in reg.names:
            return reg.names[c]
    for c in codes:
        if c in reg.moved:
            return reg.moved[c]
    for c in codes:
        if publishers.get(c):
            return publishers[c]
    own = sorted(lb for lb in role.labels if lb and not GENERIC.match(lb) and lb not in codes)
    if own:
        return own[0]
    for c in codes:
        if c in reg.revoked:
            return f"{reg.revoked[c]} (revoked code)"
    name = f"Organisation code {codes[0]}" if codes else role.iri.rsplit("/", 1)[-1]
    # Not in the register: say whose data uses it, when that is one publisher.
    by = {publishers.get(g.rstrip("/").rsplit("/", 1)[-1]) for g in role.graphs}
    if len(by) == 1 and (who := by.pop()):
        name += f" (in the data of {who})"
    return name


def _lit(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r") + '"@en'


def ntriples(names: dict[str, str]) -> str:
    return "".join(f"<{iri}> <{RDFS_LABEL}> {_lit(name)} .\n" for iri, name in sorted(names.items()))


def digest(names: dict[str, str]) -> str:
    return hashlib.sha256(ntriples(names).encode()).hexdigest()[:16]


def drop_other_labels(tt, iris: list[str], batch: int = 200) -> None:
    """Deletes the `rdfs:label`s of `iris` in every graph but NAMES_GRAPH."""
    for i in range(0, len(iris), batch):
        values = " ".join(f"<{x}>" for x in iris[i:i + batch])
        tt.update(f"""DELETE {{ GRAPH ?g {{ ?r <{RDFS_LABEL}> ?l }} }}
WHERE {{ VALUES ?r {{ {values} }} GRAPH ?g {{ ?r <{RDFS_LABEL}> ?l }} FILTER(?g != <{NAMES_GRAPH}>) }}""")
