"""Tests for opening 'STREAM STARTING' intro detection and lossless YouTube start-trim."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from vods_pipeline.intro_detector import (
    _DEFAULT_REFS_PATH,
    _load_reference_data,
    compute_best_intro_mae,
    compute_frame_intro_mae,
    detect_opening_intro_end,
)
from vods_pipeline.splitter import VideoSplitter


def test_intro_reference_templates_loaded():
    data = _load_reference_data(str(_DEFAULT_REFS_PATH))
    assert data["width"] == 160
    assert data["height"] == 90
    templates = data["templates"]
    assert set(templates.keys()) == {
        "normal1",
        "normal2",
        "normal3",
        "normal4",
        "xmas1",
        "xmas2",
        "xmas3",
    }
    # Self-match MAE must be 0.0
    assert compute_best_intro_mae(templates["xmas1"], templates) == 0.0
    assert compute_best_intro_mae(templates["normal4"], templates) == 0.0

    custom = data.get("custom_templates") or {}
    assert {"temp_head_left", "temp_head_left_ref", "temp_head_center"}.issubset(
        set(custom.keys())
    )


def test_detect_opening_intro_with_leading_and_trailing_black_screens(tmp_path: Path):
    dummy_mp4 = tmp_path / "vod.mp4"
    dummy_mp4.write_bytes(b"fake")

    # Stream starts with 210s of pure black OBS screen, then intro [210..530s],
    # then 30s trailing black screen [530..560s], then live content [560..1200s].
    def fake_mae(_video_path, ts, **_kw):
        if 210.0 <= ts < 530.0:
            return 8.5
        return 75.0

    def fake_black(_video_path, ts, **_kw):
        return ts < 210.0 or (530.0 <= ts < 560.0)

    with (
        patch("vods_pipeline.intro_detector.sample_frame_intro_mae", side_effect=fake_mae),
        patch("vods_pipeline.intro_detector.sample_frame_is_black", side_effect=fake_black),
    ):
        end_sec = detect_opening_intro_end(dummy_mp4, duration_sec=1200.0, coarse_step_sec=20.0)
    assert 559.0 <= end_sec <= 562.0

    # Black screen followed directly by live content (NO intro screen) -> must return 0.0
    def fake_mae_no_intro(_video_path, ts, **_kw):
        return 75.0

    def fake_black_only(_video_path, ts, **_kw):
        return ts < 60.0

    with (
        patch("vods_pipeline.intro_detector.sample_frame_intro_mae", side_effect=fake_mae_no_intro),
        patch("vods_pipeline.intro_detector.sample_frame_is_black", side_effect=fake_black_only),
    ):
        end_sec_none = detect_opening_intro_end(dummy_mp4, duration_sec=1200.0, coarse_step_sec=20.0)
    assert end_sec_none == 0.0


def test_custom_intro_templates_match_and_reject_black_frame():
    data = _load_reference_data(str(_DEFAULT_REFS_PATH))
    w, h = int(data["width"]), int(data["height"])

    # Pure black frame must stay far above threshold so dark scenes never false-trigger
    black_rgb = bytes(w * h * 3)
    assert compute_frame_intro_mae(black_rgb, data) > 50.0

    # Painting any custom template ROI into a blank RGB frame must yield MAE 0.0
    for key in ("temp_head_left", "temp_head_left_ref", "temp_head_center"):
        entry = data["custom_templates"][key]
        buf = bytearray(w * h * 3)
        vec = entry["vector"]
        idx = 0
        for x0, x1, y0, y1 in entry["rois"]:
            for y in range(int(y0), int(y1)):
                for x in range(int(x0), int(x1)):
                    off = (y * w + x) * 3
                    buf[off] = vec[idx]
                    buf[off + 1] = vec[idx + 1]
                    buf[off + 2] = vec[idx + 2]
                    idx += 3
        assert compute_frame_intro_mae(bytes(buf), data) == 0.0


def test_detect_opening_intro_end_strictly_at_start_and_never_midstream(tmp_path: Path):
    dummy_mp4 = tmp_path / "vod.mp4"
    dummy_mp4.write_bytes(b"fake")

    # Case 1: Stream starts with intro [0 .. 74s], switches to live [74 .. 300s],
    # and even if intro reappeared at [200 .. 240s], only the opening intro (74s) is detected.
    def fake_mae_with_opening(video_path, ts, **_kw):
        if ts < 74.0:
            return 4.2
        if 200.0 <= ts <= 240.0:
            return 4.1
        return 62.0

    with patch("vods_pipeline.intro_detector.sample_frame_intro_mae", side_effect=fake_mae_with_opening):
        end_sec = detect_opening_intro_end(dummy_mp4, duration_sec=300.0, coarse_step_sec=20.0)
    assert 73.5 <= end_sec <= 75.0

    # Case 2: Stream does NOT start with intro screen -> returns 0.0 immediately,
    # even if intro screen appears later at [90 .. 180s]!
    def fake_mae_midstream_only(video_path, ts, **_kw):
        if 90.0 <= ts <= 180.0:
            return 3.8
        return 65.0

    with patch("vods_pipeline.intro_detector.sample_frame_intro_mae", side_effect=fake_mae_midstream_only):
        end_sec_none = detect_opening_intro_end(dummy_mp4, duration_sec=300.0, coarse_step_sec=20.0)
    assert end_sec_none == 0.0


def test_splitter_trim_start_sec_cuts_opening_intro_once(tmp_path: Path):
    raw = tmp_path / "raw.mp4"
    raw.write_bytes(b"x" * 2000)
    out_dir = tmp_path / "out"

    def fake_run(cmd, **_kwargs):
        if cmd[0] == "ffprobe":
            return subprocess.CompletedProcess(cmd, 0, stdout="25115.0\n", stderr="")
        (out_dir / "part_000.mp4").write_bytes(b"p0")
        (out_dir / "part_001.mp4").write_bytes(b"p1")
        (out_dir / "part_002.mp4").write_bytes(b"p2")
        (out_dir / "parts.csv").write_text(
            "part_000.mp4,0.000,10800.000\n"
            "part_001.mp4,10800.000,21600.000\n"
            "part_002.mp4,21600.000,24006.000\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    disk_ok = type("Usage", (), {"total": 10**9, "used": 0, "free": 10**9})()
    with (
        patch("vods_pipeline.splitter.subprocess.run", side_effect=fake_run) as mock_run,
        patch("vods_pipeline.splitter.shutil.disk_usage", return_value=disk_ok),
    ):
        splitter = VideoSplitter()
        res = splitter.split_video(raw, out_dir, trim_start_sec=1109.0)

    ffmpeg_cmd = mock_run.call_args_list[1][0][0]
    ss_idx = ffmpeg_cmd.index("-ss")
    i_idx = ffmpeg_cmd.index("-i")
    assert ss_idx < i_idx
    assert ffmpeg_cmd[ss_idx + 1] == "1109.000"
    assert res.parts[0].start_sec == pytest.approx(1109.0)
    assert res.parts[0].end_sec == pytest.approx(11909.0)
    assert res.parts[2].end_sec == pytest.approx(25115.0)
