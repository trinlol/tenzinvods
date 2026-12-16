"""Unauthenticated Twitch past-broadcast discovery and download via yt-dlp."""

from __future__ import annotations

import gzip
import json
import logging
import os
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

TWITCH_MATCH_FILTER = "live_status = was_live & !is_live"
DEFAULT_CONTAINER_YTDLP = "/opt/yt-dlp-venv/bin/yt-dlp"
DEFAULT_TWITCH_DOWNLOADER_BIN = "/usr/local/bin/TwitchDownloaderCLI"


class TwitchError(RuntimeError):
    """Base error for Twitch pipeline operations."""


class TwitchDiscoveryError(TwitchError):
    """Raised when yt-dlp fails to discover Twitch archive metadata."""


class TwitchDownloadError(TwitchError):
    """Raised when Twitch VOD video download fails."""


class TwitchChatDownloadError(TwitchError):
    """Raised when TwitchDownloaderCLI fails to download or compact chat."""


@dataclass(frozen=True)
class DiscoveredVod:
    """Normalized metadata for a completed Twitch past broadcast."""

    vod_id: str
    channel: str
    title: str
    game: str
    uploaded_at: str
    duration_sec: float
    view_count: int
    twitch_url: str
    live_status: str = "was_live"
    thumbnail_url: Optional[str] = None
    chapters: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class DownloadResult:
    """Local artifacts produced by downloading a Twitch VOD."""

    vod_id: str
    video_path: Path
    thumbnail_path: Optional[Path] = None
    info_json_path: Optional[Path] = None


def resolve_ytdlp_bin(explicit: Optional[str] = None) -> str:
    """Resolve the yt-dlp executable path."""
    if explicit:
        return explicit
    env_bin = os.environ.get("YTDLP_BIN")
    if env_bin:
        return env_bin
    if Path(DEFAULT_CONTAINER_YTDLP).exists():
        return DEFAULT_CONTAINER_YTDLP
    return "yt-dlp"


def resolve_twitch_downloader_bin(explicit: Optional[str] = None) -> str:
    """Resolve the TwitchDownloaderCLI executable path."""
    if explicit:
        return explicit
    env_bin = os.environ.get("TWITCH_DOWNLOADER_BIN")
    if env_bin:
        return env_bin
    if Path(DEFAULT_TWITCH_DOWNLOADER_BIN).exists():
        return DEFAULT_TWITCH_DOWNLOADER_BIN
    return "TwitchDownloaderCLI"


def compact_chat_data(raw_data: dict[str, Any], vod_id: str) -> dict[str, Any]:
    """Convert verbose TwitchDownloaderCLI chat JSON into a compact web-overlay format.

    Each comment is encoded as:
      [offset_sec, display_name, color, fragments]
    or, when the user has Twitch chat badges:
      [offset_sec, display_name, color, fragments, badges]
    where each fragment is either a plain string or [emote_id, emote_text],
    and each badge is a "setID/version" string (e.g. "moderator/1", "subscriber/12").
    """
    raw_comments = raw_data.get("comments")
    if not isinstance(raw_comments, list):
        raw_comments = []

    compact_comments: list[list[Any]] = []
    for item in raw_comments:
        if not isinstance(item, dict):
            continue
        try:
            offset_sec = round(float(item.get("content_offset_seconds") or 0.0), 2)
        except (TypeError, ValueError):
            offset_sec = 0.0

        commenter = item.get("commenter")
        if not isinstance(commenter, dict):
            commenter = {}
        display_name = str(
            commenter.get("display_name") or commenter.get("name") or "Anonymous"
        ).strip() or "Anonymous"

        msg = item.get("message")
        if not isinstance(msg, dict):
            msg = {}
        color = str(msg.get("user_color") or "").strip()

        badges_out: list[str] = []
        raw_badges = msg.get("user_badges")
        if isinstance(raw_badges, list) and raw_badges:
            seen_badges: set[str] = set()
            for badge in raw_badges:
                if not isinstance(badge, dict):
                    continue
                bid = str(badge.get("_id") or badge.get("id") or "").strip()
                if not bid:
                    continue
                bver = str(badge.get("version") if badge.get("version") is not None else "1").strip() or "1"
                bkey = f"{bid}/{bver}"
                if bkey not in seen_badges:
                    seen_badges.add(bkey)
                    badges_out.append(bkey)

        fragments_out: list[Any] = []
        raw_fragments = msg.get("fragments")
        if isinstance(raw_fragments, list) and raw_fragments:
            for frag in raw_fragments:
                if not isinstance(frag, dict):
                    continue
                frag_text = str(frag.get("text") or "")
                emoticon = frag.get("emoticon")
                emote_id = None
                if isinstance(emoticon, dict):
                    emote_id = emoticon.get("emoticon_id") or emoticon.get("_id")
                if emote_id:
                    fragments_out.append([str(emote_id), frag_text])
                elif frag_text:
                    fragments_out.append(frag_text)
        else:
            body = str(msg.get("body") or "")
            if body:
                fragments_out.append(body)

        if not fragments_out:
            continue

        row: list[Any] = [offset_sec, display_name, color, fragments_out]
        if badges_out:
            row.append(badges_out)
        compact_comments.append(row)

    compact_comments.sort(key=lambda row: row[0])
    return {
        "v": 1,
        "vod_id": normalize_vod_id(vod_id),
        "count": len(compact_comments),
        "comments": compact_comments,
    }


def normalize_vod_id(raw_id: Any) -> str:
    """Normalize a Twitch VOD identifier (strip optional leading 'v')."""
    text = str(raw_id or "").strip()
    if text.startswith("v") and text[1:].isdigit():
        return text[1:]
    return text


def _format_uploaded_at(raw: dict[str, Any]) -> str:
    """Extract an ISO-8601 UTC timestamp from yt-dlp metadata."""
    for key in ("timestamp", "release_timestamp"):
        val = raw.get(key)
        if isinstance(val, (int, float)) and val > 0:
            dt = datetime.fromtimestamp(float(val), tz=timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    upload_date = raw.get("upload_date")
    if isinstance(upload_date, str) and len(upload_date) == 8 and upload_date.isdigit():
        return f"{upload_date[0:4]}-{upload_date[4:6]}-{upload_date[6:8]}T00:00:00Z"

    return ""


def _extract_game(raw: dict[str, Any]) -> str:
    """Determine the primary streamed category from Twitch chapters or metadata.

    Twitch archives via yt-dlp expose category segments in `chapters` with
    `title`, `start_time`, and `end_time`. If a non-'Just Chatting' game was
    played for a meaningful share of the broadcast (>= 25% of total runtime or
    >= 45 minutes), select the longest-played game; otherwise if the broadcast
    was mainly 'Just Chatting', return 'Just Chatting'.
    """
    chapters = raw.get("chapters")
    if isinstance(chapters, list) and chapters:
        totals: dict[str, float] = {}
        first_seen_title = ""
        for ch in chapters:
            if not isinstance(ch, dict):
                continue
            title = str(ch.get("title") or "").strip()
            if not title:
                continue
            if not first_seen_title:
                first_seen_title = title
            try:
                start = float(ch.get("start_time") or 0.0)
                end = float(ch.get("end_time") or start)
                dur = max(0.0, end - start)
            except (TypeError, ValueError):
                dur = 0.0
            totals[title] = totals.get(title, 0.0) + dur

        if totals:
            total_dur = sum(totals.values())
            games = {
                cat: dur
                for cat, dur in totals.items()
                if cat.lower() != "just chatting"
            }
            if not games:
                return next(iter(totals.keys()))

            top_game, top_game_dur = max(games.items(), key=lambda kv: kv[1])
            game_total_dur = sum(games.values())

            if total_dur <= 0:
                return top_game

            # If they played game(s) for >= 25% of the stream or >= 45 minutes, prefer the main game;
            # otherwise it was mainly Just Chatting.
            if (game_total_dur / total_dur) >= 0.25 or top_game_dur >= 2700.0:
                return top_game

            return max(totals.items(), key=lambda kv: kv[1])[0]

        if first_seen_title:
            return first_seen_title

    for key in ("game", "category"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    categories = raw.get("categories")
    if isinstance(categories, list):
        for item in categories:
            if isinstance(item, str) and item.strip():
                return item.strip()

    return ""


def _extract_chapters(raw: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    """Extract normalized game/category chapters from yt-dlp Twitch metadata."""
    raw_chapters = raw.get("chapters")
    if not isinstance(raw_chapters, list) or not raw_chapters:
        return ()
    out: list[dict[str, Any]] = []
    for ch in raw_chapters:
        if not isinstance(ch, dict):
            continue
        title = " ".join(str(ch.get("title") or "").split())
        if not title:
            continue
        try:
            start_sec = max(0.0, float(ch.get("start_time") or 0.0))
            end_sec = max(start_sec, float(ch.get("end_time") or start_sec))
        except (TypeError, ValueError):
            continue
        out.append({"start_sec": start_sec, "end_sec": end_sec, "title": title})
    out.sort(key=lambda item: (item["start_sec"], item["end_sec"]))
    return tuple(out)


def parse_vod_metadata(
    raw: dict[str, Any], default_channel: str = ""
) -> Optional[DiscoveredVod]:
    """Parse a single yt-dlp JSON entry into a DiscoveredVod.

    Returns None for live streams, in-progress broadcasts, playlists, or
    entries lacking a valid VOD ID.
    """
    if not isinstance(raw, dict):
        return None

    if raw.get("_type") == "playlist":
        return None

    if raw.get("is_live") is True:
        return None

    live_status = str(raw.get("live_status") or "").strip()
    if live_status != "was_live":
        return None

    vod_id = normalize_vod_id(raw.get("id") or raw.get("display_id"))
    if not vod_id:
        return None

    channel = (
        str(
            raw.get("uploader_id")
            or raw.get("channel")
            or raw.get("uploader")
            or default_channel
            or ""
        ).strip()
    )
    title = str(raw.get("title") or raw.get("fulltitle") or f"Twitch VOD {vod_id}").strip()
    game = _extract_game(raw)
    uploaded_at = _format_uploaded_at(raw)

    try:
        duration_sec = float(raw.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration_sec = 0.0

    try:
        view_count = int(raw.get("view_count") or 0)
    except (TypeError, ValueError):
        view_count = 0

    twitch_url = str(
        raw.get("webpage_url")
        or raw.get("original_url")
        or f"https://www.twitch.tv/videos/{vod_id}"
    ).strip()

    thumbnail_url = raw.get("thumbnail")
    if thumbnail_url is not None:
        thumbnail_url = str(thumbnail_url).strip() or None

    return DiscoveredVod(
        vod_id=vod_id,
        channel=channel,
        title=title,
        game=game,
        uploaded_at=uploaded_at,
        duration_sec=duration_sec,
        view_count=view_count,
        twitch_url=twitch_url,
        live_status=live_status,
        thumbnail_url=thumbnail_url,
        chapters=_extract_chapters(raw),
    )


def parse_ytdlp_json_lines(
    stdout: str, default_channel: str = ""
) -> list[DiscoveredVod]:
    """Parse newline-delimited yt-dlp --dump-json output into DiscoveredVods."""
    vods: list[DiscoveredVod] = []
    seen: set[str] = set()

    for line in stdout.splitlines():
        text = line.strip()
        if not text or not text.startswith("{"):
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            logger.debug("Skipping non-JSON yt-dlp line: %s", text[:120])
            continue

        vod = parse_vod_metadata(payload, default_channel=default_channel)
        if vod is None or vod.vod_id in seen:
            continue
        seen.add(vod.vod_id)
        vods.append(vod)

    return vods


class TwitchClient:
    """Wrapper around yt-dlp for unauthenticated Twitch archive operations."""

    def __init__(
        self,
        ytdlp_bin: Optional[str] = None,
        twitch_downloader_bin: Optional[str] = None,
        ffmpeg_bin: str = "ffmpeg",
        discovery_timeout_sec: int = 300,
        download_timeout_sec: Optional[int] = None,
        chat_timeout_sec: int = 1800,
    ) -> None:
        self.ytdlp_bin = resolve_ytdlp_bin(ytdlp_bin)
        self.twitch_downloader_bin = resolve_twitch_downloader_bin(twitch_downloader_bin)
        self.ffmpeg_bin = ffmpeg_bin
        self.discovery_timeout_sec = discovery_timeout_sec
        self.download_timeout_sec = download_timeout_sec
        self.chat_timeout_sec = chat_timeout_sec

    def build_archives_url(self, channel: str) -> str:
        clean_channel = channel.strip().lstrip("@")
        return f"https://www.twitch.tv/{clean_channel}/videos?filter=archives&sort=time"

    def build_vod_url(self, vod_id: str) -> str:
        clean_id = normalize_vod_id(vod_id)
        return f"https://www.twitch.tv/videos/{clean_id}"

    def discover_archives(
        self, channel: str, max_items: Optional[int] = None
    ) -> list[DiscoveredVod]:
        """Discover completed past broadcasts for a Twitch channel."""
        url = self.build_archives_url(channel)
        cmd = [
            self.ytdlp_bin,
            "--dump-json",
            "--skip-download",
            "--no-warnings",
            "--ignore-errors",
            "--match-filter",
            TWITCH_MATCH_FILTER,
        ]
        if max_items is not None and max_items > 0:
            cmd.extend(["--playlist-end", str(max_items)])
        cmd.append(url)

        logger.info("Discovering Twitch archives for %s", channel)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.discovery_timeout_sec,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise TwitchDiscoveryError(f"Failed to execute yt-dlp: {exc}") from exc

        vods = parse_ytdlp_json_lines(proc.stdout, default_channel=channel)
        if proc.returncode != 0 and not vods:
            stderr = (proc.stderr or "").strip()
            # yt-dlp may exit non-zero only if nothing matched or a network error occurred.
            if "does not pass filter" not in stderr.lower():
                raise TwitchDiscoveryError(
                    f"yt-dlp archive discovery failed (exit {proc.returncode}): {stderr}"
                )

        return vods

    def fetch_vod_metadata(
        self, vod_id: str, channel: str = ""
    ) -> Optional[DiscoveredVod]:
        """Fetch metadata for a specific Twitch VOD ID (e.g. seed VOD)."""
        clean_id = normalize_vod_id(vod_id)
        url = self.build_vod_url(clean_id)
        cmd = [
            self.ytdlp_bin,
            "--dump-json",
            "--skip-download",
            "--no-warnings",
            "--match-filter",
            TWITCH_MATCH_FILTER,
            url,
        ]

        logger.info("Fetching Twitch metadata for VOD %s", clean_id)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.discovery_timeout_sec,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise TwitchDiscoveryError(
                f"Failed to execute yt-dlp for VOD {clean_id}: {exc}"
            ) from exc

        vods = parse_ytdlp_json_lines(proc.stdout, default_channel=channel)
        if vods:
            return vods[0]

        stderr = (proc.stderr or "").strip()
        if proc.returncode == 0 or "does not pass filter" in stderr.lower():
            return None

        raise TwitchDiscoveryError(
            f"yt-dlp metadata probe failed for VOD {clean_id} (exit {proc.returncode}): {stderr}"
        )

    def download_vod(
        self,
        vod_id: str,
        staging_dir: Path,
        thumbs_dir: Optional[Path] = None,
        twitch_url: Optional[str] = None,
    ) -> DownloadResult:
        """Download a completed Twitch VOD to staging_dir/raw.mp4 via TwitchDownloaderCLI."""
        clean_id = normalize_vod_id(vod_id)
        staging_dir = Path(staging_dir)
        staging_dir.mkdir(parents=True, exist_ok=True)

        video_path = staging_dir / "raw.mp4"
        td_temp_dir = staging_dir / "td_video_tmp"
        td_temp_dir.mkdir(parents=True, exist_ok=True)

        cmd = [
            self.twitch_downloader_bin,
            "videodownload",
            "-u",
            clean_id,
            "-o",
            str(video_path),
            "-t",
            "6",
            "--collision",
            "Overwrite",
            "--banner",
            "false",
            "--temp-path",
            str(td_temp_dir),
            "--ffmpeg-path",
            shutil.which(self.ffmpeg_bin) or self.ffmpeg_bin,
        ]

        logger.info(
            "Downloading Twitch VOD %s into %s via TwitchDownloaderCLI",
            clean_id,
            staging_dir,
        )
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.download_timeout_sec,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise TwitchDownloadError(
                f"Failed to execute TwitchDownloaderCLI videodownload for VOD {clean_id}: {exc}"
            ) from exc
        finally:
            shutil.rmtree(td_temp_dir, ignore_errors=True)

        if proc.returncode != 0:
            stderr = (proc.stderr or proc.stdout or "").strip()
            raise TwitchDownloadError(
                f"TwitchDownloaderCLI videodownload failed for VOD {clean_id} "
                f"(exit {proc.returncode}): {stderr[-500:]}"
            )

        if not video_path.exists() or video_path.stat().st_size == 0:
            raise TwitchDownloadError(
                f"Expected downloaded file {video_path} is missing or empty"
            )

        url = twitch_url or self.build_vod_url(clean_id)
        thumbnail_path = self._fetch_thumbnail(clean_id, staging_dir, thumbs_dir, url)

        return DownloadResult(
            vod_id=clean_id,
            video_path=video_path,
            thumbnail_path=thumbnail_path,
            info_json_path=None,
        )

    def download_chat(
        self,
        vod_id: str,
        staging_dir: Path,
        chats_dir: Path,
    ) -> Path:
        """Download Twitch VOD chat via TwitchDownloaderCLI and store compact gzipped JSON."""
        clean_id = normalize_vod_id(vod_id)
        staging_dir = Path(staging_dir)
        staging_dir.mkdir(parents=True, exist_ok=True)
        chats_dir = Path(chats_dir)
        chats_dir.mkdir(parents=True, exist_ok=True)

        raw_chat_path = staging_dir / "chat_raw.json"
        td_temp_dir = staging_dir / "td_chat_tmp"
        td_temp_dir.mkdir(parents=True, exist_ok=True)

        cmd = [
            self.twitch_downloader_bin,
            "chatdownload",
            "-u",
            clean_id,
            "-o",
            str(raw_chat_path),
            "-t",
            "4",
            "--collision",
            "Overwrite",
            "--banner",
            "false",
            "--temp-path",
            str(td_temp_dir),
        ]

        logger.info("Downloading Twitch chat for VOD %s via TwitchDownloaderCLI", clean_id)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.chat_timeout_sec,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            shutil.rmtree(td_temp_dir, ignore_errors=True)
            raise TwitchChatDownloadError(
                f"Failed to execute TwitchDownloaderCLI chatdownload for VOD {clean_id}: {exc}"
            ) from exc

        try:
            if proc.returncode != 0:
                stderr = (proc.stderr or proc.stdout or "").strip()
                raise TwitchChatDownloadError(
                    f"TwitchDownloaderCLI chatdownload failed for VOD {clean_id} "
                    f"(exit {proc.returncode}): {stderr[-500:]}"
                )

            if not raw_chat_path.exists() or raw_chat_path.stat().st_size == 0:
                raise TwitchChatDownloadError(
                    f"Expected chat JSON {raw_chat_path} is missing or empty"
                )

            with raw_chat_path.open("r", encoding="utf-8") as handle:
                raw_data = json.load(handle)

            compact = compact_chat_data(raw_data, clean_id)
            dest_path = chats_dir / f"{clean_id}.json.gz"
            tmp_path = chats_dir / f".{clean_id}.json.gz.tmp"
            payload_bytes = json.dumps(compact, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            with gzip.open(tmp_path, "wb", compresslevel=6) as gz:
                gz.write(payload_bytes)
            os.replace(tmp_path, dest_path)

            logger.info(
                "Saved compacted chat for VOD %s (%d comments, %d bytes gz)",
                clean_id,
                compact["count"],
                dest_path.stat().st_size,
            )
            return dest_path
        finally:
            shutil.rmtree(td_temp_dir, ignore_errors=True)
            if raw_chat_path.exists():
                try:
                    raw_chat_path.unlink()
                except OSError:
                    pass

    def _fetch_thumbnail(
        self,
        vod_id: str,
        staging_dir: Path,
        thumbs_dir: Optional[Path],
        url: str,
    ) -> Optional[Path]:
        """Best-effort thumbnail download via yt-dlp --skip-download."""
        existing = self._collect_thumbnail(vod_id, staging_dir, thumbs_dir)
        if existing is not None:
            return existing

        output_template = str(staging_dir / "raw.%(ext)s")
        cmd = [
            self.ytdlp_bin,
            "--no-warnings",
            "--skip-download",
            "--write-thumbnail",
            "--convert-thumbnails",
            "jpg",
            "-o",
            output_template,
            url,
        ]
        try:
            subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("Thumbnail fetch failed for VOD %s: %s", vod_id, exc)
            return None

        return self._collect_thumbnail(vod_id, staging_dir, thumbs_dir)

    def _collect_thumbnail(
        self, vod_id: str, staging_dir: Path, thumbs_dir: Optional[Path]
    ) -> Optional[Path]:
        candidates = sorted(staging_dir.glob("raw*.jpg")) + sorted(
            staging_dir.glob("raw*.jpeg")
        )
        if not candidates:
            return None

        source_thumb = candidates[0]
        if thumbs_dir is None:
            return source_thumb

        thumbs_dir = Path(thumbs_dir)
        thumbs_dir.mkdir(parents=True, exist_ok=True)
        dest_thumb = thumbs_dir / f"{vod_id}.jpg"
        tmp_thumb = thumbs_dir / f".{vod_id}.jpg.tmp"
        shutil.copy2(source_thumb, tmp_thumb)
        os.replace(tmp_thumb, dest_thumb)
        return dest_thumb
