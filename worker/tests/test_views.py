"""The views' requirement checks (shapes/views/*.ttl) as TripleTrail computes them from the
converted shapes, one track per case. Skipped when the `tripletrail` command is not installed."""
import shutil
import socket
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from atlas.tt_store import TripleTrail, atlas_pack

BIN = shutil.which("tripletrail")
pytestmark = pytest.mark.skipif(BIN is None, reason="the tripletrail command is not installed")
REPO = Path(__file__).resolve().parents[2]
ERA = "http://data.europa.eu/949/"
CLS, ESS = f"<{ERA}concepts/contact-line-systems/", f"<{ERA}concepts/energy-supply-systems/"
NS = "https://rinf-atlas.matdata.eu/ns#"

# What RINF says about the contact line of a track -> the result of the electrification checks (#274)
CONTACT_LINE = {
    "supply": (f"era:contactLineSystem [ era:energySupplySystem {ESS}AC10> ]", "Meets"),
    "supply-and-type": (f"era:contactLineSystem [ era:energySupplySystem {ESS}AC10> ; era:contactLineSystemType {CLS}10> ]", "Meets"),
    "overhead-no-voltage": (f"era:contactLineSystem [ era:contactLineSystemType {CLS}10> ]", "Meets"),
    "third-rail-no-voltage": (f"era:contactLineSystem [ era:contactLineSystemType {CLS}20> ]", "Meets"),
    "overhead-voltage-not-applicable": (
        f"era:contactLineSystem [ era:contactLineSystemType {CLS}10> ; era:notApplicable era:energySupplySystem ]", "Meets"),
    "not-electrified": (f"era:contactLineSystem [ era:contactLineSystemType {CLS}40> ]", "DoesNotMeet"),
    # a supply code outside ERA's list that some providers give with "Not electrified"
    "not-electrified-supply-n": (
        f"era:contactLineSystem [ era:contactLineSystemType {CLS}40> ; era:energySupplySystem {ESS}N> ]", "DoesNotMeet"),
    "supply-not-applicable": ("era:contactLineSystem [ era:notApplicable era:energySupplySystem ]", "DoesNotMeet"),
    "type-not-applicable": ("era:contactLineSystem [ era:notApplicable era:contactLineSystemType ]", "DoesNotMeet"),
    "track-supply-not-applicable": ("era:notApplicable era:energySupplySystem", "DoesNotMeet"),
    "track-contact-line-not-applicable": ("era:notApplicable era:contactLineSystem", "DoesNotMeet"),
    "nothing": ("", "NoData"),
    "empty-contact-line": ("era:contactLineSystem [ a era:ContactLineSystem ]", "NoData"),
    "other-not-applicable": ("era:notApplicable era:etcs", "NoData"),
}


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    """{(class, case): {check: result}} of a running track and a track per case, and the section of each running track."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([BIN, "serve", "--bind", f"127.0.0.1:{port}", "--location", str(tmp_path_factory.mktemp("tt")),
                          "--dataset", "prod", "--union-default-graph", "prod"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/$/ready").json().get("ready"):
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    tt = TripleTrail(base, "prod")
    data = []
    for case, (says, _) in CONTACT_LINE.items():
        ten = f"era:partOfTENT [ era:tentNetworkLevel <{ERA}concepts/ten-t-network-levels/01> ] ; {says}"
        data += [f'ex:sol-{case} a era:SectionOfLine ; gsp:hasGeometry [ gsp:asWKT "LINESTRING (6 49.6, 6.1 49.6)"^^gsp:wktLiteral ] .',
                 f"ex:rt-{case} a era:RunningTrack ; era:isPartOf ex:sol-{case} ; {ten} .", f"ex:tr-{case} a era:Track ; {ten} ."]
    tt.update(f"PREFIX era: <{ERA}> PREFIX ex: <http://ex/> "
              "PREFIX gsp: <http://www.opengis.net/ont/geosparql#> INSERT DATA { GRAPH ex:g {\n" + "\n".join(data) + "\n} }")
    tt.put_shapes(atlas_pack(REPO / "shapes", BIN))
    out: dict = {}
    for cls, prefix in (("running-track", "rt"), ("track", "tr"), ("section-of-line", "sol")):
        for check in ("electrification.electrified", "tent.electrification"):
            for res in ("Meets", "DoesNotMeet", "NoData"):
                r = httpx.get(f"{base}/prod/tiles/features", params={"collection": cls, check: NS + res, "limit": 100})
                r.raise_for_status()
                for f in r.json()["features"]:
                    case = f["iri"].removeprefix(f"http://ex/{prefix}-")
                    assert out.setdefault((cls, case), {}).setdefault(check, res) == res
    yield out
    p.terminate()
    p.wait(10)


@pytest.mark.parametrize("cls", ["running-track", "track", "section-of-line"])
@pytest.mark.parametrize("case", CONTACT_LINE)
def test_electrification_checks(results, cls, case):
    want = CONTACT_LINE[case][1]
    assert results.get((cls, case)) == {"electrification.electrified": want, "tent.electrification": want}
