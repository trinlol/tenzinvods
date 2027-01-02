"""Opening 'STREAM STARTING' intro detector for normal and seasonal scenes.

Strictly anchored at the beginning of a VOD (t=0):
- Used by tenzinvods.com to display a 'Skip Intro' button on uncut B2 HLS VODs.
- Used by VideoSplitter to losslessly trim [0 .. intro_end_sec] once from the
  start of YouTube uploads (never applied mid-stream or more than once).
"""

from __future__ import annotations

import gzip
import json
import logging
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

from vods_pipeline.splitter import probe_duration

logger = logging.getLogger(__name__)

_DEFAULT_REFS_PATH = Path(__file__).resolve().parent / "intro_refs.json.gz"
DEFAULT_THRESHOLD_MAE = 18.0


@lru_cache(maxsize=2)
def _load_reference_data(refs_path_str: str) -> dict[str, Any]:
    path = Path(refs_path_str)
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        data = json.load(fh)
    return data


def extract_roi_vector_from_rgb(
    rgb: bytes,
    width: int,
    rois: Sequence[Sequence[int]],
) -> list[int]:
    out: list[int] = []
    for x0, x1, y0, y1 in rois:
        for y in range(int(y0), int(y1)):
            row_off = y * width * 3
            for x in range(int(x0), int(x1)):
                i = row_off + x * 3
                out.extend((rgb[i], rgb[i + 1], rgb[i + 2]))
    return out


def compute_best_intro_mae(
    frame_vec: Sequence[int],
    templates: dict[str, Sequence[int]],
) -> float:
    best = 999.0
    n = len(frame_vec)
    if n == 0:
        return best
    for ref_vec in templates.values():
        if len(ref_vec) != n:
            continue
        score = sum(abs(a - b) for a, b in zip(frame_vec, ref_vec)) / n
        if score < best:
            best = score
    return best


def compute_frame_intro_mae(rgb: bytes, ref_data: dict[str, Any]) -> float:
    """Return the lowest MAE across all standard and custom-ROI intro templates."""
    w = int(ref_data["width"])
    rois = ref_data["rois"]
    templates = ref_data["templates"]

    vec = extract_roi_vector_from_rgb(rgb, w, rois)
    best = compute_best_intro_mae(vec, templates)

    custom_templates = ref_data.get("custom_templates") or {}
    if custom_templates:
        roi_cache: dict[tuple[tuple[int, ...], ...], list[int]] = {}
        for entry in custom_templates.values():
            if not isinstance(entry, dict):
                continue
            entry_rois = entry.get("rois")
            entry_vec = entry.get("vector")
            if not entry_rois or not entry_vec:
                continue
            cache_key = tuple(tuple(int(c) for c in box) for box in entry_rois)
            c_vec = roi_cache.get(cache_key)
            if c_vec is None:
                c_vec = extract_roi_vector_from_rgb(rgb, w, entry_rois)
                roi_cache[cache_key] = c_vec
            n = len(c_vec)
            if n == 0 or len(entry_vec) != n:
                continue
            score = sum(abs(a - b) for a, b in zip(c_vec, entry_vec)) / n
            if score < best:
                best = score

    return best


def is_black_frame_rgb(rgb: bytes, *, max_mean_luma: float = 4.0) -> bool:
    """Return True if a 160x90 RGB24 frame is a pure/near-black OBS screen."""
    if not rgb:
        return False
    return (sum(rgb) / len(rgb)) <= float(max_mean_luma)


def _grab_scaled_rgb(
    video_path: Path | str,
    timestamp_sec: float,
    width: int,
    height: int,
    *,
    ffmpeg_bin: str = "ffmpeg",
) -> bytes | None:
    ffmpeg_exe = shutil.which(ffmpeg_bin) or ffmpeg_bin
    src = str(video_path)
    cmd = [
        ffmpeg_exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, float(timestamp_sec)):.2f}",
    ]
    if src.startswith("http://") or src.startswith("https://"):
        cmd += ["-user_agent", "Mozilla/5.0 tenzinvods/1.0"]
    cmd += [
        "-i",
        src,
        "-frames:v",
        "1",
        "-vf",
        f"scale={width}:{height}:flags=area",
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
        "-",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, check=False, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    expected_bytes = width * height * 3
    if res.returncode != 0 or len(res.stdout) != expected_bytes:
        return None
    return res.stdout


def sample_frame_is_black(
    video_path: Path | str,
    timestamp_sec: float,
    *,
    ffmpeg_bin: str = "ffmpeg",
    refs_path: Path = _DEFAULT_REFS_PATH,
    max_mean_luma: float = 4.0,
) -> bool:
    """Return True if the frame at timestamp_sec is a pure/near-black OBS screen."""
    ref_data = _load_reference_data(str(refs_path))
    w = int(ref_data["width"])
    h = int(ref_data["height"])
    rgb = _grab_scaled_rgb(video_path, timestamp_sec, w, h, ffmpeg_bin=ffmpeg_bin)
    if rgb is None:
        return False
    return is_black_frame_rgb(rgb, max_mean_luma=max_mean_luma)


def sample_frame_intro_mae(
    video_path: Path | str,
    timestamp_sec: float,
    *,
    ffmpeg_bin: str = "ffmpeg",
    refs_path: Path = _DEFAULT_REFS_PATH,
) -> float | None:
    """Seek to timestamp_sec, extract a 160x90 RGB24 frame, and return best template MAE."""
    ref_data = _load_reference_data(str(refs_path))
    w = int(ref_data["width"])
    h = int(ref_data["height"])
    rgb = _grab_scaled_rgb(video_path, timestamp_sec, w, h, ffmpeg_bin=ffmpeg_bin)
    if rgb is None:
        return None
    return compute_frame_intro_mae(rgb, ref_data)


def detect_opening_intro_end(
    video_path: Path,
    *,
    duration_sec: float = 0.0,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
    refs_path: Path = _DEFAULT_REFS_PATH,
    threshold_mae: float = DEFAULT_THRESHOLD_MAE,
    coarse_step_sec: float = 15.0,
    max_intro_sec: float = 14400.0,
    max_leading_black_sec: float = 900.0,
    max_trailing_black_sec: float = 180.0,
) -> float:
    """Return the timestamp (seconds) where the opening 'STREAM STARTING' intro ends.

    Returns 0.0 if the video does not begin with an intro screen (optionally
    preceded by a pure-black OBS startup screen) or if the entire video is just
    the intro screen. Never scans past the first contiguous opening intro block,
    so mid-stream or outro scenes are never affected.
    """
    video_path = Path(video_path)
    if not video_path.is_file() or not refs_path.is_file():
        return 0.0

    total_dur = float(duration_sec or 0.0)
    if total_dur <= 0.0:
        try:
            total_dur = probe_duration(video_path, ffprobe_bin=ffprobe_bin)
        except Exception:
            return 0.0

    if total_dur < 20.0:
        return 0.0

    def _is_intro(t_sec: float) -> bool:
        mae = sample_frame_intro_mae(
            video_path,
            t_sec,
            ffmpeg_bin=ffmpeg_bin,
            refs_path=refs_path,
        )
        return mae is not None and mae <= threshold_mae

    def _is_black(t_sec: float) -> bool:
        return sample_frame_is_black(
            video_path,
            t_sec,
            ffmpeg_bin=ffmpeg_bin,
            refs_path=refs_path,
        )

    step = max(5.0, float(coarse_step_sec))
    scan_limit = min(float(max_intro_sec), total_dur - 10.0)

    # 1. Verify the broadcast starts on an intro screen (allowing up to ~25s of OBS
    #    startup frames, or a longer contiguous pure-black OBS startup screen that
    #    transitions straight into an intro screen).
    opening_probes = [t for t in (2.0, 10.0, 25.0) if t < total_dur - 10.0]
    first_intro_t: float | None = None
    for t in opening_probes:
        if _is_intro(t):
            first_intro_t = t
            break

    if first_intro_t is None and any(_is_black(t) for t in opening_probes[:2]):
        black_limit = min(scan_limit, float(max_leading_black_sec))
        cursor = max(opening_probes) + step
        while cursor <= black_limit:
            if _is_intro(cursor):
                first_intro_t = cursor
                break
            if _is_black(cursor):
                cursor += step
                continue
            # First non-black frame after leading black screen: check slightly ahead too
            confirm_t = min(scan_limit, cursor + 10.0)
            if confirm_t > cursor + 1.0 and _is_intro(confirm_t):
                first_intro_t = confirm_t
            break

    if first_intro_t is None:
        logger.info("No opening 'STREAM STARTING' intro detected at start of %s", video_path.name)
        return 0.0

    # 2. Coarse forward scan strictly through the contiguous opening intro block
    last_intro_t = first_intro_t
    first_live_t: float | None = None
    cursor = first_intro_t + step

    while cursor <= scan_limit:
        if _is_intro(cursor):
            last_intro_t = cursor
            cursor += step
            continue

        # Debounce: confirm 5s later is also non-intro so a brief 1s OBS glitch doesn't cut early
        confirm_t = min(scan_limit, cursor + 5.0)
        if confirm_t > cursor + 1.0 and _is_intro(confirm_t):
            last_intro_t = confirm_t
            cursor = confirm_t + step
            continue

        first_live_t = cursor
        break

    if first_live_t is None:
        # Check near the end of scan_limit; if the whole video was intro, don't trim everything
        if scan_limit > last_intro_t + 1.0 and not _is_intro(scan_limit):
            first_live_t = scan_limit
        else:
            logger.info("Opening intro extended across entire scan window of %s; skipping trim", video_path.name)
            return 0.0

    # 3. Binary-search [last_intro_t, first_live_t] down to 1-second resolution
    lo = last_intro_t
    hi = first_live_t
    while (hi - lo) > 1.0:
        mid = (lo + hi) / 2.0
        if _is_intro(mid):
            lo = mid
        else:
            hi = mid

    # 4. If the intro transitions into a short contiguous black OBS screen before
    #    the live camera turns on, advance past those trailing black frames too.
    if max_trailing_black_sec > 0.0 and (hi + 3.0) < scan_limit and _is_black(hi + 3.0):
        t_limit = min(scan_limit, hi + float(max_trailing_black_sec))
        b_lo = hi + 3.0
        b_cursor = b_lo + step
        b_hi: float | None = None
        while b_cursor <= t_limit:
            if _is_black(b_cursor):
                b_lo = b_cursor
                b_cursor += step
                continue
            b_hi = b_cursor
            break
        if b_hi is None and t_limit > b_lo + 1.0 and not _is_black(t_limit):
            b_hi = t_limit
        if b_hi is not None:
            while (b_hi - b_lo) > 1.0:
                mid = (b_lo + b_hi) / 2.0
                if _is_black(mid):
                    b_lo = mid
                else:
                    b_hi = mid
            hi = b_hi

    intro_end = round(hi, 1)
    if intro_end < 5.0 or intro_end >= total_dur - 15.0:
        return 0.0

    logger.info(
        "Detected opening 'STREAM STARTING' intro on %s: 00:00 -> %02d:%02d (%.1fs)",
        video_path.name,
        int(intro_end) // 60,
        int(intro_end) % 60,
        intro_end,
    )
    return intro_end
