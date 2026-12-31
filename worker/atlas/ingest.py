"""RINF Atlas 2.0 ingest: ERA's named graphs straight into TripleTrail (docs/tripletrail-migration.md).

Each environment is the TripleTrail dataset of its key (`prod`, `uat`): one named graph per ERA
graph, under the same IRI, and the facet shapes as its shape set. There is no mirror and no
index: TripleTrail's map, facets, search and OGC API answer from the graphs themselves.

One sync of an environment:
1. the vocabulary graphs (ontology, SKOS, countries) and ERA's SHACL shapes graph: written again
   when their size changed;
2. the provider graphs: written again when their fingerprint (dataset id, publication date and
   triples) changed and the change has settled (see `settled`), unless it shrank sharply (see
   `Ingest.hold_back`). A graph is downloaded to a file
   and written with one Graph Store `PUT`, so TripleTrail swaps it in one step;
3. graphs that are gone from ERA, or are now excluded by the config: `DELETE`d;
4. which elements are not valid today (atlas.validity), when the day or a graph changed; also
   looked at first of all, so that a new day counts while ERA is down;
5. the names of the infrastructure managers (atlas.orgs): one graph of `rdfs:label`s from ERA's
   Organisation Code register, in place of the generic "IM role of the body ..." labels; and
   the providers' own labels of what ERA's vocabularies name (a country, a code) deleted, and
   the codes that nobody names given one (atlas.codes);
6. which elements of a class with `atlas:presentWhen` exist (atlas.presence), when a graph or a rule
   changed, and then the facet shapes, when `tripletrail shapes import-atlas` gives files other than
   the ones installed;
7. the features of each provider graph: its resources of the facet shapes' classes, counted
   again when the graph or the classes changed (the Datasets dialog shows them);
8. data quality (atlas.quality2);
9. data quality under other versions of ERA's shapes (atlas.quality_versions).

What was written is kept in the `atlas` dataset (`atlas.state`): a `dcat:Dataset` per graph
with its fingerprint and status, an `atlas:IngestRun` per sync, and the digest of the shapes.
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import subprocess
import time
import uuid
from datetime import timedelta
from pathlib import Path

from . import codes, defs, era, orgs, presence, quality2, quality_versions, validity
from .config import Env, Settings
from .shapes import PREFIXES, RDFS, SECTION_CLASS, ShapeSet, load_shapes, rolled_up
from .state import State, now
from .tt_store import (
    HIDE_GENERATED,
    OTHER_CLASSES_FILE,
    PACK_VERSION,
    TripleTrail,
    atlas_pack,
    describe_files,
    hidden_classes,
    shaped_in_data,
)

log = logging.getLogger(__name__)

SKOS_PREF = "http://www.w3.org/2004/02/skos/core#prefLabel"

SHAPES_KEY = "facet-shapes"
DEFS_KEY = "defs"  # the compiled shapes for the api (atlas.defs)
# "pending" from the moment a graph is written (its generic role labels are back) until
# write_names has deleted them: a names step that fails or is skipped is made up for next sync.
ROLE_LABELS_KEY = "role-labels"
# The same for the providers' labels of ERA's concepts (drop_provider_labels). Unset on an instance
# from before it: the first sync deletes them, without loading a graph again.
SHARED_LABELS_KEY = "shared-labels"
# What the names of the codes were last written for (atlas.codes), or "pending" after a graph was.
CODE_NAMES_KEY = "code-names"
QUALITY_SET_FILE = "_atlas-quality.ttl"
ROLL_UP_SET_FILE = "_atlas-roll-up.ttl"


def quality_facet(classes: list[str]) -> str:
    """Turtle that gives each class shape (by its key) the `quality` facet: the worst severity of an element
    in any dataset, else `unchecked` when a dataset that holds it was not checked, else `ok`
    (atlas.quality2, planning/decisions/0010). TripleTrail's own (`tts:qualityReport`) has no `unchecked`."""
    sh = quality2.SH
    value = '"ok"'
    value = (f'IF(EXISTS {{ GRAPH ?g {{ $this a ?c }} GRAPH <{quality2.UNCHECKED}> '
             f'{{ ?g a <{quality2.UNCHECKED_DATASET}> }} }}, "unchecked", {value})')
    for name in ("info", "warning", "violation"):  # the worst is tested first
        value = (f'IF(EXISTS {{ GRAPH <{quality2.COMBINED}> {{ ?r <{sh}focusNode> $this ; '
                 f'<{sh}resultSeverity> <{sh}{name.capitalize()}> }} }}, "{name}", {value})')
    return ("@prefix sh: <http://www.w3.org/ns/shacl#> .\n@prefix tts: <http://w3id.org/tripletrail/shapes#> .\n"
            + "".join(f"""<https://rinf-atlas.matdata.eu/shapes/{key}> sh:property [
    sh:path <urn:atlas:data-quality> ; tts:key "quality" ; sh:name "Data quality" ;
    tts:facet tts:Facet-Values ; tts:onlyFor tts:Reader-Map ;
    tts:select '''BIND({value} AS ?value)''' ] .
""" for key in classes))


def roll_up_facets(shapes: ShapeSet) -> str:
    """Turtle that gives the section of line the lowest value of its tracks for each facet with
    `atlas:rollUp "lowest"`, without its `atlas:unknownValue`s (planning/decisions/0011). TripleTrail rolls
    up the highest value, and only for a facet that the section lacks: this one takes its place. A facet
    with only `atlas:unknownValue` needs it too, with the highest: TripleTrail rolls up no computed facet."""
    if not any(c.key == SECTION_CLASS for c in shapes.classes):
        return ""
    out = []
    for cls, f in rolled_up(shapes):
        known = "".join(f" FILTER(?v != {v})" for v in f.unknown_values)
        select = (f"{{ SELECT $this ({'MIN' if f.roll_up else 'MAX'}(?v) AS ?value) {{ ?part {'|'.join(cls.geometry_from)} $this . "
                  f"?part {f.path} ?v{known} }} GROUP BY $this }}")
        lines = [f"sh:path <urn:atlas:roll-up:{f.key}>", f"tts:key {_text(f.key)}", f"sh:name {_text(f.label)}",
                 f"sh:order {f.order}", "tts:facet tts:Facet-Range", "tts:onlyFor tts:Reader-Map"]
        if f.datatype:
            lines.append(f"sh:datatype <{f.datatype}>")
        if f.unit:
            lines.append(f"<http://qudt.org/schema/qudt/hasUnit> <http://qudt.org/vocab/unit/{f.unit}>")
        if f.color_classes:
            classes = [" ; ".join(([f"tts:upTo {c['up_to']}"] if c["up_to"] is not None else [])
                                  + ([f"rdfs:label {_text(c['label'])}"] if c["label"] else [])) for c in f.color_classes]
            lines.append(f"tts:colorClasses ( {' '.join(f'[ {c} ]' for c in classes)} )")
        lines.append(f"tts:select {_text(select)}")
        out.append(f"<{PREFIXES['shape']}{SECTION_CLASS}> sh:property [\n    " + " ;\n    ".join(lines) + " ] .\n")
    if not out:
        return ""
    return ("@prefix sh: <http://www.w3.org/ns/shacl#> .\n@prefix tts: <http://w3id.org/tripletrail/shapes#> .\n"
            f"@prefix rdfs: <{RDFS}> .\n" + "".join(out))


def _text(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def fingerprint(pub: era.Published | None, size: int, previous: str | None = None) -> str:
    """dataset id|publication date|triples. Without explorer data (`previous` given: the explorer is down),
    keep the dataset part of the previous fingerprint so only a size change counts as a change."""
    if previous is not None:
        return f"{previous.rsplit('|', 1)[0]}|{size}" if previous.count("|") >= 2 else f"||{size}"
    return f"{pub.dataset_id if pub else ''}|{pub.published.isoformat() if pub and pub.published else ''}|{size}"


def settled(old: dict | None, fp: str) -> bool:
    """Whether a provider graph's new fingerprint may be loaded now.

    A graph that is loaded is written again only once its change has settled: the same new
    fingerprint at two polls in a row. ERA loads a large dataset into its endpoint in chunks (Germany
    in steps of a million triples), and every poll in between sees another count: reloading each
    step would download the whole graph again and make TripleTrail rebuild its map and facet indexes
    every sync, with 503s for map tiles while it does. New and failed graphs load at once."""
    if not old or old["status"] != "loaded" or not old["fingerprint"]:
        return True
    return old.get("seen") == fp


# A graph that shrank sharply is taken once ERA has announced a newer dataset and its count has been
# the same for this long (#251).
HOLD = timedelta(hours=24)
NOT_HELD = {"held_since": None, "held_triples": None, "held_at": None}


def loaded_triples(old: dict | None) -> int | None:
    """The triples of the copy in TripleTrail, None without one. From the fingerprint: `triples` is
    already ERA's new count while a load runs, and after one that failed."""
    if not old or old["status"] == "removed" or not old["fingerprint"]:
        return None
    n = old["fingerprint"].rsplit("|", 1)[-1]
    return int(n) if n.isdigit() else None


def newer_dataset(fp: str, pub: era.Published | None) -> bool:
    """Whether the explorer shows a newer dataset than the one a fingerprint was made of."""
    if not pub:
        return False
    old, new = fp.rsplit("|", 1)[0], fingerprint(pub, 0).rsplit("|", 1)[0]
    before, after = old.rsplit("|", 1)[-1], new.rsplit("|", 1)[-1]
    return old != new and (not before or not after or after >= before)


def shapes_digest(shapes_dir: Path, tripletrail_bin: str, describe_dir: Path | None = None) -> str:
    """What the installed shape set is made from: the shape files, rinf-describe's shapes and the
    TripleTrail version that converts them, and what the set hides.
    (Not the converted files: `import-atlas` does not write them in the same order every time.)"""
    try:
        version = subprocess.run([tripletrail_bin, "--version"], capture_output=True, text=True,
                                 timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        version = ""
    files = {str(f.relative_to(shapes_dir)): f.read_text(encoding="utf-8")
             for f in sorted(shapes_dir.rglob("*.ttl"))}
    parts = [version, files, HIDE_GENERATED, PACK_VERSION]
    if describe := describe_files(describe_dir):
        parts.append(describe)
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


class Ingest:
    """Syncs environments into their TripleTrail datasets, keeping track in `state`."""

    def __init__(self, cfg: Settings, state: State, client_for=None):
        self.cfg = cfg
        self.state = state
        self._elsewhere: set[tuple[str, str]] = set()  # missing vocabulary graphs already logged
        self._client_for = client_for or (lambda env: TripleTrail(cfg.tripletrail_url, env.dataset,
                                                                   token=cfg.tripletrail_token or None))

    def tt(self, env: Env) -> TripleTrail:
        return self._client_for(env)

    def _write(self, tt: TripleTrail, env: Env, graph: str) -> int:
        """Download one graph from ERA and PUT it into the dataset. Returns the bytes written."""
        self.cfg.tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.cfg.tmp_dir / f"{env.key}-{uuid.uuid4().hex}.nt"
        try:
            t0 = time.time()
            n = era.download_graph(env, graph, tmp)
            t1 = time.time()
            tt.put_graph(graph, tmp)
            log.info("%s %s: downloaded %.1f MB in %.1fs, written in %.1fs", env.key, graph, n / 1e6,
                     t1 - t0, time.time() - t1)
            return n
        finally:
            tmp.unlink(missing_ok=True)

    def sync(self, env: Env, force: bool = False, should_stop=lambda: False) -> dict:
        """One poll of one environment. Returns the counts."""
        tt = self.tt(env)
        if not tt.ready():
            raise RuntimeError(f"TripleTrail at {tt.base} has no dataset {tt.dataset!r} ({env.key}) or is not ready")
        run = self.state.start_run(env.key)
        try:
            res = self._sync(tt, env, force, should_stop)
        except Exception as e:  # ERA's graph list, TripleTrail or the shapes failed: close the run anyway
            self.state.finish_run(run, 0, 0, 0, 1, f"failed: {e}"[:2000])
            raise
        msg = (f"new={res['new']} changed={res['changed']} removed={res['removed']} failed={res['failed']} "
               f"shapes={'installed' if res['shapes'] else 'same'} validated={res['validated']}")
        self.state.finish_run(run, res["new"], res["changed"], res["removed"], res["failed"], msg)
        log.info("%s sync done: %s", env.key, msg)
        return res

    def hold_back(self, env: Env, graph: str, old: dict | None, size: int, fp: str,
                  pub: era.Published | None, explorer_ok: bool) -> bool:
        """Whether the loaded copy of a graph stays because ERA's has shrunk sharply (#251): ERA has
        most likely loaded only a part of it. True as long as the explorer shows no newer dataset; with
        one, until ERA's count has been the same for HOLD, as a provider may really publish less.
        What is held back, and since when, is recorded for the Datasets dialog."""
        have, limit = loaded_triples(old), self.cfg.max_shrink_percent
        if have is None or limit <= 0 or size >= have * (1 - limit / 100):
            return False
        t = now()
        same = old["held_triples"] == size and (not explorer_ok or old["seen"] == fp)
        at = old["held_at"] if same and old["held_at"] else t
        since = old["held_since"] or t
        newer = explorer_ok and newer_dataset(old["fingerprint"], pub)
        if newer and t - at >= HOLD:
            log.info("%s %s: taking the smaller copy (%d triples, %d loaded): it is a newer dataset, and unchanged "
                     "since %s", env.key, graph, size, have, at.isoformat(timespec="minutes"))
            return False
        log.warning("%s %s held back since %s: ERA has %d triples, %d are loaded; %s", env.key, graph,
                    since.isoformat(timespec="minutes"), size, have,
                    f"taken when the count is the same for {HOLD.total_seconds() / 3600:.0f} hours" if newer
                    else "no newer dataset is published")
        self.state.set_dataset(env.key, graph, status="loaded", error=None, triples=have, held_since=since,
                               held_triples=size, held_at=at, seen=old["seen"] if same else fp)
        return True

    def _sync(self, tt: TripleTrail, env: Env, force: bool, should_stop) -> dict:
        # A new day changes what is valid, also when ERA is down or the downloads take long.
        self._refresh_validity(env, tt)
        graphs = era.list_graphs(env)
        explorer_ok = True
        try:
            published = era.published_datasets(env)
        except Exception as e:  # explorer down: graph sizes alone still tell what changed
            log.warning("%s dataset explorer unavailable, comparing graph sizes only: %s", env.key, e)
            published, explorer_ok = {}, False
        known = self.state.datasets(env.key)
        new = changed = removed = failed = 0
        vocab_written = False

        # 1. Vocabularies and ERA's SHACL shapes graph: labels and validation, no features.
        q = env.quality or self.cfg.quality
        vocab = env.vocab_graphs + ([q.shapes_graph] if q.enabled and q.shapes_graph not in env.vocab_graphs else [])
        for g in vocab:
            if should_stop():
                break
            if g not in graphs:
                # ERA PROD and UAT keep the border points under different names, and both are listed.
                other = next((o for o in vocab if o in graphs and o.rsplit("/", 1)[-1] == g.rsplit("/", 1)[-1]), None)
                if not other:
                    log.warning("%s vocabulary graph %s not found", env.key, g)
                elif (env.key, g) not in self._elsewhere:  # once per start, not on every poll
                    self._elsewhere.add((env.key, g))
                    log.info("%s vocabulary graph %s is not at ERA, %s is used", env.key, g, other)
                continue
            size = era.graph_size(env, g)
            fp = f"|{size}"
            old = known.get(g)
            if not force and old and old["fingerprint"] == fp and old["status"] == "loaded":
                continue
            try:
                self._write(tt, env, g)
                vocab_written = True
                self.state.set_dataset(env.key, g, kind="vocab", title=g.rsplit("/", 1)[-1], fingerprint=fp,
                                       triples=size, status="loaded", error=None, ingested_at=now())
            except Exception as e:
                failed += 1
                log.exception("%s vocabulary %s failed", env.key, g)
                self.state.set_dataset(env.key, g, kind="vocab", status="failed", error=str(e)[:2000])

        # 2. Provider graphs.
        provider = [g for g in graphs if self.cfg.is_provider_graph(env, g)]
        for g in provider:
            if should_stop():
                break
            code = g.rstrip("/").rsplit("/", 1)[-1]
            pub = published.get(code)
            old = known.get(g)
            try:
                size = era.graph_size(env, g)
                fp = fingerprint(pub, size, (old["fingerprint"] or "") if old and not explorer_ok else None)
                meta = {"triples": size}
                if explorer_ok or not old:  # else keep the explorer metadata already there
                    meta.update(title=(pub.file_name if pub else None) or code, provider=pub.provider if pub else None,
                                country=pub.country if pub else None, modified=pub.published if pub else None,
                                dataset_id=pub.dataset_id if pub else None, file_name=pub.file_name if pub else None)
                if not force and old and old["fingerprint"] == fp and old["status"] == "loaded":
                    self.state.set_dataset(env.key, g, seen=None, **NOT_HELD, **meta)
                    continue
                if not force and self.hold_back(env, g, old, size, fp, pub, explorer_ok):
                    continue
                if not force and not settled(old, fp):
                    log.info("%s %s changed (%s), loading it once ERA's copy stops changing", env.key, g, fp)
                    self.state.set_dataset(env.key, g, seen=fp, **NOT_HELD)
                    continue
                self.state.set_dataset(env.key, g, kind="provider", status="loading", **meta)
                if q.enabled:
                    self._mark_unchecked(env, tt, g)
                self._write(tt, env, g)
                self.state.set_dataset(env.key, g, fingerprint=fp, seen=None, status="loaded", error=None,
                                       ingested_at=now(), **NOT_HELD)
                if old is None or old["status"] == "removed" or not old["fingerprint"]:
                    new += 1
                else:
                    changed += 1
            except Exception as e:
                failed += 1
                log.exception("%s %s failed", env.key, g)
                self.state.set_dataset(env.key, g, kind="provider", status="failed", error=str(e)[:2000])

        # 3. Graphs that disappeared (or are now excluded by the config).
        if not should_stop():
            for g, rec in known.items():
                if rec["kind"] == "provider" and g not in provider and rec["status"] != "removed":
                    try:
                        tt.delete_graph(g)
                        quality2.remove(tt, g, self.cfg, env.key)
                        self.state.set_dataset(env.key, g, status="removed", error=None, **NOT_HELD)
                        removed += 1
                        log.info("%s %s removed", env.key, g)
                    except Exception as e:
                        failed += 1
                        log.warning("%s removing %s failed: %s", env.key, g, e)

        # 4. What is not valid today, right after the graphs: new elements count as valid until then.
        if not should_stop():
            self._refresh_validity(env, tt)

        # 5. The names of the infrastructure managers (atlas.orgs), after the graphs that bring the
        #    generic role labels back (a vocabulary graph can hold them as well).
        graphs_written = force or vocab_written or bool(new or changed)
        if graphs_written:
            self.state.set_setting(env.key, ROLE_LABELS_KEY, "pending")
            self.state.set_setting(env.key, SHARED_LABELS_KEY, "pending")
            self.state.set_setting(env.key, CODE_NAMES_KEY, "pending")
        if not should_stop():
            try:
                self.write_names(tt, env, published, graphs_written)
            except Exception:
                log.exception("%s infrastructure manager names failed", env.key)
            try:
                self.drop_provider_labels(tt, env)
            except Exception:
                log.exception("%s deleting the providers' names of shared concepts failed", env.key)
            try:
                self.write_code_names(tt, env)
            except Exception:
                log.exception("%s names of codes failed", env.key)

        # 6. The facet shapes.
        shapes = self.install_shapes(env, tt)

        # 7. The features of each provider graph.
        if not should_stop():
            try:
                self.count_features(tt, env, should_stop)
            except Exception:
                log.exception("%s feature counts failed", env.key)

        # 8. Data quality: new or changed graphs, and every graph again when the shapes changed.
        validated = 0
        if not should_stop():
            try:
                validated = quality2.validate_pending(self.cfg, self.state, tt, env, force=False,
                                                      should_stop=should_stop)
            except Exception:
                log.exception("%s data quality pass failed", env.key)

        # 9. The same checks against other versions of ERA's shapes, for the Datasets window
        #    (files only, a time budget per pass; atlas.quality_versions).
        compared = 0
        if not should_stop():
            try:
                compared = quality_versions.compare_pending(self.cfg, self.state, tt, env, should_stop=should_stop)
            except Exception:
                log.exception("%s shapes versions pass failed", env.key)
        return {"new": new, "changed": changed, "removed": removed, "failed": failed, "shapes": shapes,
                "validated": validated, "compared": compared}

    def count_features(self, tt: TripleTrail, env: Env, should_stop=lambda: False) -> int:
        """`features` of each loaded provider graph: its distinct resources of the classes of the
        facet shapes (what the map, facets and search show), counted when the graph's data or the
        classes changed since the last count. Returns how many graphs were counted."""
        raw = self.state.setting(env.key, DEFS_KEY)
        shaped = [c for c in json.loads(raw)["classes"] if c.get("class_iri")] if raw else []
        if not shaped:
            return 0
        facet_shapes = load_shapes(self.shapes_dir())
        marked = presence.markers(self.state, env.key, facet_shapes)
        classes = sorted({c["class_iri"] for c in shaped if c["class"] not in marked})
        # Of a class with placeholders only the elements that exist (atlas.presence).
        exist = sorted((c["class_iri"], marked[c["class"]]) for c in shaped if c["class"] in marked)
        rules = [str(c.present_when) for c in facet_shapes.classes if c.key in marked]
        key = hashlib.sha256("\n".join(classes + [" ".join(x) for x in exist] + rules).encode()).hexdigest()[:16]
        parts = [f"{{ VALUES ?c {{ {' '.join(f'<{c}>' for c in classes)} }} GRAPH <%s> {{ ?s a ?c }} }}"] + [
            f"{{ GRAPH <%s> {{ ?s a <{c}> }} GRAPH <{presence.GRAPH}> {{ ?s a <{m}> }} }}" for c, m in exist]
        count = f"SELECT (COUNT(DISTINCT ?s) AS ?n) WHERE {{ {' UNION '.join(parts)} }}"
        done = 0
        for g, rec in sorted(self.state.datasets(env.key).items()):
            if should_stop():
                break
            if rec["kind"] != "provider" or rec["status"] != "loaded":
                continue
            mark = f"{rec['fingerprint']}|{key}"
            if rec.get("features") is not None and rec.get("features_data") == mark:
                continue
            try:
                rows = tt.select(count.replace("%s", g))
                n = int(rows[0]["n"]["value"]) if rows and "n" in rows[0] else 0
            except Exception as e:  # counted again next sync
                log.warning("%s %s: counting features failed: %s", env.key, g, e)
                continue
            self.state.set_dataset(env.key, g, features=n, features_data=mark)
            done += 1
        if done:
            log.info("%s counted the features of %d graph(s)", env.key, done)
        return done

    def write_names(self, tt: TripleTrail, env: Env, published: dict[str, era.Published],
                    graphs_written: bool, roles: dict[str, orgs.Role] | None = None) -> int:
        """The `rdfs:label` of every IM role the data references, from ERA's Organisation Code
        register (atlas.orgs), in its own graph; the roles' other labels deleted. Writes the graph
        when the names changed, deletes the other labels when a graph or the names changed, or
        when an earlier sync wrote a graph and did not get to it (ROLE_LABELS_KEY).
        Returns the number of names."""
        if roles is None:
            roles = orgs.roles_from_bindings(era.select(env, orgs.ROLES_QUERY))
        if not roles:
            return 0
        drop = graphs_written or self.state.setting(env.key, ROLE_LABELS_KEY) == "pending"
        old = self.state.datasets(env.key).get(orgs.NAMES_GRAPH)
        reg = orgs.load_register(self.cfg.org_register_url, self.cfg.org_register_cache)
        if not reg and self.cfg.org_register_url and old and old["status"] == "loaded":
            log.warning("%s organisation code register unavailable: keeping the names written before", env.key)
            if drop:  # the rewritten graphs' generic labels would win over the names that stay
                orgs.drop_other_labels(tt, sorted(roles))
                self.state.set_setting(env.key, ROLE_LABELS_KEY, "done")
            return 0
        publishers = {code: p.provider for code, p in published.items() if p.provider}
        names = {iri: orgs.name_of(r, reg, publishers) for iri, r in roles.items()}
        fp = orgs.digest(names)
        changed = not old or old["fingerprint"] != fp or old["status"] != "loaded"
        if changed:
            self.cfg.tmp_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.cfg.tmp_dir / f"{env.key}-names-{uuid.uuid4().hex}.nt"
            try:
                tmp.write_text(orgs.ntriples(names), encoding="utf-8")
                tt.put_graph(orgs.NAMES_GRAPH, tmp)
            finally:
                tmp.unlink(missing_ok=True)
            self.state.set_dataset(env.key, orgs.NAMES_GRAPH, kind="vocab", title="Infrastructure manager names",
                                   fingerprint=fp, triples=len(names), status="loaded", error=None,
                                   ingested_at=now())
            log.info("%s infrastructure manager names written: %d (%d from the register)", env.key, len(names),
                     sum(1 for r in roles.values() if r.code in reg.names))
        if changed or drop:
            orgs.drop_other_labels(tt, sorted(names))
            self.state.set_setting(env.key, ROLE_LABELS_KEY, "done")
        return len(names)

    def drop_provider_labels(self, tt: TripleTrail, env: Env) -> int:
        """Deletes the labels that provider graphs give to what a vocabulary graph names (#286: Greece's
        dataset calls the country "GRC"): TripleTrail shows one label per IRI and would otherwise
        pick any of them. A vocabulary's name counts when it is in English or without a language, as
        those are what the app shows. Runs when a graph was written since the last time.
        Returns the number of (graph, resource) pairs whose labels were deleted."""
        if self.state.setting(env.key, SHARED_LABELS_KEY) == "done":
            return 0
        known = self.state.datasets(env.key)
        vocab = " ".join(f"<{g}>" for g in env.vocab_graphs)
        providers = " ".join(f"<{g}>" for g, r in known.items() if r["kind"] == "provider" and r["status"] == "loaded")
        dropped = 0
        if vocab and providers:
            label = f"<{orgs.RDFS_LABEL}>|<{SKOS_PREF}>"
            rows = tt.select(f"""SELECT DISTINCT ?g ?r WHERE {{
  VALUES ?v {{ {vocab} }} GRAPH ?v {{ ?r {label} ?name }} FILTER(LANG(?name) IN ("", "en"))
  VALUES ?g {{ {providers} }} GRAPH ?g {{ ?r {label} ?theirs }} }}""")
            pairs = [f"(<{r['g']['value']}> <{r['r']['value']}>)" for r in rows if r["r"]["type"] == "uri"]
            for i in range(0, len(pairs), 200):
                tt.update(f"""DELETE {{ GRAPH ?g {{ ?r ?p ?l }} }}
WHERE {{ VALUES (?g ?r) {{ {" ".join(pairs[i:i + 200])} }} VALUES ?p {{ <{orgs.RDFS_LABEL}> <{SKOS_PREF}> }}
  GRAPH ?g {{ ?r ?p ?l }} }}""")
            dropped = len(pairs)
            if dropped:
                log.info("%s deleted the providers' own labels of %d shared concepts", env.key, dropped)
        self.state.set_setting(env.key, SHARED_LABELS_KEY, "done")
        return dropped

    def write_code_names(self, tt: TripleTrail, env: Env, force: bool = False) -> int | None:
        """The `rdfs:label` of every ERA code that a facet uses and no graph names (atlas.codes), in
        its own graph. Looked for again after a graph was written, or when the facets or the known
        names changed. Returns the number of names, None when there was nothing to do."""
        props = codes.properties(load_shapes(self.shapes_dir()))
        mark = codes.fingerprint(props)
        if not force and self.state.setting(env.key, CODE_NAMES_KEY) == mark:
            return None
        names = codes.unnamed(tt, props)
        fp = orgs.digest(names)
        old = self.state.datasets(env.key).get(codes.CODES_GRAPH)
        if not old or old["fingerprint"] != fp or old["status"] != "loaded":
            self.cfg.tmp_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.cfg.tmp_dir / f"{env.key}-codes-{uuid.uuid4().hex}.nt"
            try:
                tmp.write_text(orgs.ntriples(names), encoding="utf-8")
                tt.put_graph(codes.CODES_GRAPH, tmp)
            finally:
                tmp.unlink(missing_ok=True)
            self.state.set_dataset(env.key, codes.CODES_GRAPH, kind="vocab", title="Names of unnamed codes",
                                   fingerprint=fp, triples=len(names), status="loaded", error=None,
                                   ingested_at=now())
            log.info("%s names written for %d codes that no graph names", env.key, len(names))
        self.state.set_setting(env.key, CODE_NAMES_KEY, mark)
        return len(names)

    def _refresh_validity(self, env: Env, tt: TripleTrail) -> None:
        """What is not valid today (atlas.validity). When this fails the previous result stays."""
        try:
            validity.refresh(tt, self.state, env.key, self.cfg.tmp_dir)
        except Exception:
            log.exception("%s validity periods failed", env.key)

    def _mark_unchecked(self, env: Env, tt: TripleTrail, loading: str | None = None) -> None:
        """Mark the datasets that were not checked (quality2.mark_unchecked). When this fails the next
        refresh puts it right."""
        try:
            quality2.mark_unchecked(self.state, tt, env.key, loading)
        except Exception:
            log.exception("%s marking the datasets that were not checked failed", env.key)

    def load_file(self, env: Env, graph: str, path: Path, vocab: bool = False, validate: bool = True) -> dict:
        """Offline testing and the browser tests: one N-Triples file as `graph`, recorded like a synced
        graph, then the shapes and a data quality pass (as after a sync)."""
        tt = self.tt(env)
        if not tt.ready():
            raise RuntimeError(f"TripleTrail at {tt.base} has no dataset {env.key!r} or is not ready")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        triples = sum(1 for line in path.open(encoding="utf-8") if line.strip() and not line.startswith("#"))
        if not vocab and (env.quality or self.cfg.quality).enabled:
            self._mark_unchecked(env, tt, graph)
        tt.put_graph(graph, path)
        title = path.name if vocab else graph.rstrip("/").rsplit("/", 1)[-1]
        self.state.set_dataset(env.key, graph, kind="vocab" if vocab else "provider", title=title,
                               fingerprint=f"file:{digest}|{triples}", triples=triples, status="loaded",
                               error=None, ingested_at=now())
        self._refresh_validity(env, tt)
        self.write_code_names(tt, env, force=True)
        shapes = self.install_shapes(env, tt)
        self.count_features(tt, env)
        validated = 0
        if validate and (env.quality or self.cfg.quality).enabled:
            validated = quality2.validate_pending(self.cfg, self.state, tt, env, force=False)
        log.info("%s %s: loaded %d triples from %s", env.key, graph, triples, path)
        return {"triples": triples, "shapes": shapes, "validated": validated}

    def shapes_dir(self) -> Path:
        """The facet shapes to install (compatibility.ttl in it is generated from RINF Routing's
        shared rules, rinf-atlas#176)."""
        return self.cfg.shapes_dir

    def install_shapes(self, env: Env, tt: TripleTrail | None = None, force: bool = False) -> bool:
        """Install the facet shapes as the dataset's shape set when they changed. True when installed."""
        tt = tt or self.tt(env)
        binary = shutil.which(self.cfg.quality.tripletrail_bin) or self.cfg.quality.tripletrail_bin
        quality = (env.quality or self.cfg.quality).enabled
        shapes_dir = self.shapes_dir()
        describe_dir = getattr(self.cfg, "describe_shapes_dir", None)
        facet_shapes = load_shapes(shapes_dir)  # fails on invalid shapes, before installing
        try:  # before the shapes, which only then leave the placeholders out
            presence.refresh(tt, self.state, env.key, facet_shapes, self.cfg.tmp_dir)
        except Exception:  # the previous result stays
            log.exception("%s finding the elements that exist failed", env.key)
        if quality:  # before the shapes too: their quality facet reads the marks
            self._mark_unchecked(env, tt)
        marked = presence.markers(self.state, env.key, facet_shapes)
        targets = {c.key: (facet_shapes.class_files[c.key], c.class_iri, marked[c.key])
                   for c in facet_shapes.classes if c.key in marked}
        shown = {c.class_iri for c in facet_shapes.classes if c.key not in marked}
        # A class replaced by its marker is hidden like the ones without a facet shape.
        others = hidden_classes(sorted((set(shaped_in_data(tt)) | {old for _, old, _ in targets.values()}) - shown))
        digest = (shapes_digest(shapes_dir, binary, describe_dir) + ("+quality" if quality else "")
                  + "+" + hashlib.sha256((others + "".join(sorted(marked.values()))).encode()).hexdigest()[:12])
        if not force and self.state.setting(env.key, SHAPES_KEY) == digest:
            if self.state.setting(env.key, DEFS_KEY) is None:  # installed by a worker from before defs
                self.state.set_setting(env.key, DEFS_KEY, defs.dumps(facet_shapes, quality))
                log.info("%s published the compiled shapes for the api", env.key)
            return False
        files = atlas_pack(shapes_dir, binary, describe_dir, targets)
        if quality:  # the map's data quality facet, from the validation reports (atlas.quality2)
            files[QUALITY_SET_FILE] = quality_facet([c.key for c in facet_shapes.classes])
        if rolled := roll_up_facets(facet_shapes):
            files[ROLL_UP_SET_FILE] = rolled
        files[OTHER_CLASSES_FILE] = others
        compiled = defs.dumps(facet_shapes, quality)
        tt.put_shapes(files, {"name": "rinf-atlas shapes", "digest": digest})
        self.state.set_setting(env.key, DEFS_KEY, compiled)
        self.state.set_setting(env.key, SHAPES_KEY, digest)
        log.info("%s installed the facet shapes (%d files, %s)", env.key, len(files), digest[:12])
        return True
