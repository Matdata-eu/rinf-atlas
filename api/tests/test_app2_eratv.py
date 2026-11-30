"""2.0 ERATV endpoints (api/app2/eratv2.py) on TripleTrail's `atlas` dataset: types the worker
stored (atlas.eratv.store2) are listed and served; lookups and uploads are queued for it."""
import importlib
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
BIN = shutil.which("tripletrail")
pytestmark = pytest.mark.skipif(BIN is None, reason="the tripletrail command is not installed")
REPO = Path(__file__).resolve().parents[2]
DATA = REPO / "worker" / "tests" / "data" / "eratv"
IORE = "11-256-0001-3-002-001"
WAGON = "51-508-0001-8-001-001"


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([BIN, "serve", "--bind", f"127.0.0.1:{port}", "--location", str(tmp_path_factory.mktemp("tt")),
                          "--dataset", "prod", "--dataset", "atlas"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/$/ready").json().get("ready"):
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    from atlas.eratv import store2
    from atlas.eratv import vocab as vb
    from atlas.state import State
    from atlas.tt_store import TripleTrail
    st = State(TripleTrail(base, "atlas"))
    vocab = vb.load_file(DATA / "vocab.ttl")
    st.set_setting("eratv", "vocab-version", "v1")
    store2.store(st, vocab, (DATA / f"{IORE}.xml").read_bytes(), 12558, source="eratv")
    store2.store(st, vocab, (DATA / f"{WAGON}.xml").read_bytes(), source="upload")
    mp = pytest.MonkeyPatch()
    mp.setenv("ATLAS_TRIPLETRAIL_URL", base)
    mp.setenv("ATLAS_CONFIG", str(REPO / "config" / "environments.yaml"))
    mp.setenv("ATLAS_SHAPES", str(REPO / "shapes"))
    mp.setenv("ATLAS_LAYERS", str(tmp_path_factory.mktemp("cfg") / "none.yaml"))
    mp.setenv("ATLAS_ENVS", "prod")
    import app2.main as m
    from fastapi.testclient import TestClient
    m = importlib.reload(m)
    with TestClient(m.app) as c:
        yield c
    mp.undo()
    p.terminate()
    p.wait(10)


def test_info_and_list_leave_uploads_out(client):
    assert client.get("/api/eratv").json() == {"lookup": True, "stored": 1, "ready": True,
                                               "source": "https://eratv.era.europa.eu/"}
    items = client.get("/api/eratv/types", params={"q": "iore"}).json()
    assert [(x["typeId"], x["name"]) for x in items] == [(IORE, "IORE M")]
    assert [x["typeId"] for x in client.get("/api/eratv/types").json()] == [IORE]


def test_one_type(client):
    t = client.get(f"/api/eratv/types/{IORE}").json()
    assert t["summary"]["name"] == "IORE M" and t["source"] == "eratv" and "@prefix" in t["ttl"]
    assert t["url"].endswith(IORE) and 0 < t["coverage"] <= 1
    assert client.get(f"/api/eratv/types/{WAGON}").json()["source"] == "upload"  # still given by its Type ID
    assert client.get("/api/eratv/types/12-000-0000-0-000-000").status_code == 404
    assert client.get("/api/eratv/types/nonsense").status_code == 400


def test_lookups_are_queued(client):
    r = client.post(f"/api/eratv/types/{IORE}/fetch").json()
    assert (r["id"], r["status"], r["message"]) == (None, "done", "already stored")
    # an uploaded copy does not answer a lookup: the worker asks ERATV
    q = client.post(f"/api/eratv/types/{WAGON}/fetch").json()
    assert q["status"] == "queued" and len(q["id"]) == 32
    assert client.post(f"/api/eratv/types/{WAGON}/fetch").json()["id"] == q["id"]  # the same lookup
    assert client.get(f"/api/eratv/requests/{q['id']}").json()["typeId"] == WAGON
    assert client.get("/api/eratv/requests/12").status_code == 404
    u = client.post("/api/eratv/upload", params={"filename": "x.xml"}, content=b"<xml/>").json()
    assert u["status"] == "queued" and u["typeId"] is None
    assert client.post("/api/eratv/upload", params={"filename": "VehicleType_x_DRAFT.xml"}, content=b"<x/>").status_code == 400
    assert client.post("/api/eratv/upload", content=b"not xml").status_code == 400
