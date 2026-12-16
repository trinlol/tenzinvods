"""Unit tests for vods_pipeline.twitch and vods_pipeline.splitter."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from vods_pipeline.splitter import (
    InsufficientDiskSpaceError,
    SplitterError,
    VideoSplitter,
    parse_parts_csv,
    probe_duration,
)
from vods_pipeline.twitch import (
    TWITCH_MATCH_FILTER,
    TwitchClient,
    TwitchDiscoveryError,
    TwitchDownloadError,
    normalize_vod_id,
    parse_vod_metadata,
    parse_ytdlp_json_lines,
)


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(
        args=["cmd"], returncode=returncode, stdout=stdout, stderr=stderr
    )


class TestTwitchDiscovery:
    def test_normalize_vod_id_strips_v_prefix(self):
        assert normalize_vod_id("v2953075682") == "2953075682"
        assert normalize_vod_id("2953075682") == "2953075682"
        assert normalize_vod_id("  v12345  ") == "12345"

    def test_parse_vod_metadata_skips_live_and_non_archive(self):
        live_entry = {
            "id": "v999999",
            "title": "Live Now!",
            "is_live": True,
            "live_status": "is_live",
        }
        post_live_entry = {
            "id": "v888888",
            "title": "Processing...",
            "is_live": False,
            "live_status": "post_live",
        }
        playlist_entry = {
            "_type": "playlist",
            "id": "tenzinniznet",
            "live_status": "was_live",
        }
        assert parse_vod_metadata(live_entry) is None
        assert parse_vod_metadata(post_live_entry) is None
        assert parse_vod_metadata(playlist_entry) is None

    def test_extract_game_prefers_game_over_just_chatting_intro(self):
        from vods_pipeline.twitch import _extract_game

        # 1) Pure Just Chatting
        assert _extract_game({
            "chapters": [{"title": "Just Chatting", "start_time": 0, "end_time": 18000}]
        }) == "Just Chatting"

        # 2) 1.5h Just Chatting intro + 2h Minecraft -> Minecraft
        assert _extract_game({
            "chapters": [
                {"title": "Just Chatting", "start_time": 0, "end_time": 5400},
                {"title": "Minecraft", "start_time": 5400, "end_time": 12600},
            ]
        }) == "Minecraft"

        # 3) Mainly Just Chatting (4h Just Chatting + 15m brief game check) -> Just Chatting
        assert _extract_game({
            "chapters": [
                {"title": "Just Chatting", "start_time": 0, "end_time": 14400},
                {"title": "GeoGuessr", "start_time": 14400, "end_time": 15300},
            ]
        }) == "Just Chatting"

    def test_parse_vod_metadata_extracts_seed_vod_fields(self):
        raw = {
            "id": "v2953075682",
            "uploader_id": "TenzinNiznet",
            "title": "Small changes may go unnoticed today",
            "categories": ["Just Chatting"],
            "timestamp": 1796754600,
            "duration": 22541,
            "view_count": 14089,
            "webpage_url": "https://www.twitch.tv/videos/2953075682",
            "live_status": "was_live",
            "is_live": False,
            "thumbnail": "https://static-cdn.jtvnw.net/cf_vods/thumb.jpg",
        }
        vod = parse_vod_metadata(raw)
        assert vod is not None
        assert vod.vod_id == "2953075682"
        assert vod.channel == "TenzinNiznet"
        assert vod.title == "Small changes may go unnoticed today"
        assert vod.game == "Just Chatting"
        assert vod.duration_sec == 22541.0
        assert vod.view_count == 14089
        assert vod.twitch_url == "https://www.twitch.tv/videos/2953075682"
        assert vod.uploaded_at.endswith("Z")

    def test_parse_ytdlp_json_lines_deduplicates_and_filters(self):
        lines = "\n".join(
            [
                "WARNING: some noise",
                json.dumps(
                    {
                        "id": "v2953075682",
                        "title": "Completed Stream",
                        "live_status": "was_live",
                        "is_live": False,
                        "duration": 22541,
                        "upload_date": "20261208",
                    }
                ),
                json.dumps(
                    {
                        "id": "v2953075682",
                        "title": "Duplicate",
                        "live_status": "was_live",
                        "is_live": False,
                    }
                ),
                json.dumps(
                    {
                        "id": "v999",
                        "title": "Currently Live",
                        "live_status": "is_live",
                        "is_live": True,
                    }
                ),
            ]
        )
        vods = parse_ytdlp_json_lines(lines, default_channel="TenzinNiznet")
        assert len(vods) == 1
        assert vods[0].vod_id == "2953075682"
        assert vods[0].channel == "TenzinNiznet"
        assert vods[0].uploaded_at == "2026-12-08T00:00:00Z"

    def test_discover_archives_uses_match_filter_and_archives_url(self):
        payload = json.dumps(
            {
                "id": "2953075682",
                "title": "Archive 1",
                "live_status": "was_live",
                "is_live": False,
                "duration": 3600,
            }
        )
        with patch("vods_pipeline.twitch.subprocess.run", return_value=_completed(stdout=payload)) as mock_run:
            client = TwitchClient(ytdlp_bin="/usr/bin/yt-dlp")
            vods = client.discover_archives("TenzinNiznet", max_items=5)

        assert len(vods) == 1
        assert vods[0].vod_id == "2953075682"
        cmd = mock_run.call_args[0][0]
        assert cmd[0] == "/usr/bin/yt-dlp"
        assert "--match-filter" in cmd
        assert TWITCH_MATCH_FILTER in cmd
        assert "--playlist-end" in cmd
        assert "5" in cmd
        assert cmd[-1] == "https://www.twitch.tv/TenzinNiznet/videos?filter=archives&sort=time"

    def test_discover_archives_raises_on_hard_failure(self):
        with patch(
            "vods_pipeline.twitch.subprocess.run",
            return_value=_completed(stderr="ERROR: network unreachable", returncode=1),
        ):
            client = TwitchClient(ytdlp_bin="yt-dlp")
            with pytest.raises(TwitchDiscoveryError):
                client.discover_archives("TenzinNiznet")

    def test_fetch_vod_metadata_supports_seed_vod(self):
        payload = json.dumps(
            {
                "id": "2953075682",
                "title": "Seed VOD",
                "live_status": "was_live",
                "is_live": False,
                "duration": 22541,
            }
        )
        with patch("vods_pipeline.twitch.subprocess.run", return_value=_completed(stdout=payload)) as mock_run:
            client = TwitchClient(ytdlp_bin="yt-dlp")
            vod = client.fetch_vod_metadata("2953075682", channel="TenzinNiznet")

        assert vod is not None
        assert vod.vod_id == "2953075682"
        cmd = mock_run.call_args[0][0]
        assert cmd[-1] == "https://www.twitch.tv/videos/2953075682"

    def test_download_vod_runs_expected_flags_and_copies_thumbnail(self, tmp_path: Path):
        staging = tmp_path / "staging" / "2953075682"
        thumbs = tmp_path / "thumbs"

        def fake_run(cmd, **_kwargs):
            staging.mkdir(parents=True, exist_ok=True)
            if cmd[1] == "videodownload":
                (staging / "raw.mp4").write_bytes(b"mp4-bytes")
            elif "--write-thumbnail" in cmd:
                (staging / "raw.jpg").write_bytes(b"jpg-bytes")
            return _completed()

        with patch("vods_pipeline.twitch.subprocess.run", side_effect=fake_run) as mock_run:
            client = TwitchClient(ytdlp_bin="yt-dlp", twitch_downloader_bin="TwitchDownloaderCLI")
            result = client.download_vod("2953075682", staging, thumbs_dir=thumbs)

        video_cmd = mock_run.call_args_list[0][0][0]
        assert video_cmd[0] == "TwitchDownloaderCLI"
        assert video_cmd[1] == "videodownload"
        assert "-u" in video_cmd and "2953075682" in video_cmd
        assert "--collision" in video_cmd and "Overwrite" in video_cmd
        assert result.video_path == staging / "raw.mp4"
        assert result.thumbnail_path == thumbs / "2953075682.jpg"
        assert result.thumbnail_path.read_bytes() == b"jpg-bytes"

    def test_download_chat_compacts_emotes_and_writes_gzip(self, tmp_path: Path):
        import gzip
        import json

        staging = tmp_path / "staging" / "2953075682"
        chats = tmp_path / "chats"

        sample_raw = {
            "comments": [
                {
                    "content_offset_seconds": 25.5,
                    "commenter": {"display_name": "ViewerB"},
                    "message": {
                        "user_color": "#00FF00",
                        "fragments": [
                            {"text": "nice ", "emoticon": None},
                            {"text": "LUL", "emoticon": {"emoticon_id": "425618"}},
                        ],
                    },
                },
                {
                    "content_offset_seconds": 10.0,
                    "commenter": {"display_name": "ViewerA"},
                    "message": {"user_color": "#FF4500", "body": "hello"},
                },
            ]
        }

        def fake_run(cmd, **_kwargs):
            staging.mkdir(parents=True, exist_ok=True)
            (staging / "chat_raw.json").write_text(json.dumps(sample_raw), encoding="utf-8")
            return _completed()

        with patch("vods_pipeline.twitch.subprocess.run", side_effect=fake_run) as mock_run:
            client = TwitchClient(twitch_downloader_bin="TwitchDownloaderCLI")
            dest = client.download_chat("2953075682", staging, chats_dir=chats)

        cmd = mock_run.call_args[0][0]
        assert cmd[0] == "TwitchDownloaderCLI"
        assert cmd[1] == "chatdownload"
        assert dest == chats / "2953075682.json.gz"
        assert dest.is_file()
        assert not (staging / "chat_raw.json").exists()

        data = json.loads(gzip.decompress(dest.read_bytes()).decode("utf-8"))
        assert data["v"] == 1
        assert data["vod_id"] == "2953075682"
        assert data["count"] == 2
        assert data["comments"][0] == [10.0, "ViewerA", "#FF4500", ["hello"]]
        assert data["comments"][1] == [25.5, "ViewerB", "#00FF00", ["nice ", ["425618", "LUL"]]]

    def test_download_vod_raises_when_raw_mp4_missing(self, tmp_path: Path):
        with patch("vods_pipeline.twitch.subprocess.run", return_value=_completed()):
            client = TwitchClient(ytdlp_bin="yt-dlp")
            with pytest.raises(TwitchDownloadError):
                client.download_vod("2953075682", tmp_path / "staging")


class TestVideoSplitter:
    def test_probe_duration_parses_float(self, tmp_path: Path):
        raw = tmp_path / "raw.mp4"
        raw.write_bytes(b"video")
        with patch("vods_pipeline.splitter.subprocess.run", return_value=_completed(stdout="22541.500\n")):
            assert probe_duration(raw) == pytest.approx(22541.5)

    def test_exact_three_hour_vod_stays_single_part(self, tmp_path: Path):
        """Strict 3-hour boundary: 10800s <= 10800s stays 1 part without -f segment."""
        raw = tmp_path / "raw.mp4"
        raw.write_bytes(b"x" * 1000)
        out_dir = tmp_path / "out"

        def fake_run(cmd, **_kwargs):
            if cmd[0] == "ffprobe":
                return _completed(stdout="10800.0\n")
            out_path = Path(cmd[-1])
            out_path.write_bytes(b"faststart-mp4")
            return _completed()

        disk_ok = type("Usage", (), {"total": 10**9, "used": 0, "free": 10**9})()
        with (
            patch("vods_pipeline.splitter.subprocess.run", side_effect=fake_run) as mock_run,
            patch("vods_pipeline.splitter.shutil.disk_usage", return_value=disk_ok),
        ):
            splitter = VideoSplitter()
            result = splitter.split_video(raw, out_dir)

        assert result.was_segmented is False
        assert len(result.parts) == 1
        assert result.parts[0].part_index == 1
        assert result.parts[0].part_count == 1
        assert result.parts[0].start_sec == 0.0
        assert result.parts[0].end_sec == pytest.approx(10800.0)
        assert result.parts[0].duration_sec == pytest.approx(10800.0)
        ffmpeg_cmd = mock_run.call_args_list[1][0][0]
        assert "-f" not in ffmpeg_cmd
        assert "-c" in ffmpeg_cmd and "copy" in ffmpeg_cmd
        assert "-movflags" in ffmpeg_cmd and "+faststart" in ffmpeg_cmd

    def test_over_three_hours_by_one_second_splits_into_two_parts(self, tmp_path: Path):
        """Strict 3-hour boundary: 10801s > 10800s splits into 2 parts at 3 hours."""
        raw = tmp_path / "raw.mp4"
        raw.write_bytes(b"x" * 1000)
        out_dir = tmp_path / "out"

        def fake_run(cmd, **_kwargs):
            if cmd[0] == "ffprobe":
                return _completed(stdout="10801.0\n")
            (out_dir / "part_000.mp4").write_bytes(b"p0")
            (out_dir / "part_001.mp4").write_bytes(b"p1")
            (out_dir / "parts.csv").write_text(
                "part_000.mp4,0.000,10800.000\n"
                "part_001.mp4,10800.000,10801.000\n",
                encoding="utf-8",
            )
            return _completed()

        disk_ok = type("Usage", (), {"total": 10**9, "used": 0, "free": 10**9})()
        with (
            patch("vods_pipeline.splitter.subprocess.run", side_effect=fake_run) as mock_run,
            patch("vods_pipeline.splitter.shutil.disk_usage", return_value=disk_ok),
        ):
            splitter = VideoSplitter()
            result = splitter.split_video(raw, out_dir)

        assert result.was_segmented is True
        assert len(result.parts) == 2
        assert [p.part_index for p in result.parts] == [1, 2]
        assert all(p.part_count == 2 for p in result.parts)
        ffmpeg_cmd = mock_run.call_args_list[1][0][0]
        assert "-f" in ffmpeg_cmd and "segment" in ffmpeg_cmd
        assert "-segment_time" in ffmpeg_cmd and "10800" in ffmpeg_cmd

    def test_long_vod_splits_into_three_parts_with_parts_csv(self, tmp_path: Path):
        """AE1: 22541s (6h15m41s) splits into 3 parts via -c copy and parses parts.csv."""
        raw = tmp_path / "raw.mp4"
        raw.write_bytes(b"x" * 2000)
        out_dir = tmp_path / "out"

        def fake_run(cmd, **_kwargs):
            if cmd[0] == "ffprobe":
                return _completed(stdout="22541.0\n")
            (out_dir / "part_000.mp4").write_bytes(b"p0")
            (out_dir / "part_001.mp4").write_bytes(b"p1")
            (out_dir / "part_002.mp4").write_bytes(b"p2")
            (out_dir / "parts.csv").write_text(
                "part_000.mp4,0.000,10800.500\n"
                "part_001.mp4,10800.500,21601.000\n"
                "part_002.mp4,21601.000,22541.000\n",
                encoding="utf-8",
            )
            return _completed()

        disk_ok = type("Usage", (), {"total": 10**9, "used": 0, "free": 10**9})()
        with (
            patch("vods_pipeline.splitter.subprocess.run", side_effect=fake_run) as mock_run,
            patch("vods_pipeline.splitter.shutil.disk_usage", return_value=disk_ok),
        ):
            splitter = VideoSplitter()
            result = splitter.split_video(raw, out_dir)

        assert result.was_segmented is True
        assert len(result.parts) == 3
        assert [p.part_index for p in result.parts] == [1, 2, 3]
        assert all(p.part_count == 3 for p in result.parts)
        assert result.parts[0].start_sec == pytest.approx(0.0)
        assert result.parts[0].end_sec == pytest.approx(10800.5)
        assert result.parts[2].end_sec == pytest.approx(22541.0)
        assert result.parts[2].duration_sec == pytest.approx(940.0)

        ffmpeg_cmd = mock_run.call_args_list[1][0][0]
        assert "-c" in ffmpeg_cmd and "copy" in ffmpeg_cmd
        assert "-map" in ffmpeg_cmd and "0:v:0" in ffmpeg_cmd and "0:a:0" in ffmpeg_cmd
        assert "-avoid_negative_ts" in ffmpeg_cmd and "make_zero" in ffmpeg_cmd
        assert "-f" in ffmpeg_cmd and "segment" in ffmpeg_cmd
        assert "-segment_time" in ffmpeg_cmd and "10800" in ffmpeg_cmd
        assert "-reset_timestamps" in ffmpeg_cmd and "1" in ffmpeg_cmd
        assert "-segment_format_options" in ffmpeg_cmd and "movflags=+faststart" in ffmpeg_cmd
        assert "-segment_list" in ffmpeg_cmd

    def test_insufficient_disk_space_raises_and_preserves_raw(self, tmp_path: Path):
        raw = tmp_path / "raw.mp4"
        raw.write_bytes(b"x" * 1000)
        out_dir = tmp_path / "out"

        disk_low = type("Usage", (), {"total": 10**6, "used": 998000, "free": 2000})()
        with (
            patch("vods_pipeline.splitter.subprocess.run", return_value=_completed(stdout="22541.0\n")),
            patch("vods_pipeline.splitter.shutil.disk_usage", return_value=disk_low),
        ):
            splitter = VideoSplitter()
            with pytest.raises(InsufficientDiskSpaceError):
                splitter.split_video(raw, out_dir)

        assert raw.exists()

    def test_split_failure_preserves_raw_file(self, tmp_path: Path):
        raw = tmp_path / "raw.mp4"
        raw.write_bytes(b"x" * 1000)
        out_dir = tmp_path / "out"

        def fake_run(cmd, **_kwargs):
            if cmd[0] == "ffprobe":
                return _completed(stdout="22541.0\n")
            return _completed(stderr="muxing failed", returncode=1)

        disk_ok = type("Usage", (), {"total": 10**9, "used": 0, "free": 10**9})()
        with (
            patch("vods_pipeline.splitter.subprocess.run", side_effect=fake_run),
            patch("vods_pipeline.splitter.shutil.disk_usage", return_value=disk_ok),
        ):
            splitter = VideoSplitter()
            with pytest.raises(SplitterError):
                splitter.split_video(raw, out_dir)

        assert raw.exists()

    def test_parse_parts_csv_rejects_empty_segment(self, tmp_path: Path):
        (tmp_path / "part_000.mp4").write_bytes(b"")
        csv_path = tmp_path / "parts.csv"
        csv_path.write_text("part_000.mp4,0.0,100.0\n", encoding="utf-8")
        with pytest.raises(SplitterError):
            parse_parts_csv(csv_path, tmp_path)


def test_compact_chat_data_preserves_badges_and_omits_empty():
    from vods_pipeline.twitch import compact_chat_data

    raw = {
        "comments": [
            {
                "content_offset_seconds": 12.5,
                "commenter": {"display_name": "ModUser"},
                "message": {
                    "user_color": "#00FF00",
                    "user_badges": [
                        {"_id": "moderator", "version": "1"},
                        {"_id": "subscriber", "version": "12"},
                        {"_id": "moderator", "version": "1"},
                    ],
                    "fragments": [{"text": "hello chat"}],
                },
            },
            {
                "content_offset_seconds": 5.0,
                "commenter": {"display_name": "NormalUser"},
                "message": {
                    "user_color": "#FFFFFF",
                    "user_badges": [],
                    "fragments": [{"text": "first"}],
                },
            },
        ]
    }
    compact = compact_chat_data(raw, "v12345")
    assert compact["vod_id"] == "12345"
    assert compact["count"] == 2
    # Sorted by timestamp: NormalUser (5.0) has no 5th badge element; ModUser (12.5) has deduped badges
    assert compact["comments"][0] == [5.0, "NormalUser", "#FFFFFF", ["first"]]
    assert compact["comments"][1] == [
        12.5,
        "ModUser",
        "#00FF00",
        ["hello chat"],
        ["moderator/1", "subscriber/12"],
    ]
