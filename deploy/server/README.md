# Production server

Every release (tag `vX.Y.Z`) is deployed to the production server by the **Deploy** workflow
([`.github/workflows/deploy.yml`](../../.github/workflows/deploy.yml)) the night after it is tagged, with docker compose, the
same `docker-compose.yml` as everywhere else. The server is a dedicated host that also runs
ViaFerra (with a TripleTrail of its own) and the TripleTrail demo, whose TripleTrail Atlas
shares.

The same host also runs rinf-atlas-dev.matdata.eu, which follows `main` with a stack of its own
([`../dev/`](../dev/README.md)).

## When it deploys

The release tag publishes the release and its images at once; the server gets it at night.
**Deploy** is scheduled at 22:47, 23:47, 05:17 and 05:47 Brussels time (the `schedule` in the
workflow). GitHub can start a scheduled run hours late or drop it, so one a night is not enough;
a run that starts outside 22:30 to 06:30 does nothing. The times are around the ones at which the
dev stack on the same host takes its new TripleTrail (01:00 to 05:00,
[`../dev/`](../dev/README.md)), so the two normally do not restart together. If GitHub drops all
four, the release waits for the next night. A nightly run takes the newest release tag
and deploys it only when the server has not run it yet: each deploy leaves a `.deployed` file in
`/opt/rinf-atlas/releases/<version>`, so a release that was replaced by an older one by hand
(see [Going back](#going-back)) is not put back. A deploy that failed before the release was
started is tried again by the next run.

For an urgent fix, run **Deploy** by hand (Actions > Deploy > Run workflow) with the version: it
deploys at once.

## What a deploy does

1. Waits until **Publish images** has pushed the version's worker, api and web images.
2. Connects over SSH, but only after the server's host keys match
   [`host-keys.sha256`](host-keys.sha256).
3. Copies the tagged `docker-compose.yml`, `.env.example`, `config/`, `shapes/`, `describe-shapes/`
   (from the release that added it) and `site/`, with
   `deploy/` from the commit the workflow runs at (so a fix to the deploy tooling also deploys
   older releases), to `/opt/rinf-atlas/releases/<version>`. `deploy/server/server.yml` is always
   added to the compose files: it keeps the web port on 127.0.0.1, also for releases whose compose
   file has no `ATLAS_HOST_IP`.
4. Runs [`deploy.sh`](deploy.sh) there, which
   - pulls the images (nothing changes if that fails);
   - saves the `atlas` dataset (jobs, exports, settings, ERATV lookups) to
     `/var/backups/rinf-atlas/atlas-<time>.nq.gz` (the last 14 are kept), through a one-off
     container of the new api image, so it works while the running api is broken. Only if the
     dump itself cannot work (TripleTrail does not start) tick **no state backup** on a manual run;
   - with a TripleTrail of its own only: when the TripleTrail image changes, or with **full backup** ticked on a manual run, stops
     TripleTrail and copies its whole volume to `tripletrail-volume-<time>.tar.gz` (the last 2
     are kept). A newer TripleTrail upgrades the datasets in place, and an older one cannot
     open them again (README, "Upgrading TripleTrail");
   - starts the release (`docker compose up -d`, project `rinf-atlas-2`, so the volumes stay
     the same across releases), points `/opt/rinf-atlas/current` at it and waits up to 10
     minutes for `/api/health`.

The job fails if the images, the SSH key or a backup are missing. If a step fails after the
stack was stopped for the volume copy, the script starts the previous containers again and
removes the partial file, so the site stays as it was. A stopped stack still counts as the
running version, so the next deploy backs up again. A
pre-release tag (`v2.2.0-rc1`) is not deployed.

## Checking the server

Run **Deploy** by hand with action **check**: it verifies the host keys and the SSH login and
prints the server's layout (OS, CPU and memory, disk, Docker and its compose projects,
containers and their ports, volumes, whether ports 80, 443, 7878, 8079 and 8080 are free, whether
ufw is active, the host Caddy's site addresses,
`/opt`). It changes nothing, so it is safe to run any time, e.g. after setting up the secret. The
repository is public and so is the run's log: the check prints layout facts only, no secrets
and nothing about SSH or firewall settings; look those up on the server itself.

## Going back

Run **Deploy** by hand (Actions > Deploy > Run workflow) with the older version. The nightly run
leaves it there until a newer release is tagged. If that older
release also has an older TripleTrail, first put the volume copy back, on the server:

```sh
cd /opt/rinf-atlas/current && docker compose stop
docker run --rm -v rinf-atlas-2_tripletrail:/data -v /var/backups/rinf-atlas:/b alpine \
  sh -c 'rm -rf /data/* && tar -xzf /b/tripletrail-volume-<time>.tar.gz -C /data'
```

(or roll each dataset back with `store rollback`, README "Upgrading TripleTrail"). The worker
syncs again what ERA published since.

## Once, before the first deploy

- In GitHub, **Settings > Environments > production**: the secret `DEPLOY_SSH_KEY` (a private
  key in OpenSSH format whose public key is in the server's `authorized_keys`; a key only for
  this, e.g. `ssh-keygen -t ed25519 -C rinf-atlas-deploy`) and the variables `DEPLOY_HOST`
  (default `95.216.102.116`), `DEPLOY_USER` (default `root`; any other user needs
  passwordless sudo) and `ATLAS_PUBLIC_URL`. Required reviewers on the environment make every
  deploy wait for an approval, if wanted.
- The first deploy writes `/opt/rinf-atlas/.env` from `.env.example` with a new
  `ATLAS_TRIPLETRAIL_TOKEN`, `ATLAS_HOST_IP=127.0.0.1` and `ATLAS_PUBLIC_URL`. Later deploys never
  change it; edit it on the server and deploy again.
- Reverse proxy: the web app listens on `127.0.0.1:8080` only (Docker's published ports bypass
  ufw). Add [`Caddyfile.atlas`](Caddyfile.atlas) to the host's Caddy with the real host name
  and point DNS at the server, proxied through Cloudflare (orange cloud). It needs the host
  Caddyfile's Cloudflare `trusted_proxies` and its `access_log` snippet
  (ViaFerra's `deploy/host/Caddyfile`).
- Privacy page: matdata.eu's instance uses [`privacy.matdata.html`](privacy.matdata.html). A deploy
  copies it to `/opt/rinf-atlas/site/privacy.html` when that file is missing, and every deploy
  copies that file into the release's `site/` (docs/privacy.md). Edit it there to change the
  statement of this server only.
- Data: an empty TripleTrail loads PROD and UAT from ERA in a few hours. To skip that, copy
  the `rinf-atlas-2_tripletrail` volume from the old host (stop TripleTrail there first) into
  the new one before the first deploy.

Ports in use on the host: Atlas 8080 (web) and 8079 (api) (7878 only with its own TripleTrail), all on
127.0.0.1; ViaFerra's demo 8091 and 8010; the TripleTrail demo 8093.

## On the TripleTrail demo's TripleTrail

On the production server Atlas runs no TripleTrail of its own (Mathias, 2026-12-08): it uses the
TripleTrail demo's ([Matdata-eu/tripletrail-demo](https://github.com/Matdata-eu/tripletrail-demo),
`deploy/shared-host/`, in `/opt/tripletrail-demo`), which serves Atlas's datasets `rinf-prod`,
`rinf-uat` and `atlas` beside the demo's own, so ERA's RINF is one of the demo's cases. That deploy owns the
TripleTrail version, its flags (`--base-path /tt`, `--timeout 120`, `--allowed-host
tripletrail`) and the backup of Atlas's datasets before a TripleTrail upgrade; a demo redeploy
replaces only the demo's datasets and stops TripleTrail for a few minutes.

- `ATLAS_TRIPLETRAIL_NETWORK=tripletrail-shared` in `/opt/rinf-atlas/.env` makes `deploy.sh` add
  [`shared-tripletrail.yml`](shared-tripletrail.yml): Atlas's `tripletrail` service is switched
  off, and the worker, api and web join that network, where the demo's server answers as
  `tripletrail`. `ATLAS_TRIPLETRAIL_TOKEN` is the demo's `ADMIN_TOKEN`.
- `ATLAS_TRIPLETRAIL_DATASETS=prod=rinf-prod,uat=rinf-uat`: on the demo a bare `prod` and `uat`
  say little to a visitor (Mathias, 2026-12-08), so the environments' datasets are named after
  RINF there. Atlas's own URLs (`?env=prod`), its records and its menus keep the keys; only the
  TripleTrail paths change (`/tt/rinf-prod/...`).
- The first deploy sets all three by itself when the network exists and
  `/opt/tripletrail-demo/.env` holds the token, so deploy the demo first.
- `deploy.sh` still saves the `atlas` dataset before each deploy; it skips the volume copy, also
  with **full backup** ticked (it warns then).
- demo.tripletrail.eu serves all of Atlas's datasets read only, `atlas` (export jobs and ERATV
  lookups) included: Mathias wants them in the demo (2026-12-08).

Without `ATLAS_TRIPLETRAIL_NETWORK` the stack runs its own TripleTrail as everywhere else. Its
command takes extra arguments from `ATLAS_TRIPLETRAIL_EXTRA_ARGS`, and
`/opt/rinf-atlas/local.yml` is read after `docker-compose.yml` for anything else of this server
only. ViaFerra keeps its own TripleTrail (`own-tripletrail.yml` in its repository) either way.
