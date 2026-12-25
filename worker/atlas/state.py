"""RINF Atlas 2.0's own state, kept in the TripleTrail dataset `atlas` (docs/tripletrail-migration.md).

There is no SQL database in 2.0. What the worker and the API share lives as RDF in a dataset of
its own on the same TripleTrail server, next to `prod` and `uat`, in that dataset's default graph:

- `dcat:Dataset` per ERA graph and environment: fingerprint, status, triples, error, explorer
  metadata (title, provider, country, published, dataset id, file name), when it was loaded;
- `atlas:IngestRun` per sync of an environment, with its counts;
- `atlas:Job`: a queue of work for the worker (sync, resync ...), claimed with one SPARQL update
  so that two workers never take the same job;
- `atlas:Export`: an export the api queued and the worker writes (atlas.exporter2);
- `atlas:EratvType` and `atlas:EratvRequest`: ERATV vehicle types and the lookups users ask
  for (atlas.eratv.store2);
- `atlas:Setting`: small values per environment, such as the digest of the shapes installed.

Every record is an IRI under `urn:atlas:`. A change is one SPARQL update that deletes the
record's old values of the properties it writes and inserts the new ones.

`SHAPES` describes the same records as SHACL. Installed as the dataset's own shape set, they
give TripleTrail's REST API (`/atlas/api/v1/datasets`, `/jobs`, ...) and its describe pages.
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone
from urllib.parse import quote

from .tt_store import TripleTrail

ATLAS = "https://rinf-atlas.matdata.eu/ns#"
XSD = "http://www.w3.org/2001/XMLSchema#"
PREFIXES = f"""PREFIX atlas: <{ATLAS}>
PREFIX dcat: <http://www.w3.org/ns/dcat#>
PREFIX dct: <http://purl.org/dc/terms/>
PREFIX xsd: <{XSD}>
"""
# The records: class -> (REST API key, {field: (property, kind)}). Kinds: str, int, dt, iri.
RECORDS: dict[str, tuple[str, dict[str, tuple[str, str]]]] = {
    "dcat:Dataset": ("datasets", {
        "env": ("atlas:env", "str"),
        "graph": ("atlas:graph", "iri"),
        "kind": ("atlas:kind", "str"),                 # provider | vocab
        "title": ("dct:title", "str"),
        "provider": ("atlas:provider", "str"),
        "country": ("atlas:country", "str"),
        "modified": ("dct:modified", "dt"),            # publication date from ERA's dataset explorer
        "dataset_id": ("atlas:datasetId", "str"),
        "file_name": ("atlas:fileName", "str"),
        "triples": ("atlas:triples", "int"),
        "fingerprint": ("atlas:fingerprint", "str"),
        "seen": ("atlas:seenFingerprint", "str"),      # a changed fingerprint waiting to settle (atlas.ingest)
        # ERA's copy shrank sharply and is not loaded (atlas.ingest hold_back): since when, its
        # triples, and since when it has had that many
        "held_since": ("atlas:heldSince", "dt"),
        "held_triples": ("atlas:heldTriples", "int"),
        "held_at": ("atlas:heldAt", "dt"),
        "status": ("atlas:status", "str"),             # loading | loaded | failed | removed
        "error": ("atlas:error", "str"),
        "ingested_at": ("atlas:ingestedAt", "dt"),
        # resources of the facet shapes' classes in the graph (atlas.ingest count_features)
        "features": ("atlas:features", "int"),
        "features_data": ("atlas:featuresData", "str"),  # the graph's fingerprint and classes when counted
        # its last validation (atlas.quality2)
        "qa_status": ("atlas:qaStatus", "str"),        # conforms | violations | warnings | info | skipped | failed
        "qa_violations": ("atlas:qaViolations", "int"),
        "qa_warnings": ("atlas:qaWarnings", "int"),
        "qa_infos": ("atlas:qaInfos", "int"),
        "qa_note": ("atlas:qaNote", "str"),
        "qa_shapes": ("atlas:qaShapes", "str"),         # the shapes it was checked against
        "qa_fingerprint": ("atlas:qaFingerprint", "str"),  # shapes, rules left out, vocabularies, validator
        "qa_data": ("atlas:qaData", "str"),             # the graph's fingerprint when it was checked
        "qa_at": ("atlas:qaAt", "dt"),
    }),
    "atlas:IngestRun": ("ingest-runs", {
        "env": ("atlas:env", "str"),
        "started_at": ("atlas:startedAt", "dt"),
        "finished_at": ("atlas:finishedAt", "dt"),
        "new": ("atlas:newGraphs", "int"),
        "changed": ("atlas:changedGraphs", "int"),
        "removed": ("atlas:removedGraphs", "int"),
        "failed": ("atlas:failedGraphs", "int"),
        "message": ("atlas:message", "str"),
    }),
    "atlas:Job": ("jobs", {
        "kind": ("atlas:jobKind", "str"),              # sync | resync
        "env": ("atlas:env", "str"),
        "status": ("atlas:status", "str"),             # queued | running | done | failed
        "created_at": ("atlas:createdAt", "dt"),
        "started_at": ("atlas:startedAt", "dt"),
        "finished_at": ("atlas:finishedAt", "dt"),
        "claimed_by": ("atlas:claimedBy", "str"),
        "error": ("atlas:error", "str"),
    }),
    # An export (api/app2/exports2.py queues it, atlas.exporter2 writes the file): the request as
    # JSON, the progress, and the graphs read (JSON) for the recipe.
    "atlas:Export": ("exports", {
        "env": ("atlas:env", "str"),
        "request": ("atlas:request", "str"),
        "status": ("atlas:status", "str"),             # queued | running | done | failed | cancelled | expired
        "total": ("atlas:total", "int"),
        "done": ("atlas:done", "int"),
        "bytes": ("atlas:bytes", "int"),
        "filename": ("atlas:filename", "str"),
        "path": ("atlas:path", "str"),
        "warning": ("atlas:warning", "str"),
        "error": ("atlas:error", "str"),
        "datasets": ("atlas:datasets", "str"),
        "created_at": ("atlas:createdAt", "dt"),
        "started_at": ("atlas:startedAt", "dt"),
        "finished_at": ("atlas:finishedAt", "dt"),
        "expires_at": ("atlas:expiresAt", "dt"),
        "claimed_by": ("atlas:claimedBy", "str"),
    }),
    # ERATV vehicle types (atlas.eratv.store2): one per Type ID, the XML as exported (base64) and
    # its conversion; a lookup a user asked for (a Type ID, or an uploaded XML export).
    "atlas:EratvType": ("eratv-types", {
        "type_id": ("atlas:typeId", "str"),
        "type_number": ("atlas:typeNumber", "str"),
        "internal_id": ("atlas:internalId", "int"),
        "state": ("atlas:typeState", "str"),
        "name": ("atlas:name", "str"),
        "category": ("atlas:category", "str"),
        "subcategory": ("atlas:subcategory", "str"),
        "manufacturer": ("atlas:manufacturer", "str"),
        "last_update": ("atlas:lastUpdate", "str"),
        "summary": ("atlas:summary", "str"),
        "unmapped": ("atlas:unmapped", "str"),
        "coverage": ("atlas:coverage", "str"),
        "ttl": ("atlas:turtle", "str"),
        "xml": ("atlas:xml", "str"),
        "xml_sha": ("atlas:xmlSha", "str"),
        "source": ("atlas:source", "str"),              # eratv | import | upload
        "fetched_at": ("atlas:fetchedAt", "dt"),
        "converted_at": ("atlas:convertedAt", "dt"),
    }),
    "atlas:EratvRequest": ("eratv-requests", {
        "type_id": ("atlas:typeId", "str"),
        "xml": ("atlas:xml", "str"),
        "filename": ("atlas:filename", "str"),
        "refresh": ("atlas:refresh", "int"),
        "status": ("atlas:status", "str"),             # queued | running | done | failed
        "reason": ("atlas:reason", "str"),
        "message": ("atlas:message", "str"),
        "requested_at": ("atlas:requestedAt", "dt"),
        "finished_at": ("atlas:finishedAt", "dt"),
        "claimed_by": ("atlas:claimedBy", "str"),
    }),
    "atlas:Setting": ("settings", {
        "env": ("atlas:env", "str"),
        "key": ("atlas:key", "str"),
        "value": ("atlas:value", "str"),
    }),
}
DATASET = RECORDS["dcat:Dataset"][1]
_DT = {"str": "xsd:string", "int": "xsd:integer", "dt": "xsd:dateTime"}


def _shapes() -> str:
    out = [PREFIXES.replace("PREFIX ", "@prefix ").replace(">\n", "> .\n"),
           "@prefix sh: <http://www.w3.org/ns/shacl#> .\n@prefix tts: <http://w3id.org/tripletrail/shapes#> .\n"]
    for cls, (key, fields) in RECORDS.items():
        name = cls.split(":")[1]
        props = []
        for f, (p, kind) in fields.items():
            kind_line = "sh:nodeKind sh:IRI" if kind == "iri" else f"sh:datatype {_DT[kind]}"
            props.append(f"  sh:property [ sh:path {p} ; tts:key \"{f}\" ; {kind_line} ; sh:maxCount 1 ]")
        out.append(f"atlas:{name}Shape a sh:NodeShape ;\n  sh:targetClass {cls} ;\n  tts:key \"{key}\" ;\n"
                   + " ;\n".join(props) + " .\n")
    return "\n".join(out)


SHAPES = _shapes()


def now() -> datetime:
    return datetime.now(timezone.utc)


def lit(v, kind: str) -> str:
    """A SPARQL term for a Python value."""
    if kind == "iri":
        return f"<{v}>"
    if kind == "int":
        return f'"{int(v)}"^^xsd:integer'
    if kind == "dt":
        if isinstance(v, datetime):
            v = (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()
        return f'"{v}"^^xsd:dateTime'
    s = str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")
    return f'"{s}"'


def value(b: dict | None):
    """A Python value for a SPARQL JSON result binding."""
    if not b:
        return None
    v, dt = b["value"], b.get("datatype", "")
    if dt in (XSD + "integer", XSD + "long", XSD + "int"):
        return int(v)
    if dt == XSD + "dateTime":
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    return v


def dataset_iri(env: str, graph: str) -> str:
    return f"urn:atlas:{env}:dataset:{quote(graph, safe='')}"


class State:
    """The records of the `atlas` dataset (TripleTrail client on that dataset)."""

    def __init__(self, tt: TripleTrail):
        self.tt = tt

    def install_shapes(self) -> None:
        self.tt.put_shapes({"atlas-state.ttl": SHAPES},
                           {"name": "rinf-atlas state", "digest": hashlib.sha256(SHAPES.encode()).hexdigest()})

    # --- low level -------------------------------------------------------------------------------
    def _set(self, iri: str, cls: str, **fields) -> None:
        """Replace these fields of one record (a value None removes the field)."""
        spec = RECORDS[cls][1]
        unknown = set(fields) - set(spec)
        if unknown:
            raise KeyError(f"unknown {cls} fields: {', '.join(sorted(unknown))}")
        props = [spec[f][0] for f in fields]
        old = " ".join(f"<{iri}> {p} ?o{i} ." for i, p in enumerate(props))
        where = " ".join(f"OPTIONAL {{ <{iri}> {p} ?o{i} }}" for i, p in enumerate(props))
        new = " ".join(f"<{iri}> {spec[f][0]} {lit(v, spec[f][1])} ." for f, v in fields.items() if v is not None)
        self.tt.update(f"{PREFIXES}DELETE {{ {old} }}\nINSERT {{ <{iri}> a {cls} . {new} }}\nWHERE {{ {where} }}")

    def _records(self, cls: str, where: str = "", order: str = "", limit: int | None = None) -> list[dict]:
        spec = RECORDS[cls][1]
        opt = " ".join(f"OPTIONAL {{ ?r {p} ?{f} }}" for f, (p, _) in spec.items())
        q = f"SELECT ?r {' '.join('?' + f for f in spec)} WHERE {{ ?r a {cls} . {where} {opt} }}"
        if order:
            q += f" ORDER BY {order}"
        if limit:
            q += f" LIMIT {int(limit)}"
        return [{"iri": r["r"]["value"], **{f: value(r.get(f)) for f in spec}} for r in self.tt.select(PREFIXES + q)]

    # --- datasets --------------------------------------------------------------------------------
    def datasets(self, env: str) -> dict[str, dict]:
        """Every dataset record of the environment, by graph IRI."""
        rows = self._records("dcat:Dataset", f"?r atlas:env {lit(env, 'str')} .")
        return {r["graph"]: r for r in rows if r["graph"]}

    def set_dataset(self, env: str, graph: str, **fields) -> None:
        self._set(dataset_iri(env, graph), "dcat:Dataset", env=env, graph=graph, **fields)

    # --- ingest runs -----------------------------------------------------------------------------
    def start_run(self, env: str) -> str:
        iri = f"urn:atlas:{env}:run:{uuid.uuid4().hex}"
        self._set(iri, "atlas:IngestRun", env=env, started_at=now())
        return iri

    def finish_run(self, iri: str, new: int, changed: int, removed: int, failed: int, message: str) -> None:
        self._set(iri, "atlas:IngestRun", finished_at=now(), new=new, changed=changed, removed=removed,
                  failed=failed, message=message)

    def runs(self, env: str, limit: int = 20) -> list[dict]:
        return self._records("atlas:IngestRun", f"?r atlas:env {lit(env, 'str')} .", "DESC(?started_at)", limit)

    # --- jobs ------------------------------------------------------------------------------------
    def enqueue(self, kind: str, env: str | None = None) -> str:
        iri = f"urn:atlas:job:{uuid.uuid4().hex}"
        self._set(iri, "atlas:Job", kind=kind, env=env, status="queued", created_at=now())
        return iri

    def claim(self, worker: str) -> dict | None:
        """Take the oldest queued job in one update, so that two workers never get the same one."""
        token = f"{worker}:{uuid.uuid4().hex}"
        self.tt.update(f"""{PREFIXES}DELETE {{ ?j atlas:status "queued" }}
INSERT {{ ?j atlas:status "running" ; atlas:claimedBy {lit(token, 'str')} ; atlas:startedAt {lit(now(), 'dt')} }}
WHERE {{ {{ SELECT ?j WHERE {{ ?j a atlas:Job ; atlas:status "queued" ; atlas:createdAt ?c }}
          ORDER BY ?c ?j LIMIT 1 }} }}""")
        rows = self._records("atlas:Job", f"?r atlas:claimedBy {lit(token, 'str')} .")
        return rows[0] if rows else None

    def requeue(self, worker_prefix: str) -> int:
        """Put the jobs left running by an earlier process of this worker (killed mid-job) back in the queue."""
        stale = [j for j in self.jobs("running", limit=1000)
                 if (j["claimed_by"] or "").startswith(worker_prefix)]
        for j in stale:
            self._set(j["iri"], "atlas:Job", status="queued", claimed_by=None, started_at=None)
        return len(stale)

    def finish_job(self, iri: str, status: str, error: str | None = None) -> None:
        self._set(iri, "atlas:Job", status=status, finished_at=now(), error=error)

    def jobs(self, status: str | None = None, limit: int = 50) -> list[dict]:
        where = f"?r atlas:status {lit(status, 'str')} ." if status else ""
        return self._records("atlas:Job", where, "DESC(?created_at)", limit)

    # --- exports ---------------------------------------------------------------------------------
    @staticmethod
    def export_iri(eid: str) -> str:
        return f"urn:atlas:export:{quote(eid, safe='')}"

    def set_export(self, eid: str, **fields) -> None:
        self._set(self.export_iri(eid), "atlas:Export", **fields)

    def export(self, eid: str) -> dict | None:
        rows = self._records("atlas:Export", f"FILTER(?r = <{self.export_iri(eid)}>)")
        return rows[0] if rows else None

    def exports(self, status: str | None = None, limit: int = 1000) -> list[dict]:
        where = f"?r atlas:status {lit(status, 'str')} ." if status else ""
        return self._records("atlas:Export", where, "?created_at", limit)

    def claim_export(self, worker: str) -> dict | None:
        """Take the oldest queued export in one update (as claim)."""
        token = f"{worker}:{uuid.uuid4().hex}"
        self.tt.update(f"""{PREFIXES}DELETE {{ ?j atlas:status "queued" }}
INSERT {{ ?j atlas:status "running" ; atlas:claimedBy {lit(token, 'str')} ; atlas:startedAt {lit(now(), 'dt')} }}
WHERE {{ {{ SELECT ?j WHERE {{ ?j a atlas:Export ; atlas:status "queued" ; atlas:createdAt ?c }}
          ORDER BY ?c ?j LIMIT 1 }} }}""")
        rows = self._records("atlas:Export", f"?r atlas:claimedBy {lit(token, 'str')} .")
        return rows[0] if rows else None

    def forget_export(self, eid: str) -> None:
        self.tt.update(f"DELETE WHERE {{ <{self.export_iri(eid)}> ?p ?o }}")

    # --- settings --------------------------------------------------------------------------------
    def setting(self, env: str, key: str) -> str | None:
        rows = self.tt.select(f"{PREFIXES}SELECT ?v WHERE {{ <{self._setting_iri(env, key)}> atlas:value ?v }}")
        return rows[0]["v"]["value"] if rows else None

    def set_setting(self, env: str, key: str, value_: str | None) -> None:
        self._set(self._setting_iri(env, key), "atlas:Setting", env=env, key=key, value=value_)

    @staticmethod
    def _setting_iri(env: str, key: str) -> str:
        return f"urn:atlas:{env}:setting:{hashlib.sha1(key.encode()).hexdigest()[:16]}"
