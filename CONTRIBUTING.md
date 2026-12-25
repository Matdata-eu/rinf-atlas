# Contributing

Thanks for helping improve RINF Atlas. Issues and pull requests are welcome.

## Layout

| Path | |
|---|---|
| `worker/` | the worker (`atlas` CLI): ERA discovery, loading graphs into TripleTrail, data quality validation, export jobs, ERATV lookups |
| `api/` | FastAPI app (`app2/`; helpers in `app/`): datasets, data quality, features and describe, line profile, vehicle check, views' scorecard, exports |
| `web/` | TypeScript + MapLibre frontend, served by nginx (which also proxies TripleTrail's map API); browser tests in `web/e2e/` |
| `shapes/` | SHACL facet shapes (most data-model changes start here) and the vehicle check rules (`compatibility.ttl`) |
| `config/` | environments, data quality settings, example extra map layers |
| `tests/` | `smoke.sh` and its sample data |
| `docs/` | `api.md` (HTTP contract), `urls.md` (link scheme), `datasets.md` (update cycle, data quality), `architecture.md`, `DESIGN.md` (design notes), `layers.md`, `privacy.md` |
| `planning/` | `agents/`: how the work is organised and the roles in it; `decisions/`: decision records |

## Running locally

```sh
cp .env.example .env      # set ATLAS_TRIPLETRAIL_TOKEN
docker compose up -d --build
```

For a quick start, set `ATLAS_ENVS=prod` and `ATLAS_ONLY_GRAPHS=0082` (CFL,
Luxembourg) in `.env`.

Frontend development against that stack: `cd web && npm ci && npm run dev`
serves the UI on http://localhost:5173 and proxies `/api` to the api
(`127.0.0.1:8079`) and `/tt` to TripleTrail (`127.0.0.1:7878`);
`VITE_API_PROXY` and `VITE_TT_PROXY` point them elsewhere.

## Checks

CI runs the same checks; please run them before opening a pull request.

```sh
pip install ./worker -r api/requirements.txt pytest ruff
ruff check worker api
pytest -q worker/tests api/tests
(cd web && npm ci && npm run build)

# end to end: load the bundled Luxembourg sample and query the stack
# (ATLAS_IMAGE keeps the local build from taking the published images' tags, as in CI)
export ATLAS_ENVS=prod ATLAS_IMAGE=local/rinf-atlas ATLAS_TRIPLETRAIL_TOKEN=local-test-token
docker compose build worker api web
docker compose up -d --wait tripletrail api web
bash tests/smoke.sh

# browser tests (Playwright) against that stack, desktop and phone sizes
(cd web && npx playwright install chromium && npm run test:e2e)
```

The worker and api tests that run TripleTrail need its `tripletrail` binary on
the `PATH` (CI copies it from `ghcr.io/matdata-eu/tripletrail:0.7.0`); without
it they are skipped. `scripts/tripletrail-binary.sh` fetches it from that image without
Docker.

The browser tests live in `web/e2e/`. A change to what the UI shows or does
should keep them passing, and a new feature gets a test there. They read the
expected counts from the API, so they hold when the sample changes;
`ATLAS_URL` points them at another instance, and `PW_CHANNEL=chrome` runs
them in an installed Google Chrome instead of Playwright's Chromium (as CI
does).

## Guidelines

- Nothing the app shows queries ERA live: everything reads the local
  TripleTrail server; keep it that way.
- An API change updates `docs/api.md`.
- New UI state that changes what is shown goes in the link (`web/src/url.ts`) and `docs/urls.md`; old links keep working.
- Facet changes belong in `shapes/*.ttl` (see `shapes/atlas.ttl` for the
  annotations), not in code.
- Commit messages follow [Conventional Commits](https://www.conventionalcommits.org):
  `<type>(<optional scope>): <description>`, with type `feat`, `fix`, `docs`,
  `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore` or `revert`
  (e.g. `fix(web): keep the legend open on zoom`). CI checks every commit in a
  pull request; run `scripts/check-commits.sh` to check yours locally.
- Keep pull requests focused, and describe what a user would see before and
  after the change.
- There is no changelog file: release notes live on
  [GitHub Releases](https://github.com/Matdata-eu/rinf-atlas/releases), generated
  from the merged pull requests and edited there, so give your pull request a
  Conventional Commits title that reads well as a line in them.
- With each release, add an entry at the top of `web/src/whats-new.json`: the
  app's "What's new" dialog. Keep it short and for users: one line per item
  under `new`, `improved` and `fixed`, leaving out contributor-only changes.
  A returning visitor gets a dot on the About button until they open it.
