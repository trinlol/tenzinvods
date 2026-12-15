"""Unit tests for peak-chat thumbnail selection and YouTube thumbnail upload."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from unittest.mock import MagicMock

from vods_pipeline.thumbnails import find_peak_chat_timestamp
from vods_pipeline.youtube_client import YouTubeClient


def test_find_peak_chat_timestamp_skips_intro_and_splits_parts(tmp_path: Path):
    # Create synthetic chat: big Starting Soon spike at t=120s, Part 1 peak at t=4200s, Part 2 peak at t=15000s
    comments = []
    for i in range(40):
        comments.append([120.0 + i * 0.2, f"u{i}", "", ["hi"]])
    for i in range(25):
        comments.append([4200.0 + i * 0.3, f"p1_{i}", "", ["LUL"]])
    for i in range(30):
        comments.append([15000.0 + i * 0.3, f"p2_{i}", "", ["POG"]])
    comments.append([19000.0, "end", "", ["gg"]])

    gz = tmp_path / "chat.json.gz"
    gz.write_bytes(gzip.compress(json.dumps({"v": 1, "comments": comments}).encode("utf-8")))

    # Part 1 (0..10800s) must skip the t=120s intro spike and pick ~4200s
    p1_peak = find_peak_chat_timestamp(gz, start_sec=0.0, end_sec=10800.0)
    assert p1_peak is not None
    assert 4195.0 <= p1_peak <= 4215.0

    # Part 2 (10800..19000s) must pick ~15000s
    p2_peak = find_peak_chat_timestamp(gz, start_sec=10800.0, end_sec=19000.0)
    assert p2_peak is not None
    assert 14995.0 <= p2_peak <= 15015.0


def test_youtube_client_set_video_thumbnail(tmp_path: Path):
    thumb = tmp_path / "thumb.jpg"
    thumb.write_bytes(b"fake-jpeg-bytes")

    service = MagicMock()
    service.thumbnails.return_value.set.return_value.execute.return_value = {"items": []}

    client = YouTubeClient(
        token_path=tmp_path / "token.json",
        client_secrets_path=tmp_path / "client_secrets.json",
        service=service,
        media_upload_factory=lambda path, mimetype=None: ("MEDIA", path, mimetype),
    )
    client.set_video_thumbnail("vid_abc", thumb)
    service.thumbnails.return_value.set.assert_called_once()
