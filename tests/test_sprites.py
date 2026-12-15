"""Tests for fast keyframe timeline hover preview sprite-sheet generation."""

from __future__ import annotations

import subprocess
from pathlib import Path

from vods_pipeline.sprites import generate_vod_sprites


def test_generate_vod_sprites_end_to_end(tmp_path: Path):
    src = tmp_path / "raw.mp4"
    thumbs_dir = tmp_path / "thumbs"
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
            "testsrc=duration=12:size=640x360:rate=30",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-g",
            "30",
            "-pix_fmt",
            "yuv420p",
            str(src),
        ],
        check=True,
    )

    manifest = generate_vod_sprites(
        src,
        thumbs_dir,
        "12345678",
        interval_sec=4,
        thumb_w=160,
        thumb_h=90,
        cols=2,
        rows=2,
    )
    assert manifest["ok"] is True
    assert manifest["vod_id"] == "12345678"
    assert len(manifest["sheets"]) >= 1
    assert (thumbs_dir / "sprite_12345678.json").is_file()
    assert (thumbs_dir / "sprite_12345678_001.jpg").is_file()
