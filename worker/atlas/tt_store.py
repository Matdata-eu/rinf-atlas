"""A TripleTrail server, over HTTP: readiness, the Graph Store Protocol, SPARQL and the facet shapes.

Every environment is a dataset of the same name on that server, with one named graph per ERA
graph under the same IRI (atlas.ingest writes them). The facet shapes are installed as the
dataset's own shape set (`tripletrail shapes import-atlas`, with TripleTrail's generated layers
hidden from the map).
"""
from __future__ import annotations

import logging
import subprocess
import tempfile
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

# Hides TripleTrail's generated shapes (NetPointReference, Point, ...) from its map, so the map
# has the atlas's classes only; the OGC API and describe pages still have them.
HIDE_GENERATED = """@prefix tts: <http://w3id.org/tripletrail/shapes#> .
<https://rinf-atlas.matdata.eu/ns#ShapeSet> a tts:ShapeSet ; tts:hidesGenerated tts:Reader-Map .
"""
SET_FILE = "_atlas-set.ttl"


class TripleTrail:
    """The Graph Store Protocol and shapes API of one TripleTrail dataset."""

    def __init__(self, base_url: str, dataset: str, client: httpx.Client | None = None,
                 token: str | None = None):
        self.base = base_url.rstrip("/")
        self.dataset = dataset
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.http = client or httpx.Client(timeout=httpx.Timeout(30, read=3600, write=3600), headers=headers)

    def ready(self) -> bool:
        try:
            r = self.http.get(f"{self.base}/$/ready")
            return r.status_code == 200 and self.dataset in (r.json().get("datasets") or {})
        except (httpx.HTTPError, ValueError):
            return False

    def put_graph(self, graph: str, ntriples: Path, content_type: str = "application/n-triples") -> None:
        def chunks():
            with ntriples.open("rb") as f:
                while block := f.read(1 << 20):
                    yield block
        r = self.http.put(f"{self.base}/{self.dataset}/data", params={"graph": graph}, content=chunks(),
                          headers={"Content-Type": content_type})
        r.raise_for_status()

    def get_graph(self, graph: str, dest: Path) -> int:
        """One named graph as N-Triples into `dest`. Returns the bytes written."""
        n = 0
        with self.http.stream("GET", f"{self.base}/{self.dataset}/data", params={"graph": graph},
                              headers={"Accept": "application/n-triples"}) as r:
            r.raise_for_status()
            with dest.open("wb") as f:
                for block in r.iter_bytes(1 << 20):
                    f.write(block)
                    n += len(block)
        return n

    def delete_graph(self, graph: str) -> None:
        r = self.http.delete(f"{self.base}/{self.dataset}/data", params={"graph": graph})
        if r.status_code != 404:  # already gone is fine
            r.raise_for_status()

    def select(self, query: str) -> list[dict]:
        """A SPARQL SELECT on the dataset: the JSON result bindings."""
        r = self.http.post(f"{self.base}/{self.dataset}/query", content=query.encode(),
                           headers={"Content-Type": "application/sparql-query",
                                    "Accept": "application/sparql-results+json"})
        r.raise_for_status()
        return r.json()["results"]["bindings"]

    def update(self, update: str) -> None:
        """A SPARQL update on the dataset."""
        r = self.http.post(f"{self.base}/{self.dataset}/update", content=update.encode(),
                           headers={"Content-Type": "application/sparql-update"})
        r.raise_for_status()

    def put_shapes(self, files: dict[str, str], source: dict | None = None) -> None:
        """The dataset's own shape set, as its next version (checked as one set)."""
        r = self.http.put(f"{self.base}/$/datasets/{self.dataset}/shapes/files",
                          json={"files": files, "source": source or {}})
        r.raise_for_status()


def atlas_pack(shapes_dir: Path, tripletrail_bin: str) -> dict[str, str]:
    """The facet shapes in TripleTrail's terms: `tripletrail shapes import-atlas`, plus the set file."""
    with tempfile.TemporaryDirectory(prefix="atlas-pack-") as tmp:
        out = Path(tmp) / "pack"
        p = subprocess.run([tripletrail_bin, "shapes", "import-atlas", str(shapes_dir), "--out", str(out)],
                           capture_output=True, text=True, timeout=300)
        if p.returncode != 0:
            raise RuntimeError(f"tripletrail shapes import-atlas failed: {p.stderr.strip()[:2000]}")
        for line in p.stderr.splitlines():
            if line.startswith("left out"):
                log.info("tripletrail import-atlas %s", line)
        files = {f.name: f.read_text(encoding="utf-8") for f in sorted(out.glob("*.ttl"))}
    if "_set.ttl" not in files:  # TripleTrail 0.3.0 and later write it themselves
        files[SET_FILE] = HIDE_GENERATED
    return files
