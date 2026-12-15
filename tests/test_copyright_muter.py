"""Tests for YouTube-only copyright music muting and burned-in timecode banner."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from vods_pipeline.copyright_muter import (
    apply_muted_overlays_to_part,
    build_timeline_slices,
    clip_segments_to_part,
    merge_muted_segments,
)
from vods_pipeline.youtube_client import build_youtube_description


def test_merge_and_clip_muted_segments():
    raw = [
        (0, 203),
        (203, 406),
        (608, 811),
        (810, 1013),
        (10900, 11100),
    ]
    merged = merge_muted_segments(raw)
    assert merged == [(0.0, 406.0), (608.0, 1013.0), (10900.0, 11100.0)]

    part1 = clip_segments_to_part(merged, 0.0, 10800.0)
    assert part1 == [(0.0, 406.0), (608.0, 1013.0)]

    part2 = clip_segments_to_part(merged, 10800.0, 21600.0)
    assert part2 == [(100.0, 300.0)]

    part3 = clip_segments_to_part(merged, 21600.0, 25000.0)
    assert part3 == []


def test_build_timeline_slices():
    slices = build_timeline_slices(100.0, [(20.0, 45.0), (80.0, 90.0)])
    assert slices == [
        ("copy", 0.0, 20.0),
        ("mute", 20.0, 45.0),
        ("copy", 45.0, 80.0),
        ("mute", 80.0, 90.0),
        ("copy", 90.0, 100.0),
    ]


def test_youtube_description_includes_muted_ranges():
    desc = build_youtube_description(
        channel="TenzinNiznet",
        uploaded_at="2026-12-14T00:00:00Z",
        part_index=1,
        part_count=2,
        start_sec=0.0,
        end_sec=10800.0,
        muted_ranges=[(608.0, 1418.0)],
        site_domain="tenzinvods.com",
    )
    assert "Chapters:" in desc
    assert "10:08 Muted Audio (Copyright) (10:08 - 23:37)" in desc
    assert "https://tenzinvods.com" in desc


def _measure_mean_volume_db(video_path: Path, start: float, dur: float) -> float:
    res = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-ss",
            str(start),
            "-t",
            str(dur),
            "-i",
            str(video_path),
            "-af",
            "volumedetect",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    m = re.search(r"mean_volume:\s*([-0-9.]+)\s*dB", res.stderr)
    assert m is not None, f"volumedetect output missing mean_volume: {res.stderr}"
    return float(m.group(1))


def test_apply_muted_overlays_to_part_end_to_end(tmp_path: Path):
    part_mp4 = tmp_path / "part_1.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=9:size=640x360:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=9",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-g",
            "30",
            "-keyint_min",
            "30",
            "-sc_threshold",
            "0",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ac",
            "2",
            str(part_mp4),
        ],
        check=True,
    )

    apply_muted_overlays_to_part(
        part_mp4,
        [(3.0, 6.0)],
        tmp_path,
        site_domain="tenzinvods.com",
    )

    # Full decode must produce zero H.264/AAC errors
    dec = subprocess.run(
        ["ffmpeg", "-hide_banner", "-v", "error", "-i", str(part_mp4), "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    assert dec.returncode == 0
    assert dec.stderr.strip() == ""

    # Unmuted slices stay audible; muted slice is silent
    assert _measure_mean_volume_db(part_mp4, 0.5, 1.5) > -25.0
    assert _measure_mean_volume_db(part_mp4, 3.5, 2.0) < -70.0
    assert _measure_mean_volume_db(part_mp4, 7.0, 1.5) > -25.0
