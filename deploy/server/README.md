# Production server

Every release tag (`vX.Y.Z`) is deployed to the production server by the **Deploy** workflow
([`.github/workflows/deploy.yml`](../../.github/workflows/deploy.yml)) with docker compose, the
same `docker-compose.yml` as everywhere else. The server is a dedicated host that also runs
ViaFerra (with a TripleTrail of its own) and, later, the TripleTrail demo on Atlas's
TripleTrail.

## What a deploy does

1. Waits until **Publish images** has pushed the version's worker, api and web images.
2. Connects over SSH, but only after the server's host keys match
   [`host-keys.sha256`](host-keys.sha256).
3. Copies the tagged `docker-compose.yml`, `.env.example`, `config/`, `shapes/`, `site/` and
   `deploy/` to `/opt/rinf-atlas/releases/<version>`.
4. Runs [`deploy.sh`](deploy.sh) there, which
   - pulls the images (nothing changes if that fails);
   - saves the `atlas` dataset (jobs, exports, settings, ERATV lookups) to
     `/var/backups/rinf-atlas/atlas-<time>.nq.gz` (the last 14 are kept), through a one-off
     container of the new api image, so it works while the running api is broken. Only if the
     dump itself cannot work (TripleTrail does not start) tick **no state backup** on a manual run;
   - when the TripleTrail image changes, or with **full backup** ticked on a manual run, stops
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

Run **Deploy** by hand (Actions > Deploy > Run workflow) with the older version. If that older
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
  Caddyfile's Cloudflare `trusted_proxies` and its `access_log` and `security_headers` snippets
  (ViaFerra's `deploy/host/Caddyfile`).
- Privacy page: matdata.eu's instance uses [`privacy.matdata.html`](privacy.matdata.html). Copy it
  once to `/opt/rinf-atlas/site/privacy.html`; every deploy copies that file into the release's
  `site/` (docs/privacy.md).
- Data: an empty TripleTrail loads PROD and UAT from ERA in a few hours. To skip that, copy
  the `rinf-atlas-2_tripletrail` volume from the old host (stop TripleTrail there first) into
  the new one before the first deploy.

Ports in use on the host: Atlas 8080 (web), 8079 (api) and 7878 (TripleTrail), all on
127.0.0.1; ViaFerra's demo 8091 and 8010.

## Sharing Atlas's TripleTrail

The TripleTrail demo can use Atlas's TripleTrail instead of one of its own, with ERA's RINF
(`prod`, `uat`) as one of its demo cases. Two hooks, both kept across deploys:

- `ATLAS_TRIPLETRAIL_EXTRA_ARGS` in `/opt/rinf-atlas/.env`: arguments added to Atlas's
  `tripletrail serve`, such as `--dataset networks --dataset knowledge
  --pack networks=/packs/networks --pack knowledge=/packs/knowledge`.
- `/opt/rinf-atlas/local.yml`: an extra compose file read after `docker-compose.yml`, e.g. for the
  packs' volumes or the demo's own services:

  ```yaml
  services:
    tripletrail:
      volumes:
        - /opt/tripletrail-demo/packs:/packs:ro
  ```

Atlas's datasets (`prod`, `uat`, `atlas`) stay Atlas's; another app adds datasets of its own
names. Writes need `ATLAS_TRIPLETRAIL_TOKEN`. ViaFerra keeps its own TripleTrail (its
`own-tripletrail.yml`), so it is not affected by Atlas's deploys.
