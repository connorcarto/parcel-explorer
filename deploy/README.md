# Putting Parcel Explorer on connorcarto.com

The app is a Python server plus static files, so it needs a host that runs a
process, not a static site. What the domain looks like today (checked
2026-12-12): `connorcarto.com` and `www` point at Squarespace, whose site shows
"Website Expired"; the DNS is at the Google Domains / Squarespace nameservers.
Squarespace cannot run this server and cannot forward a path to another host,
so `connorcarto.com/parcels` means taking the root domain off Squarespace, or
putting a proxy in front of it. The three workable routes:

## What is live (Dec 2026)

- Render free web service `parcel-explorer` (region Oregon) from this repository's
  `deploy/render.yaml`, at https://parcel-explorer-ak05.onrender.com. Render is
  not connected to GitHub, so after a push use the service's *Manual Deploy >
  Deploy latest commit* button (or connect GitHub for auto-deploy).
- Two keep-warm mechanisms, either of which is enough: `KEEP_WARM_URL` on the
  service makes the server request its own public URL every 10 minutes, and
  `.github/workflows/keep-warm.yml` pings `/api/sources` on a 10-minute cron as a
  backup (GitHub's cron can lag or pause after 60 days without a commit). Render
  stops a free instance after ~15 quiet minutes and the next visitor would wait
  30-50 s otherwise.
- `parcels.connorcarto.com`: CNAME to the Render hostname at Squarespace
  Domains; verified in Render, certificate issued.
- `connorcarto.com` is parked in Squarespace Domains (no website attached) with
  a forwarding rule: root -> https://parcels.connorcarto.com, temporary (302),
  path forwarded. The server folds `/parcels` back to `/`, so
  connorcarto.com/parcels reaches the app. `www` is not forwarded yet (its old
  Squarespace record was removed when the domain was parked; add `www` to the
  rule to cover it). Every Squarespace DNS or forwarding change asks for an
  emailed verification code.

## Route S: Squarespace keeps the root, Render (free) runs the app at parcels.connorcarto.com

The route to use when the Squarespace site stays live at `connorcarto.com`.
Squarespace cannot run or proxy the app, but it can redirect a path, so:

1. Put this folder in a GitHub repository (the `.gitignore` keeps the 181 MB
   Warren archive out; the 52 MB `data/warren/DownloadData.sqlite` built from
   it is committed and is all the server needs).
2. In Render: New > Blueprint > pick the repository; `deploy/render.yaml`
   creates the free web service. First deploy takes a few minutes.
3. In the service's Settings > Custom Domains add `parcels.connorcarto.com`;
   Render shows the CNAME target. In Squarespace Domains add
   `CNAME parcels -> <that target>`. Render issues the certificate.
4. In the Squarespace site: Settings > Developer Tools > URL Mappings, add
   `/parcels -> https://parcels.connorcarto.com/ 301` (and `/parcels/ -> …`).
   Now `connorcarto.com/parcels` lands on the app. Optionally add a navigation
   link to the same address.

Free-tier facts: 512 MB of memory (the SQLite supplement needs about 50 MB, so
Warren's values, sales and conditions are all there), the service sleeps after
15 idle minutes and takes ~30 s to wake, and the filesystem resets on each
deploy (the owner-logo and photo-assessment caches start empty; fine).

## Route 0: one Fly.io app serves the whole domain (when there is no other site)

With no website plan on the domain, the simplest setup is a single small Fly.io
machine that answers for `connorcarto.com` itself: `/` shows `web/landing.html`
and `/parcels/` is the app (`BASE_PATH=/parcels`, already set in `deploy/fly.toml`).
Fly issues the HTTPS certificate. Steps:

1. Create a Fly.io account and `fly auth login`; `brew install flyctl` first.
2. In this folder: `fly launch --copy-config --no-deploy`, `fly volumes create data --size 3`, `fly deploy`.
3. `fly certs add connorcarto.com` and `fly certs add www.connorcarto.com`; Fly prints the records.
4. In the domain's DNS (Squarespace Domains, where the Google Domains records moved):
   `A @ -> <Fly IPv4>`, `AAAA @ -> <Fly IPv6>`, `CNAME www -> <app>.fly.dev`,
   and remove the old Squarespace A records. Certificates issue within minutes of the records propagating.

Cost: a shared-cpu-1x machine with 1 GB of memory and a 3 GB volume is a few
dollars a month; `auto_stop_machines` lets it sleep when nobody is using it.

## Route A: parcels.connorcarto.com (keeps the root free)

Run the server on a small host (Fly.io, Render, Railway, or any VPS) and add
one DNS record: `parcels  CNAME  <your app's hostname>`. The Squarespace site
stays as it is. Set `BASE_PATH` empty. Done in an afternoon; no proxy to run.

## Route B: connorcarto.com/parcels on your own server

Point the root domain at a VPS you control (A record for `@` and `www`), run
Caddy with `deploy/Caddyfile` (automatic HTTPS; serves a static home page and
forwards `/parcels*` to the app), and run the app with `BASE_PATH=/parcels`
(`deploy/parcel-explorer.service` for systemd). This replaces Squarespace as
the host of the root domain; the expired Squarespace site would no longer show.

## Route C: keep Squarespace at the root, proxy /parcels through Cloudflare

Move the domain's nameservers to Cloudflare (free plan), keep the root
pointing at Squarespace, and add a Cloudflare Worker route for
`connorcarto.com/parcels*` that proxies to the app host (Route A's host) with
`BASE_PATH=/parcels`. Works, but adds a second system to maintain.

## Running the server anywhere

Environment variables the server understands:

| Variable | Purpose |
| --- | --- |
| `PORT` | listening port (8000) |
| `HOST` | bind address; use `0.0.0.0` in a container or on a server |
| `BASE_PATH` | mount path such as `/parcels` (empty = root) |
| `SITE_PASSWORD`, `SITE_USER` | when set, the whole app asks for a sign-in (HTTP basic auth) |
| `RATE_LIMIT` | expensive calls allowed per IP per 10 minutes (30; 0 disables; 60 on the live service) |
| `KEEP_WARM_URL` | when set, the server requests this URL (its own public address) every 10 minutes to keep a free instance awake |
| `BYPASS_PASSWORD` | when set, the "Request limit reached" prompt accepts it and the browser gets a year-long exemption cookie; change it to sign every browser out |
| `GOOGLE_MAPS_API_KEY`, `REGRID_API_KEY`, `ANTHROPIC_API_KEY` | optional features |

`deploy/Dockerfile` builds a small image (Python plus `data/`, which holds the
compact Warren SQLite). The archive itself is not needed on a server: the
server reads `DownloadData.sqlite` directly when the zip is absent, and rebuilds
it from the zip when a newer zip is present.

**Before making it public:** any API key you set is spent by whoever uses the
site. Leave `ANTHROPIC_API_KEY` unset on a public deployment, or set
`SITE_PASSWORD` so only you can reach it. The upstream county servers and
Google News / Nominatim / Overpass also have rate limits; the per-IP limit here
is a courtesy to them, not a guarantee.

Test the path mount locally:

```bash
BASE_PATH=/parcels PORT=8010 python3 server.py
# then open http://localhost:8010/parcels/
```
