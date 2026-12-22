"""atlas: the RINF Atlas worker, on TripleTrail (docs/architecture.md). `atlas2` is the same command.

  atlas run                     poll loop (the worker container's command): syncs every
                                 environment every ATLAS_POLL_MINUTES and runs queued jobs
  atlas sync [--env E] [--force] [--now]
                                 queue a sync (a resync with --force: every graph again), or
                                 run it in this process with --now
  atlas validate [--env E] [--force] [--now]
                                 queue a data quality pass over the graphs not checked with
                                 the current shapes (every graph with --force), or run it now
  atlas validate-versions [--env E] [--force] [--minutes M]
                                 check the graphs against the other versions of ERA's shapes
                                 (quality.compare_tags) in this process, for M minutes at most
                                 (0: no limit; default quality.compare_minutes_per_pass)
  atlas shapes [--env E] [--force]
                                 install the facet shapes now when they changed
  atlas status [--env E]        datasets, last runs and queued jobs, from the `atlas` dataset
  atlas exports                 run the queued exports in this process (the poll loop runs them
                                 in the background as well)
  atlas eratv import FILE.xml|DIR...
                                 store ERATV XML exports (no request to ERATV)
  atlas eratv vocab|status      read the ERATV vocabulary from the ontology now; what is stored
                                 (the poll loop looks types up when users ask, docs/eratv.md)
  atlas load-file --env E --graph IRI [--vocab] [--no-validate] file.nt
                                 offline testing: write one N-Triples file as a graph, then
                                 install the shapes and validate (the browser tests use it)

It needs ATLAS_TRIPLETRAIL_URL (and ATLAS_TRIPLETRAIL_TOKEN for a server with tokens), with a
dataset per environment and the dataset ATLAS_STATE_DATASET (`atlas`) for the app's state.
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sys
import time
from pathlib import Path

from . import exporter2, quality2, quality_versions
from .config import settings
from .eratv.store2 import LookupService
from .ingest import Ingest
from .profiles import load_profiles
from .state import State
from .tt_store import TripleTrail

log = logging.getLogger("atlas2")
_stop = False


def _set_stop(*_):
    global _stop
    _stop = True


def _state() -> State:
    cfg = settings()
    if not cfg.tripletrail_url:
        raise SystemExit("ATLAS_TRIPLETRAIL_URL is not set: 2.0 keeps everything in TripleTrail")
    return State(TripleTrail(cfg.tripletrail_url, cfg.state_dataset, token=cfg.tripletrail_token or None))


def _envs(arg: str | None):
    cfg = settings()
    return [cfg.env(arg)] if arg else list(cfg.envs.values())


def wait_ready(tts: list[TripleTrail], should_stop=lambda: _stop, every: float = 5) -> bool:
    """Wait until every dataset is served (TripleTrail opens and warms up its datasets first)."""
    waiting = None
    while not should_stop():
        missing = [t.dataset for t in tts if not t.ready()]
        if not missing:
            return True
        if missing != waiting:
            log.info("waiting for TripleTrail at %s to serve %s", tts[0].base, ", ".join(missing))
            waiting = missing
        time.sleep(every)
    return False


def run_job(ingest: Ingest, job: dict) -> None:
    cfg = settings()
    envs = [cfg.env(job["env"])] if job.get("env") else list(cfg.envs.values())
    for env in envs:
        if _stop:
            break
        if job["kind"] in ("sync", "resync"):
            ingest.sync(env, force=job["kind"] == "resync", should_stop=lambda: _stop)
        elif job["kind"] in ("validate", "revalidate"):
            quality2.validate_pending(cfg, ingest.state, ingest.tt(env), env, force=job["kind"] == "revalidate",
                                      should_stop=lambda: _stop)
        elif job["kind"] == "shapes":
            ingest.install_shapes(env, force=True)
        else:
            raise ValueError(f"unknown job kind {job['kind']!r}")


def cmd_run(a) -> None:
    cfg, state = settings(), _state()
    signal.signal(signal.SIGTERM, _set_stop)
    signal.signal(signal.SIGINT, _set_stop)
    ingest = Ingest(cfg, state)
    if not wait_ready([state.tt] + [ingest.tt(e) for e in cfg.envs.values()]):
        return
    state.install_shapes()
    host = socket.gethostname()  # fixed in docker-compose.yml, so it survives a new container
    if n := state.requeue(f"{host}:"):
        log.info("queued %d job(s) again that an earlier run of this worker left running", n)
    worker = f"{host}:{os.getpid()}"
    exports = exporter2.ExportService(cfg, state, worker)
    if n := exports.requeue(f"{host}:"):
        log.info("queued %d export(s) again that an earlier run of this worker left running", n)
    exports.start()
    lookups = LookupService(cfg, state, worker, lambda env: exporter2.TTStore(cfg.tripletrail_url, cfg.dataset(env), state.tt.http))
    lookups.start()
    next_poll = 0.0
    while not _stop:
        job = state.claim(worker)
        if job:
            log.info("job %s: %s %s", job["iri"], job["kind"], job.get("env") or "all environments")
            try:
                run_job(ingest, job)
                state.finish_job(job["iri"], "done")
            except Exception as e:
                log.exception("job %s failed", job["iri"])
                state.finish_job(job["iri"], "failed", str(e)[:2000])
            continue
        if time.time() >= next_poll:
            for env in cfg.envs.values():
                if _stop:
                    break
                try:
                    ingest.sync(env, should_stop=lambda: _stop)
                except Exception:
                    log.exception("%s sync failed; trying again next poll", env.key)
            next_poll = time.time() + cfg.poll_interval_minutes * 60
            continue
        for _ in range(10):  # look for jobs every 10 s
            if _stop:
                break
            time.sleep(1)
    exports.stop()
    lookups.stop()


def cmd_sync(a) -> None:
    cfg, state = settings(), _state()
    if not a.now:
        iri = state.enqueue("resync" if a.force else "sync", a.env)
        print(f"queued {iri} for {a.env or 'all environments'}; the running worker picks it up shortly")
        return
    ingest = Ingest(cfg, state)
    for env in _envs(a.env):
        print(env.key, ingest.sync(env, force=a.force))


def cmd_validate(a) -> None:
    cfg, state = settings(), _state()
    if not a.now:
        iri = state.enqueue("revalidate" if a.force else "validate", a.env)
        print(f"queued {iri} for {a.env or 'all environments'}; the running worker picks it up shortly")
        return
    ingest = Ingest(cfg, state)
    for env in _envs(a.env):
        print(env.key, quality2.validate_pending(cfg, state, ingest.tt(env), env, force=a.force), "validated")


def cmd_validate_versions(a) -> None:
    cfg, state = settings(), _state()
    ingest = Ingest(cfg, state)
    for env in _envs(a.env):
        n = quality_versions.compare_pending(cfg, state, ingest.tt(env), env, force=a.force, budget_minutes=a.minutes)
        print(env.key, n, "checked against the other shapes versions")


def cmd_shapes(a) -> None:
    cfg, state = settings(), _state()
    ingest = Ingest(cfg, state)
    for env in _envs(a.env):
        print(env.key, "installed" if ingest.install_shapes(env, force=a.force) else "unchanged")
    exporter2.publish_profiles(state, [e.key for e in _envs(a.env)], load_profiles(cfg.shapes_dir))


def cmd_load_file(a) -> None:
    cfg, state = settings(), _state()
    ingest = Ingest(cfg, state)
    tt = ingest.tt(cfg.env(a.env))
    if not wait_ready([state.tt, tt], should_stop=lambda: False, every=2):
        raise SystemExit("TripleTrail is not ready")
    state.install_shapes()
    print(a.env, ingest.load_file(cfg.env(a.env), a.graph, Path(a.file), vocab=a.vocab, validate=not a.no_validate))
    exporter2.publish_profiles(state, [a.env], load_profiles(cfg.shapes_dir))


def cmd_status(a) -> None:
    state = _state()
    for env in _envs(a.env):
        ds = state.datasets(env.key)
        by = {}
        for r in ds.values():
            by[r["status"]] = by.get(r["status"], 0) + 1
        print(f"{env.key}: {len(ds)} graphs ({', '.join(f'{k} {v}' for k, v in sorted(by.items(), key=str))})")
        for r in sorted(ds.values(), key=lambda r: r["graph"]):
            if r["status"] != "loaded":
                print(f"  {r['graph']} {r['status']} {r['error'] or ''}".rstrip())
        for r in state.runs(env.key, limit=3):
            print(f"  run {r['started_at']:%Y-%m-%d %H:%M} {r['message'] or 'running'}")
    for j in state.jobs("queued") + state.jobs("running"):
        print(f"job {j['iri']} {j['kind']} {j['env'] or '*'} {j['status']}")


def cmd_eratv(a) -> None:
    from .eratv import store2
    cfg, state = settings(), _state()
    if a.what in ("vocab", "import") and not store2.refresh_vocab(
            state, lambda env: exporter2.TTStore(cfg.tripletrail_url, cfg.dataset(env), state.tt.http), list(cfg.envs)):
        raise SystemExit("no environment has the ERA ontology with era:eratvIndex yet")
    if a.what == "import":
        vocab = store2.TTBackend(state).vocab()
        ok, failed = store2.import_files(state, vocab, [Path(f) for f in a.files])
        print(f"{ok} type(s) stored, {failed} failed")
    elif a.what == "status":
        rows = state.tt.select(f"""{store2.PREFIXES}SELECT ?src (COUNT(?t) AS ?n) WHERE {{ ?t a atlas:EratvType ;
  atlas:source ?src }} GROUP BY ?src""")
        print("types:", ", ".join(f"{r['src']['value']} {r['n']['value']}" for r in rows) or "none")
        print("vocabulary:", state.setting(store2.VOCAB_ENV, store2.VOCAB_VERSION) or "not loaded")
    else:
        print("vocabulary", state.setting(store2.VOCAB_ENV, store2.VOCAB_VERSION))


def cmd_exports(a) -> None:
    cfg, state = settings(), _state()
    print(exporter2.run_queued(cfg, state), "export(s) run")


def main(argv=None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    ap = argparse.ArgumentParser(prog="atlas", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run").set_defaults(fn=cmd_run)
    s = sub.add_parser("sync")
    s.add_argument("--env")
    s.add_argument("--force", action="store_true")
    s.add_argument("--now", action="store_true")
    s.set_defaults(fn=cmd_sync)
    s = sub.add_parser("validate")
    s.add_argument("--env")
    s.add_argument("--force", action="store_true")
    s.add_argument("--now", action="store_true")
    s.set_defaults(fn=cmd_validate)
    s = sub.add_parser("validate-versions")
    s.add_argument("--env")
    s.add_argument("--force", action="store_true")
    s.add_argument("--minutes", type=float, default=None)
    s.set_defaults(fn=cmd_validate_versions)
    s = sub.add_parser("shapes")
    s.add_argument("--env")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_shapes)
    s = sub.add_parser("load-file")
    s.add_argument("--env", required=True)
    s.add_argument("--graph", required=True)
    s.add_argument("--vocab", action="store_true", help="a vocabulary or ERA's SHACL shapes graph, not a provider")
    s.add_argument("--no-validate", action="store_true")
    s.add_argument("file")
    s.set_defaults(fn=cmd_load_file)
    sub.add_parser("exports").set_defaults(fn=cmd_exports)
    s = sub.add_parser("eratv", help="ERATV vehicle types (docs/eratv.md)")
    s.add_argument("what", choices=["import", "vocab", "status"])
    s.add_argument("files", nargs="*", help="import: XML exports, or folders of them")
    s.set_defaults(fn=cmd_eratv)
    s = sub.add_parser("status")
    s.add_argument("--env")
    s.set_defaults(fn=cmd_status)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main(sys.argv[1:])
