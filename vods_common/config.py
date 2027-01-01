"""Environment-driven configuration for vods-web and vods-worker."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

VALID_PRIVACY_VALUES: tuple[str, ...] = ("unlisted", "private", "public")
VALID_PLAYBACK_SOURCES: tuple[str, ...] = ("auto", "hls", "youtube")

DEFAULT_YTDLP_VENV_BIN = "/opt/yt-dlp-venv/bin/yt-dlp"
DEFAULT_TWITCH_DOWNLOADER_BIN = "/usr/local/bin/TwitchDownloaderCLI"


def _parse_int(env: Mapping[str, str], keys: tuple[str, ...], default: int) -> int:
    for key in keys:
        raw = env.get(key)
        if raw is not None and raw.strip() != "":
            try:
                return int(raw.strip())
            except ValueError as exc:
                raise ValueError(f"Environment variable {key} must be an integer, got {raw!r}") from exc
    return default


def _default_ytdlp_bin() -> str:
    if Path(DEFAULT_YTDLP_VENV_BIN).exists():
        return DEFAULT_YTDLP_VENV_BIN
    return "yt-dlp"


def _default_twitch_downloader_bin() -> str:
    if Path(DEFAULT_TWITCH_DOWNLOADER_BIN).exists():
        return DEFAULT_TWITCH_DOWNLOADER_BIN
    return "TwitchDownloaderCLI"


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings loaded from environment variables."""

    site_domain: str = "vods.trin.wtf"
    site_title: str = "TenzinNiznet VOD Archive"
    twitch_channel: str = "TenzinNiznet"
    seed_vod_id: str | None = None
    max_part_seconds: int = 10800
    grace_seconds: int = 10800
    target_privacy: str = "unlisted"
    poll_interval_seconds: int = 1800
    max_vod_age_days: int = 7
    admin_token: str = ""
    admin_twitch_users: tuple[str, ...] = ()
    data_dir: Path = Path("/data")
    thumbs_dir: Path = Path("/data/thumbs")
    chats_dir: Path = Path("/data/chats")
    staging_dir: Path = Path("/staging")
    secrets_dir: Path = Path("/secrets")
    ytdlp_bin: str = DEFAULT_YTDLP_VENV_BIN
    twitch_downloader_bin: str = DEFAULT_TWITCH_DOWNLOADER_BIN
    ffmpeg_bin: str = "ffmpeg"
    ffprobe_bin: str = "ffprobe"
    log_level: str = "INFO"
    enable_live_recording: bool = True
    record_only: bool = False
    live_poll_interval_seconds: int = 60
    streamlink_bin: str = "streamlink"
    s3_endpoint_url: str = ""
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket: str = ""
    r2_public_base_url: str = ""
    discord_webhook_url: str = ""
    youtube_global_block_threshold: int = 180
    b2_uploads_paused: bool = False
    playback_source: str = "auto"
    enable_copyright_premute: bool = False

    def __post_init__(self) -> None:
        if self.target_privacy not in VALID_PRIVACY_VALUES:
            raise ValueError(
                f"TARGET_PRIVACY must be one of {VALID_PRIVACY_VALUES}, got {self.target_privacy!r}"
            )
        if self.max_part_seconds <= 0:
            raise ValueError(f"MAX_PART_SECONDS must be > 0, got {self.max_part_seconds}")
        if self.grace_seconds < self.max_part_seconds:
            raise ValueError(
                f"GRACE_SECONDS ({self.grace_seconds}) must be >= MAX_PART_SECONDS ({self.max_part_seconds})"
            )
        if self.poll_interval_seconds <= 0:
            raise ValueError(f"POLL_INTERVAL_SECONDS must be > 0, got {self.poll_interval_seconds}")
        if self.max_vod_age_days < 0:
            raise ValueError(f"MAX_VOD_AGE_DAYS must be >= 0, got {self.max_vod_age_days}")
        if self.playback_source not in VALID_PLAYBACK_SOURCES:
            raise ValueError(
                f"PLAYBACK_SOURCE must be one of {VALID_PLAYBACK_SOURCES}, got {self.playback_source!r}"
            )

    @property
    def part_max_seconds(self) -> int:
        """Alias for max_part_seconds."""
        return self.max_part_seconds

    @property
    def db_path(self) -> Path:
        return self.data_dir / "vods.db"

    @property
    def catalog_path(self) -> Path:
        return self.data_dir / "catalog.json"

    @property
    def client_secrets_path(self) -> Path:
        return self.secrets_dir / "client_secrets.json"

    @property
    def token_path(self) -> Path:
        return self.secrets_dir / "token.json"

    @property
    def effective_s3_endpoint(self) -> str:
        if self.s3_endpoint_url:
            return self.s3_endpoint_url
        if self.r2_account_id:
            return f"https://{self.r2_account_id}.r2.cloudflarestorage.com"
        return ""

    @property
    def r2_enabled(self) -> bool:
        return bool(
            self.effective_s3_endpoint
            and self.r2_access_key_id
            and self.r2_secret_access_key
            and self.r2_bucket
            and self.r2_public_base_url
        )

    def site_meta(self) -> dict[str, str]:
        return {
            "domain": self.site_domain,
            "title": self.site_title,
            "channel": self.twitch_channel,
        }

    def ensure_dirs(self) -> None:
        """Create writable runtime directories if they do not already exist."""
        for directory in (self.data_dir, self.thumbs_dir, self.chats_dir, self.staging_dir, self.secrets_dir):
            if not directory.exists():
                directory.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ

        site_domain = (env.get("SITE_DOMAIN") or "vods.trin.wtf").strip()
        site_title = (env.get("SITE_TITLE") or "TenzinNiznet VOD Archive").strip()
        twitch_channel = (env.get("TWITCH_CHANNEL") or "TenzinNiznet").strip()
        raw_seed = (env.get("SEED_VOD_ID") or "").strip()
        seed_vod_id = raw_seed or None

        max_part_seconds = _parse_int(env, ("MAX_PART_SECONDS", "PART_MAX_SECONDS"), 10800)
        grace_seconds = _parse_int(env, ("GRACE_SECONDS",), max_part_seconds)
        target_privacy = (env.get("TARGET_PRIVACY") or "unlisted").strip().lower()
        poll_interval_seconds = _parse_int(env, ("POLL_INTERVAL_SECONDS",), 1800)
        max_vod_age_days = _parse_int(env, ("MAX_VOD_AGE_DAYS",), 7)
        admin_token = (env.get("ADMIN_TOKEN") or "").strip()

        data_dir = Path((env.get("DATA_DIR") or "/data").strip())
        raw_thumbs = (env.get("THUMBS_DIR") or "").strip()
        thumbs_dir = Path(raw_thumbs) if raw_thumbs else (data_dir / "thumbs")
        raw_chats = (env.get("CHATS_DIR") or "").strip()
        chats_dir = Path(raw_chats) if raw_chats else (data_dir / "chats")
        staging_dir = Path((env.get("STAGING_DIR") or "/staging").strip())
        secrets_dir = Path((env.get("SECRETS_DIR") or "/secrets").strip())

        raw_ytdlp = (env.get("YTDLP_BIN") or "").strip()
        ytdlp_bin = raw_ytdlp or _default_ytdlp_bin()
        raw_td = (env.get("TWITCH_DOWNLOADER_BIN") or "").strip()
        twitch_downloader_bin = raw_td or _default_twitch_downloader_bin()
        ffmpeg_bin = (env.get("FFMPEG_BIN") or "ffmpeg").strip()
        ffprobe_bin = (env.get("FFPROBE_BIN") or "ffprobe").strip()
        log_level = (env.get("LOG_LEVEL") or "INFO").strip().upper()
        raw_live = (env.get("ENABLE_LIVE_RECORDING") or "true").strip().lower()
        enable_live_recording = raw_live not in ("0", "false", "no", "off")
        raw_rec_only = (env.get("RECORD_ONLY") or "false").strip().lower()
        record_only = raw_rec_only in ("1", "true", "yes", "on")
        live_poll_interval_seconds = _parse_int(env, ("LIVE_POLL_INTERVAL_SECONDS",), 60)
        streamlink_bin = (env.get("STREAMLINK_BIN") or "streamlink").strip()
        raw_admins = (env.get("ADMIN_TWITCH_USERS") or "").strip()
        admin_twitch_users = tuple(
            u.strip().lstrip("@").lower()
            for u in raw_admins.split(",")
            if u.strip().lstrip("@")
        )
        s3_endpoint_url = (env.get("S3_ENDPOINT_URL") or env.get("B2_ENDPOINT_URL") or "").strip().rstrip("/")
        r2_account_id = (env.get("R2_ACCOUNT_ID") or "").strip()
        r2_access_key_id = (env.get("S3_ACCESS_KEY_ID") or env.get("B2_KEY_ID") or env.get("R2_ACCESS_KEY_ID") or "").strip()
        r2_secret_access_key = (env.get("S3_SECRET_ACCESS_KEY") or env.get("B2_APPLICATION_KEY") or env.get("R2_SECRET_ACCESS_KEY") or "").strip()
        r2_bucket = (env.get("S3_BUCKET") or env.get("B2_BUCKET") or env.get("R2_BUCKET") or "").strip()
        r2_public_base_url = (env.get("S3_PUBLIC_BASE_URL") or env.get("B2_PUBLIC_BASE_URL") or env.get("R2_PUBLIC_BASE_URL") or "").strip().rstrip("/")
        discord_webhook_url = (env.get("DISCORD_WEBHOOK_URL") or "").strip()
        youtube_global_block_threshold = _parse_int(env, ("YOUTUBE_GLOBAL_BLOCK_THRESHOLD",), 180)
        raw_pause_b2 = (env.get("PAUSE_B2_UPLOADS") or env.get("PAUSE_R2_UPLOADS") or "false").strip().lower()
        b2_uploads_paused = raw_pause_b2 in ("1", "true", "yes", "on")
        playback_source = (env.get("PLAYBACK_SOURCE") or "auto").strip().lower()
        raw_premute = (env.get("ENABLE_COPYRIGHT_PREMUTE") or "false").strip().lower()
        enable_copyright_premute = raw_premute in ("1", "true", "yes", "on")

        return cls(
            site_domain=site_domain,
            site_title=site_title,
            twitch_channel=twitch_channel,
            seed_vod_id=seed_vod_id,
            max_part_seconds=max_part_seconds,
            grace_seconds=grace_seconds,
            target_privacy=target_privacy,
            poll_interval_seconds=poll_interval_seconds,
            max_vod_age_days=max_vod_age_days,
            admin_token=admin_token,
            admin_twitch_users=admin_twitch_users,
            data_dir=data_dir,
            thumbs_dir=thumbs_dir,
            chats_dir=chats_dir,
            staging_dir=staging_dir,
            secrets_dir=secrets_dir,
            ytdlp_bin=ytdlp_bin,
            twitch_downloader_bin=twitch_downloader_bin,
            ffmpeg_bin=ffmpeg_bin,
            ffprobe_bin=ffprobe_bin,
            log_level=log_level,
            enable_live_recording=enable_live_recording,
            record_only=record_only,
            live_poll_interval_seconds=live_poll_interval_seconds,
            streamlink_bin=streamlink_bin,
            s3_endpoint_url=s3_endpoint_url,
            r2_account_id=r2_account_id,
            r2_access_key_id=r2_access_key_id,
            r2_secret_access_key=r2_secret_access_key,
            r2_bucket=r2_bucket,
            r2_public_base_url=r2_public_base_url,
            discord_webhook_url=discord_webhook_url,
            youtube_global_block_threshold=youtube_global_block_threshold,
            b2_uploads_paused=b2_uploads_paused,
            playback_source=playback_source,
            enable_copyright_premute=enable_copyright_premute,
        )
