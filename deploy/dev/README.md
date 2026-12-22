# rinf-atlas-dev.matdata.eu: main, on the production server

rinf-atlas-dev.matdata.eu runs the latest `main` of RINF Atlas, so changes can be tried on the real
server before a release (issue #243). Production (rinf-atlas.matdata.eu, [`../server/`](../server/README.md))
keeps running tagged releases. It follows the same pattern as dev.tripletrail.eu and
dev.viaferra.eu on that host.

```
merge to main ─► "Publish images" ─► ghcr.io/matdata-eu/rinf-atlas-{worker,api,web}:edge + :sha-<commit>
                                                   │ pulled every 5 min
          rinf-atlas-dev.matdata.eu ◄─ Cloudflare Access ◄─ tunnel ◄─ update.sh on the server
```

Nothing pushes to the server: a systemd timer on it pulls the public images, so there is no SSH
deploy key, token or secret in any repository or workflow. A merge shows up on dev about the
image build time plus up to 5 minutes later.

## What it adds to the host, and nothing else

- `/opt/rinf-atlas-dev`: `.env` (dev's own settings and tokens; never production's), `update.sh`,
  `releases/<commit>` (that commit's compose file, config, shapes, describe-shapes, site and
  deploy/, from GitHub), `current` (the release that runs), `status.log`.
- The compose project `rinf-atlas-dev`: `docker-compose.yml` + [`../server/server.yml`](../server/server.yml)
  + [`dev.yml`](dev.yml). Its own TripleTrail, worker, api, web, volumes and network, and
  `cloudflared`. It never joins `tripletrail-shared`, so a shape change on main never rebuilds
  production's indexes and dev's loads never slow production.
- Loopback ports only: web `127.0.0.1:8095`, api `8096`, TripleTrail `8097` (production has 8080
  and 8079, ViaFerra 8091/8010 and 8092/8011, the TripleTrail demo 8093, TripleTrail dev 8094).
- The systemd units `rinf-atlas-dev-update.service` and `.timer`, which run
  [`update.sh`](update.sh) every 5 minutes.
- Caps (`dev.yml`): TripleTrail 10 GB and 2 CPUs, the worker 3 GB, a quarter of production's CPU
  weight when the host is busy, and a high OOM score so the kernel kills dev first.

The host's Caddy and firewall are not changed: dev has no public origin.

| | Production (rinf-atlas.matdata.eu) | Dev (rinf-atlas-dev.matdata.eu) |
|---|---|---|
| Folder, compose project | `/opt/rinf-atlas`, `rinf-atlas-2` | `/opt/rinf-atlas-dev`, `rinf-atlas-dev` |
| Images | releases (`2.2.3`) | main's `sha-<commit>` |
| TripleTrail | the demo's shared one (a release) | its own, TripleTrail's `main` |
| Data | PROD and UAT | UAT (`ATLAS_ENVS=uat`) |
| Deployed by | "Deploy", the night after a release tag | `update.sh`, every 5 minutes |
| Who | everyone | MatData only: Cloudflare Access |
| Search engines | indexed | `ATLAS_INDEXING=off` |

## Set it up (once)

**In Cloudflare** (the account with matdata.eu; done 2026-12-13). The host name has one level
below matdata.eu on purpose: Cloudflare's free certificate covers `*.matdata.eu` only, so a name
like dev.rinf-atlas.matdata.eu would need Advanced Certificate Manager.

1. Access controls, Applications: a self-hosted application `rinf-atlas-dev` for
   `rinf-atlas-dev.matdata.eu` with the policy `MatData dev` (Allow, the emails that may use dev;
   login by one-time PIN). Add people to that policy; other dev sites can reuse it.
2. Networking, Tunnels: the tunnel `rinf-atlas-dev` (cloudflared), with the published application
   route `rinf-atlas-dev.matdata.eu` to `http://web:80`. That route made the DNS record (a proxied
   CNAME to the tunnel); dev needs no A or AAAA record. The tunnel's token (on its page, under
   Tunnel token) goes into dev's `.env` when `install.sh` asks for it.

**On the server**, as `mathias`:

```sh
curl -fsSL https://codeload.github.com/Matdata-eu/rinf-atlas/tar.gz/main | tar -xz -C /tmp
sudo bash /tmp/rinf-atlas-main/deploy/dev/install.sh     # asks for the tunnel token
```

[`install.sh`](install.sh) writes `.env` (from `.env.example`, with a new TripleTrail token,
`ATLAS_ENVS=uat`, the public address, `ATLAS_INDEXING=off` and the tunnel token), installs the
timer, then runs `update.sh` once: it pulls main's images, starts dev and waits until it answers.
The worker then loads UAT from ERA and validates it (an hour or two); the Datasets panel shows how
far it is.

## How an update goes

[`update.sh`](update.sh) pulls the api's `edge` image and reads the commit it was built from. Once
the worker, api and web images of that commit (`sha-<commit>`) are all published, it downloads
that commit's files from GitHub into `releases/<commit>`, so images and files always match. Between
01:00 and 05:00 (Brussels) it also pulls TripleTrail's `main` and tags it `rinf-atlas-dev-tripletrail:current` (the one before becomes
`:previous`). When either changed, it starts the new build. If it is not healthy (`/api/health`)
within 10 minutes, it goes back to the build that ran before and skips this one until main or
TripleTrail moves on. `update.sh` updates itself from each new release.

A new TripleTrail rebuilds dev's map and facet indexes, which leaves the map empty or slow for 5 to
15 minutes (tiles and facets answer 503 meanwhile). That is why it waits for the night;
`ATLAS_DEV_TRIPLETRAIL_WINDOW` in `.env` changes the window (`HH:MM-HH:MM`, in
`ATLAS_DEV_TRIPLETRAIL_TZ`), and `always` takes each one at once.

- Update now: `sudo /opt/rinf-atlas-dev/update.sh`.
- What runs and what happened: `tail /opt/rinf-atlas-dev/status.log`, `journalctl -u rinf-atlas-dev-update`.
- Pause: `sudo systemctl stop rinf-atlas-dev-update.timer` (`start` to resume).
- Keep TripleTrail on a release: `ATLAS_DEV_TRIPLETRAIL_SOURCE=ghcr.io/matdata-eu/tripletrail:0.4.0`
  in `.env`.
- Load PROD too: `ATLAS_ENVS=` (empty = all) and `ATLAS_DEV_TT_MEM=24g` in `.env`, then
  `sudo /opt/rinf-atlas-dev/update.sh` after `sudo rm /opt/rinf-atlas-dev/current` (forces a
  restart). Mind the host's memory: production's TripleTrail already holds PROD.

A newer TripleTrail upgrades the store in place, so going back to an older one can fail after a
store format change ("the build before does not start either" in the log). Dev's data is
disposable: remove the volume and let the worker load UAT again:

```sh
cd /opt/rinf-atlas-dev/current && sudo docker compose -p rinf-atlas-dev --env-file .env \
  -f docker-compose.yml -f deploy/server/server.yml -f deploy/dev/dev.yml down -v
sudo rm /opt/rinf-atlas-dev/current /opt/rinf-atlas-dev/skip; sudo /opt/rinf-atlas-dev/update.sh
```

## Remove it

```sh
sudo systemctl disable --now rinf-atlas-dev-update.timer
sudo rm /etc/systemd/system/rinf-atlas-dev-update.{service,timer} && sudo systemctl daemon-reload
cd /opt/rinf-atlas-dev/current && sudo docker compose -p rinf-atlas-dev --env-file .env \
  -f docker-compose.yml -f deploy/server/server.yml -f deploy/dev/dev.yml down -v
sudo rm -rf /opt/rinf-atlas-dev
# then delete the tunnel and the Access application in Cloudflare Zero Trust
```
