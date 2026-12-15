# vods.trin.wtf — Automated Twitch-to-YouTube VOD Pipeline & Broadcast Tape-Archive

Self-hosted Raspberry Pi 5 appliance that polls public Twitch past broadcasts (`archives`) without Twitch authentication or a VPN, splits broadcasts longer than 3 hours losslessly (`ffmpeg -c copy`), uploads each part to a dedicated YouTube account via OAuth2 resumable uploads, and serves a warm broadcast tape-archive catalog site at `vods.trin.wtf`.

## Architecture & Pi 5 Paths

- **Repository deploy directory:** `/mnt/storage/projects/vods`
- **Persistent SSD data root:** `/mnt/storage/vods` (owned by `1000:1000` / `pi5`)
  - `/mnt/storage/vods/data` — SQLite WAL database (`vods.db`) and atomic `catalog.json`
  - `/mnt/storage/vods/thumbs` — locally cached JPEG thumbnails
  - `/mnt/storage/vods/staging` — temporary download and split workspace (raw & part MP4s are deleted immediately after verification/upload)
  - `/mnt/storage/vods/secrets` — YouTube OAuth `client_secrets.json` and `token.json`
- **Services (`compose.yml`):**
  - `vods-web`: Flask + Gunicorn on `127.0.0.1:8790:8080`, attached to external Docker network `cloudflared_default`
  - `vods-worker`: Background archival daemon (`python -m vods_pipeline.worker`)

## Configuration (`.env`)

Copy `.env.example` to `.env` (done automatically on first `./deploy.sh` run with a random `ADMIN_TOKEN`).

Key environment variables:
- `SITE_DOMAIN` (default `vods.trin.wtf`)
- `SITE_TITLE` (default `TenzinNiznet VOD Archive`)
- `TWITCH_CHANNEL` (default `TenzinNiznet`)
- `SEED_VOD_ID` (optional initial backfill VOD ID, e.g. `2953075682`)
- `MAX_PART_SECONDS` (default `10800` = 3 hours)
- `GRACE_SECONDS` (default `10980` = 3h 03m; VODs at or below this are kept as 1 part)
- `TARGET_PRIVACY` (default `unlisted`; `private` and `public` also supported)
- `POLL_INTERVAL_SECONDS` (default `1800` = 30 minutes)
- `ADMIN_TOKEN` (Bearer token protecting `/api/admin/*`)

**Moving domains later:** update `SITE_DOMAIN` (and `SITE_TITLE` / `TWITCH_CHANNEL` if desired) in `/mnt/storage/projects/vods/.env`, restart the stack (`docker compose up -d`), and update the Cloudflare Tunnel Public Hostname. No code changes are required.

## Deployment

From a machine with SSH access to `pi5`:

```bash
chmod +x vods/deploy.sh
./vods/deploy.sh
```

Verify locally on the Pi 5:

```bash
ssh pi5 "cd /mnt/storage/projects/vods && docker compose ps && curl -sf http://127.0.0.1:8790/health"
```

## One-Time Activation Steps

### 1. Google Cloud & YouTube OAuth Setup

1. In [Google Cloud Console](https://console.cloud.google.com/), create/select a project and enable **YouTube Data API v3**.
2. Open **Google Auth Platform -> Audience** (OAuth consent screen) and publish the app to **In Production**.
   - **Important:** Leaving the consent screen in *Testing* causes refresh tokens to expire every 7 days. Publishing to *In Production* keeps refresh tokens long-lived even without formal verification (you simply click through the warning once during sign-in).
3. Create an OAuth 2.0 Client ID of type **Desktop app** and download the JSON as `client_secrets.json`.
4. Copy `client_secrets.json` to the Pi 5:
   ```bash
   scp client_secrets.json pi5:/mnt/storage/vods/secrets/client_secrets.json
   ssh pi5 "chmod 600 /mnt/storage/vods/secrets/client_secrets.json"
   ```
5. In **YouTube Studio** for the dedicated upload channel, complete **phone verification** (`Settings -> Channel -> Feature eligibility -> Intermediate features`) so uploads longer than 15 minutes are accepted.
6. Run the headless OAuth flow over an SSH port forward:
   ```bash
   ssh -L 8080:localhost:8080 pi5
   ```
   Inside that SSH session:
   ```bash
   cd /mnt/storage/projects/vods
   docker compose run --rm -p 127.0.0.1:8080:8080 vods-worker python -m vods_pipeline.auth_youtube
   ```
   Open the printed Google authorization URL in your desktop browser, sign into the dedicated YouTube account, and approve `youtube.upload` + `youtube.readonly`. The callback tunnels to the Pi and writes `/mnt/storage/vods/secrets/token.json`.

### 2. Cloudflare Zero Trust Tunnel Routing

In the Cloudflare Zero Trust dashboard for the existing `trin.wtf` tunnel (`cloudflared_default`), add a **Public Hostname**:
- **Subdomain:** `vods`
- **Domain:** `trin.wtf`
- **Service Type:** `HTTP`
- **URL:** `vods-web:8080`

## Operator Commands & API

Run a one-shot seed backfill for a specific VOD:
```bash
ssh pi5 "cd /mnt/storage/projects/vods && docker compose exec vods-worker python -m vods_pipeline.worker --seed-vod 2953075682 --once"
```

Run a privacy-only sync immediately (promotes `private_pending` parts to `ready` once flipped to Unlisted in YouTube Studio):
```bash
ssh pi5 "cd /mnt/storage/projects/vods && docker compose exec vods-worker python -m vods_pipeline.worker --sync-privacy-only"
```

HTTP endpoints (`http://127.0.0.1:8790` on Pi 5 or `https://vods.trin.wtf`):
- `GET /health` — health and DB VOD count
- `GET /api/catalog` — full public catalog (`Cache-Control: no-store`)
- `GET /api/vods/<vod_id>` — single VOD with ordered parts
- `GET /api/admin/status` — recent runs, VOD/part state counts, `/staging` disk free bytes (`Authorization: Bearer <ADMIN_TOKEN>`)
- `POST /api/admin/sync-request` — wakes worker for immediate `videos.list` privacy check (`Authorization: Bearer <ADMIN_TOKEN>`)
- `POST /api/admin/parts/<youtube_id>/privacy` — manual override `{"state": "ready" | "private_pending"}` (`Authorization: Bearer <ADMIN_TOKEN>`)

## Running Tests

Locally:
```bash
pytest vods/tests/ -v
```

Inside the built container image on Pi 5:
```bash
ssh pi5 "docker exec vods-web pytest /app/tests -v"
```
