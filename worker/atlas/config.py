"""Settings from environment variables and config/environments.yaml."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path

import yaml


@dataclass
class Env:
    key: str
    label: str
    sparql: str
    datasets_api: str | None = None
    portal: str | None = None
    default: bool = False
    vocab_graphs: list[str] = field(default_factory=list)
    include_graphs: list[str] = field(default_factory=list)
    exclude_graphs: list[str] = field(default_factory=list)
    # Data quality settings of this environment: the global `quality:` block with the
    # environment's own `quality:` block (and the ATLAS_QUALITY_* overrides) on top.
    quality: Quality | None = None
    # The TripleTrail dataset that holds this environment: its key unless `dataset:` or
    # ATLAS_TRIPLETRAIL_DATASETS (`prod=rinf-prod,uat=rinf-uat`) names another, e.g. on a
    # TripleTrail that other apps share, where a bare `prod` says little.
    dataset: str = ""

    def __post_init__(self):
        self.dataset = self.dataset or self.key


SLOW_SHAPES = (
    "http://data.europa.eu/949/shapes/LinesideDistanceIndicationRequiredForSoL",
    "http://data.europa.eu/949/shapes/MaxPermittedTrainLengthApplicability",
)


@dataclass
class Quality:
    """Validation of provider graphs against ERA's SHACL shapes (config `quality:`)."""
    enabled: bool = True
    # Where the shapes come from: the mirrored `shapes_graph` (default), or, when
    # `shapes_tag` is set, that tag of ERA's ontology repository on GitLab: the first of
    # `shapes_files` that exists at the tag is downloaded once and cached.
    shapes_graph: str = "http://data.europa.eu/949/graph/rinf/shacl"
    shapes_tag: str = ""
    shapes_repo: str = "era-europa-eu/public/interoperable-data-programme/era-ontology/era-ontology"
    shapes_files: list[str] = field(default_factory=lambda: ["era-shacl/ERA-RINF-shapes.ttl", "era-shapes.ttl"])
    gitlab_url: str = "https://gitlab.com"
    max_triples: int = 15_000_000
    time_budget_minutes: float = 60
    max_results_per_constraint: int = 10_000
    max_results_per_graph: int = 200_000
    html_max_results: int = 20_000
    # Left out unless configured otherwise: two ERA warnings whose SPARQL takes minutes per
    # graph (see config/environments.yaml and docs/DESIGN.md#data-quality).
    exclude_shapes: list[str] = field(default_factory=lambda: list(SLOW_SHAPES))
    shacl_report_bin: str = "shacl-report"
    # Which SHACL validator checks the graphs: `tripletrail` (the `tripletrail validate` command,
    # complete SHACL and many times faster), `builtin` (atlas.shacl, in Python on the mirror), or
    # `auto`: tripletrail when the command is installed (the worker image ships it), else builtin.
    engine: str = "auto"
    tripletrail_bin: str = "tripletrail"
    # Shapes versions the Datasets window can compare (issue #262): `auto` (the newest patch of
    # each of ERA's last three minor versions, from the repository's tags), tags (`v3.3.4`), or
    # none. Results go to files in `report_dir`, never into the environment's dataset.
    compare_tags: list[str] | str = "auto"
    compare_count: int = 3
    # Minutes a sync spends on the comparison; what is left goes on at the next sync.
    compare_minutes_per_pass: float = 20


@dataclass
class Eratv:
    """Harvesting ERATV, the register of authorised vehicle types (docs/eratv.md).

    The bulk harvest is off by default: it reads another organisation's web application,
    so a deployment turns it on (ATLAS_ERATV=1) once it may. Looking up one type when a
    user asks for it is on (ATLAS_ERATV_LOOKUP=0 turns it off)."""
    enabled: bool = False
    base_url: str = "https://eratv.era.europa.eu"
    delay_seconds: float = 2.0          # between two requests
    sync_hours: float = 6.0             # how often the newest page of the list is checked
    full_days: float = 30.0             # how often every internal id is visited again
    contact: str = ""                   # added to the User-Agent (an e-mail or URL)
    # Lookups: one type at a time, when a user asks for it in the web app (2 requests each).
    lookup: bool = True
    lookups_per_hour: int = 30          # across all users; more wait for the next hour

    def user_agent(self) -> str:
        extra = f"; {self.contact}" if self.contact else ""
        return f"rinf-atlas (+https://github.com/Matdata-eu/rinf-atlas{extra})"


def _describe_shapes_dir() -> Path | None:
    """ATLAS_DESCRIBE_SHAPES: the folder of rinf-describe's shapes, `none` (or empty) for none."""
    v = os.environ.get("ATLAS_DESCRIBE_SHAPES", "/app/describe-shapes").strip()
    return None if not v or v.lower() == "none" else Path(v)


@dataclass
class Settings:
    envs: dict[str, Env]
    provider_graph_pattern: str
    poll_interval_minutes: float
    shapes_dir: Path
    tmp_dir: Path
    # A provider graph that lost more than this share of its triples is held back (atlas.ingest
    # hold_back); 0 takes every graph as ERA has it.
    max_shrink_percent: float = 30
    quality: Quality = field(default_factory=Quality)
    shapes_cache: Path = Path("/data/shapes-cache")
    # rinf-describe's shapes (describe-shapes/), installed beside the facet shapes so TripleTrail's
    # describe pages show its rows and widgets. None (ATLAS_DESCRIBE_SHAPES=none) leaves them out.
    describe_shapes_dir: Path | None = None
    # Export jobs (docs/export.md): where the files go (a volume shared with the api
    # container), how many run at once, how long a finished file is kept.
    export_dir: Path = Path("/data/exports")
    # shacl-report's HTML viewer of each validation report, gzipped (a volume the api reads).
    report_dir: Path = Path("/data/reports")
    export_workers: int = 2
    export_retention_hours: float = 24
    # Features per batch an export reads from the index (small values are for tests).
    export_batch: int = 500
    eratv: "Eratv" = field(default_factory=lambda: Eratv())
    # The TripleTrail server (ATLAS_TRIPLETRAIL_URL). Each environment is the dataset of its key on it.
    tripletrail_url: str = ""
    tripletrail_token: str = ""
    # The TripleTrail dataset that holds the app's own state (atlas.state).
    state_dataset: str = "atlas"
    # ERA's Organisation Code register (atlas.orgs): the names of the infrastructure managers.
    # None (ATLAS_ORG_REGISTER_URL=none) leaves the register out.
    org_register_url: str | None = "https://teleref.era.europa.eu/DownloadOrganizationCodes.aspx"
    org_register_cache: Path = Path("/data/organisation-codes.xlsx")

    def dataset(self, key: str) -> str:
        """The TripleTrail dataset of an environment key (the key itself when unknown)."""
        return self.envs[key].dataset if key in self.envs else key

    def env(self, key: str) -> Env:
        if key not in self.envs:
            raise KeyError(f"unknown environment {key!r}; known: {', '.join(self.envs)}")
        return self.envs[key]

    def is_provider_graph(self, env: Env, iri: str) -> bool:
        if not re.search(self.provider_graph_pattern, iri):
            return False
        if any(re.search(p, iri) for p in env.exclude_graphs):
            return False
        only = os.environ.get("ATLAS_ONLY_GRAPHS", "").strip()
        include = [s.strip() for s in only.split(",") if s.strip()] if only else env.include_graphs
        if include:
            code = iri.rstrip("/").rsplit("/", 1)[-1]
            return any(p == iri or p == code or (len(p) > 4 and re.search(p, iri)) for p in include)
        return True


def dataset_names(raw: dict) -> dict[str, str]:
    """Environment key -> TripleTrail dataset: each environment's `dataset:` in the config, with
    ATLAS_TRIPLETRAIL_DATASETS (`prod=rinf-prod,uat=rinf-uat`) on top. Same rule in api/app2/main.py."""
    out = {k: str(e.get("dataset") or k).strip() for k, e in (raw.get("environments") or {}).items()}
    for pair in os.environ.get("ATLAS_TRIPLETRAIL_DATASETS", "").split(","):
        if "=" in pair:
            k, v = (x.strip() for x in pair.split("=", 1))
            if k and v:
                out[k] = v
    for k, v in out.items():
        if not re.fullmatch(r"[A-Za-z0-9_-]+", v):
            raise SystemExit(f"environment {k}: TripleTrail dataset name {v!r} may only hold letters, digits, - and _")
    return out


@lru_cache
def settings() -> Settings:
    cfg_path = Path(os.environ.get("ATLAS_CONFIG", "/app/config/environments.yaml"))
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    global_excl = raw.get("exclude_graphs") or []
    datasets = dataset_names(raw)
    envs = {}
    for key, e in (raw.get("environments") or {}).items():
        envs[key] = Env(
            key=key,
            label=e.get("label", key.upper()),
            sparql=e["sparql"],
            datasets_api=e.get("datasets_api"),
            portal=e.get("portal"),
            default=bool(e.get("default", False)),
            vocab_graphs=list(e.get("vocab_graphs") or []),
            include_graphs=list(e.get("include_graphs") or []),
            exclude_graphs=list(e.get("exclude_graphs") or []) + list(global_excl),
            dataset=datasets.get(key, key),
        )
    enabled = os.environ.get("ATLAS_ENVS", "").strip()
    if enabled:
        wanted = [s.strip().lower() for s in enabled.split(",") if s.strip()]
        unknown = [w for w in wanted if w not in {k.lower() for k in envs}]
        if unknown:
            raise SystemExit(f"ATLAS_ENVS: unknown environment(s) {', '.join(unknown)}; "
                             f"known: {', '.join(envs)} (see config/environments.yaml)")
        envs = {k: v for k, v in envs.items() if k.lower() in wanted}
    q = raw.get("quality") or {}
    quality = _quality(q, None)
    env_blocks = raw.get("environments") or {}
    for key, env in envs.items():
        env.quality = _quality({**q, **(env_blocks.get(key, {}).get("quality") or {})}, key)
        env.quality.enabled = env.quality.enabled and quality.enabled
    return Settings(
        envs=envs,
        provider_graph_pattern=raw.get("provider_graph_pattern", r"^http://data\.europa\.eu/949/graph/[A-Z0-9]{4}$"),
        poll_interval_minutes=float(os.environ.get("ATLAS_POLL_MINUTES", raw.get("poll_interval_minutes", 30))),
        max_shrink_percent=float(os.environ.get("ATLAS_MAX_SHRINK_PERCENT", "").strip()
                                 or raw.get("max_shrink_percent", 30)),
        shapes_dir=Path(os.environ.get("ATLAS_SHAPES", "/app/shapes")),
        tmp_dir=Path(os.environ.get("ATLAS_TMP", "/data/tmp")),
        quality=quality,
        shapes_cache=Path(os.environ.get("ATLAS_SHAPES_CACHE", "/data/shapes-cache")),
        describe_shapes_dir=_describe_shapes_dir(),
        export_dir=Path(os.environ.get("ATLAS_EXPORTS", "/data/exports")),
        report_dir=Path(os.environ.get("ATLAS_REPORTS", "/data/reports")),
        export_workers=int(os.environ.get("ATLAS_EXPORT_WORKERS") or 2),
        export_retention_hours=float(os.environ.get("ATLAS_EXPORT_RETENTION_HOURS") or 24),
        export_batch=max(1, int(os.environ.get("ATLAS_EXPORT_BATCH") or 500)),
        tripletrail_url=os.environ.get("ATLAS_TRIPLETRAIL_URL", "").strip() or str(raw.get("tripletrail_url") or ""),
        tripletrail_token=os.environ.get("ATLAS_TRIPLETRAIL_TOKEN", "").strip(),
        state_dataset=os.environ.get("ATLAS_STATE_DATASET", "").strip() or "atlas",
        org_register_url=_org_register_url(raw),
        org_register_cache=Path(os.environ.get("ATLAS_ORG_REGISTER_CACHE", "/data/organisation-codes.xlsx")),
        eratv=Eratv(
            enabled=_flag(os.environ.get("ATLAS_ERATV"), bool((raw.get("eratv") or {}).get("enabled", False))),
            base_url=os.environ.get("ATLAS_ERATV_URL") or (raw.get("eratv") or {}).get("base_url") or Eratv.base_url,
            delay_seconds=float(os.environ.get("ATLAS_ERATV_DELAY") or (raw.get("eratv") or {}).get("delay_seconds", 2.0)),
            sync_hours=float(os.environ.get("ATLAS_ERATV_SYNC_HOURS") or (raw.get("eratv") or {}).get("sync_hours", 6.0)),
            full_days=float(os.environ.get("ATLAS_ERATV_FULL_DAYS") or (raw.get("eratv") or {}).get("full_days", 30.0)),
            contact=os.environ.get("ATLAS_ERATV_CONTACT") or (raw.get("eratv") or {}).get("contact", ""),
            lookup=_flag(os.environ.get("ATLAS_ERATV_LOOKUP"), bool((raw.get("eratv") or {}).get("lookup", True))),
            lookups_per_hour=int(os.environ.get("ATLAS_ERATV_LOOKUPS_PER_HOUR")
                                 or (raw.get("eratv") or {}).get("lookups_per_hour", 30)),
        ),
    )


def _org_register_url(raw: dict) -> str | None:
    v = os.environ.get("ATLAS_ORG_REGISTER_URL", "").strip() or str(raw.get("org_register_url") or "").strip()
    if not v:
        return Settings.org_register_url
    return None if v.lower() == "none" else v


def _quality(q: dict, env: str | None) -> Quality:
    """Quality settings from a merged `quality:` block, with the environment variables on top.

    ATLAS_QUALITY_MAX_TRIPLES, ATLAS_QUALITY_MINUTES and ATLAS_QUALITY_SHAPES_TAG take either one
    value for every environment or `prod=…,uat=…` pairs."""
    d = Quality()
    max_triples = _env_value("ATLAS_QUALITY_MAX_TRIPLES", env)
    minutes = _env_value("ATLAS_QUALITY_MINUTES", env)
    tag = _env_value("ATLAS_QUALITY_SHAPES_TAG", env)
    return replace(
        d,
        enabled=_flag(os.environ.get("ATLAS_QUALITY"), bool(q.get("enabled", True))),
        shapes_graph=q.get("shapes_graph") or d.shapes_graph,
        shapes_tag=str(tag if tag is not None else (q.get("shapes_tag") or "")).strip(),
        shapes_repo=q.get("shapes_repo") or d.shapes_repo,
        shapes_files=list(q.get("shapes_files") or d.shapes_files),
        gitlab_url=(q.get("gitlab_url") or d.gitlab_url).rstrip("/"),
        max_triples=int(float(max_triples or q.get("max_triples", d.max_triples))),
        time_budget_minutes=float(minutes or q.get("time_budget_minutes", d.time_budget_minutes)),
        max_results_per_constraint=int(q.get("max_results_per_constraint", d.max_results_per_constraint)),
        max_results_per_graph=int(q.get("max_results_per_graph", d.max_results_per_graph)),
        html_max_results=int(q.get("html_max_results", d.html_max_results)),
        exclude_shapes=list(SLOW_SHAPES if "exclude_shapes" not in q else q["exclude_shapes"] or []),
        shacl_report_bin=os.environ.get("ATLAS_SHACL_REPORT_BIN", "shacl-report"),
        engine=(os.environ.get("ATLAS_QUALITY_ENGINE", "").strip() or str(q.get("engine") or d.engine)).lower(),
        tripletrail_bin=os.environ.get("ATLAS_TRIPLETRAIL_BIN", "").strip() or d.tripletrail_bin,
        compare_tags=_compare_tags(_env_value("ATLAS_QUALITY_COMPARE_TAGS", env), q.get("compare_tags", d.compare_tags)),
        compare_count=int(q.get("compare_count", d.compare_count)),
        compare_minutes_per_pass=float(_env_value("ATLAS_QUALITY_COMPARE_MINUTES", env)
                                       or q.get("compare_minutes_per_pass", d.compare_minutes_per_pass)),
    )


def _compare_tags(env_value: str | None, raw) -> list[str] | str:
    """`quality.compare_tags`: "auto", or a list of tags (empty: no comparison). The variable
    ATLAS_QUALITY_COMPARE_TAGS takes `auto`, `none` or tags separated by spaces or `+`."""
    if env_value is not None:
        raw = env_value
    if raw is None or raw is False:
        return []
    if isinstance(raw, str):
        v = raw.strip()
        if v.lower() == "auto":
            return "auto"
        if v.lower() in ("", "none", "off", "false", "0"):
            return []
        return [t for t in re.split(r"[\s+;]+", v) if t]
    return [str(t).strip() for t in raw if str(t).strip()]


def _env_value(name: str, env: str | None) -> str | None:
    """`VALUE` (every environment) or `prod=VALUE,uat=VALUE`; None when unset for `env`."""
    v = os.environ.get(name, "").strip()
    if not v:
        return None
    if "=" not in v:
        return v
    pairs = dict(p.split("=", 1) for p in v.split(",") if "=" in p)
    return pairs.get(env).strip() if env and pairs.get(env) is not None else None


def _flag(v: str | None, default: bool) -> bool:
    if v is None or not v.strip():
        return default
    return v.strip().lower() not in ("0", "false", "no", "off")
