"""Peak-chat thumbnail extraction for unique VOD cards and YouTube thumbnails."""

from __future__ import annotations

import gzip
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


class ThumbnailError(RuntimeError):
    """Raised when thumbnail frame extraction fails."""


def find_peak_chat_timestamp(
    chat_gz_path: Path,
    *,
    start_sec: float = 0.0,
    end_sec: Optional[float] = None,
    skip_leading_sec: float = 900.0,
    window_sec: float = 15.0,
) -> Optional[float]:
    """Find the timestamp (seconds from stream start) of peak chat activity.

    Skips the first `skip_leading_sec` seconds (default 15 min) on full streams
    or Part 1 so "Starting Soon" hype isn't selected as the thumbnail.
    """
    chat_gz_path = Path(chat_gz_path)
    if not chat_gz_path.is_file():
        return None

    try:
        raw_bytes = gzip.decompress(chat_gz_path.read_bytes())
        data = json.loads(raw_bytes.decode("utf-8"))
        comments = data.get("comments")
        if not isinstance(comments, list) or not comments:
            return None
    except Exception as exc:
        logger.debug("Could not read chat JSON %s for thumbnail peak: %s", chat_gz_path, exc)
        return None

    all_ts = [float(c[0]) for c in comments if isinstance(c, list) and len(c) >= 1]
    if not all_ts:
        return None

    max_ts = end_sec if end_sec is not None else max(all_ts)
    seg_len = max(0.0, max_ts - start_sec)

    # Skip first 15m on Part 1 / full stream (or 15% if stream is shorter than 25m)
    if start_sec <= 1.0:
        min_ts = min(skip_leading_sec, seg_len * 0.15) if seg_len < skip_leading_sec + 600 else skip_leading_sec
    else:
        min_ts = start_sec + min(60.0, seg_len * 0.05)

    # Also avoid the final 2 minutes (outro / raid screen)
    upper_ts = max(min_ts + 1.0, max_ts - min(120.0, seg_len * 0.05))

    in_range = [t for t in all_ts if min_ts <= t <= upper_ts]
    if not in_range:
        in_range = [t for t in all_ts if start_sec <= t <= max_ts]
    if not in_range:
        return None

    in_range.sort()
    best_count = 0
    best_center = in_range[len(in_range) // 2]
    left = 0
    for right, ts in enumerate(in_range):
        while in_range[left] < ts - window_sec:
            left += 1
        count = right - left + 1
        if count > best_count:
            best_count = count
            # Pick ~2s before the reaction peak end so we capture the moment chat reacted to
            best_center = max(start_sec, ts - 2.0)

    return round(best_center, 2)


def extract_thumbnail_frame(
    video_path: Path,
    output_jpg: Path,
    *,
    target_sec: Optional[float] = None,
    duration_sec: float = 0.0,
    ffmpeg_bin: str = "ffmpeg",
) -> Path:
    """Extract a crisp 1280x720 JPEG frame from video_path via ffmpeg."""
    video_path = Path(video_path)
    output_jpg = Path(output_jpg)
    output_jpg.parent.mkdir(parents=True, exist_ok=True)

    ffmpeg_exe = shutil.which(ffmpeg_bin) or ffmpeg_bin
    tmp_jpg = output_jpg.parent / f".{output_jpg.stem}.tmp.jpg"

    if target_sec is not None and target_sec >= 0:
        seek_sec = max(0.0, float(target_sec))
        vf = "scale=1280:720:force_original_aspect_ratio=decrease"
    else:
        # Fallback when no chat exists: grab a sharp frame ~38% into the video
        seek_sec = max(0.0, float(duration_sec) * 0.38) if duration_sec > 30 else 5.0
        vf = "thumbnail=n=45,scale=1280:720:force_original_aspect_ratio=decrease"

    cmd = [
        ffmpeg_exe,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{seek_sec:.2f}",
        "-i",
        str(video_path),
        "-vf",
        vf,
        "-frames:v",
        "1",
        "-q:v",
        "3",
        str(tmp_jpg),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    if proc.returncode != 0 or not tmp_jpg.is_file() or tmp_jpg.stat().st_size == 0:
        if tmp_jpg.exists():
            tmp_jpg.unlink(missing_ok=True)
        raise ThumbnailError(
            f"ffmpeg thumbnail extraction failed at {seek_sec:.1f}s (exit {proc.returncode}): {(proc.stderr or '').strip()}"
        )

    os.replace(tmp_jpg, output_jpg)
    return output_jpg
