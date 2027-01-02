"""Resumable vods-worker daemon orchestrating Twitch -> ffmpeg -> YouTube -> Catalog."""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import signal
import sys
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from vods_common import CatalogStore, Settings
from vods_common.progress import write_progress
from vods_pipeline.copyright_muter import (
    apply_muted_overlays_to_part,
    clip_segments_to_part,
    fetch_twitch_muted_segments,
)
from vods_pipeline.intro_detector import detect_opening_intro_end
from vods_pipeline.live_recorder import LiveStreamRecorder, check_channel_live
from vods_pipeline.r2_uploader import R2HlsUploader
from vods_pipeline.splitter import VideoSplitter, probe_duration
from vods_pipeline.sprites import generate_vod_sprites
from vods_pipeline.thumbnails import extract_thumbnail_frame, find_peak_chat_timestamp
from vods_pipeline.twitch import DiscoveredVod, TwitchClient, normalize_vod_id
from vods_pipeline.youtube_client import (
    QuotaExceededError,
    UploadRejectedError,
    YouTubeAuthError,
    YouTubeClient,
    build_youtube_description,
    clip_chapters_to_part,
    extract_vod_date,
    format_youtube_title,
)

logger = logging.getLogger(__name__)

_YT_GLOBAL_BLOCK_ALERTED_KV_KEY = "yt_global_block_alerted_json"


def send_discord_global_block_alert(
    webhook_url: str,
    *,
    vod_id: str,
    vod_title: str,
    part_index: int,
    part_count: int,
    youtube_id: str,
    blocked_count: int = 0,
    rejection_reason: str = "",
    site_domain: str = "",
) -> bool:
    """Send a Discord webhook notification for a globally blocked YouTube VOD part."""
    url = str(webhook_url or "").strip()
    if not url or not youtube_id:
        return False

    studio_url = f"https://studio.youtube.com/video/{youtube_id}/copyright"
    watch_url = f"https://www.youtube.com/watch?v={youtube_id}"
    reason_text = (
        "Rejected by YouTube for copyright"
        if rejection_reason == "copyright"
        else f"Blocked in {blocked_count} countries"
        if blocked_count > 0
        else "Blocked globally"
    )
    part_label = f"Part {part_index}/{part_count}" if part_count > 1 else "Full VOD"
    links = [f"[Open YouTube Studio (Trim/Mute)]({studio_url})", f"[YouTube Video]({watch_url})"]
    if site_domain and vod_id:
        links.append(f"[View on {site_domain}](https://{site_domain}/vod/{vod_id})")

    payload = {
        "username": "VOD Archive Alerts",
        "embeds": [
            {
                "title": f"YouTube VOD Globally Blocked ({part_label})",
                "url": studio_url,
                "color": 0xEF4444,
                "description": (
                    f"**{vod_title or f'VOD {vod_id}'}**\n"
                    f"Status: {reason_text}\n\n"
                    + " | ".join(links)
                ),
                "footer": {"text": f"Video ID: {youtube_id}"},
                "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            }
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "tenzinvods/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return 200 <= int(getattr(resp, "status", 200)) < 300


def _parse_iso_utc(value: str) -> Optional[datetime]:
    text = (value or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _unlink_if_exists(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError as exc:
        logger.warning("Failed to delete %s: %s", path, exc)


class PipelineWorker:
    """Single-VOD-at-a-time resumable archival pipeline worker."""

    def __init__(
        self,
        settings: Settings,
        store: CatalogStore,
        *,
        twitch: Optional[TwitchClient] = None,
        splitter: Optional[VideoSplitter] = None,
        youtube: Optional[YouTubeClient] = None,
        r2_uploader: Optional[R2HlsUploader] = None,
        live_recorder: Optional[LiveStreamRecorder] = None,
        now_fn: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.settings = settings
        self.store = store
        self.twitch = twitch or TwitchClient(
            ytdlp_bin=settings.ytdlp_bin,
            twitch_downloader_bin=settings.twitch_downloader_bin,
            ffmpeg_bin=settings.ffmpeg_bin,
        )
        self.splitter = splitter or VideoSplitter(
            ffmpeg_bin=settings.ffmpeg_bin,
            ffprobe_bin=settings.ffprobe_bin,
            max_part_seconds=settings.max_part_seconds,
            grace_seconds=settings.grace_seconds,
        )
        self._injected_youtube = youtube is not None
        self.youtube = youtube or YouTubeClient(
            token_path=settings.token_path,
            client_secrets_path=settings.client_secrets_path,
        )
        self._now = now_fn
        self._vod_lock = threading.Lock()
        self._stop_event = threading.Event()
        self.r2_uploader = r2_uploader
        if settings.b2_uploads_paused:
            logger.info("Backblaze/S3 HLS uploads are paused (PAUSE_B2_UPLOADS=true); running YouTube-only")
        elif self.r2_uploader is None and settings.r2_enabled:
            self.r2_uploader = R2HlsUploader(
                account_id=settings.r2_account_id,
                endpoint_url=settings.effective_s3_endpoint,
                access_key_id=settings.r2_access_key_id,
                secret_access_key=settings.r2_secret_access_key,
                bucket=settings.r2_bucket,
                public_base_url=settings.r2_public_base_url,
                ffmpeg_bin=settings.ffmpeg_bin,
            )
        if not settings.enable_copyright_premute:
            logger.info("YouTube copyright pre-muting is disabled (ENABLE_COPYRIGHT_PREMUTE=false)")
        self.live_recorder = live_recorder or LiveStreamRecorder(
            streamlink_bin=settings.streamlink_bin,
            ffmpeg_bin=settings.ffmpeg_bin,
        )

    def _youtube_ready(self) -> bool:
        if self._injected_youtube:
            return True
        return self.settings.token_path.exists()

    def request_stop(self) -> None:
        self._stop_event.set()

    def _record_discovered(self, vod: DiscoveredVod) -> bool:
        if self.store.vod_exists(vod.vod_id):
            return False
        self.store.upsert_vod(
            vod.vod_id,
            channel=vod.channel or self.settings.twitch_channel,
            title=vod.title,
            game=vod.game,
            uploaded_at=vod.uploaded_at,
            duration_sec=vod.duration_sec,
            view_count=vod.view_count,
            twitch_url=vod.twitch_url,
            status="discovered",
            chapters=vod.chapters,
        )
        return True

    def seed_vod(self, vod_id: str) -> bool:
        """Seed a specific Twitch VOD ID into the catalog if not already tracked."""
        clean_id = normalize_vod_id(vod_id)
        if not clean_id:
            return False
        if self.store.vod_exists(clean_id):
            logger.debug("Seed VOD %s already tracked in store", clean_id)
            return False

        vod = self.twitch.fetch_vod_metadata(
            clean_id, channel=self.settings.twitch_channel
        )
        if vod is None:
            logger.warning(
                "Seed VOD %s not found or not yet a completed archive", clean_id
            )
            return False

        added = self._record_discovered(vod)
        if added:
            self.store.export_catalog()
            logger.info("Seeded VOD %s (%s)", vod.vod_id, vod.title)
        return added

    def _is_within_age_limit(
        self, vod: DiscoveredVod, cutoff: Optional[datetime]
    ) -> bool:
        if cutoff is None:
            return True
        uploaded_dt = _parse_iso_utc(vod.uploaded_at)
        if uploaded_dt is None:
            return True
        return uploaded_dt >= cutoff

    def discover_new_vods(self) -> int:
        """Poll public Twitch archives and insert any newly completed VODs."""
        vods = self.twitch.discover_archives(self.settings.twitch_channel)
        cutoff: Optional[datetime] = None
        if self.settings.max_vod_age_days > 0:
            cutoff = self._now() - timedelta(days=self.settings.max_vod_age_days)

        added = 0
        skipped_old = 0
        for vod in vods:
            if not self._is_within_age_limit(vod, cutoff):
                skipped_old += 1
                continue
            if self._record_discovered(vod):
                added += 1
        if skipped_old > 0:
            logger.info(
                "Skipped %d Twitch VOD(s) older than %d day(s)",
                skipped_old,
                self.settings.max_vod_age_days,
            )
        if added > 0:
            self.store.export_catalog()
            logger.info("Discovered %d new Twitch VOD(s)", added)
        return added

    def sync_privacy(self) -> int:
        """Reconcile private_pending YouTube uploads -> ready via videos.list."""
        pending_parts = self.store.list_private_pending_parts()
        if not pending_parts:
            if self.store.is_sync_requested():
                self.store.clear_sync_request()
            return 0

        if not self._youtube_ready():
            logger.warning(
                "Skipping privacy sync for %d pending part(s): YouTube token not found at %s",
                len(pending_parts),
                self.settings.token_path,
            )
            return 0

        yt_ids = [p["youtube_id"] for p in pending_parts if p.get("youtube_id")]
        statuses = self.youtube.fetch_privacy_statuses(yt_ids)

        promoted = 0
        for part in pending_parts:
            yt_id = part.get("youtube_id", "")
            actual_privacy = (statuses.get(yt_id) or "").lower()
            if actual_privacy in ("unlisted", "public"):
                updated = self.store.update_part_privacy_by_youtube_id(
                    yt_id, state="ready", privacy_status=actual_privacy
                )
                if updated:
                    promoted += 1
                    logger.info(
                        "Promoted YouTube video %s (VOD %s part %d) to ready (%s)",
                        yt_id,
                        part.get("vod_id"),
                        part.get("part_index"),
                        actual_privacy,
                    )

        if self.store.is_sync_requested():
            self.store.clear_sync_request()

        if promoted > 0:
            self.store.export_catalog()
        return promoted

    def process_vod(self, vod: dict[str, Any]) -> tuple[int, bool]:
        """Download, split, upload, and clean up a single VOD.

        Returns (parts_uploaded, hit_quota_limit).
        """
        vod_id = str(vod["vod_id"])
        if not self._youtube_ready():
            logger.warning(
                "YouTube OAuth token missing at %s; deferring processing for VOD %s",
                self.settings.token_path,
                vod_id,
            )
            return 0, False

        with self._vod_lock:
            return self._process_vod_locked(vod)

    def _report_progress(
        self,
        *,
        active: bool,
        stage: str = "idle",
        vod_id: Optional[str] = None,
        title: str = "",
        percent: Optional[float] = None,
        speed_bps: Optional[float] = None,
        bytes_done: Optional[int] = None,
        bytes_total: Optional[int] = None,
        detail: str = "",
    ) -> None:
        write_progress(
            self.settings.data_dir,
            active=active,
            stage=stage,
            vod_id=vod_id,
            title=title,
            percent=percent,
            speed_bps=speed_bps,
            bytes_done=bytes_done,
            bytes_total=bytes_total,
            detail=detail,
        )

    def _ensure_vod_chat(self, vod_id: str, vod_staging: Path) -> Optional[Path]:
        if str(vod_id).startswith("live_"):
            return None
        chat_path = self.settings.chats_dir / f"{vod_id}.json.gz"
        if chat_path.is_file() and chat_path.stat().st_size > 0:
            return chat_path
        download_chat = getattr(self.twitch, "download_chat", None)
        if not callable(download_chat):
            return None
        try:
            return download_chat(
                vod_id,
                vod_staging,
                chats_dir=self.settings.chats_dir,
            )
        except Exception as exc:
            logger.warning(
                "Chat download failed for VOD %s (continuing): %s", vod_id, exc
            )
            return None

    def _process_vod_locked(self, vod: dict[str, Any]) -> tuple[int, bool]:
        vod_id = str(vod["vod_id"])
        vod_staging = self.settings.staging_dir / vod_id
        parts = self.store.get_parts(vod_id, include_internal=True)

        # Ensure Twitch chat replay JSON is cached locally (non-blocking on failure)
        self._ensure_vod_chat(vod_id, vod_staging)

        # Phase 1 & 2: Download + Split (skipped if parts already exist in DB)
        if not parts:
            raw_path = vod_staging / "raw.mp4"
            thumbnail_file: Optional[str] = None
            if not raw_path.exists() or raw_path.stat().st_size == 0:
                if self.settings.record_only:
                    logger.info(
                        "RECORD_ONLY enabled and no live recording exists at %s; skipping VOD download for %s",
                        raw_path,
                        vod_id,
                    )
                    return 0, False
                self.store.set_vod_status(vod_id, "downloading")
                self._report_progress(
                    active=True,
                    stage="downloading_video",
                    vod_id=vod_id,
                    title=str(vod.get("title") or ""),
                    detail="Downloading video from Twitch",
                )
                dl_result = self.twitch.download_vod(
                    vod_id,
                    vod_staging,
                    thumbs_dir=self.settings.thumbs_dir,
                    twitch_url=vod.get("twitch_url") or None,
                )
                raw_path = dl_result.video_path
                if dl_result.thumbnail_path is not None:
                    thumbnail_file = dl_result.thumbnail_path.name
            else:
                # Live-recorded raw.mp4 already staged: fetch thumbnail without downloading video
                fetch_thumb = getattr(self.twitch, "_fetch_thumbnail", None)
                if (
                    callable(fetch_thumb)
                    and not vod.get("thumbnail_file")
                    and not vod_id.startswith("live_")
                ):
                    try:
                        thumb_url = (
                            vod.get("twitch_url")
                            or f"https://www.twitch.tv/videos/{vod_id}"
                        )
                        tpath = fetch_thumb(
                            vod_id, vod_staging, self.settings.thumbs_dir, thumb_url
                        )
                        if tpath is not None:
                            thumbnail_file = tpath.name
                    except Exception as exc:
                        logger.warning(
                            "Thumbnail fetch for live-recorded VOD %s failed: %s",
                            vod_id,
                            exc,
                        )

            # Detect opening 'STREAM STARTING' intro once (B2 keeps full video + Skip Intro button; YouTube cuts it out)
            intro_end_sec = float(vod.get("intro_end_sec") or 0.0)
            if not self._injected_youtube and intro_end_sec <= 0.0:
                try:
                    self._report_progress(
                        active=True,
                        stage="detecting_intro",
                        vod_id=vod_id,
                        title=str(vod.get("title") or ""),
                        detail="Scanning opening intro screen",
                    )
                    intro_end_sec = detect_opening_intro_end(
                        raw_path,
                        duration_sec=float(vod.get("duration_sec") or 0.0),
                        ffmpeg_bin=self.settings.ffmpeg_bin,
                        ffprobe_bin=self.settings.ffprobe_bin,
                    )
                    if intro_end_sec > 0.0:
                        self.store.set_vod_intro_end(vod_id, intro_end_sec)
                        self.store.export_catalog()
                except Exception as exc:
                    logger.warning(
                        "Intro screen detection failed for VOD %s (continuing without intro trim): %s",
                        vod_id,
                        exc,
                    )
                    intro_end_sec = 0.0

            if self.r2_uploader is not None and not self.settings.b2_uploads_paused and not vod.get("hls_url"):
                try:
                    self._report_progress(
                        active=True,
                        stage="uploading_r2",
                        vod_id=vod_id,
                        title=str(vod.get("title") or ""),
                        percent=0.0,
                        detail="Uploading unmuted HLS to CDN",
                    )
                    hls_url = self.r2_uploader.publish_vod_hls(
                        vod_id,
                        raw_path,
                        vod_staging,
                        progress_callback=lambda info: self._report_progress(
                            active=True,
                            stage="uploading_r2",
                            vod_id=vod_id,
                            title=str(vod.get("title") or ""),
                            percent=info.get("percent"),
                            speed_bps=info.get("speed_bps"),
                            bytes_done=info.get("bytes_done"),
                            bytes_total=info.get("bytes_total"),
                            detail="Uploading unmuted HLS to CDN",
                        ),
                    )
                    self.store.set_vod_hls_url(vod_id, hls_url)
                    self.store.export_catalog()
                except Exception as exc:
                    logger.warning(
                        "R2 HLS upload failed for VOD %s (continuing to YouTube): %s",
                        vod_id,
                        exc,
                    )

            # Generate fast keyframe timeline hover preview sprite sheets
            if (
                not self._injected_youtube
                and not (self.settings.thumbs_dir / f"sprite_{vod_id}.json").is_file()
            ):
                try:
                    self._report_progress(
                        active=True,
                        stage="generating_sprites",
                        vod_id=vod_id,
                        title=str(vod.get("title") or ""),
                        detail="Building timeline preview thumbnails",
                    )
                    generate_vod_sprites(
                        raw_path,
                        self.settings.thumbs_dir,
                        vod_id,
                        ffmpeg_bin=self.settings.ffmpeg_bin,
                    )
                except Exception as exc:
                    logger.warning(
                        "Timeline sprite generation failed for VOD %s (continuing): %s",
                        vod_id,
                        exc,
                    )

            # Extract unique peak-chat thumbnail for the site card from raw.mp4
            try:
                chat_gz = self.settings.chats_dir / f"{vod_id}.json.gz"
                peak_ts = find_peak_chat_timestamp(
                    chat_gz, start_sec=max(900.0, intro_end_sec + 30.0)
                )
                dest_thumb = self.settings.thumbs_dir / f"{vod_id}.jpg"
                extract_thumbnail_frame(
                    raw_path,
                    dest_thumb,
                    target_sec=peak_ts,
                    duration_sec=float(vod.get("duration_sec") or 0.0),
                    ffmpeg_bin=self.settings.ffmpeg_bin,
                )
                thumbnail_file = dest_thumb.name
                logger.info(
                    "Extracted unique peak-chat card thumbnail for VOD %s (at %ss)",
                    vod_id,
                    peak_ts,
                )
            except Exception as exc:
                logger.warning(
                    "Peak-chat card thumbnail extraction failed for VOD %s (keeping fallback): %s",
                    vod_id,
                    exc,
                )

            # Record the source file size for the website card (raw.mp4 is
            # deleted after splitting; its size matches the downloadable
            # MP4 remux closely enough for display).
            try:
                raw_size = raw_path.stat().st_size
                if raw_size > 0:
                    self.store.set_kv_state(f"vod_file_size:{vod_id}", str(raw_size))
            except Exception as exc:
                logger.warning(
                    "Failed to record file size for VOD %s (continuing): %s",
                    vod_id,
                    exc,
                )

            self.store.set_vod_status(
                vod_id, "splitting", thumbnail_file=thumbnail_file
            )
            self._report_progress(
                active=True,
                stage="splitting",
                vod_id=vod_id,
                title=str(vod.get("title") or ""),
                detail="Splitting into 3-hour parts",
            )
            split_result = self.splitter.split_video(
                raw_path,
                vod_staging,
                max_part_seconds=self.settings.max_part_seconds,
                grace_seconds=self.settings.grace_seconds,
                trim_start_sec=intro_end_sec,
            )

            # Verify every split output exists before committing & deleting raw.mp4
            for spec in split_result.parts:
                if not spec.local_path.exists() or spec.local_path.stat().st_size == 0:
                    raise RuntimeError(
                        f"Split part verification failed for {spec.local_path}"
                    )

            part_records = [
                {
                    "part_index": spec.part_index,
                    "part_count": spec.part_count,
                    "start_sec": spec.start_sec,
                    "end_sec": spec.end_sec,
                    "duration_sec": spec.duration_sec,
                    "local_path": str(spec.local_path),
                    "state": "pending",
                }
                for spec in split_result.parts
            ]
            parts = self.store.replace_vod_parts(vod_id, part_records)

            # Delete raw.mp4 immediately after verified split parts are persisted (R7)
            _unlink_if_exists(raw_path)
            _unlink_if_exists(vod_staging / "raw.info.json")
            for thumb in vod_staging.glob("raw*.jp*g"):
                _unlink_if_exists(thumb)

            self.store.set_vod_status(vod_id, "uploading")
            self.store.export_catalog()

        # Phase 3: Fetch Twitch copyright muteInfo (after B2 upload gave Twitch time to scan) & upload parts
        vod_chapters: list[dict[str, Any]] = list(vod.get("chapters") or [])
        if not vod_chapters and not self._injected_youtube and str(vod_id).isdigit():
            try:
                refreshed_meta = self.twitch.fetch_vod_metadata(
                    vod_id, channel=vod.get("channel") or self.settings.twitch_channel
                )
                if refreshed_meta and refreshed_meta.chapters:
                    vod_chapters = [dict(c) for c in refreshed_meta.chapters]
                    self.store.set_vod_chapters(vod_id, vod_chapters)
                    self.store.export_catalog()
            except Exception as exc:
                logger.warning("Chapter metadata refresh failed for VOD %s: %s", vod_id, exc)

        vod_muted_ranges: list[tuple[float, float]] = []
        if not self._injected_youtube and self.settings.enable_copyright_premute:
            try:
                raw_mutes = fetch_twitch_muted_segments(vod_id)
                c_off = float(vod.get("chat_offset_sec") or 0.0)
                vod_muted_ranges = [
                    (max(0.0, ms - c_off), max(0.0, me - c_off))
                    for ms, me in raw_mutes
                    if me - max(0.0, ms - c_off) >= 0.5
                ]
            except Exception as exc:
                logger.warning(
                    "Twitch muteInfo lookup failed for VOD %s: %s", vod_id, exc
                )

        uploaded_count = 0
        hit_quota = False
        now_utc = self._now()

        # Re-read the VOD so a freshly detected intro_end_sec (set in
        # Phase 1 above, after the in-memory `vod` dict was loaded) is
        # available for the YouTube Part 1 description timestamps.
        _fresh_vod = self.store.get_vod(vod_id) or vod
        vod_intro_end_sec = float(_fresh_vod.get("intro_end_sec") or 0.0)

        for idx, part in enumerate(parts):
            intr = self.store.get_pipeline_interrupt(vod_id)
            if intr is not None:
                self.store.clear_pipeline_interrupt()
                logger.info(
                    "Admin interrupted processing for VOD %s (mode=%s)",
                    vod_id,
                    intr.get("mode"),
                )
                if intr.get("mode") == "discard":
                    shutil.rmtree(vod_staging, ignore_errors=True)
                    self.store.delete_vod(vod_id)
                    self.store.export_catalog()
                self._report_progress(active=False, stage="idle")
                return uploaded_count, False
            state = part["state"]
            part_index = int(part["part_index"])
            part_count = int(part["part_count"])

            if state in ("ready", "private_pending"):
                continue
            if state == "failed":
                logger.warning(
                    "Skipping previously failed part %d/%d of VOD %s",
                    part_index,
                    part_count,
                    vod_id,
                )
                continue
            if state == "quota_deferred":
                retry_dt = _parse_iso_utc(part.get("retry_after", ""))
                if retry_dt is not None and now_utc < retry_dt:
                    logger.info(
                        "Part %d/%d of VOD %s deferred until %s",
                        part_index,
                        part_count,
                        vod_id,
                        part.get("retry_after"),
                    )
                    hit_quota = True
                    break

            local_path = Path(part.get("local_path") or "")
            if not local_path.is_file() or local_path.stat().st_size == 0:
                msg = f"Local part file missing for VOD {vod_id} part {part_index}: {local_path}"
                logger.error(msg)
                self.store.update_part_state(vod_id, part_index, "failed")
                self.store.set_vod_status(vod_id, "failed", error_message=msg)
                self.store.export_catalog()
                break

            p_start_sec = float(part.get("start_sec", 0.0))
            p_end_sec = float(part.get("end_sec", 0.0))
            p_dur_sec = float(
                part.get("duration_sec") or max(0.0, p_end_sec - p_start_sec)
            )
            part_muted_ranges = clip_segments_to_part(
                vod_muted_ranges,
                p_start_sec,
                p_end_sec if p_end_sec > p_start_sec else (p_start_sec + p_dur_sec),
            )

            # Pre-extract per-part thumbnail BEFORE burning copyright mute banner onto local_path
            part_thumb_path = vod_staging / f"thumb_part_{part_index}.jpg"
            if (
                not self._injected_youtube
                and local_path.is_file()
                and not part_thumb_path.is_file()
            ):
                try:
                    chat_gz = self.settings.chats_dir / f"{vod_id}.json.gz"
                    peak_abs = find_peak_chat_timestamp(
                        chat_gz,
                        start_sec=p_start_sec,
                        end_sec=p_end_sec if p_end_sec > p_start_sec else None,
                    )
                    local_seek = (
                        max(0.0, peak_abs - p_start_sec)
                        if peak_abs is not None
                        else None
                    )
                    extract_thumbnail_frame(
                        local_path,
                        part_thumb_path,
                        target_sec=local_seek,
                        duration_sec=p_dur_sec,
                        ffmpeg_bin=self.settings.ffmpeg_bin,
                    )
                except Exception as exc:
                    logger.warning(
                        "Pre-mute thumbnail extraction failed for VOD %s part %d: %s",
                        vod_id,
                        part_index,
                        exc,
                    )

            # Mute copyrighted music segments on the YouTube copy only (when enabled)
            mute_marker = vod_staging / f".muted_part_{part_index}.done"
            if (
                not self._injected_youtube
                and self.settings.enable_copyright_premute
                and part_muted_ranges
                and not mute_marker.exists()
            ):
                try:
                    self._report_progress(
                        active=True,
                        stage="muting_copyright",
                        vod_id=vod_id,
                        title=str(vod.get("title") or ""),
                        percent=0.0,
                        detail=f"Muting {len(part_muted_ranges)} copyrighted song segment(s) on Part {part_index}",
                    )
                    apply_muted_overlays_to_part(
                        local_path,
                        part_muted_ranges,
                        vod_staging,
                        site_domain=self.settings.site_domain,
                        ffmpeg_bin=self.settings.ffmpeg_bin,
                        ffprobe_bin=self.settings.ffprobe_bin,
                        progress_callback=lambda info: self._report_progress(
                            active=True,
                            stage="muting_copyright",
                            vod_id=vod_id,
                            title=str(vod.get("title") or ""),
                            percent=info.get("percent"),
                            detail=str(
                                info.get("detail") or "Muting copyrighted music"
                            ),
                        ),
                    )
                    mute_marker.write_text("ok", encoding="utf-8")
                except Exception as exc:
                    logger.warning(
                        "Copyright mute overlay failed for VOD %s part %d (uploading unmuted fallback): %s",
                        vod_id,
                        part_index,
                        exc,
                    )
                    part_muted_ranges = []

            self.store.update_part_state(vod_id, part_index, "uploading")
            channel = vod.get("channel") or self.settings.twitch_channel
            uploaded_at = vod.get("uploaded_at", "")
            display_channel = (
                self.settings.twitch_channel
                if channel.lower() == self.settings.twitch_channel.lower()
                else (channel or self.settings.twitch_channel)
            )
            yt_title = format_youtube_title(
                channel=display_channel,
                uploaded_at=uploaded_at,
                part_index=part_index,
                part_count=part_count,
                stream_title=str(vod.get("title") or ""),
                vod_id=vod_id,
            )
            part_chapters = clip_chapters_to_part(
                vod_chapters,
                p_start_sec,
                p_end_sec if p_end_sec > p_start_sec else (p_start_sec + p_dur_sec),
                chat_offset_sec=float(vod.get("chat_offset_sec") or 0.0),
            )
            existing_uploaded_parts = [
                p
                for p in self.store.get_parts(vod_id, include_internal=True)
                if p.get("youtube_id")
            ]
            description = build_youtube_description(
                channel=display_channel,
                uploaded_at=uploaded_at,
                part_index=part_index,
                part_count=part_count,
                start_sec=p_start_sec,
                end_sec=p_end_sec,
                muted_ranges=part_muted_ranges or None,
                site_domain=self.settings.site_domain,
                stream_title=str(vod.get("title") or ""),
                intro_end_sec=vod_intro_end_sec,
                chapters=part_chapters or None,
                other_parts=existing_uploaded_parts or None,
            )

            try:
                self._report_progress(
                    active=True,
                    stage="uploading",
                    vod_id=vod_id,
                    title=str(vod.get("title") or ""),
                    percent=0.0,
                    detail=f"Uploading Part {part_index}/{part_count}"
                    if part_count > 1
                    else "Uploading to YouTube",
                )

                def _on_upload_progress(info: dict[str, Any]) -> None:
                    self._report_progress(
                        active=True,
                        stage="uploading",
                        vod_id=vod_id,
                        title=str(vod.get("title") or ""),
                        percent=info.get("percent"),
                        speed_bps=info.get("speed_bps"),
                        bytes_done=info.get("bytes_done"),
                        bytes_total=info.get("bytes_total"),
                        detail=f"Uploading Part {part_index}/{part_count}"
                        if part_count > 1
                        else "Uploading to YouTube",
                    )

                upload_kwargs: dict[str, Any] = {
                    "title": yt_title,
                    "description": description,
                    "privacy_status": self.settings.target_privacy,
                    "part_index": part_index,
                    "part_count": part_count,
                }
                if not self._injected_youtube:
                    upload_kwargs["progress_callback"] = _on_upload_progress
                upload_res = self.youtube.upload_video(local_path, **upload_kwargs)
            except QuotaExceededError as exc:
                logger.warning(
                    "Quota exceeded uploading VOD %s part %d/%d; deferring remaining parts until %s",
                    vod_id,
                    part_index,
                    part_count,
                    exc.retry_after,
                )
                for rem_part in parts[idx:]:
                    if rem_part["state"] not in ("ready", "private_pending", "failed"):
                        self.store.update_part_state(
                            vod_id,
                            int(rem_part["part_index"]),
                            "quota_deferred",
                            retry_after=exc.retry_after,
                        )
                self.store.set_vod_status(vod_id, "uploading")
                self.store.export_catalog()
                hit_quota = True
                break
            except UploadRejectedError as exc:
                logger.error(
                    "YouTube permanently rejected VOD %s part %d/%d: %s",
                    vod_id,
                    part_index,
                    part_count,
                    exc,
                )
                self.store.update_part_state(vod_id, part_index, "failed")
                self.store.set_vod_status(vod_id, "failed", error_message=str(exc))
                self.store.export_catalog()
                break

            # Upload pre-extracted clean thumbnail to YouTube BEFORE deleting local_path
            if (
                not self._injected_youtube
                and upload_res.youtube_id
                and (part_thumb_path.is_file() or local_path.is_file())
            ):
                try:
                    if not part_thumb_path.is_file():
                        extract_thumbnail_frame(
                            local_path,
                            part_thumb_path,
                            target_sec=None,
                            duration_sec=p_dur_sec,
                            ffmpeg_bin=self.settings.ffmpeg_bin,
                        )
                    self.youtube.set_video_thumbnail(
                        upload_res.youtube_id, part_thumb_path
                    )
                except Exception as exc:
                    logger.warning(
                        "Failed to set custom YouTube thumbnail for %s (continuing): %s",
                        upload_res.youtube_id,
                        exc,
                    )
                finally:
                    _unlink_if_exists(part_thumb_path)

            # Persist YouTube ID BEFORE deleting local part file (R7)
            self.store.update_part_upload(
                vod_id,
                part_index,
                youtube_id=upload_res.youtube_id,
                youtube_url=upload_res.youtube_url,
                privacy_status=upload_res.privacy_status,
                state=upload_res.part_state,
                clear_local_path=True,
            )

            if not self._injected_youtube and upload_res.youtube_id:
                try:
                    playlist_id = self.youtube.add_video_to_monthly_playlist(
                        upload_res.youtube_id,
                        uploaded_at,
                        privacy_status="public",
                    )
                    month_key = extract_vod_date(uploaded_at)[:7]
                    if playlist_id and month_key:
                        self.store.set_kv_state(
                            f"youtube_playlist:{month_key}",
                            json.dumps(
                                {
                                    "month": month_key,
                                    # Site-facing short name ("December 2026");
                                    # the YouTube playlist itself carries the long title.
                                    "title": datetime.strptime(
                                        month_key, "%Y-%m"
                                    ).strftime("%B %Y"),
                                    "playlist_id": str(playlist_id),
                                    "url": f"https://www.youtube.com/playlist?list={playlist_id}",
                                    "privacy_status": "public",
                                }
                            ),
                        )
                except Exception as exc:
                    logger.warning(
                        "Failed to add %s to monthly YouTube playlist (continuing): %s",
                        upload_res.youtube_id,
                        exc,
                    )
            _unlink_if_exists(local_path)
            self.store.export_catalog()
            uploaded_count += 1
            logger.info(
                "Uploaded VOD %s part %d/%d -> %s (%s -> %s)",
                vod_id,
                part_index,
                part_count,
                upload_res.youtube_id,
                upload_res.privacy_status,
                upload_res.part_state,
            )

            # Wait for Part N to finish YouTube initial processing before uploading Part N+1
            # so YouTube always publishes Part 1 -> Part 2 -> Part 3 in exact order.
            if (
                not self._injected_youtube
                and part_count > 1
                and part_index < part_count
                and upload_res.youtube_id
                and str(upload_res.privacy_status or "").lower() == "public"
            ):
                wait_fn = getattr(self.youtube, "wait_until_processed", None)
                if callable(wait_fn):
                    self._report_progress(
                        active=True,
                        stage="uploading",
                        vod_id=vod_id,
                        title=str(vod.get("title") or ""),
                        detail=f"Waiting for Part {part_index}/{part_count} to publish on YouTube before uploading Part {part_index + 1}",
                    )
                    wait_fn(
                        upload_res.youtube_id,
                        timeout_sec=900.0,
                        poll_interval_sec=20.0,
                        stop_check=self._stop_event.is_set,
                    )

        # Phase 4: Finalize VOD, cross-link multi-part YouTube descriptions, and clean staging dir
        refreshed_parts = self.store.get_parts(vod_id, include_internal=True)
        if refreshed_parts and all(
            p["state"] in ("ready", "private_pending") for p in refreshed_parts
        ):
            if len(refreshed_parts) > 1 and uploaded_count > 0:
                display_channel = (
                    self.settings.twitch_channel
                    if channel.lower() == self.settings.twitch_channel.lower()
                    else (channel or self.settings.twitch_channel)
                )
                part_total = len(refreshed_parts)
                # Update earlier parts so Part 1 links to Parts 2 & 3, Part 2 links to Parts 1 & 3, etc.
                # (The final part already received links to all earlier parts on initial upload.)
                for rp in refreshed_parts[:-1]:
                    rp_yt_id = str(rp.get("youtube_id") or "").strip()
                    if not rp_yt_id:
                        continue
                    rp_idx = int(rp["part_index"])
                    rp_start = float(rp.get("start_sec") or 0.0)
                    rp_end = float(rp.get("end_sec") or 0.0)
                    rp_dur = float(rp.get("duration_sec") or 0.0)
                    rp_chapters = clip_chapters_to_part(
                        vod_chapters,
                        rp_start,
                        rp_end if rp_end > rp_start else (rp_start + rp_dur),
                        chat_offset_sec=float(vod.get("chat_offset_sec") or 0.0),
                    )
                    full_desc = build_youtube_description(
                        channel=display_channel,
                        uploaded_at=uploaded_at,
                        part_index=rp_idx,
                        part_count=part_total,
                        start_sec=rp_start,
                        end_sec=rp_end,
                        site_domain=self.settings.site_domain,
                        stream_title=str(vod.get("title") or ""),
                        intro_end_sec=vod_intro_end_sec,
                        chapters=rp_chapters or None,
                        other_parts=refreshed_parts,
                    )
                    try:
                        self.youtube.update_video_description(rp_yt_id, full_desc)
                    except Exception as exc:
                        logger.warning(
                            "Failed to cross-link description for VOD %s part %d (%s): %s",
                            vod_id,
                            rp_idx,
                            rp_yt_id,
                            exc,
                        )
            self.store.set_vod_status(vod_id, "uploaded")
            shutil.rmtree(vod_staging, ignore_errors=True)
            self.store.export_catalog()
            logger.info("Completed archival for VOD %s; cleaned staging dir", vod_id)

        self._report_progress(active=False, stage="idle")
        return uploaded_count, hit_quota

    def run_cycle(
        self,
        *,
        seed_vod_id: Optional[str] = None,
        sync_privacy_only: bool = False,
    ) -> dict[str, Any]:
        """Execute a single pipeline run cycle and record telemetry."""
        self.settings.ensure_dirs()
        run_id = self.store.start_pipeline_run()
        vods_discovered = 0
        parts_uploaded = 0
        parts_promoted = 0
        errors: list[str] = []

        try:
            try:
                parts_promoted = self.sync_privacy()
            except (QuotaExceededError, YouTubeAuthError) as exc:
                logger.warning("Privacy sync deferred: %s", exc)
                errors.append(str(exc))
            except Exception as exc:
                logger.exception("Privacy sync failed")
                errors.append(str(exc))

            if not sync_privacy_only:
                effective_seed = seed_vod_id or self.settings.seed_vod_id
                if effective_seed:
                    try:
                        if self.seed_vod(effective_seed):
                            vods_discovered += 1
                    except Exception as exc:
                        logger.exception("Seed VOD %s failed", effective_seed)
                        errors.append(str(exc))

                if not self.settings.record_only:
                    try:
                        vods_discovered += self.discover_new_vods()
                    except Exception as exc:
                        logger.exception("Twitch archive discovery failed")
                        errors.append(str(exc))

                for vod in self.store.list_pending_vods():
                    if self._stop_event.is_set():
                        break
                    try:
                        uploaded, hit_quota = self.process_vod(vod)
                        parts_uploaded += uploaded
                        if hit_quota:
                            break
                    except YouTubeAuthError as exc:
                        logger.error("YouTube auth error: %s", exc)
                        errors.append(str(exc))
                        break
                    except Exception as exc:
                        logger.exception("Failed processing VOD %s", vod["vod_id"])
                        self.store.set_vod_status(
                            vod["vod_id"], "failed", error_message=str(exc)
                        )
                        self.store.export_catalog()
                        errors.append(f"{vod['vod_id']}: {exc}")

            try:
                self.check_youtube_global_blocks()
            except (QuotaExceededError, YouTubeAuthError) as exc:
                logger.warning("Global block check deferred: %s", exc)
            except Exception:
                logger.exception("Global block check failed")

            status = "ok" if not errors else "partial"
            summary = (
                f"discovered={vods_discovered} uploaded={parts_uploaded} "
                f"promoted={parts_promoted}"
            )
            if errors:
                summary = f"{summary}; errors={'; '.join(errors)[:300]}"
            self.store.finish_pipeline_run(
                run_id,
                status=status,
                vods_discovered=vods_discovered,
                parts_uploaded=parts_uploaded,
                parts_promoted=parts_promoted,
                summary=summary,
            )
            if not sync_privacy_only:
                self._report_progress(active=False, stage="idle")
            return {
                "run_id": run_id,
                "status": status,
                "vods_discovered": vods_discovered,
                "parts_uploaded": parts_uploaded,
                "parts_promoted": parts_promoted,
                "summary": summary,
            }
        except Exception as exc:
            self.store.finish_pipeline_run(
                run_id,
                status="error",
                vods_discovered=vods_discovered,
                parts_uploaded=parts_uploaded,
                parts_promoted=parts_promoted,
                summary=str(exc)[:300],
            )
            raise

    def _match_live_archive(
        self,
        live: Any,
        *,
        max_attempts: int = 4,
        retry_delay_sec: float = 30.0,
    ) -> Optional[DiscoveredVod]:
        """Find the newly published Twitch archive matching a finished live stream.

        Never matches a VOD ID that already exists in the catalog or whose start
        time is far from the recorded broadcast's start time. Retries a few times
        while Twitch finalizes the archive entry.
        """
        live_dt = _parse_iso_utc(getattr(live, "started_at", "") or "")
        stream_id = str(getattr(live, "stream_id", "") or "").strip()

        for attempt in range(1, max(1, int(max_attempts)) + 1):
            try:
                archives = self.twitch.discover_archives(self.settings.twitch_channel)
            except Exception as exc:
                logger.warning(
                    "Archive lookup after live recording failed (attempt %d/%d): %s",
                    attempt,
                    max_attempts,
                    exc,
                )
                archives = []

            for cand in archives[:5]:
                if self.store.vod_exists(cand.vod_id):
                    continue
                thumb_url = str(getattr(cand, "thumbnail_url", "") or "")
                if stream_id and f"_{stream_id}_" in thumb_url:
                    return cand
                cand_dt = _parse_iso_utc(getattr(cand, "uploaded_at", "") or "")
                if live_dt is not None and cand_dt is not None:
                    if abs((cand_dt - live_dt).total_seconds()) <= 7200:
                        return cand
                elif live_dt is None and cand_dt is None:
                    return cand

            if attempt < max_attempts:
                logger.info(
                    "Waiting for Twitch to finalize VOD archive for stream %s (attempt %d/%d)",
                    stream_id or "unknown",
                    attempt,
                    max_attempts,
                )
                if self._stop_event.wait(timeout=retry_delay_sec):
                    break

        return None

    def _try_record_live_stream(self) -> bool:
        """If configured channel is live, record unmuted stream and stage raw.mp4 for archival."""
        live = check_channel_live(self.settings.twitch_channel)
        if live is None:
            return False
        if self.store.is_live_stream_ignored(live.stream_id):
            logger.debug(
                "Skipping live stream %s (ignored via admin interrupt)", live.stream_id
            )
            return False

        logger.info(
            "Detected LIVE broadcast for %s (stream %s); recording unmuted",
            live.channel,
            live.stream_id,
        )
        live_dir = self.settings.staging_dir / f"live_{live.stream_id}"
        try:
            self._report_progress(
                active=True,
                stage="recording_live",
                vod_id=live.stream_id,
                title=live.title,
                detail="Processing",
            )
            mp4_path = self.live_recorder.record_to_mp4(
                self.settings.twitch_channel,
                live_dir,
                progress_callback=lambda info: self._report_progress(
                    active=True,
                    stage="recording_live",
                    vod_id=live.stream_id,
                    title=live.title,
                    bytes_done=info.get("bytes_done"),
                    speed_bps=info.get("speed_bps"),
                    detail="Processing",
                ),
                stop_check=lambda: (
                    self._stop_event.is_set()
                    or (self.store.get_pipeline_interrupt(live.stream_id) is not None)
                ),
            )
        except Exception as exc:
            intr = self.store.get_pipeline_interrupt(live.stream_id)
            if intr is not None:
                self.store.clear_pipeline_interrupt()
                if intr.get("mode") == "discard":
                    shutil.rmtree(live_dir, ignore_errors=True)
            logger.warning(
                "Live stream recording stopped/failed for %s: %s", live.channel, exc
            )
            self._report_progress(active=False, stage="idle")
            return False

        intr = self.store.get_pipeline_interrupt(live.stream_id)
        if intr is not None:
            self.store.clear_pipeline_interrupt()
            if intr.get("mode") == "discard":
                logger.info(
                    "Admin aborted & discarded live recording %s", live.stream_id
                )
                shutil.rmtree(live_dir, ignore_errors=True)
                self._report_progress(active=False, stage="idle")
                return False
            logger.info(
                "Admin stopped live recording %s early (mode=finish); archiving partial stream",
                live.stream_id,
            )

        # Give Twitch ~25s to finalize the public archive VOD metadata so we attach to its real VOD ID
        if not self._stop_event.wait(timeout=25):
            pass

        matched_vod_id: Optional[str] = None
        twitch_archive_dur: float = 0.0
        matched_archive = self._match_live_archive(live)
        if matched_archive is not None:
            self._record_discovered(matched_archive)
            matched_vod_id = matched_archive.vod_id
            twitch_archive_dur = float(matched_archive.duration_sec or 0.0)

        if matched_vod_id is None:
            matched_vod_id = f"live_{live.stream_id}"
            fallback_dur = 0.0
            try:
                fallback_dur = probe_duration(
                    mp4_path, ffprobe_bin=self.settings.ffprobe_bin
                )
            except Exception:
                fallback_dur = 0.0
            logger.warning(
                "No matching new Twitch archive found for stream %s; falling back to %s",
                live.stream_id,
                matched_vod_id,
            )
            if not self.store.vod_exists(matched_vod_id):
                self.store.upsert_vod(
                    matched_vod_id,
                    channel=live.channel,
                    title=live.title or f"{live.channel} Live Recording",
                    game=live.game,
                    uploaded_at=live.started_at,
                    duration_sec=fallback_dur,
                    view_count=0,
                    twitch_url=f"https://www.twitch.tv/{live.channel.lower()}",
                    status="discovered",
                )

        target_dir = self.settings.staging_dir / matched_vod_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target_mp4 = target_dir / "raw.mp4"
        shutil.move(str(mp4_path), str(target_mp4))
        shutil.rmtree(live_dir, ignore_errors=True)
        if intr is None and twitch_archive_dur > 0.0:
            try:
                rec_dur = probe_duration(
                    target_mp4, ffprobe_bin=self.settings.ffprobe_bin
                )
                diff = twitch_archive_dur - rec_dur
                if 0.0 < diff <= 600.0:
                    # Subtract ~2.5s OBS on-screen chat render latency so side chat matches on-screen chat
                    computed_offset = round(max(0.0, diff - 2.5), 1)
                    self.store.set_vod_chat_offset(matched_vod_id, computed_offset)
                    logger.info(
                        "Auto-calibrated chat_offset_sec=%.1fs for live-recorded VOD %s (twitch=%.1fs, rec=%.1fs)",
                        computed_offset,
                        matched_vod_id,
                        twitch_archive_dur,
                        rec_dur,
                    )
            except Exception as exc:
                logger.warning(
                    "Failed to compute chat_offset_sec for VOD %s: %s",
                    matched_vod_id,
                    exc,
                )
        self.store.export_catalog()
        logger.info(
            "Staged unmuted live recording at %s; triggering archival cycle", target_mp4
        )
        return True

    def check_youtube_global_blocks(self, *, max_age_hours: float = 48.0) -> int:
        """Check recently uploaded YouTube parts for global copyright blocks and alert Discord once."""
        webhook_url = (self.settings.discord_webhook_url or "").strip()
        if not webhook_url:
            return 0
        if not self._youtube_ready():
            return 0

        raw_alerted = self.store.get_kv_state(_YT_GLOBAL_BLOCK_ALERTED_KV_KEY)
        alerted_list: list[str] = []
        if raw_alerted:
            try:
                parsed = json.loads(raw_alerted)
                if isinstance(parsed, list):
                    alerted_list = [str(x) for x in parsed if str(x).strip()]
            except (TypeError, ValueError):
                alerted_list = []
        alerted_set = set(alerted_list)

        cutoff = datetime.now(timezone.utc) - timedelta(hours=max(1.0, float(max_age_hours)))
        candidates: list[dict[str, Any]] = []
        for vod in self.store.list_vods(include_hidden=True)[:25]:
            vod_dt = _parse_iso_utc(str(vod.get("uploaded_at") or vod.get("created_at") or ""))
            if vod_dt is not None and vod_dt < cutoff:
                continue
            parts = vod.get("parts") or []
            for p in parts:
                yt_id = str(p.get("youtube_id") or "").strip()
                if not yt_id or yt_id in alerted_set:
                    continue
                candidates.append(
                    {
                        "vod_id": str(vod.get("vod_id") or ""),
                        "vod_title": str(vod.get("title") or ""),
                        "part_index": int(p.get("part_index") or 1),
                        "part_count": int(p.get("part_count") or len(parts) or 1),
                        "youtube_id": yt_id,
                    }
                )

        if not candidates:
            return 0

        statuses = self.youtube.fetch_global_block_statuses(
            [c["youtube_id"] for c in candidates],
            global_threshold=self.settings.youtube_global_block_threshold,
        )

        sent = 0
        changed = False
        for c in candidates:
            yt_id = c["youtube_id"]
            info = statuses.get(yt_id)
            if not info or not info.get("is_global_block"):
                continue
            try:
                ok = send_discord_global_block_alert(
                    webhook_url,
                    vod_id=c["vod_id"],
                    vod_title=c["vod_title"],
                    part_index=c["part_index"],
                    part_count=c["part_count"],
                    youtube_id=yt_id,
                    blocked_count=int(info.get("blocked_count") or 0),
                    rejection_reason=str(info.get("rejection_reason") or ""),
                    site_domain=self.settings.site_domain,
                )
            except Exception as exc:
                logger.warning(
                    "Failed to send Discord global-block alert for %s: %s", yt_id, exc
                )
                continue
            if ok:
                sent += 1
                alerted_list.append(yt_id)
                alerted_set.add(yt_id)
                changed = True
                logger.warning(
                    "Sent Discord alert for globally blocked YouTube part %s (VOD %s part %d/%d, blocked_count=%d)",
                    yt_id,
                    c["vod_id"],
                    c["part_index"],
                    c["part_count"],
                    int(info.get("blocked_count") or 0),
                )

        if changed:
            trimmed = alerted_list[-200:]
            self.store.set_kv_state(
                _YT_GLOBAL_BLOCK_ALERTED_KV_KEY,
                json.dumps(trimmed, ensure_ascii=False),
            )
        return sent

    def run_daemon(self, *, seed_vod_id: Optional[str] = None) -> None:
        """Run continuous polling loop with graceful SIGTERM/SIGINT handling."""

        def _handle_signal(signum: int, _frame: Any) -> None:
            logger.info("Received signal %d; shutting down gracefully...", signum)
            self._stop_event.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _handle_signal)
            except (ValueError, OSError):
                pass

        first_cycle = True
        while not self._stop_event.is_set():
            try:
                self.run_cycle(seed_vod_id=seed_vod_id if first_cycle else None)
            except Exception:
                logger.exception("Unhandled error in pipeline cycle")
            first_cycle = False

            remaining = max(1, int(self.settings.poll_interval_seconds))
            live_check_accum = 0
            block_check_accum = 0
            live_interval = max(15, int(self.settings.live_poll_interval_seconds))
            block_interval = 600
            while remaining > 0 and not self._stop_event.is_set():
                step = min(5, remaining)
                if self._stop_event.wait(timeout=step):
                    break
                remaining -= step
                live_check_accum += step
                block_check_accum += step
                if (
                    self.settings.enable_live_recording
                    and live_check_accum >= live_interval
                ):
                    live_check_accum = 0
                    if self._try_record_live_stream():
                        break
                if (
                    self.settings.discord_webhook_url
                    and block_check_accum >= block_interval
                ):
                    block_check_accum = 0
                    try:
                        self.check_youtube_global_blocks()
                    except (QuotaExceededError, YouTubeAuthError) as exc:
                        logger.warning("Global block check deferred: %s", exc)
                    except Exception:
                        logger.exception("Periodic global block check failed")
                if self.store.is_sync_requested():
                    logger.info(
                        "Admin sync-request detected; running immediate privacy sync"
                    )
                    try:
                        self.sync_privacy()
                    except Exception:
                        logger.exception("On-demand privacy sync failed")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="vods.trin.wtf automated Twitch-to-YouTube VOD pipeline worker."
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single discovery/upload/sync cycle and exit.",
    )
    parser.add_argument(
        "--seed-vod",
        default=None,
        help="Seed a specific Twitch VOD ID (e.g. 2953075682) before polling.",
    )
    parser.add_argument(
        "--sync-privacy-only",
        action="store_true",
        help="Only reconcile private_pending YouTube uploads -> ready and exit.",
    )
    parser.add_argument(
        "--download-chat",
        default=None,
        help="Download and compact Twitch chat for a specific VOD ID and exit.",
    )
    parser.add_argument(
        "--check-blocks-now",
        action="store_true",
        help="Check recent YouTube uploads for global copyright blocks and alert Discord.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    settings.ensure_dirs()
    store = CatalogStore.from_settings(settings)
    worker = PipelineWorker(settings=settings, store=store)

    if args.download_chat:
        clean_id = normalize_vod_id(args.download_chat)
        worker.twitch.download_chat(
            clean_id,
            settings.staging_dir / f"chat_{clean_id}",
            chats_dir=settings.chats_dir,
        )
        return 0

    if args.check_blocks_now:
        sent = worker.check_youtube_global_blocks()
        logger.info("Global block check complete (alerts_sent=%d)", sent)
        return 0

    if args.sync_privacy_only:
        worker.run_cycle(sync_privacy_only=True)
        return 0

    if args.once:
        worker.run_cycle(seed_vod_id=args.seed_vod)
        return 0

    worker.run_daemon(seed_vod_id=args.seed_vod)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
