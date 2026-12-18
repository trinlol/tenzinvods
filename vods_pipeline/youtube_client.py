"""YouTube Data API v3 resumable uploader and batch privacy reconciler."""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
DEFAULT_CHUNK_SIZE = 16 * 1024 * 1024  # 16 MiB
MAX_YOUTUBE_TITLE_LENGTH = 100
RETRIABLE_STATUS_CODES = {500, 502, 503, 504}
DEFAULT_MAX_RETRIES = 6
PRIVACY_BATCH_SIZE = 50
QUOTA_ERROR_REASONS = {
    "quotaExceeded",
    "dailyLimitExceeded",
    "userRateLimitExceeded",
}
NON_RETRIABLE_UPLOAD_REASONS = {
    "uploadLimitExceeded",
    "videoLengthExceeded",
    "forbidden",
    "youtubeSignupRequired",
}


class YouTubeError(RuntimeError):
    """Base error for YouTube API interactions."""


class YouTubeAuthError(YouTubeError):
    """Raised when OAuth credentials are missing, expired, or revoked."""


class QuotaExceededError(YouTubeError):
    """Raised on HTTP 403 quotaExceeded with a UTC retry_after timestamp."""

    def __init__(
        self, message: str, retry_after: str, reason: str = "quotaExceeded"
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.reason = reason


class UploadRejectedError(YouTubeError):
    """Raised when YouTube permanently rejects an upload (e.g., >15m unverified)."""


@dataclass(frozen=True)
class UploadResult:
    """Result returned after a YouTube resumable upload completes."""

    youtube_id: str
    youtube_url: str
    privacy_status: str
    part_state: str


def _get_pacific_tz():
    try:
        return ZoneInfo("America/Los_Angeles")
    except ZoneInfoNotFoundError:
        # Fallback for environments lacking tzdata (e.g. minimal Windows installs).
        return timezone(timedelta(hours=-8))


def next_quota_reset_utc(now_utc: Optional[datetime] = None) -> str:
    """Return the next 00:05 America/Los_Angeles timestamp formatted as UTC ISO-8601."""
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    elif now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    else:
        now_utc = now_utc.astimezone(timezone.utc)

    pt = _get_pacific_tz()
    now_pt = now_utc.astimezone(pt)
    next_day_pt = (now_pt + timedelta(days=1)).replace(
        hour=0, minute=5, second=0, microsecond=0
    )
    # If we are currently between 00:00 and 00:05 PT, wait until 00:05 today PT.
    today_reset_pt = now_pt.replace(hour=0, minute=5, second=0, microsecond=0)
    target_pt = today_reset_pt if now_pt < today_reset_pt else next_day_pt
    target_utc = target_pt.astimezone(timezone.utc)
    return target_utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def format_timecode(seconds: float) -> str:
    """Format seconds as HH:MM:SS."""
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def extract_vod_date(uploaded_at: str) -> str:
    """Extract YYYY-MM-DD from an ISO-8601 UTC timestamp string, or '' if missing/invalid."""
    text = (uploaded_at or "").strip()
    if not text:
        return ""
    try:
        iso = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso)
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        pass
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        prefix = text[:10]
        if prefix[:4].isdigit() and prefix[5:7].isdigit() and prefix[8:10].isdigit():
            return prefix
    return ""


def _truncate_title(text: str, max_len: int = MAX_YOUTUBE_TITLE_LENGTH) -> str:
    clean = " ".join((text or "").split()) or "Archived Broadcast"
    if len(clean) <= max_len:
        return clean
    if max_len <= 3:
        return clean[:max_len]
    return f"{clean[: max_len - 3].rstrip()}..."


def extract_vod_date_dmy_short(uploaded_at: str) -> str:
    """Extract DD/MM/YY from an ISO-8601 UTC timestamp string, or '' if missing/invalid."""
    iso_date = extract_vod_date(uploaded_at)
    if len(iso_date) == 10 and iso_date[4] == "-" and iso_date[7] == "-":
        yyyy, mm, dd = iso_date.split("-")
        return f"{dd}/{mm}/{yyyy[2:]}"
    return ""


def format_month_playlist_title(uploaded_at: str = "") -> str:
    """Format an ISO-8601 UTC timestamp as a monthly playlist title.

    E.g. 'December 2026 - TenzinNiznet VOD Archive'.
    """
    text = (uploaded_at or "").strip()
    dt: Optional[datetime] = None
    if text:
        try:
            iso = text[:-1] + "+00:00" if text.endswith("Z") else text
            dt = datetime.fromisoformat(iso)
        except ValueError:
            iso_date = extract_vod_date(text)
            if iso_date:
                try:
                    dt = datetime.strptime(iso_date, "%Y-%m-%d").replace(
                        tzinfo=timezone.utc
                    )
                except ValueError:
                    dt = None
    if dt is None:
        dt = datetime.now(timezone.utc)
    return f"{dt.strftime('%B %Y')} - TenzinNiznet VOD Archive"


def _sanitize_youtube_title_chars(text: str) -> str:
    """Remove angle brackets disallowed by YouTube Data API v3 videos.insert."""
    return (text or "").replace("<", "").replace(">", "")


def format_youtube_title(
    channel: str,
    uploaded_at: str = "",
    part_index: int = 1,
    part_count: int = 1,
    *,
    stream_title: str = "",
    vod_id: str = "",
    max_len: int = MAX_YOUTUBE_TITLE_LENGTH,
) -> str:
    """Format a YouTube VOD title safely within YouTube's 100-char limit.

    When stream_title is provided:
      Single-part: '[{DD/MM/YY}] VOD - {stream_title}'
      Multi-part:  '[{DD/MM/YY}] VOD (Part {part_index}/{part_count}) - {stream_title}'
    """
    clean_stream_title = " ".join(_sanitize_youtube_title_chars(stream_title).split())
    if clean_stream_title:
        dmy = extract_vod_date_dmy_short(uploaded_at)
        date_part = f"[{dmy}] " if dmy else ""
        part_tag = f" (Part {part_index}/{part_count})" if part_count > 1 else ""
        prefix = f"{date_part}VOD{part_tag} - "
        return _truncate_title(f"{prefix}{clean_stream_title}", max_len=max_len)

    clean_channel = " ".join(_sanitize_youtube_title_chars(channel).split())
    date_or_id = extract_vod_date(uploaded_at) or str(vod_id or "").strip()

    if clean_channel and date_or_id:
        base = f"{clean_channel} VOD {date_or_id}"
    elif clean_channel:
        base = f"{clean_channel} VOD"
    elif date_or_id:
        base = f"VOD {date_or_id}"
    else:
        base = "Archived VOD"

    if part_count <= 1:
        return _truncate_title(base, max_len=max_len)

    suffix = f" Part {part_index}"
    available = max_len - len(suffix)
    if available <= 0:
        return suffix.strip()[:max_len]
    if len(base) <= available:
        return f"{base}{suffix}"
    if available <= 3:
        return f"{base[:available]}{suffix}"
    return f"{base[: available - 3].rstrip()}...{suffix}"


def format_chapter_timestamp(seconds: float) -> str:
    """Format seconds for YouTube Video Chapters (MM:SS under 1h, H:MM:SS at >=1h)."""
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def clip_chapters_to_part(
    vod_chapters: Optional[list[dict[str, Any]]],
    part_start_sec: float,
    part_end_sec: float,
    *,
    chat_offset_sec: float = 0.0,
    min_chapter_sec: float = 10.0,
) -> list[dict[str, Any]]:
    """Clip global VOD game chapters to a YouTube part's [0 .. duration] timeline.

    Accounts for chat_offset_sec (recording start delta), trimmed opening intro
    (part_start_sec), and multi-part splits. Merges adjacent identical categories,
    absorbs sub-10s blips (YouTube's minimum chapter length), and snaps the first
    chapter to 00:00 so YouTube renders native Video Chapters on the seekbar.
    """
    if not vod_chapters or part_end_sec <= part_start_sec:
        return []

    offset = float(chat_offset_sec or 0.0)
    part_dur = max(0.0, float(part_end_sec) - float(part_start_sec))
    if part_dur <= 0.0:
        return []

    raw_local: list[dict[str, Any]] = []
    for ch in vod_chapters:
        if not isinstance(ch, dict):
            continue
        title = " ".join(_sanitize_youtube_title_chars(str(ch.get("title") or "")).split())
        if not title:
            continue
        try:
            abs_s = max(0.0, float(ch.get("start_sec") or 0.0) - offset)
            abs_e = max(abs_s, float(ch.get("end_sec") or abs_s) - offset)
        except (TypeError, ValueError):
            continue
        clipped_s = max(float(part_start_sec), abs_s)
        clipped_e = min(float(part_end_sec), abs_e)
        if clipped_e - clipped_s >= 1.0:
            raw_local.append(
                {
                    "start_sec": clipped_s - float(part_start_sec),
                    "end_sec": clipped_e - float(part_start_sec),
                    "title": title,
                }
            )

    if not raw_local:
        return []

    raw_local.sort(key=lambda item: (item["start_sec"], item["end_sec"]))

    # Merge adjacent identical categories
    merged: list[dict[str, Any]] = [dict(raw_local[0])]
    for ch in raw_local[1:]:
        if ch["title"].lower() == merged[-1]["title"].lower():
            merged[-1]["end_sec"] = max(merged[-1]["end_sec"], ch["end_sec"])
        else:
            merged.append(dict(ch))

    # Drop tiny < min_chapter_sec blips (unless it is the only chapter)
    if len(merged) > 1:
        filtered = [ch for ch in merged if (ch["end_sec"] - ch["start_sec"]) >= min_chapter_sec]
        if filtered:
            merged = filtered

    # Re-merge in case dropping a tiny blip put two identical categories next to each other
    final: list[dict[str, Any]] = [dict(merged[0])]
    for ch in merged[1:]:
        if ch["title"].lower() == final[-1]["title"].lower():
            final[-1]["end_sec"] = max(final[-1]["end_sec"], ch["end_sec"])
        else:
            final.append(dict(ch))

    # Snap first chapter to 00:00 and make consecutive boundaries contiguous
    final[0]["start_sec"] = 0.0
    for idx in range(len(final) - 1):
        final[idx]["end_sec"] = final[idx + 1]["start_sec"]
    final[-1]["end_sec"] = max(final[-1]["end_sec"], part_dur)
    return final


def build_youtube_description(
    *,
    channel: str,
    uploaded_at: str = "",
    part_index: int = 1,
    part_count: int = 1,
    start_sec: float = 0.0,
    end_sec: float = 0.0,
    muted_ranges: Optional[list[tuple[float, float]]] = None,
    site_domain: str = "",
    stream_title: str = "",
    intro_end_sec: float = 0.0,
    chapters: Optional[list[dict[str, Any]]] = None,
) -> str:
    """Build the archival description for a YouTube VOD upload.

    Layout:
        <Channel> VOD Archive
        <stream title>
        Date streamed: YYYY-MM-DD

    Part 1 additionally gets clickable timestamps covering the opening
    intro section so it can be skipped in one click.
    """
    clean_channel = " ".join((channel or "").split())
    lines = [f"{clean_channel} VOD Archive" if clean_channel else "VOD Archive"]
    clean_title = " ".join((stream_title or "").split())
    if clean_title:
        lines.append(clean_title)
    date_str = extract_vod_date(uploaded_at) or (uploaded_at or "").strip()
    if date_str:
        lines.append(f"Date streamed: {date_str}")

    # Part 1 only: intro timestamps. intro_end_sec is on the original
    # timeline; start_sec is this part's stored original-timeline start
    # (the splitter's trim offset), so the skip point within the uploaded
    # part is their difference (0 when the intro was already trimmed out).
    intro_ts = (
        max(0.0, float(intro_end_sec) - float(start_sec or 0.0))
        if part_index == 1 and intro_end_sec > 5
        else 0.0
    )
    part_dur = max(0.0, float(end_sec or 0.0) - float(start_sec or 0.0))

    # Build unified, strictly ascending YouTube Chapters (game categories + copyright muted windows)
    base_entries: list[tuple[float, float, str]] = []
    if chapters:
        if intro_ts >= 10.0:
            base_entries.append((0.0, intro_ts, "Intro"))
        for ch in chapters:
            ch_title = " ".join(str(ch.get("title") or "").split())
            if not ch_title:
                continue
            s_val = max(0.0, float(ch.get("start_sec") or 0.0))
            e_val = max(s_val, float(ch.get("end_sec") or s_val))
            if intro_ts >= 10.0:
                if e_val <= intro_ts + 1.0:
                    continue
                s_val = max(s_val, intro_ts)
            base_entries.append((s_val, e_val, ch_title))
    elif muted_ranges:
        total_span = max(part_dur, max(float(me) for _, me in muted_ranges))
        if intro_ts >= 10.0 and total_span > intro_ts:
            base_entries.append((0.0, intro_ts, "Intro"))
            base_entries.append((intro_ts, total_span, "Stream"))
        elif total_span > 0:
            base_entries.append((0.0, total_span, "Stream"))

    # Interleave copyright muted intervals into base_entries so YouTube shows them
    # directly on the video timeline & in the description in the same start-end format.
    if base_entries and muted_ranges:
        norm_mutes = sorted(
            (max(0.0, float(ms)), max(0.0, float(me)))
            for ms, me in muted_ranges
            if float(me) - float(ms) >= 1.0
        )
        interleaved: list[tuple[float, float, str]] = []
        for bs, be, btitle in base_entries:
            cursor = bs
            for ms, me in norm_mutes:
                if me <= cursor or ms >= be:
                    continue
                ov_s = max(cursor, ms)
                ov_e = min(be, me)
                if ov_s - cursor >= 1.0:
                    interleaved.append((cursor, ov_s, btitle))
                if ov_e - ov_s >= 1.0:
                    interleaved.append((ov_s, ov_e, "Muted Audio (Copyright)"))
                cursor = ov_e
            if be - cursor >= 1.0:
                interleaved.append((cursor, be, btitle))
        # Merge any adjacent identical titles created across chapter boundaries
        merged_entries: list[tuple[float, float, str]] = []
        for s_val, e_val, title_val in interleaved:
            if merged_entries and merged_entries[-1][2] == title_val and abs(s_val - merged_entries[-1][1]) <= 1.5:
                ps, _, pt = merged_entries[-1]
                merged_entries[-1] = (ps, max(merged_entries[-1][1], e_val), pt)
            else:
                merged_entries.append((s_val, e_val, title_val))
        chapter_entries = merged_entries
    else:
        chapter_entries = base_entries

    if chapter_entries:
        lines.append("")
        lines.append("Chapters:")
        for idx, (s_val, e_val, ch_title) in enumerate(chapter_entries):
            s_str = format_chapter_timestamp(s_val)
            disp_end = (
                max(s_val, e_val - 1.0)
                if idx < len(chapter_entries) - 1 and (e_val - s_val) >= 2.0
                else e_val
            )
            e_str = format_chapter_timestamp(disp_end)
            lines.append(f"{s_str} {ch_title} ({s_str} - {e_str})")
        if muted_ranges and site_domain:
            lines.append("")
            lines.append(f"Full unmuted VOD: https://{site_domain}")
    elif part_index == 1 and intro_end_sec > 5:
        lines.append("")
        lines.append("Timestamps:")
        if intro_ts > 5:
            lines.append(f"{format_timecode(0)} Intro")
            lines.append(f"{format_timecode(intro_ts)} Stream starts")
        else:
            lines.append(f"{format_timecode(0)} Stream starts")
    return "\n".join(lines)


def map_privacy_to_part_state(privacy_status: str) -> str:
    """Map YouTube privacyStatus to catalog part state."""
    normalized = (privacy_status or "").strip().lower()
    if normalized in ("unlisted", "public"):
        return "ready"
    return "private_pending"


def extract_http_error_info(exc: Exception) -> tuple[Optional[int], list[str], str]:
    """Extract (status_code, reasons, message) from a googleapiclient HttpError-like exception."""
    status_code: Optional[int] = None
    resp = getattr(exc, "resp", None)
    if resp is not None:
        raw_status = getattr(resp, "status", None)
        if raw_status is not None:
            try:
                status_code = int(raw_status)
            except (TypeError, ValueError):
                status_code = None

    content = getattr(exc, "content", b"")
    if isinstance(content, bytes):
        text = content.decode("utf-8", errors="replace")
    else:
        text = str(content or "")

    reasons: list[str] = []
    message = str(exc)
    if text:
        try:
            payload = json.loads(text)
            err = payload.get("error", {}) if isinstance(payload, dict) else {}
            if isinstance(err, dict):
                if err.get("message"):
                    message = str(err["message"])
                for item in err.get("errors", []) or []:
                    if isinstance(item, dict) and item.get("reason"):
                        reasons.append(str(item["reason"]))
        except json.JSONDecodeError:
            pass

    return status_code, reasons, message


def persist_credentials(creds: Any, token_path: Path) -> None:
    """Atomically save OAuth credentials JSON to disk."""
    token_path = Path(token_path)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = token_path.with_name(f".{token_path.name}.tmp")
    tmp_path.write_text(creds.to_json(), encoding="utf-8")
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    os.replace(tmp_path, token_path)


class YouTubeClient:
    """Resumable YouTube uploader and batch privacy reconciler."""

    def __init__(
        self,
        token_path: Path,
        client_secrets_path: Optional[Path] = None,
        *,
        service: Any = None,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        max_retries: int = DEFAULT_MAX_RETRIES,
        sleep_fn: Callable[[float], None] = time.sleep,
        media_upload_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.token_path = Path(token_path)
        self.client_secrets_path = (
            Path(client_secrets_path) if client_secrets_path is not None else None
        )
        self._service = service
        self._playlist_cache: dict[str, str] = {}
        self.chunk_size = chunk_size
        self.max_retries = max_retries
        self._sleep = sleep_fn
        self._media_upload_factory = media_upload_factory

    def _load_credentials(self) -> Any:
        if not self.token_path.exists():
            raise YouTubeAuthError(
                f"YouTube OAuth token not found at {self.token_path}. "
                "Run `python -m vods_pipeline.auth_youtube` first."
            )

        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        creds = Credentials.from_authorized_user_file(
            str(self.token_path), YOUTUBE_SCOPES
        )
        if creds.expired:
            if not creds.refresh_token:
                raise YouTubeAuthError(
                    "YouTube OAuth token expired and has no refresh_token. "
                    "Re-run `python -m vods_pipeline.auth_youtube`."
                )
            try:
                creds.refresh(Request())
            except RefreshError as exc:
                raise YouTubeAuthError(
                    f"Failed to refresh YouTube OAuth token ({exc}). "
                    "Verify the Google Cloud OAuth consent screen is set to 'In Production' "
                    "and re-run `python -m vods_pipeline.auth_youtube`."
                ) from exc
            persist_credentials(creds, self.token_path)

        return creds

    def _get_service(self) -> Any:
        if self._service is not None:
            return self._service

        from googleapiclient.discovery import build

        creds = self._load_credentials()
        self._service = build("youtube", "v3", credentials=creds, cache_discovery=False)
        return self._service

    def _make_media_upload(self, video_path: Path) -> Any:
        if self._media_upload_factory is not None:
            return self._media_upload_factory(
                str(video_path),
                mimetype="video/mp4",
                chunksize=self.chunk_size,
                resumable=True,
            )

        from googleapiclient.http import MediaFileUpload

        return MediaFileUpload(
            str(video_path),
            mimetype="video/mp4",
            chunksize=self.chunk_size,
            resumable=True,
        )

    def upload_video(
        self,
        video_path: Path,
        *,
        title: str = "",
        channel: str = "",
        uploaded_at: str = "",
        vod_id: str = "",
        description: str = "",
        privacy_status: str = "unlisted",
        category_id: str = "20",
        tags: Optional[list[str]] = None,
        part_index: int = 1,
        part_count: int = 1,
        progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> UploadResult:
        """Upload a video part using resumable 16MB chunks with retry handling."""
        video_path = Path(video_path)
        if not video_path.exists() or video_path.stat().st_size == 0:
            raise YouTubeError(f"Video file missing or empty: {video_path}")

        service = self._get_service()
        if channel or not title:
            formatted_title = format_youtube_title(
                channel=channel,
                uploaded_at=uploaded_at,
                part_index=part_index,
                part_count=part_count,
                vod_id=vod_id,
            )
        else:
            formatted_title = _truncate_title(title)
        body: dict[str, Any] = {
            "snippet": {
                "title": formatted_title,
                "description": description,
                "categoryId": category_id,
            },
            "status": {
                "privacyStatus": privacy_status,
                "selfDeclaredMadeForKids": False,
            },
        }
        if tags:
            body["snippet"]["tags"] = tags

        media = self._make_media_upload(video_path)
        request = service.videos().insert(
            part="snippet,status",
            body=body,
            media_body=media,
        )

        response: Optional[dict[str, Any]] = None
        attempt = 0
        file_size = video_path.stat().st_size
        last_cb_ts = time.monotonic()
        last_cb_bytes = 0
        while response is None:
            try:
                _status, response = request.next_chunk()
                attempt = 0
                if progress_callback is not None:
                    now_ts = time.monotonic()
                    if response is not None:
                        done_bytes = file_size
                        pct = 100.0
                    elif _status is not None:
                        done_bytes = int(getattr(_status, "resumable_progress", 0) or 0)
                        total_sz = int(
                            getattr(_status, "total_size", file_size) or file_size
                        )
                        pct = (done_bytes / total_sz * 100.0) if total_sz > 0 else 0.0
                    else:
                        done_bytes = last_cb_bytes
                        pct = 0.0
                    dt = max(0.05, now_ts - last_cb_ts)
                    speed = max(0.0, (done_bytes - last_cb_bytes) / dt)
                    if response is not None or dt >= 1.0:
                        last_cb_ts = now_ts
                        last_cb_bytes = done_bytes
                        try:
                            progress_callback(
                                {
                                    "percent": pct,
                                    "bytes_done": done_bytes,
                                    "bytes_total": file_size,
                                    "speed_bps": speed,
                                }
                            )
                        except Exception:
                            pass
            except Exception as exc:
                status_code, reasons, message = extract_http_error_info(exc)
                quota_reason = next(
                    (r for r in reasons if r in QUOTA_ERROR_REASONS), None
                )
                if status_code == 403 and (
                    quota_reason is not None or "quotaexceeded" in message.lower()
                ):
                    retry_after = next_quota_reset_utc()
                    raise QuotaExceededError(
                        f"YouTube upload quota exceeded: {message}",
                        retry_after=retry_after,
                        reason=quota_reason or "quotaExceeded",
                    ) from exc

                rejected_reason = next(
                    (r for r in reasons if r in NON_RETRIABLE_UPLOAD_REASONS), None
                )
                if rejected_reason is not None:
                    raise UploadRejectedError(
                        f"YouTube rejected upload ({rejected_reason}): {message}"
                    ) from exc

                is_retriable = status_code in RETRIABLE_STATUS_CODES or isinstance(
                    exc, (OSError, TimeoutError)
                )
                if is_retriable and attempt < self.max_retries:
                    attempt += 1
                    delay = min(60.0, float(2 ** (attempt - 1)))
                    logger.warning(
                        "Transient YouTube upload error (status=%s, attempt=%d/%d): %s; retrying in %.1fs",
                        status_code,
                        attempt,
                        self.max_retries,
                        message,
                        delay,
                    )
                    self._sleep(delay)
                    continue

                raise YouTubeError(
                    f"YouTube upload failed (status={status_code}): {message}"
                ) from exc

        video_id = str(response.get("id") or "").strip()
        if not video_id:
            raise YouTubeError(
                f"YouTube upload response missing video id: {response!r}"
            )

        actual_privacy = str(
            response.get("status", {}).get("privacyStatus") or privacy_status
        ).strip()
        part_state = map_privacy_to_part_state(actual_privacy)

        return UploadResult(
            youtube_id=video_id,
            youtube_url=f"https://www.youtube.com/watch?v={video_id}",
            privacy_status=actual_privacy,
            part_state=part_state,
        )

    def fetch_privacy_statuses(self, youtube_ids: list[str]) -> dict[str, str]:
        """Batch-fetch current status.privacyStatus for up to 50 IDs per call."""
        clean_ids: list[str] = []
        seen: set[str] = set()
        for raw_id in youtube_ids:
            vid = str(raw_id or "").strip()
            if vid and vid not in seen:
                seen.add(vid)
                clean_ids.append(vid)

        if not clean_ids:
            return {}

        service = self._get_service()
        results: dict[str, str] = {}

        for start in range(0, len(clean_ids), PRIVACY_BATCH_SIZE):
            batch = clean_ids[start : start + PRIVACY_BATCH_SIZE]
            try:
                response = (
                    service.videos().list(part="status", id=",".join(batch)).execute()
                )
            except Exception as exc:
                status_code, reasons, message = extract_http_error_info(exc)
                quota_reason = next(
                    (r for r in reasons if r in QUOTA_ERROR_REASONS), None
                )
                if status_code == 403 and (
                    quota_reason is not None or "quotaexceeded" in message.lower()
                ):
                    raise QuotaExceededError(
                        f"YouTube videos.list quota exceeded: {message}",
                        retry_after=next_quota_reset_utc(),
                        reason=quota_reason or "quotaExceeded",
                    ) from exc
                raise YouTubeError(
                    f"YouTube videos.list failed (status={status_code}): {message}"
                ) from exc

            for item in response.get("items", []) or []:
                vid = str(item.get("id") or "").strip()
                privacy = str(item.get("status", {}).get("privacyStatus") or "").strip()
                if vid and privacy:
                    results[vid] = privacy

        return results

    def get_or_create_monthly_playlist(
        self,
        title: str,
        *,
        privacy_status: str = "public",
    ) -> str:
        """Find an existing playlist by title or create a new playlist.

        Monthly archive playlists are public so they can be linked from
        the website; an existing playlist found with a different privacy
        is flipped to the requested one (best effort).
        """
        clean_title = " ".join((title or "").split())
        if not clean_title:
            raise ValueError("Playlist title must be non-empty")

        cache_key = clean_title.lower()
        if cache_key in self._playlist_cache:
            return self._playlist_cache[cache_key]

        service = self._get_service()
        page_token: Optional[str] = None
        found_item: Optional[dict[str, Any]] = None
        while True:
            req = service.playlists().list(
                part="snippet,status",
                mine=True,
                maxResults=50,
                pageToken=page_token,
            )
            resp = req.execute()
            for item in resp.get("items", []):
                snippet = item.get("snippet") or {}
                item_title = " ".join(str(snippet.get("title") or "").split())
                item_id = str(item.get("id") or "")
                if item_id and item_title:
                    self._playlist_cache[item_title.lower()] = item_id
                    if item_title.lower() == cache_key:
                        found_item = item
            if cache_key in self._playlist_cache:
                playlist_id = self._playlist_cache[cache_key]
                current_privacy = str(
                    ((found_item or {}).get("status") or {}).get("privacyStatus") or ""
                )
                if (
                    privacy_status == "public"
                    and current_privacy
                    and current_privacy != "public"
                ):
                    try:
                        found_snippet = (found_item or {}).get("snippet") or {}
                        service.playlists().update(
                            part="snippet,status",
                            body={
                                "id": playlist_id,
                                "snippet": {
                                    "title": clean_title,
                                    "description": str(
                                        found_snippet.get("description")
                                        or (
                                            clean_title
                                            if clean_title.endswith("VOD Archive")
                                            else f"{clean_title} VOD Archive"
                                        )
                                    ),
                                },
                                "status": {"privacyStatus": "public"},
                            },
                        ).execute()
                        logger.info(
                            "Set monthly YouTube playlist %r (%s) privacy -> public",
                            clean_title,
                            playlist_id,
                        )
                    except Exception as exc:
                        logger.warning(
                            "Failed to make monthly playlist %r public (continuing): %s",
                            clean_title,
                            exc,
                        )
                return playlist_id
            page_token = resp.get("nextPageToken")
            if not page_token:
                break

        created = (
            service.playlists()
            .insert(
                part="snippet,status",
                body={
                    "snippet": {
                        "title": clean_title,
                        "description": clean_title
                        if clean_title.endswith("VOD Archive")
                        else f"{clean_title} VOD Archive",
                    },
                    "status": {
                        "privacyStatus": privacy_status,
                    },
                },
            )
            .execute()
        )
        playlist_id = str(created.get("id") or "")
        if not playlist_id:
            raise YouTubeError(
                f"YouTube playlists.insert returned no id for {clean_title!r}"
            )
        self._playlist_cache[cache_key] = playlist_id
        logger.info(
            "Created %s YouTube playlist %r -> %s",
            privacy_status,
            clean_title,
            playlist_id,
        )
        return playlist_id

    def add_video_to_playlist(self, playlist_id: str, video_id: str) -> None:
        """Insert a YouTube video into the specified playlist."""
        service = self._get_service()
        service.playlistItems().insert(
            part="snippet",
            body={
                "snippet": {
                    "playlistId": str(playlist_id),
                    "resourceId": {
                        "kind": "youtube#video",
                        "videoId": str(video_id),
                    },
                }
            },
        ).execute()
        logger.info("Added YouTube video %s to playlist %s", video_id, playlist_id)

    def add_video_to_monthly_playlist(
        self,
        video_id: str,
        uploaded_at: str = "",
        *,
        privacy_status: str = "public",
    ) -> str:
        """Ensure the 'Month YYYY' public playlist exists and add video_id to it."""
        playlist_title = format_month_playlist_title(uploaded_at)
        playlist_id = self.get_or_create_monthly_playlist(
            playlist_title,
            privacy_status=privacy_status,
        )
        self.add_video_to_playlist(playlist_id, video_id)
        return playlist_id

    def set_video_thumbnail(self, video_id: str, thumbnail_path: Path) -> None:
        """Upload a custom JPEG thumbnail for a YouTube video via thumbnails.set."""
        thumb_path = Path(thumbnail_path)
        if not thumb_path.is_file() or thumb_path.stat().st_size == 0:
            raise FileNotFoundError(f"Thumbnail file missing or empty: {thumb_path}")
        service = self._get_service()
        if self._media_upload_factory is not None:
            media = self._media_upload_factory(str(thumb_path), mimetype="image/jpeg")
        else:
            from googleapiclient.http import MediaFileUpload

            media = MediaFileUpload(str(thumb_path), mimetype="image/jpeg")
        service.thumbnails().set(
            videoId=str(video_id),
            media_body=media,
        ).execute()
        logger.info(
            "Set custom YouTube thumbnail for video %s from %s",
            video_id,
            thumb_path.name,
        )

    def delete_video(self, video_id: str) -> bool:
        """Delete a YouTube video by ID. Returns False if already not found (404)."""
        vid = str(video_id or "").strip()
        if not vid:
            return False
        service = self._get_service()
        try:
            service.videos().delete(id=vid).execute()
            logger.info("Deleted YouTube video %s", vid)
            return True
        except Exception as exc:
            resp = getattr(exc, "resp", None)
            status = getattr(resp, "status", None)
            if status == 404:
                logger.info("YouTube video %s already absent (404)", vid)
                return False
            raise

    def set_video_privacy(self, video_id: str, privacy_status: str) -> bool:
        """Update privacyStatus ('private', 'unlisted', 'public') of an existing YouTube video."""
        vid = str(video_id or "").strip()
        if not vid:
            return False
        if privacy_status not in ("private", "unlisted", "public"):
            raise ValueError(f"Invalid privacy_status: {privacy_status!r}")
        service = self._get_service()
        resp = service.videos().list(part="status", id=vid).execute()
        items = (resp or {}).get("items") or []
        if not items:
            return False
        status_obj = dict(items[0].get("status") or {})
        status_obj["privacyStatus"] = privacy_status
        service.videos().update(
            part="status",
            body={"id": vid, "status": status_obj},
        ).execute()
        logger.info("Updated YouTube video %s privacyStatus -> %s", vid, privacy_status)
        return True

    def update_video_title(self, video_id: str, new_title: str) -> bool:
        """Update snippet.title of an existing YouTube video while preserving description/category."""
        vid = str(video_id or "").strip()
        clean_title = _truncate_title(_sanitize_youtube_title_chars(new_title))
        if not vid or not clean_title:
            return False
        service = self._get_service()
        resp = service.videos().list(part="snippet", id=vid).execute()
        items = (resp or {}).get("items") or []
        if not items:
            return False
        snippet = dict(items[0].get("snippet") or {})
        snippet["title"] = clean_title
        if not snippet.get("categoryId"):
            snippet["categoryId"] = "20"
        service.videos().update(
            part="snippet",
            body={"id": vid, "snippet": snippet},
        ).execute()
        logger.info("Updated YouTube video %s title -> %s", vid, clean_title)
        return True

    def fetch_global_block_statuses(
        self,
        video_ids: list[str] | tuple[str, ...],
        *,
        global_threshold: int = 180,
    ) -> dict[str, dict[str, Any]]:
        """Batch-check YouTube videos for global copyright blocks (1 quota unit per 50 IDs).

        Ignores partial geo-blocks (e.g. RU/BY) and normal monetized claims.
        A video is flagged as `is_global_block=True` only when YouTube rejected it for
        copyright, blocked it in >= `global_threshold` territories, or restricted it
        to <= 15 allowed territories.
        """
        clean_ids = [str(v or "").strip() for v in video_ids if str(v or "").strip()]
        if not clean_ids:
            return {}

        service = self._get_service()
        results: dict[str, dict[str, Any]] = {}
        threshold = max(50, int(global_threshold))

        for start in range(0, len(clean_ids), 50):
            chunk = clean_ids[start : start + 50]
            try:
                resp = (
                    service.videos()
                    .list(part="snippet,status,contentDetails", id=",".join(chunk))
                    .execute()
                )
            except Exception as exc:
                if _is_quota_exceeded_error(exc):
                    raise QuotaExceededError(f"YouTube quota exceeded: {exc}") from exc
                raise

            for item in (resp or {}).get("items") or []:
                vid = str(item.get("id") or "").strip()
                if not vid:
                    continue
                snippet = item.get("snippet") or {}
                status_obj = item.get("status") or {}
                cd = item.get("contentDetails") or {}
                rr = cd.get("regionRestriction")
                blocked_list = rr.get("blocked") if isinstance(rr, dict) else None
                allowed_list = rr.get("allowed") if isinstance(rr, dict) else None
                blocked_count = len(blocked_list) if isinstance(blocked_list, list) else 0
                allowed_count = len(allowed_list) if isinstance(allowed_list, list) else None
                upload_status = str(status_obj.get("uploadStatus") or "").strip()
                rejection_reason = str(status_obj.get("rejectionReason") or "").strip()

                is_copyright_rejected = (
                    upload_status == "rejected" and rejection_reason == "copyright"
                )
                is_global_block = (
                    is_copyright_rejected
                    or blocked_count >= threshold
                    or (allowed_count is not None and allowed_count <= 15)
                )

                results[vid] = {
                    "video_id": vid,
                    "title": str(snippet.get("title") or ""),
                    "upload_status": upload_status,
                    "rejection_reason": rejection_reason,
                    "blocked_count": blocked_count,
                    "allowed_count": allowed_count,
                    "is_global_block": is_global_block,
                }

        return results
