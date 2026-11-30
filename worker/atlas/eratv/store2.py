"""ERATV vehicle types and lookups for 2.0, in TripleTrail's `atlas` dataset (docs/eratv.md).

1.x keeps them in the eratv_* tables; here they are `atlas:EratvType` and `atlas:EratvRequest`
records (atlas.state), and the vocabulary (ERATV parameter numbers -> ontology properties) is a
setting read from an environment's dataset over SPARQL. `TTBackend` has the methods of
atlas.eratv.lookup.PgBackend, so the same `Lookups` does the requests.

The bulk harvest (list sync, full pass) stays 1.x only: ERATV answers it with a CAPTCHA.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import threading
import time
import uuid
from datetime import timedelta
from pathlib import Path

from ..config import Settings
from ..state import PREFIXES, State, lit, now, value
from . import vocab as vocab_mod
from .convert import convert
from .lookup import Lookups
from .parse import TYPE_ID, parse

log = logging.getLogger(__name__)

VOCAB_ENV = "eratv"          # the settings' environment for the vocabulary
VOCAB_KEY, VOCAB_VERSION = "vocab", "vocab-version"


def type_iri(tid: str) -> str:
    return f"urn:atlas:eratv:type:{tid}"


def request_iri(rid: str) -> str:
    return f"urn:atlas:eratv:request:{rid}"


def _one(state: State, iri: str, fields: list[str]) -> dict | None:
    """Some fields of one record (the XML and Turtle are large: only read when needed)."""
    from ..state import RECORDS
    spec = {**RECORDS["atlas:EratvType"][1], **RECORDS["atlas:EratvRequest"][1]}
    opt = " ".join(f"OPTIONAL {{ <{iri}> {spec[f][0]} ?{f} }}" for f in fields)
    rows = state.tt.select(f"{PREFIXES}SELECT * WHERE {{ <{iri}> a ?c . {opt} }}")
    return {f: value(rows[0].get(f)) for f in fields} if rows else None


def store(state: State, vocab: vocab_mod.Vocab, xml: bytes, internal_id: int | None = None,
          last_update: str | None = None, typestate: str = "PUBLISHED", source: str = "eratv") -> tuple[str, bool]:
    """Converts and writes one published record (as atlas.eratv.harvest.store). Returns (Type ID, changed).
    An upload never replaces a type that was fetched or imported."""
    sha = hashlib.sha256(xml).hexdigest()
    rec = parse(xml)
    if not TYPE_ID.match(rec.type_id):
        raise ValueError(f"not an ERATV Type ID: {rec.type_id[:40]!r}")
    old = _one(state, type_iri(rec.type_id), ["xml_sha", "last_update", "source", "internal_id"])
    if old and source == "upload" and old["source"] not in (None, "upload"):
        return rec.type_id, False
    lu = last_update or (old or {}).get("last_update")
    res = convert(rec, vocab, state=typestate, last_update=lu)
    s = res.summary
    t = now()
    state._set(type_iri(rec.type_id), "atlas:EratvType", type_id=rec.type_id, type_number=s["typeNumber"],
               internal_id=internal_id if internal_id is not None else (old or {}).get("internal_id"),
               state=typestate, name=s["name"], category=s["category"], subcategory=s["subcategory"],
               manufacturer=s["manufacturer"], last_update=lu, summary=json.dumps(s), unmapped=json.dumps(res.unmapped),
               coverage=None if res.coverage is None else repr(float(res.coverage)), ttl=res.turtle(),
               xml=base64.b64encode(xml).decode(), xml_sha=sha, source=source, fetched_at=t, converted_at=t)
    return rec.type_id, (old is None or old["xml_sha"] != sha)


def withdraw(state: State, tid: str, why: str | None) -> None:
    if _one(state, type_iri(tid), ["type_id"]):
        state.tt.update(f"DELETE WHERE {{ <{type_iri(tid)}> ?p ?o }}")
        log.info("ERATV %s is no longer published (%s): removed", tid, why or "gone")


def refresh_vocab(state: State, store_for_env, envs: list[str]) -> bool:
    """The ERATV mapping from the first environment whose dataset has it, kept as a setting.
    `store_for_env(env)`: a pyoxigraph-like store on that dataset (atlas.exporter2.TTStore)."""
    for env in envs:
        v = vocab_mod.load(store_for_env(env))
        if v.is_empty():
            continue
        text = json.dumps(vocab_mod.to_json(v), sort_keys=True)
        digest = hashlib.sha256(text.encode()).hexdigest()[:16]
        if state.setting(VOCAB_ENV, VOCAB_VERSION) != digest:
            state.set_setting(VOCAB_ENV, VOCAB_KEY, text)
            state.set_setting(VOCAB_ENV, VOCAB_VERSION, digest)
            log.info("ERATV vocabulary from %s: %d properties", env, len(v.by_iri))
        return True
    return False


def import_files(state: State, vocab: vocab_mod.Vocab, paths: list[Path]) -> tuple[int, int]:
    """XML exports downloaded some other way (atlas2 eratv import); no request to ERATV."""
    files = [f for p in paths for f in (sorted(p.glob("*.xml")) if p.is_dir() else [p])]
    ok = failed = 0
    for f in files:
        try:
            store(state, vocab, f.read_bytes(), source="import")
            ok += 1
        except Exception as e:  # noqa: BLE001 - one bad file must not stop the others
            log.warning("ERATV import %s failed: %s", f, e)
            failed += 1
    return ok, failed


class TTBackend:
    """atlas.eratv.lookup.PgBackend's methods over the `atlas` dataset."""

    def __init__(self, state: State, worker: str = "worker"):
        self.state = state
        self.worker = worker

    def claim(self) -> dict | None:
        token = f"{self.worker}:{uuid.uuid4().hex}"
        self.state.tt.update(f"""{PREFIXES}DELETE {{ ?j atlas:status "queued" }}
INSERT {{ ?j atlas:status "running" ; atlas:claimedBy {lit(token, 'str')} }}
WHERE {{ {{ SELECT ?j WHERE {{ ?j a atlas:EratvRequest ; atlas:status "queued" ; atlas:requestedAt ?c }}
          ORDER BY ?c ?j LIMIT 1 }} }}""")
        rows = self.state.tt.select(f"""{PREFIXES}SELECT ?j WHERE {{ ?j a atlas:EratvRequest ;
  atlas:claimedBy {lit(token, 'str')} }}""")
        if not rows:
            return None
        iri = rows[0]["j"]["value"]
        r = _one(self.state, iri, ["type_id", "xml", "filename", "refresh"])
        return {"id": iri.rsplit(":", 1)[-1], "type_id": r["type_id"],
                "xml": base64.b64decode(r["xml"]) if r["xml"] else None,
                "filename": r["filename"], "refresh": bool(r["refresh"])}

    def finish(self, rid, status: str, type_id: str | None, reason: str | None, message: str | None) -> None:
        fields = {"status": status, "reason": reason, "message": message, "xml": None, "finished_at": now()}
        if type_id:
            fields["type_id"] = type_id
        self.state._set(request_iri(rid), "atlas:EratvRequest", **fields)

    def sweep(self) -> None:
        t = now()
        rows = self.state.tt.select(f"""{PREFIXES}SELECT ?j ?s ?at WHERE {{ ?j a atlas:EratvRequest ;
  atlas:status ?s ; atlas:requestedAt ?at }}""")
        for r in rows:
            iri, at = r["j"]["value"], value(r["at"])
            if at < t - timedelta(days=1):
                self.state.tt.update(f"DELETE WHERE {{ <{iri}> ?p ?o }}")
            elif r["s"]["value"] == "running" and at < t - timedelta(minutes=15):
                self.state._set(iri, "atlas:EratvRequest", status="failed", reason="error", xml=None,
                                message="the lookup was interrupted; try again", finished_at=t)

    def vocab_version(self) -> str | None:
        return self.state.setting(VOCAB_ENV, VOCAB_VERSION)

    def vocab(self) -> vocab_mod.Vocab:
        return vocab_mod.from_json(json.loads(self.state.setting(VOCAB_ENV, VOCAB_KEY) or "{}"))

    def source(self, tid: str) -> str | None:
        r = _one(self.state, type_iri(tid), ["source"])
        return r["source"] if r else None

    def age(self, tid: str) -> float | None:
        r = _one(self.state, type_iri(tid), ["source", "fetched_at"])
        if not r or r["source"] == "upload" or not r["fetched_at"]:
            return None
        return (now() - r["fetched_at"]).total_seconds()

    def store(self, vocab, xml: bytes, internal_id: int | None = None, source: str = "eratv") -> tuple[str, bool]:
        return store(self.state, vocab, xml, internal_id, source=source)

    def withdraw(self, tid: str, why: str | None) -> None:
        withdraw(self.state, tid, why)

    def note_id(self, internal_id: int, tid: str | None, why: str | None) -> None:
        pass  # only the full pass (1.x) needs what each internal id answered

    def rollback(self) -> None:
        pass


class LookupService:
    """Background thread of `atlas2 run`: does the queued lookups as they come, and keeps the
    vocabulary current (every hour, from the first environment that has the ontology)."""

    def __init__(self, cfg: Settings, state: State, worker: str, store_for_env):
        self.cfg = cfg
        self.backend = TTBackend(state, worker)
        self.lookups = Lookups(cfg)
        self.store_for_env = store_for_env
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="eratv-lookup", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        last_sweep = last_vocab = 0.0
        while not self._stop.is_set():
            try:
                if time.time() - last_vocab > 3600:
                    if refresh_vocab(self.backend.state, self.store_for_env, list(self.cfg.envs)):
                        last_vocab = time.time()
                if time.time() - last_sweep > 600:
                    self.lookups.sweep(self.backend)
                    last_sweep = time.time()
                if self.lookups.step(self.backend):
                    continue
            except Exception:
                log.exception("ERATV lookups failed; retrying")
                self._stop.wait(30)
            self._stop.wait(1.5)
