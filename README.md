# TenzinVODs

A self-hosted Twitch VOD archive and live stream site built to run on a Raspberry Pi 5 (or any Linux box with Docker).

Made for [tenzinvods.com](https://tenzinvods.com), feel free to fork it and use it as a base for your own streamer's VOD site.

## What it does

- **Records live at source quality (1080p60):** Checks Twitch every 15s and records streams directly with `streamlink` + `ffmpeg`, keeping full unmuted audio even if Twitch mutes the VOD later.
- **Unmuted playback via Backblaze B2 / Cloudflare R2:** Packages streams as HLS and serves them through Cloudflare CDN (free egress with the Cloudflare-Backblaze Bandwidth Alliance).
- **YouTube backups:** Splits long VODs into parts (default 3h) without re-encoding, trims the opening intro screen, adds game chapters, mutes copyright-claimed audio windows for YouTube only, and files uploads into monthly unlisted playlists.
- **Custom web player:** HLS playback with YouTube fallback, -30s/+30s skip buttons, Skip Intro, timeline hover previews, saved volume, and resume-where-you-left-off.
- **Synced VOD chat + 7TV emotes:** Replays Twitch chat alongside the video with full 7TV, BTTV, FFZ, and Twitch emote support.
- **Live mode + fallback channel:** Shows the live Twitch player and chat when the streamer is online, and can fall back to a 24/7 rerun channel when offline (never recorded).
- **Optional Twitch login for admins:** Allowlisted Twitch accounts can delete a VOD from the site, Backblaze B2, and YouTube in one click.

## What you'll need

- A Raspberry Pi 5 or Linux server with Docker and Docker Compose
- ~100 GB of free disk space for temporary recordings (files are cleaned up after upload)
- **Backblaze B2 + Cloudflare** *(recommended)* for unmuted HLS streaming (~$6/TB/month storage, free bandwidth through Cloudflare). You can also use Cloudflare R2, or skip cloud storage and run YouTube-only.
- **Google Cloud / YouTube** *(optional)* for YouTube backups
- **Twitch Developer App** *(optional)* if you want the Twitch login button and admin delete controls

## Quick start

### 1. Clone and create data folders

```bash
git clone https://github.com/trinlol/tenzinvods.git
cd tenzinvods
sudo mkdir -p /mnt/storage/vods/{data,thumbs,staging,secrets}
sudo chown -R 1000:1000 /mnt/storage/vods
```

If you want to store data somewhere else, change the `/mnt/storage/vods/...` paths in `compose.yml`. If you aren't using a Cloudflare Tunnel, remove the `cloudflared_default` network from `compose.yml` and put Caddy or Nginx in front of `127.0.0.1:8790`.

### 2. Set up `.env`

```bash
cp .env.example .env
chmod 600 .env
```

Edit `.env` with your channel and credentials. Generate a random `ADMIN_TOKEN` with `openssl rand -hex 32`.

| Variable | What it's for |
| --- | --- |
| `SITE_DOMAIN` | Your public domain (e.g. `vods.example.com`) |
| `SITE_TITLE` | Site name shown in the header |
| `TWITCH_CHANNEL` | Twitch username to record and pull 7TV/BTTV/FFZ emotes from |
| `FALLBACK_LIVE_CHANNEL` | Optional 24/7 channel to show when offline (leave blank to disable) |
| `ENABLE_LIVE_RECORDING` | `true` to record live streams as they start |
| `RECORD_ONLY` | `true` to only archive live recordings, `false` to also grab past Twitch VODs |
| `LIVE_POLL_INTERVAL_SECONDS` | How often to check if the channel went live (default `15`) |
| `MAX_PART_SECONDS` / `GRACE_SECONDS` | YouTube split length in seconds (default `10800` = 3 hours) |
| `TARGET_PRIVACY` | YouTube upload visibility: `unlisted`, `private`, or `public` |
| `B2_ENDPOINT_URL` / `B2_BUCKET` / `B2_KEY_ID` / `B2_APPLICATION_KEY` / `B2_PUBLIC_BASE_URL` | Backblaze B2 (or `S3_*` / `R2_*`) settings for HLS hosting. Leave blank for YouTube-only. |
| `TWITCH_CLIENT_ID` / `ADMIN_TWITCH_USERS` | Optional Twitch login Client ID and comma-separated admin usernames |
| `ADMIN_TOKEN` | Secret token for `/api/admin/*` routes |

### 3. Run it

```bash
docker compose up -d --build
curl -sf http://127.0.0.1:8790/health
```

## Connecting external services

### Backblaze B2 + Cloudflare CDN

1. Create a **Public** bucket in Backblaze B2.
2. In **Bucket Settings -> CORS Rules**, allow `GET` and `HEAD` from `https://your-domain.com`.
3. Create an App Key for that bucket and copy the details into `.env`.
4. In Cloudflare DNS, add a **Proxied** CNAME (`cdn`) pointing to your bucket's Friendly URL host (e.g. `f005.backblazeb2.com`).
5. Add a Cloudflare Cache Rule for `cdn.your-domain.com` so `.ts` segments cache at the edge, and set `B2_PUBLIC_BASE_URL=https://cdn.your-domain.com/file/your-bucket`.

### YouTube uploads (optional)

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project and enable **YouTube Data API v3**.
2. Under **Google Auth Platform -> Audience**, set the app to **In Production** (if left in Testing, tokens expire every 7 days).
3. Create a **Desktop app** OAuth Client ID and save the file to `/mnt/storage/vods/secrets/client_secrets.json` (`chmod 600`).
4. Verify your YouTube channel by phone in YouTube Studio so uploads over 15 minutes are allowed.
5. Run the one-time login (use `ssh -L 8080:localhost:8080 your-server` if headless):
   ```bash
   docker compose run --rm -p 127.0.0.1:8080:8080 vods-worker python -m vods_pipeline.auth_youtube
   ```

### Twitch login (optional)

1. Register an app in the [Twitch Developer Console](https://dev.twitch.tv/console/apps) with redirect URL `https://your-domain.com/auth/twitch/callback`.
2. Put the **Client ID** into `TWITCH_CLIENT_ID` and your username(s) into `ADMIN_TWITCH_USERS` in `.env`. No client secret is needed.

### Putting it online

Point a Cloudflare Tunnel hostname (`your-domain.com` -> `http://vods-web:8080`) or reverse-proxy `127.0.0.1:8790` with Caddy/Nginx.

## Customizing for your channel

- **Header social links:** `vods_web/templates/index.html` and `vods_web/templates/legal.html`
- **Site icon:** `vods_web/static/favicon.png`
- **FAQ / Privacy / Terms:** `vods_web/templates/legal.html`
- **Colors and layout:** `vods_web/static/archive.css`
- **Intro screen detection:** `vods_pipeline/intro_refs.json.gz` matches TenzinNiznet's "Stream Starting" screen. Delete it to turn off intro detection, or replace it with hashes from your own streamer's intro screen.

## Handy commands

```bash
# Backfill a single past Twitch VOD
docker compose exec vods-worker python -m vods_pipeline.worker --seed-vod <TWITCH_VOD_ID> --once

# Sync YouTube video privacy states right now
docker compose exec vods-worker python -m vods_pipeline.worker --sync-privacy-only

# Rotate Backblaze B2 keys
./rotate_b2_key.sh

# Run tests
docker exec vods-web pytest /app/tests -v
```

## License

MIT. See [LICENSE](LICENSE).
