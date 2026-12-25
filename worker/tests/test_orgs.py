"""The names of the infrastructure managers (atlas.orgs): ERA's Organisation Code register in
place of the generic "IM role of the body with an organisation code ..." labels."""
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
import xlsxwriter
from atlas import codes, era, ingest, orgs
from atlas.state import State
from atlas.tt_store import TripleTrail

BIN = shutil.which("tripletrail")
needs_tt = pytest.mark.skipif(BIN is None, reason="the tripletrail command is not installed")
ROLE = "http://data.europa.eu/949/body/organisation/organisationRole/{}_IM"
LABEL = orgs.RDFS_LABEL


def register_xlsx(path: Path) -> Path:
    """A small copy of teleref's download: the same sheets and columns."""
    wb = xlsxwriter.Workbook(str(path))
    a = wb.add_worksheet("12-12-2026__OrganisationCodes")
    head = ["Organisation Name", "Organisation Acronym", "Code", "Second code", "Code details", "Allocation date",
            "Address", "Zipcode", "City", "Country", "Email", "Phone", "Website", "Revoked Codes",
            "Domains of Activity"]
    rows = [["ProRail", "", "0084", "", "Organisation Code", "", "", "", "", "Netherlands", "", "", "", "",
             "Infrastructure Manager (IM)"],
            ["INFRABEL S.A./N.V.", "Infrabel", "0088", "", "Organisation Code"],
            ["Steiermärkische Landesbahnen", "StLB", "3023", "P0AB", "Organisation Code", "", "", "", "", "", "", "",
             "", "5288\n4RAL"]]
    for r, row in enumerate([head, *rows]):
        for c, v in enumerate(row):
            a.write_string(r, c, v)
    b = wb.add_worksheet("RevokedCodes")
    for r, row in enumerate([["Organisation Name", "Revoked Code", "Revocation Date"], ["Old Bahn AG", "0068", "x"]]):
        for c, v in enumerate(row):
            b.write_string(r, c, v)
    wb.close()
    return path


def test_parse_register(tmp_path):
    reg = orgs.parse_register(register_xlsx(tmp_path / "r.xlsx").read_bytes())
    assert reg.names == {"0084": "ProRail", "0088": "INFRABEL S.A./N.V.", "3023": "Steiermärkische Landesbahnen",
                         "P0AB": "Steiermärkische Landesbahnen"}
    assert reg.moved == {"5288": "Steiermärkische Landesbahnen", "4RAL": "Steiermärkische Landesbahnen"}
    assert reg.revoked == {"0068": "Old Bahn AG"}


def test_load_register_falls_back_to_the_cache(tmp_path, monkeypatch):
    cache = register_xlsx(tmp_path / "cache.xlsx")

    def down(*a, **k):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(httpx.Client, "get", down)
    old = time.time() - 3 * 86400
    import os
    os.utime(cache, (old, old))
    assert orgs.load_register("https://example.invalid/x", cache).names["0084"] == "ProRail"
    assert not orgs.load_register("https://example.invalid/x", tmp_path / "none.xlsx")
    assert not orgs.load_register(None, cache)


def test_name_of_prefers_the_register_then_the_explorer_then_the_data(tmp_path):
    reg = orgs.parse_register(register_xlsx(tmp_path / "r.xlsx").read_bytes())
    generic = "IM role of the body with an organisation code {}"

    def name(code, labels=(), codes=(), publishers=None, graphs=()):
        return orgs.name_of(orgs.Role(ROLE.format(code), set(codes), {*labels}, {*graphs}), reg, publishers or {})
    assert name("0084", [generic.format("0084")]) == "ProRail"
    assert name("5288") == "Steiermärkische Landesbahnen"                     # a revoked code of a listed one
    assert name("1224", publishers={"1224": "AB LTG Infra"}) == "AB LTG Infra"
    assert name("0082", ["CFL Infrastructure", generic.format("0082")]) == "CFL Infrastructure"
    assert name("3782", ["3782"]) == "Organisation code 3782"                  # a label that is the code
    assert name("0068") == "Old Bahn AG (revoked code)"
    assert name("HU55", [generic.format("HU55")]) == "Organisation code HU55"
    g = "http://data.europa.eu/949/graph/{}"
    assert name("HU55", graphs=[g.format("0055")], publishers={"0055": "MAV"}) == \
        "Organisation code HU55 (in the data of MAV)"
    assert name("0001", graphs=[g.format("0026"), g.format("0060")], publishers={"0026": "A", "0060": "B"}) == \
        "Organisation code 0001"
    # a role IRI of another shape: the body's code
    assert orgs.name_of(orgs.Role("http://data.europa.eu/949/organisations/0076", {"0088"}), reg, {}) == \
        "INFRABEL S.A./N.V."


def test_ntriples_escapes():
    assert orgs.ntriples({"http://x/1": 'A "B"'}) == f'<http://x/1> <{LABEL}> "A \\"B\\""@en .\n'


# --- against TripleTrail -------------------------------------------------------------------------
@pytest.fixture(scope="module")
def server(tmp_path_factory):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = subprocess.Popen([BIN, "serve", "--bind", f"127.0.0.1:{port}", "--location", str(tmp_path_factory.mktemp("tt")),
                          "--dataset", "prod", "--dataset", "atlas", "--union-default-graph", "prod"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/$/ready").json().get("ready"):
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    yield base
    p.terminate()
    p.wait(10)


@dataclass
class Cfg:
    tmp_dir: Path
    org_register_url: str | None
    org_register_cache: Path


@dataclass
class Env:
    key: str = "prod"


def labels(tt):
    rows = tt.select(f"SELECT ?g ?r ?l WHERE {{ GRAPH ?g {{ ?r <{LABEL}> ?l }} }}")
    return {(b["g"]["value"], b["r"]["value"], b["l"]["value"]) for b in rows}


@needs_tt
def test_write_names_replaces_the_role_labels(server, tmp_path, monkeypatch):
    tt, atlas = TripleTrail(server, "prod"), TripleTrail(server, "atlas")
    tt.update("DROP ALL")
    atlas.update("DROP ALL")
    g = "http://data.europa.eu/949/graph/0084"
    tt.update(f"""INSERT DATA {{ GRAPH <{g}> {{
      <http://ex/op> <http://data.europa.eu/949/infrastructureManager> <{ROLE.format('0084')}> .
      <{ROLE.format('0084')}> <{LABEL}> "IM role of the body with an organisation code 0084"@en .
      <http://ex/op> <{LABEL}> "Kept" . }} }}""")
    rows = tt.select(orgs.ROLES_QUERY)  # the same query as on ERA
    monkeypatch.setattr(era, "select", lambda env, q: rows)
    cache = register_xlsx(tmp_path / "cache.xlsx")  # fresh: no download
    st = State(atlas)
    ing = ingest.Ingest(Cfg(tmp_path, "https://example.invalid/x", cache), st, client_for=lambda env: tt)
    pub = {"0084": era.Published("d", "0084", "ProRail B.V.", "NL", "f", datetime(2026, 1, 1, tzinfo=timezone.utc),
                                 "", "")}

    assert ing.write_names(tt, Env(), pub, graphs_written=True) == 1
    assert labels(tt) == {(orgs.NAMES_GRAPH, ROLE.format("0084"), "ProRail"), (g, "http://ex/op", "Kept")}
    assert st.datasets("prod")[orgs.NAMES_GRAPH]["status"] == "loaded"

    # The graph comes back with its generic label: deleted again, the names graph not rewritten.
    tt.update(f'INSERT DATA {{ GRAPH <{g}> {{ <{ROLE.format("0084")}> <{LABEL}> "IM role of the body"@en }} }}')
    fp = st.datasets("prod")[orgs.NAMES_GRAPH]["fingerprint"]
    ing.write_names(tt, Env(), pub, graphs_written=True)
    assert labels(tt) == {(orgs.NAMES_GRAPH, ROLE.format("0084"), "ProRail"), (g, "http://ex/op", "Kept")}
    assert st.datasets("prod")[orgs.NAMES_GRAPH]["fingerprint"] == fp

    # A sync that wrote a graph and did not get to the names (stopped, or ERA's query failed) left
    # the generic label: the next one deletes it, although it writes no graph itself.
    generic = f'INSERT DATA {{ GRAPH <{g}> {{ <{ROLE.format("0084")}> <{LABEL}> "IM role of the body"@en }} }}'
    tt.update(generic)
    ing.write_names(tt, Env(), pub, graphs_written=False)
    assert (g, ROLE.format("0084"), "IM role of the body") in labels(tt)  # nothing asked for it
    st.set_setting("prod", ingest.ROLE_LABELS_KEY, "pending")
    ing.write_names(tt, Env(), pub, graphs_written=False)
    assert labels(tt) == {(orgs.NAMES_GRAPH, ROLE.format("0084"), "ProRail"), (g, "http://ex/op", "Kept")}
    assert st.setting("prod", ingest.ROLE_LABELS_KEY) == "done"

    # Without the register (and no cache), the names written before stay, and the generic label
    # of a rewritten graph still goes.
    cache.unlink()
    monkeypatch.setattr(httpx.Client, "get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("down")))
    tt.update(generic)
    assert ing.write_names(tt, Env(), pub, graphs_written=True) == 0
    assert labels(tt) == {(orgs.NAMES_GRAPH, ROLE.format("0084"), "ProRail"), (g, "http://ex/op", "Kept")}


@needs_tt
def test_a_provider_does_not_rename_a_shared_concept(server, tmp_path):
    """#286: ERA's vocabularies name the country Greece, the Greek dataset "GRC"."""
    tt, atlas = TripleTrail(server, "prod"), TripleTrail(server, "atlas")
    tt.update("DROP ALL")
    atlas.update("DROP ALL")
    vocab, g = "http://data.europa.eu/949/graph/rinf/countries", "http://data.europa.eu/949/graph/0073"
    pref = "http://www.w3.org/2004/02/skos/core#prefLabel"
    renames = f"""INSERT DATA {{ GRAPH <{g}> {{ <http://ex/GRC> <{LABEL}> "GRC"@en ; <{pref}> "GRC"@en . }} }}"""
    tt.update(f"""INSERT DATA {{
      GRAPH <{vocab}> {{ <http://ex/GRC> <{pref}> "Greece"@en , "Grèce"@fr . <http://ex/only-fr> <{pref}> "Un"@fr . }}
      GRAPH <{g}> {{ <http://ex/op> <{LABEL}> "Athens" . <http://ex/own-code> <{pref}> "Own"@en .
                     <http://ex/only-fr> <{pref}> "One"@en . }} }}""")
    tt.update(renames)

    def names(graph):
        return {(b["r"]["value"], b["l"]["value"]) for b in tt.select(
            f"SELECT ?r ?l WHERE {{ GRAPH <{graph}> {{ ?r <{LABEL}>|<{pref}> ?l }} }}")}
    era_names, own = names(vocab), {("http://ex/op", "Athens"), ("http://ex/own-code", "Own"), ("http://ex/only-fr", "One")}

    @dataclass
    class VocabEnv(Env):
        vocab_graphs: tuple = (vocab,)
    st = State(atlas)
    st.set_dataset("prod", g, kind="provider", status="loaded", title="0073")
    ing = ingest.Ingest(Cfg(tmp_path, None, tmp_path / "none.xlsx"), st, client_for=lambda env: tt)
    # an instance from before: nothing says "done", so the next sync cleans it up
    assert ing.drop_provider_labels(tt, VocabEnv()) == 1
    assert names(g) == own and names(vocab) == era_names
    # only after a graph was written again
    tt.update(renames)
    assert ing.drop_provider_labels(tt, VocabEnv()) == 0
    st.set_setting("prod", ingest.SHARED_LABELS_KEY, "pending")
    assert ing.drop_provider_labels(tt, VocabEnv()) == 1
    assert names(g) == own and names(vocab) == era_names


@needs_tt
def test_a_code_that_nobody_names_gets_a_name(server, tmp_path):
    """#280: a retired ETCS level read "10" between the levels 0, 1 and 2."""
    tt, atlas = TripleTrail(server, "prod"), TripleTrail(server, "atlas")
    tt.update("DROP ALL")
    atlas.update("DROP ALL")
    era_, c = "http://data.europa.eu/949/", codes.CONCEPTS
    tt.update(f"""PREFIX era: <{era_}> INSERT DATA {{
      GRAPH <{era_}graph/0076> {{
        <http://ex/t1> era:etcs <http://ex/e1> , <http://ex/e2> , <http://ex/e3> .
        <http://ex/e1> era:etcsLevelType <{c}etcs-levels/10> . <http://ex/e2> era:etcsLevelType <{c}etcs-levels/40> .
        <http://ex/e3> era:etcsLevelType <{c}etcs-levels/20> ; era:other <{c}not-a-facet/1> .
        <http://ex/t1> era:gsmRVersion <{c}gsmr-versions/30> . }}
      GRAPH <{era_}graph/rinf/skos> {{ <{c}etcs-levels/20> <http://www.w3.org/2004/02/skos/core#prefLabel> "1"@en . }} }}""")

    def written():
        rows = tt.select(f"SELECT ?r ?l WHERE {{ GRAPH <{codes.CODES_GRAPH}> {{ ?r <{LABEL}> ?l }} }}")
        return {b["r"]["value"][len(c):]: b["l"]["value"] for b in rows}

    @dataclass
    class ShapesCfg(Cfg):
        shapes_dir: Path = Path(__file__).resolve().parents[2] / "shapes"
    st = State(atlas)
    ing = ingest.Ingest(ShapesCfg(tmp_path, None, tmp_path / "none.xlsx"), st, client_for=lambda env: tt)
    # an instance from before has nothing written: the next sync does it without loading a graph
    assert ing.write_code_names(tt, Env()) == 3
    assert written() == {"etcs-levels/10": "No ETCS (retired code 10)", "etcs-levels/40": "3 (retired code 40)",
                         "gsmr-versions/30": "gsmr-versions/30"}
    assert ing.write_code_names(tt, Env()) is None
    # ERA brings a name back: it wins, and ours goes
    tt.update(f"""INSERT DATA {{ GRAPH <{era_}graph/rinf/skos> {{
      <{c}etcs-levels/40> <http://www.w3.org/2004/02/skos/core#prefLabel> "3"@en . }} }}""")
    st.set_setting("prod", ingest.CODE_NAMES_KEY, "pending")
    assert ing.write_code_names(tt, Env()) == 2
    assert "etcs-levels/40" not in written()
