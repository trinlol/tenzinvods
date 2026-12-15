# TenzinVODs — Self-Hosted Twitch VOD Archive & Live Stream Portal

A self-hosted Twitch live-recording, VOD archival, and web player stack built to run effortlessly on a **Raspberry Pi 5** (or any Linux machine/VPS with Docker).

Originally built for [tenzinvods.com](https://tenzinvods.com), this repository is designed to be forked and adapted as a complete VOD hosting base for **any Twitch streamer**.

---

## Features

### Automated Archival Pipeline (`vods-worker`)
- **Live 1080p60 Source Recording:** Polls Twitch every 15 seconds (no Twitch API keys required) and records live broadcasts directly via `streamlink` + `ffmpeg` at source quality — preserving full unmuted audio even when Twitch later mutes VOD segments.
- **Unmuted CDN Streaming (Backblaze B2 / Cloudflare R2 / S3):** Transmuxes recorded streams losslessly into segmented HLS (`playlist.m3u8` + `.ts` chunks) and uploads to Backblaze B2 (or Cloudflare R2 / any S3-compatible bucket) fronted by Cloudflare CDN.
- **Automated YouTube Backups:**
  - Losslessly trims opening "Stream Starting" intro screens (`intro_detector.py`).
  - Losslessly splits long streams into configurable parts (default 3 hours) using `ffmpeg -c copy`.
  - Automatically adds videos to monthly unlisted playlists (e.g. `December 2026`).
  - Generates YouTube **Chapters** (`00:00 Just Chatting (00:00 - 10:07)`) from Twitch stream categories.
  - Detects Twitch-muted copyright windows and losslessly mutes only the affected audio segments for YouTube (marking them in the chapter list) while keeping the website's HLS copy 100% unmuted.
  - Extracts unique non-black, non-intro thumbnails automatically per stream.
- **Timeline Hover Previews:** Generates lightweight WebP keyframe sprite sheets (`sprites.py`) for instant scrubbing previews on the web player timeline.
- **Synced VOD Chat Capture:** Downloads full Twitch chat via `TwitchDownloaderCLI` and auto-calculates recording-start chat sync offsets (`chat_offset_sec`).

### Web Portal & Cinema Player (`vods-web`)
- **Live Stream Detection + Fallback Channel:** Automatically switches to the live Twitch player + official dark-mode Twitch chat when the streamer goes live, with an optional fallback 24/7 rerun channel (`FALLBACK_LIVE_CHANNEL`).
- **Custom Cinema VOD Player:**
  - HLS playback via `hls.js` with automatic fallback to YouTube embeds.
  - `-30s` / `+30s` skip buttons, **Skip Intro** button, keyboard shortcuts (`Space`/`K`, `J`/`L`, `←`/`→`, `M`, `F`), cached browser volume, and automatic resume-where-you-left-off playback progress.
  - Timeline hover thumbnail previews powered by generated sprite sheets.
- **Synchronized VOD Chat with 7TV, BTTV, FFZ & Twitch Emotes:**
  - Loads all static and animated WebP emotes across the streamer's 7TV emote sets, plus BTTV, FFZ, and Twitch emotes.
  - Disk-backed + `localStorage` caching for instant rendering.
  - Side panel or transparent overlay chat modes.
- **Browse & Search:** Filter by game/category, click any game chapter chip on a VOD card to jump directly to that timestamp, search by title/category, or download VODs.
- **Twitch OAuth Admin Controls:** Optional Twitch login in the header; allowlisted usernames (`ADMIN_TWITCH_USERS`) get a delete button that cleanly removes a VOD from the site database, Backblaze B2, and YouTube in one click.

---

## Architecture

```text
Twitch Live Stream
       │
       ▼ (15s poll, streamlink + ffmpeg)
┌──────────────────────────────────────────────────────────┐
│  vods-worker (Docker on Raspberry Pi 5 / Linux)          │
│  ├─ Records source 1080p60 stream + downloads VOD chat   │
│  ├─ Detects opening intro & generates hover sprites      │
│  ├─ Packages HLS ──▶ Backblaze B2 / R2 ──▶ Cloudflare CDN│
│  └─ Lossless split + YouTube chapters ──▶ YouTube API v3 │
└──────────────────────────┬───────────────────────────────┘
                           │ SQLite WAL + catalog.json
                           ▼
┌──────────────────────────────────────────────────────────┐
│  vods-web (Flask + Gunicorn on 127.0.0.1:8790)           │
│  ├─ Cinema HLS/YouTube player + synced 7TV/Twitch chat   │
│  ├─ Live Twitch embed + fallback channel                 │
│  └─ Exposed via Cloudflare Tunnel / Nginx / Caddy        │
└──────────────────────────────────────────────────────────┘
```

---

## Requirements

- **Host:** Raspberry Pi 5 (4 GB+ RAM recommended) or any Linux x86_64 / ARM64 server with Docker & Docker Compose.
- **Storage:** Fast external SSD or local volume with at least **100 GB free** for temporary staging during live recordings (raw recordings are cleaned up automatically after upload).
- **Accounts (pick what you want to enable):**
  - **Backblaze B2 + Cloudflare** *(recommended)* — for unmuted website HLS playback (~$6/TB/month storage, free egress via the Cloudflare–Backblaze Bandwidth Alliance). You can also use **Cloudflare R2** or disable cloud storage and use YouTube-only mode.
  - **Google Cloud / YouTube** *(optional)* — for automatic YouTube backups & monthly playlists.
  - **Twitch Developer App** *(optional)* — only needed if you want the Twitch Login button & admin delete controls.

---

## Quick Start Setup Guide

### 1. Clone the Repository

```bash
git clone https://github.com/trinlol/tenzinvods.git
cd tenzinvods
```

### 2. Create Persistent Data Directories

Create folders on your SSD/disk for the database, thumbnails, temporary recording staging, and secrets:

```bash
sudo mkdir -p /mnt/storage/vods/{data,thumbs,staging,secrets}
sudo chown -R 1000:1000 /mnt/storage/vods
```

> **Using a different path?** Update the host volume paths on the left side of `:` in `compose.yml` (e.g. `./vods-data/data:/data`).
>
> **Not using Cloudflare Tunnel?** Remove the `networks: [cloudflared_default]` blocks from `compose.yml` and put Nginx, Caddy, or Traefik in front of `127.0.0.1:8790`.

### 3. Configure `.env`

Copy `.env.example` to `.env` and fill in your values:

```bash
cp .env.example .env
chmod 600 .env
```

Generate a random operator token for `ADMIN_TOKEN`:

```bash
openssl rand -hex 32
```

#### Environment Variables Reference

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `SITE_DOMAIN` | Yes | `vods.example.com` | Public domain where your site is hosted (used for Twitch embed `parent=` and OAuth callbacks). |
| `SITE_TITLE` | Yes | `Streamer VOD Archive` | Title shown in the header and `<title>`. |
| `TWITCH_CHANNEL` | Yes | `yourchannel` | Main Twitch channel login to monitor, record, and pull 7TV/BTTV/FFZ emotes from. |
| `FALLBACK_LIVE_CHANNEL` | No | *(empty)* | Optional 24/7 rerun Twitch channel displayed on the home page when `TWITCH_CHANNEL` is offline. Never recorded. |
| `ENABLE_LIVE_RECORDING` | No | `true` | Record streams live as they air via `streamlink`. |
| `RECORD_ONLY` | No | `true` | When `true`, only archives live recordings (does not backfill old Twitch VODs). Set `false` to also archive past Twitch VODs. |
| `LIVE_POLL_INTERVAL_SECONDS` | No | `15` | How often (seconds) `vods-worker` checks if `TWITCH_CHANNEL` went live. |
| `MAX_PART_SECONDS` | No | `10800` | Maximum YouTube part length in seconds (`10800` = 3 hours). |
| `GRACE_SECONDS` | No | `10800` | VODs at or under this length stay as a single YouTube part. |
| `TARGET_PRIVACY` | No | `unlisted` | YouTube upload privacy: `unlisted`, `private`, or `public`. |
| `POLL_INTERVAL_SECONDS` | No | `1800` | Past-broadcast / YouTube privacy sync interval (seconds). |
| `MAX_VOD_AGE_DAYS` | No | `2` | Ignore Twitch past broadcasts older than this many days (when `RECORD_ONLY=false`). |
| `B2_ENDPOINT_URL` | No | *(empty)* | S3-compatible endpoint (e.g. `https://s3.us-east-005.backblazeb2.com`). Also accepts `S3_ENDPOINT_URL` or `R2_ACCOUNT_ID`. |
| `B2_BUCKET` | No | *(empty)* | Bucket name for HLS segments. Also accepts `S3_BUCKET` / `R2_BUCKET`. |
| `B2_KEY_ID` | No | *(empty)* | Backblaze B2 Application Key ID (or `S3_ACCESS_KEY_ID` / `R2_ACCESS_KEY_ID`). |
| `B2_APPLICATION_KEY` | No | *(empty)* | Backblaze B2 Application Key (or `S3_SECRET_ACCESS_KEY` / `R2_SECRET_ACCESS_KEY`). |
| `B2_PUBLIC_BASE_URL` | No | *(empty)* | Public CDN base URL for your bucket (e.g. `https://cdn.example.com/file/your-bucket`). |
| `TWITCH_CLIENT_ID` | No | *(empty)* | Public Client ID of your Twitch app (enables the header Twitch Login button). |
| `ADMIN_TWITCH_USERS` | No | *(empty)* | Comma-separated Twitch usernames allowed to delete VODs via the web UI (e.g. `owner,editor`). |
| `ADMIN_TOKEN` | Yes | *(empty)* | Bearer token protecting `/api/admin/*` operator endpoints. |

### 4. Start the Docker Stack

```bash
docker compose up -d --build
```

Verify the web server is healthy:

```bash
curl -sf http://127.0.0.1:8790/health
```

---

## Service Setup Guides

### A. Backblaze B2 + Cloudflare CDN (Free Egress Video Streaming)

1. In [Backblaze B2](https://www.backblaze.com/cloud-storage), create a **Public** bucket (e.g. `my-streamer-vods`).
2. Under **Bucket Settings -> CORS Rules**, allow `GET` and `HEAD` from your site origin (`https://your-domain.com`) so `hls.js` can stream `.m3u8` and `.ts` files.
3. Under **App Keys**, create an Application Key scoped to that bucket (`readFiles`, `writeFiles`, `deleteFiles`, `listBuckets`) and set `B2_ENDPOINT_URL`, `B2_BUCKET`, `B2_KEY_ID`, and `B2_APPLICATION_KEY` in `.env`.
4. In **Cloudflare DNS**, add a proxied **CNAME** record:
   - **Name:** `cdn` (for `cdn.your-domain.com`)
   - **Target:** your bucket's Friendly URL host (e.g. `f005.backblazeb2.com`)
   - **Proxy status:** Proxied (orange cloud)
5. In **Cloudflare -> Caching -> Cache Rules**, create a rule for `cdn.your-domain.com` to cache `.ts` video segments aggressively at the edge (respecting origin or setting Edge TTL), and set `B2_PUBLIC_BASE_URL=https://cdn.your-domain.com/file/my-streamer-vods` in `.env`.
6. Optional: set a daily storage cap in Backblaze B2 **Caps & Alerts** to guard your budget.

### B. YouTube Data API v3 OAuth Setup (Optional)

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project and enable **YouTube Data API v3**.
2. Open **Google Auth Platform -> Audience** (OAuth consent screen) and publish the app to **In Production**.
   - **Important:** Leaving the app in *Testing* causes OAuth refresh tokens to expire every 7 days. Publishing to *In Production* keeps refresh tokens long-lived (you simply click "Continue" through the unverified app warning once during login).
3. Create an OAuth 2.0 Client ID of type **Desktop app**, download the JSON, and save it to `/mnt/storage/vods/secrets/client_secrets.json` (`chmod 600`).
4. In **YouTube Studio** for your archive channel, complete **phone verification** (`Settings -> Channel -> Feature eligibility -> Intermediate features`) so uploads longer than 15 minutes are allowed.
5. Run the one-time OAuth flow (use SSH port forwarding if running on a headless Pi/server):
   ```bash
   ssh -L 8080:localhost:8080 your-server
   cd /path/to/tenzinvods
   docker compose run --rm -p 127.0.0.1:8080:8080 vods-worker python -m vods_pipeline.auth_youtube
   ```
   Open the printed URL in your desktop browser, sign into the archive YouTube channel, and approve access. This saves `/mnt/storage/vods/secrets/token.json`.

### C. Twitch Login & Admin Delete Controls (Optional)

1. Go to the [Twitch Developer Console](https://dev.twitch.tv/console/apps) and register a new application.
2. Add **OAuth Redirect URL:** `https://your-domain.com/auth/twitch/callback`
3. Copy the **Client ID** (no Client Secret needed — uses Implicit Grant validated server-side via Twitch's `/oauth2/validate` endpoint).
4. Set `TWITCH_CLIENT_ID` and `ADMIN_TWITCH_USERS=your_twitch_username` in `.env` and restart `vods-web`.

### D. Exposing the Site Publicly (Cloudflare Tunnel)

If you run `cloudflared` on Docker network `cloudflared_default`, add a **Public Hostname** in Cloudflare Zero Trust pointing `your-domain.com` -> `http://vods-web:8080`.

Alternatively, reverse-proxy `http://127.0.0.1:8790` with Caddy or Nginx.

---

## Customizing for Your Own Streamer

Beyond `.env`, you'll want to personalize these few files:

- **Top bar social links:** Edit `<nav class="header-socials">` in `vods_web/templates/index.html`.
- **Site icon:** Replace `vods_web/static/favicon.png`.
- **Privacy Policy / Terms contact email:** Edit `vods_web/templates/legal.html`.
- **Theme / styling:** Customize colors and typography in `vods_web/static/archive.css`.
- **Opening intro detector (optional):** `vods_pipeline/intro_refs.json.gz` contains perceptual fingerprints of TenzinNiznet's "Stream Starting" screen. If you want Skip Intro / YouTube intro trimming for your own streamer, regenerate `intro_refs.json.gz` from screenshots of your streamer's intro screen (or remove `intro_refs.json.gz` to disable intro detection cleanly).

---

## Operator Commands & API

Manually backfill a specific past Twitch VOD:
```bash
docker compose exec vods-worker python -m vods_pipeline.worker --seed-vod <TWITCH_VOD_ID> --once
```

Sync YouTube privacy statuses immediately:
```bash
docker compose exec vods-worker python -m vods_pipeline.worker --sync-privacy-only
```

Rotate Backblaze B2 keys interactively:
```bash
./rotate_b2_key.sh
```

### HTTP Endpoints
- `GET /health` — Server health & catalog VOD count
- `GET /api/catalog` — Full VOD catalog JSON
- `GET /api/live` — Live status for primary & fallback Twitch channels
- `GET /api/emotes` — Cached 7TV + BTTV + FFZ channel & global emote map
- `GET /api/vods/<vod_id>` — Single VOD metadata, parts, and chapters
- `GET /api/vods/<vod_id>/chat` — Synchronized chat replay JSON
- `GET /api/vods/<vod_id>/sprites` — Timeline hover preview sprite metadata
- `GET /api/admin/status` — Pipeline status & staging disk free space (`Authorization: Bearer <ADMIN_TOKEN>`)
- `POST /api/admin/sync-request` — Trigger immediate worker sync (`Authorization: Bearer <ADMIN_TOKEN>`)
- `DELETE /api/admin/vods/<vod_id>` — Delete VOD from DB, B2, and YouTube (`ADMIN_TOKEN` or allowlisted Twitch OAuth Bearer token)

---

## Running Tests

```bash
# Locally (with pytest installed)
pytest tests/ -v

# Inside the Docker container
docker exec vods-web pytest /app/tests -v
```

---

## License

MIT — see [LICENSE](LICENSE).
