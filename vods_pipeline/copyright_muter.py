"""Selective YouTube-only copyright music muting with burned-in timecode notice."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

logger = logging.getLogger(__name__)

_TWITCH_GQL_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"
_BOLD_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
)
_REGULAR_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
)


def format_hms(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def merge_muted_segments(
    raw_segments: Sequence[tuple[float, float]],
    *,
    merge_gap_sec: float = 2.0,
) -> list[tuple[float, float]]:
    """Sort and merge overlapping or back-to-back (start, end) intervals."""
    cleaned: list[tuple[float, float]] = []
    for start, end in raw_segments:
        s = max(0.0, float(start))
        e = float(end)
        if e - s >= 0.5:
            cleaned.append((s, e))
    if not cleaned:
        return []
    cleaned.sort(key=lambda pair: (pair[0], pair[1]))

    merged: list[tuple[float, float]] = [cleaned[0]]
    for s, e in cleaned[1:]:
        prev_s, prev_e = merged[-1]
        if s <= prev_e + merge_gap_sec:
            merged[-1] = (prev_s, max(prev_e, e))
        else:
            merged.append((s, e))
    return merged


def fetch_twitch_muted_segments(
    vod_id: str,
    *,
    timeout: float = 8.0,
) -> list[tuple[float, float]]:
    """Query Twitch public GQL for Audible Magic muted copyright segments on a VOD."""
    clean_id = str(vod_id or "").strip()
    if not clean_id.isdigit():
        return []

    query = (
        "query($id: ID!) { "
        "video(id: $id) { "
        "id lengthSeconds "
        "muteInfo { mutedSegmentConnection { nodes { offset duration } } } "
        "} }"
    )
    body = json.dumps({"query": query, "variables": {"id": clean_id}}).encode("utf-8")
    req = urllib.request.Request(
        "https://gql.twitch.tv/gql",
        data=body,
        headers={
            "Client-ID": _TWITCH_GQL_CLIENT_ID,
            "Content-Type": "application/json",
            "User-Agent": "tenzinvods/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        logger.warning("Failed to fetch Twitch muteInfo for VOD %s: %s", clean_id, exc)
        return []

    video = ((payload or {}).get("data") or {}).get("video") or {}
    nodes = (
        ((video.get("muteInfo") or {}).get("mutedSegmentConnection") or {}).get("nodes")
        or []
    )
    raw: list[tuple[float, float]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        offset = node.get("offset")
        duration = node.get("duration")
        if offset is None or duration is None:
            continue
        try:
            off_f = float(offset)
            dur_f = float(duration)
        except (TypeError, ValueError):
            continue
        if dur_f > 0:
            raw.append((off_f, off_f + dur_f))

    merged = merge_muted_segments(raw)
    if merged:
        logger.info(
            "Twitch muteInfo for VOD %s: %d raw node(s) -> %d merged range(s): %s",
            clean_id,
            len(raw),
            len(merged),
            [(format_hms(s), format_hms(e)) for s, e in merged],
        )
    return merged


def clip_segments_to_part(
    vod_muted_ranges: Sequence[tuple[float, float]],
    part_start_sec: float,
    part_end_sec: float,
) -> list[tuple[float, float]]:
    """Clip global VOD muted intervals to [part_start_sec, part_end_sec] in part-local seconds."""
    if part_end_sec <= part_start_sec:
        return []
    local: list[tuple[float, float]] = []
    for abs_s, abs_e in vod_muted_ranges:
        s = max(float(part_start_sec), float(abs_s))
        e = min(float(part_end_sec), float(abs_e))
        if e - s >= 0.5:
            local.append((s - part_start_sec, e - part_start_sec))
    return merge_muted_segments(local)


def _escape_drawtext(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "")
        .replace("%", "\\%")
        .replace(",", "\\,")
    )


def _find_font(candidates: Sequence[str]) -> str:
    for path in candidates:
        if Path(path).is_file():
            return path
    return ""


def _probe_part_info(video_path: Path, ffprobe_bin: str) -> dict[str, Any]:
    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,width,height,r_frame_rate,sample_rate,channels",
        "-of",
        "json",
        str(video_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout or "{}")
    duration = float((data.get("format") or {}).get("duration") or 0.0)
    width = 1920
    height = 1080
    fps = "60"
    sample_rate = 48000
    channels = 2
    for st in data.get("streams") or []:
        ctype = st.get("codec_type")
        if ctype == "video":
            width = int(st.get("width") or width)
            height = int(st.get("height") or height)
            r_fps = str(st.get("r_frame_rate") or "").strip()
            if r_fps and r_fps != "0/0":
                fps = r_fps
        elif ctype == "audio":
            sample_rate = int(st.get("sample_rate") or sample_rate)
            channels = int(st.get("channels") or channels)
    return {
        "duration": duration,
        "width": width,
        "height": height,
        "fps": fps,
        "sample_rate": sample_rate,
        "channels": channels,
    }


def _find_keyframe_near(
    video_path: Path,
    target_sec: float,
    ffprobe_exe: str,
    *,
    prefer: str = "before",
) -> float:
    """Find the nearest video keyframe PTS near target_sec using MP4 index fast-seek."""
    if target_sec <= 0.05:
        return 0.0
    win_start = max(0.0, target_sec - 4.0)
    interval = f"{win_start:.2f}%+8.0"
    cmd = [
        ffprobe_exe,
        "-v",
        "error",
        "-read_intervals",
        interval,
        "-select_streams",
        "v:0",
        "-skip_frame",
        "nokey",
        "-show_entries",
        "frame=best_effort_timestamp_time,pkt_pts_time",
        "-of",
        "json",
        str(video_path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=10)
        frames = (json.loads(res.stdout or "{}").get("frames")) or []
        pts_list: list[float] = []
        for fr in frames:
            raw_t = fr.get("best_effort_timestamp_time") or fr.get("pkt_pts_time")
            if raw_t is not None:
                pts_list.append(float(raw_t))
        if not pts_list:
            return target_sec
        pts_list.sort()
        if prefer == "before":
            le = [t for t in pts_list if t <= target_sec + 0.05]
            return le[-1] if le else pts_list[0]
        ge = [t for t in pts_list if t >= target_sec - 0.05]
        return ge[0] if ge else pts_list[-1]
    except Exception:
        return target_sec


def snap_ranges_to_keyframes(
    video_path: Path,
    ranges: Sequence[tuple[float, float]],
    total_duration: float,
    ffprobe_exe: str,
) -> list[tuple[float, float]]:
    """Expand each muted interval slightly outward to exact IDR keyframe boundaries."""
    snapped: list[tuple[float, float]] = []
    for s, e in ranges:
        sk = _find_keyframe_near(video_path, s, ffprobe_exe, prefer="before")
        ek = (
            total_duration
            if total_duration - e <= 0.5
            else _find_keyframe_near(video_path, e, ffprobe_exe, prefer="after")
        )
        ek = min(total_duration, max(ek, sk + 0.5))
        snapped.append((sk, ek))
    return merge_muted_segments(snapped, merge_gap_sec=0.25)


def build_timeline_slices(
    total_duration: float,
    muted_ranges: Sequence[tuple[float, float]],
) -> list[tuple[str, float, float]]:
    """Split [0, total_duration] into ('copy'|'mute', start_sec, end_sec) slices."""
    if total_duration <= 0:
        return []
    clipped = clip_segments_to_part(muted_ranges, 0.0, total_duration)
    if not clipped:
        return [("copy", 0.0, total_duration)]

    slices: list[tuple[str, float, float]] = []
    cursor = 0.0
    for s, e in clipped:
        if s - cursor >= 0.5:
            slices.append(("copy", cursor, s))
        else:
            s = cursor
        slices.append(("mute", s, e))
        cursor = e
    if total_duration - cursor >= 0.5:
        slices.append(("copy", cursor, total_duration))
    elif slices:
        kind, prev_s, _ = slices[-1]
        slices[-1] = (kind, prev_s, total_duration)
    return slices


def _build_overlay_vf(
    start_sec: float,
    end_sec: float,
    height: int,
    site_domain: str,
) -> str:
    line1 = _escape_drawtext(
        f"Audio muted ({format_hms(start_sec)} - {format_hms(end_sec)}) - Copyright claim"
    )
    line2 = _escape_drawtext(
        f"Full unmuted stream available at {site_domain}"
    )
    bold_font = _find_font(_BOLD_FONT_CANDIDATES)
    reg_font = _find_font(_REGULAR_FONT_CANDIDATES) or bold_font
    font1 = f"fontfile='{bold_font}':" if bold_font else ""
    font2 = f"fontfile='{reg_font}':" if reg_font else ""

    fs1 = max(16, int(round(height * 0.024)))
    fs2 = max(13, int(round(height * 0.018)))
    y1 = max(20, int(round(height * 0.036)))
    y2 = y1 + fs1 + max(10, int(round(height * 0.012)))
    pad1 = max(10, int(round(height * 0.011)))
    pad2 = max(8, int(round(height * 0.009)))

    dt1 = (
        f"drawtext={font1}text='{line1}':fontcolor=white:fontsize={fs1}:"
        f"box=1:boxcolor=black@0.78:boxborderw={pad1}:x=(w-text_w)/2:y={y1}"
    )
    dt2 = (
        f"drawtext={font2}text='{line2}':fontcolor=0xD4D8E0:fontsize={fs2}:"
        f"box=1:boxcolor=black@0.72:boxborderw={pad2}:x=(w-text_w)/2:y={y2}"
    )
    return f"{dt1},{dt2}"


def apply_muted_overlays_to_part(
    part_path: Path,
    local_muted_ranges: Sequence[tuple[float, float]],
    work_dir: Path,
    *,
    site_domain: str = "tenzinvods.com",
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
    progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
) -> Path:
    """Mute copyrighted audio ranges in-place while losslessly stream-copying video (-c:v copy).

    No on-video text banner is burned in; muted windows are surfaced as YouTube
    Video Chapters and description timestamps instead.
    """
    part_path = Path(part_path)
    if not local_muted_ranges:
        return part_path

    ffmpeg_exe = shutil.which(ffmpeg_bin) or ffmpeg_bin
    ffprobe_exe = shutil.which(ffprobe_bin) or ffprobe_bin
    info = _probe_part_info(part_path, ffprobe_exe)
    duration = float(info["duration"])
    if duration <= 0:
        return part_path

    clipped = clip_segments_to_part(local_muted_ranges, 0.0, duration)
    if not clipped:
        return part_path

    scratch = Path(work_dir) / f".mute_{part_path.stem}"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True, exist_ok=True)

    try:
        if progress_callback is not None:
            try:
                progress_callback(
                    {
                        "percent": 10.0,
                        "detail": f"Muting {len(clipped)} copyrighted audio segment(s) (lossless video)",
                    }
                )
            except Exception:
                pass

        enable_expr = "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in clipped)
        out_mp4 = scratch / f"{part_path.stem}_muted.mp4"
        cmd = [
            ffmpeg_exe,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(part_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-c:v",
            "copy",
            "-af",
            f"volume=enable='{enable_expr}':volume=0",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-ar",
            str(info["sample_rate"]),
            "-ac",
            str(info["channels"]),
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
        subprocess.run(cmd, check=True)

        if not out_mp4.is_file() or out_mp4.stat().st_size == 0:
            raise RuntimeError("Muted output MP4 was empty")

        os.replace(out_mp4, part_path)
        logger.info(
            "Muted %d copyright audio window(s) losslessly (-c:v copy) on %s",
            len(clipped),
            part_path.name,
        )
        return part_path
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
