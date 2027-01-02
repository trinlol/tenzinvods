"""Unit tests for vods_pipeline.youtube_client and vods_pipeline.auth_youtube."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from vods_pipeline.youtube_client import (
    QuotaExceededError,
    UploadRejectedError,
    YouTubeClient,
    build_youtube_description,
    format_timecode,
    format_youtube_title,
    next_quota_reset_utc,
    persist_credentials,
)


class FakeHttpError(Exception):
    """Lightweight stand-in for googleapiclient.errors.HttpError."""

    def __init__(self, status: int, reason: str, message: str = "API error"):
        super().__init__(message)
        self.resp = type("Resp", (), {"status": status})()
        self.content = json.dumps(
            {
                "error": {
                    "code": status,
                    "message": message,
                    "errors": [{"reason": reason, "message": message}],
                }
            }
        ).encode("utf-8")


class TestFormattingAndQuotaHelpers:
    def test_format_youtube_title_single_part_omits_part_suffix(self):
        assert (
            format_youtube_title(
                "TenzinNiznet", "2026-12-08T18:30:00Z", part_index=1, part_count=1
            )
            == "TenzinNiznet Twitch LIVE VOD - 8 December 2026"
        )
        assert (
            format_youtube_title(
                "TenzinNiznet", "", part_index=1, part_count=1, vod_id="2953075682"
            )
            == "TenzinNiznet Twitch LIVE VOD - 2953075682"
        )
        long_channel = "A" * 120
        formatted = format_youtube_title(
            long_channel, "2026-12-08T18:30:00Z", part_index=1, part_count=1
        )
        assert len(formatted) == 100
        assert "Part" not in formatted
        assert formatted.endswith("...")

    def test_format_youtube_title_multipart_and_100_char_limit(self):
        assert (
            format_youtube_title(
                "TenzinNiznet", "2026-12-08T18:30:00Z", part_index=1, part_count=3
            )
            == "TenzinNiznet Twitch LIVE VOD - 8 December 2026 Part 1"
        )
        assert (
            format_youtube_title(
                "TenzinNiznet", "2026-12-08T18:30:00Z", part_index=2, part_count=3
            )
            == "TenzinNiznet Twitch LIVE VOD - 8 December 2026 Part 2"
        )
        assert (
            format_youtube_title(
                "TenzinNiznet", "2026-12-08T18:30:00Z", part_index=3, part_count=3
            )
            == "TenzinNiznet Twitch LIVE VOD - 8 December 2026 Part 3"
        )
        assert (
            format_youtube_title(
                "TenzinNiznet", "", part_index=2, part_count=3, vod_id="2953075682"
            )
            == "TenzinNiznet Twitch LIVE VOD - 2953075682 Part 2"
        )

        long_channel = "VeryLongChannelName_" * 6
        formatted = format_youtube_title(
            long_channel, "2026-12-08T18:30:00Z", part_index=2, part_count=3
        )
        assert len(formatted) <= 100
        assert formatted.endswith(" Part 2")
        assert "..." in formatted

    def test_format_youtube_title_full_date_and_stream_title_in_description(self):
        # Stream title is omitted from YouTube title and placed in description instead
        assert (
            format_youtube_title(
                "TenzinNiznet",
                "2026-12-31T18:30:00Z",
                part_index=1,
                part_count=1,
                stream_title="Short Cozy Stream <3",
            )
            == "TenzinNiznet Twitch LIVE VOD - 31 December 2026"
        )
        assert (
            format_youtube_title(
                "TenzinNiznet",
                "2026-12-12T19:53:50Z",
                part_index=2,
                part_count=3,
                stream_title="Some super long stream title",
            )
            == "TenzinNiznet Twitch LIVE VOD - 12 December 2026 Part 2"
        )

    def test_format_timecode_and_clean_description(self):
        assert format_timecode(22541) == "06:15:41"
        desc = build_youtube_description(
            channel="TenzinNiznet",
            uploaded_at="2026-12-08T18:30:00Z",
            part_index=2,
            part_count=3,
            start_sec=10800,
            end_sec=21600,
            stream_title="Small changes may go unnoticed today",
            intro_end_sec=957,
            other_parts=[
                {"part_index": 1, "youtube_id": "ytPart1"},
                {"part_index": 2, "youtube_id": "ytPart2"},
                {"part_index": 3, "youtube_url": "https://www.youtube.com/watch?v=ytPart3"},
            ],
        )
        assert desc.splitlines()[0] == "TenzinNiznet VOD Archive"
        assert "Small changes may go unnoticed today" in desc
        assert "Date streamed: 8 December 2026" in desc
        assert "Other parts:" in desc
        assert "Part 1: https://www.youtube.com/watch?v=ytPart1" in desc
        assert "Part 2:" not in desc
        assert "Part 3: https://www.youtube.com/watch?v=ytPart3" in desc
        assert "Part: 2/3" not in desc
        assert "Timestamps:" not in desc
        assert "Category:" not in desc
        assert "Title:" not in desc

    def test_description_part1_intro_timestamps_untrimmed(self):
        desc = build_youtube_description(
            channel="TenzinNiznet",
            uploaded_at="2026-12-13T18:30:00Z",
            part_index=1,
            part_count=3,
            start_sec=0,
            end_sec=10800,
            stream_title="Not everything deserves your energy",
            intro_end_sec=957,
        )
        assert "Chapters:" in desc
        assert "0:00 Intro" in desc
        assert "15:57 Stream starts" in desc

    def test_description_part1_intro_timestamps_already_trimmed(self):
        desc = build_youtube_description(
            channel="TenzinNiznet",
            uploaded_at="2026-12-13T18:30:00Z",
            part_index=1,
            part_count=3,
            start_sec=957,
            end_sec=11757,
            stream_title="Not everything deserves your energy",
            intro_end_sec=957,
        )
        assert "Chapters:" not in desc
        assert "Intro" not in desc

    def test_next_quota_reset_utc_returns_after_midnight_pt(self):
        # 2026-12-09T20:00:00Z is 12:00 PST (UTC-8); next 00:05 PST is 2026-12-10T08:05:00Z
        now = datetime(2026, 12, 9, 20, 0, 0, tzinfo=timezone.utc)
        reset = next_quota_reset_utc(now)
        parsed = datetime.strptime(reset, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
        assert parsed > now
        assert reset == "2026-12-10T08:05:00Z"

    def test_persist_credentials_writes_json_atomically(self, tmp_path: Path):
        token_path = tmp_path / "secrets" / "token.json"
        creds = MagicMock()
        creds.to_json.return_value = '{"token": "abc", "refresh_token": "xyz"}'
        persist_credentials(creds, token_path)
        assert (
            json.loads(token_path.read_text(encoding="utf-8"))["refresh_token"] == "xyz"
        )


class TestYouTubeClientUploadAndSync:
    def _make_client(self, tmp_path: Path, service, sleeps: list[float]):
        return YouTubeClient(
            token_path=tmp_path / "token.json",
            service=service,
            sleep_fn=sleeps.append,
            media_upload_factory=lambda *args, **kwargs: {
                "args": args,
                "kwargs": kwargs,
            },
        )

    def test_resumable_upload_retries_503_and_maps_private_pending(
        self, tmp_path: Path
    ):
        """AE3: Retry transient 503 and map forced private -> private_pending."""
        video = tmp_path / "part_000.mp4"
        video.write_bytes(b"video-bytes")

        req = MagicMock()
        req.next_chunk.side_effect = [
            (MagicMock(), None),
            FakeHttpError(503, "backendError", "Service Unavailable"),
            (None, {"id": "yt_abc123", "status": {"privacyStatus": "private"}}),
        ]
        service = MagicMock()
        service.videos.return_value.insert.return_value = req
        sleeps: list[float] = []

        client = self._make_client(tmp_path, service, sleeps)
        result = client.upload_video(
            video,
            channel="TenzinNiznet",
            uploaded_at="2026-12-08T18:30:00Z",
            privacy_status="unlisted",
            part_index=1,
            part_count=3,
        )

        assert result.youtube_id == "yt_abc123"
        assert result.youtube_url == "https://www.youtube.com/watch?v=yt_abc123"
        assert result.privacy_status == "private"
        assert result.part_state == "private_pending"
        assert sleeps == [1.0]

        insert_kwargs = service.videos.return_value.insert.call_args.kwargs
        assert (
            insert_kwargs["body"]["snippet"]["title"]
            == "TenzinNiznet Twitch LIVE VOD - 8 December 2026 Part 1"
        )
        assert insert_kwargs["media_body"]["kwargs"]["chunksize"] == 16 * 1024 * 1024
        assert insert_kwargs["media_body"]["kwargs"]["resumable"] is True

    def test_resumable_upload_maps_unlisted_to_ready(self, tmp_path: Path):
        video = tmp_path / "part_000.mp4"
        video.write_bytes(b"video-bytes")

        req = MagicMock()
        req.next_chunk.return_value = (
            None,
            {"id": "yt_ready1", "status": {"privacyStatus": "unlisted"}},
        )
        service = MagicMock()
        service.videos.return_value.insert.return_value = req

        client = self._make_client(tmp_path, service, [])
        result = client.upload_video(
            video, title="Short VOD", part_index=1, part_count=1
        )
        assert result.part_state == "ready"
        assert result.privacy_status == "unlisted"

    def test_upload_quota_exceeded_raises_with_retry_after(self, tmp_path: Path):
        """AE4: HTTP 403 quotaExceeded raises QuotaExceededError with UTC retry_after."""
        video = tmp_path / "part_001.mp4"
        video.write_bytes(b"video-bytes")

        req = MagicMock()
        req.next_chunk.side_effect = FakeHttpError(
            403,
            "quotaExceeded",
            "The request cannot be completed because you have exceeded your quota.",
        )
        service = MagicMock()
        service.videos.return_value.insert.return_value = req

        client = self._make_client(tmp_path, service, [])
        with pytest.raises(QuotaExceededError) as exc_info:
            client.upload_video(video, title="Stream", part_index=2, part_count=3)

        assert exc_info.value.retry_after.endswith("Z")
        assert exc_info.value.reason == "quotaExceeded"

    def test_upload_rejected_non_retriable_raises_immediately(self, tmp_path: Path):
        video = tmp_path / "part_000.mp4"
        video.write_bytes(b"video-bytes")

        req = MagicMock()
        req.next_chunk.side_effect = FakeHttpError(
            400,
            "videoLengthExceeded",
            "Video exceeds 15 minutes for unverified account",
        )
        service = MagicMock()
        service.videos.return_value.insert.return_value = req
        sleeps: list[float] = []

        client = self._make_client(tmp_path, service, sleeps)
        with pytest.raises(UploadRejectedError):
            client.upload_video(video, title="Stream")
        assert sleeps == []

    def test_fetch_privacy_statuses_chunks_65_ids_into_50_and_15(self, tmp_path: Path):
        ids = [f"yt_{i:03d}" for i in range(65)]
        calls: list[list[str]] = []

        def fake_list(*, part, id):
            assert part == "status"
            batch = id.split(",")
            calls.append(batch)
            resp = {
                "items": [
                    {
                        "id": vid,
                        "status": {
                            "privacyStatus": "unlisted" if idx % 2 == 0 else "private"
                        },
                    }
                    for idx, vid in enumerate(batch)
                ]
            }
            req = MagicMock()
            req.execute.return_value = resp
            return req

        service = MagicMock()
        service.videos.return_value.list.side_effect = fake_list

        client = self._make_client(tmp_path, service, [])
        statuses = client.fetch_privacy_statuses(ids)

        assert len(calls) == 2
        assert len(calls[0]) == 50
        assert len(calls[1]) == 15
        assert len(statuses) == 65
        assert statuses["yt_000"] == "unlisted"
        assert statuses["yt_001"] == "private"


def test_auth_youtube_cli_defaults_and_overrides(monkeypatch, tmp_path: Path):
    from vods_pipeline.auth_youtube import parse_args

    monkeypatch.setenv("SECRETS_DIR", str(tmp_path / "secrets"))
    args = parse_args(["--port", "8081"])
    assert args.port == 8081
    assert args.host == "0.0.0.0"
    assert Path(args.client_secrets) == tmp_path / "secrets" / "client_secrets.json"
    assert Path(args.token_path) == tmp_path / "secrets" / "token.json"


def test_monthly_playlist_create_and_insert(tmp_path: Path):
    from vods_pipeline.youtube_client import format_month_playlist_title

    assert (
        format_month_playlist_title("2026-12-12T19:53:50Z")
        == "December 2026 - TenzinNiznet VOD Archive"
    )
    assert (
        format_month_playlist_title("2027-01-03T04:00:00Z")
        == "January 2027 - TenzinNiznet VOD Archive"
    )

    service = MagicMock()
    service.playlists.return_value.list.return_value.execute.return_value = {
        "items": []
    }
    service.playlists.return_value.insert.return_value.execute.return_value = {
        "id": "PL_DEC_2026"
    }
    service.playlistItems.return_value.insert.return_value.execute.return_value = {
        "id": "PLI_1"
    }

    client = YouTubeClient(
        token_path=tmp_path / "token.json",
        client_secrets_path=tmp_path / "client_secrets.json",
        service=service,
    )
    pl_id = client.add_video_to_monthly_playlist("vid_01", "2026-12-12T19:53:50Z")
    assert pl_id == "PL_DEC_2026"
    pl_id2 = client.add_video_to_monthly_playlist("vid_02", "2026-12-13T19:53:50Z")
    assert pl_id2 == "PL_DEC_2026"
    assert service.playlists.return_value.insert.call_count == 1
    assert service.playlistItems.return_value.insert.call_count == 2
    insert_kwargs = service.playlists.return_value.insert.call_args.kwargs
    assert insert_kwargs["body"]["status"]["privacyStatus"] == "public"


def test_clip_chapters_to_part_and_youtube_description():
    from vods_pipeline.youtube_client import (
        build_youtube_description,
        clip_chapters_to_part,
    )

    vod_chapters = [
        {"start_sec": 0.0, "end_sec": 100.0, "title": "Just Chatting"},
        {"start_sec": 100.0, "end_sec": 105.0, "title": "Brief Glitched Category"},
        {"start_sec": 105.0, "end_sec": 2033.0, "title": "GTA 6"},
        {"start_sec": 2033.0, "end_sec": 12000.0, "title": "Arc Raiders"},
    ]

    # With 29s chat_offset and 0s start trim on Part 1 [0 .. 10800]
    part1 = clip_chapters_to_part(vod_chapters, 0.0, 10800.0, chat_offset_sec=29.0)
    assert [c["title"] for c in part1] == ["Just Chatting", "GTA 6", "Arc Raiders"]
    assert part1[0]["start_sec"] == 0.0
    assert part1[1]["start_sec"] == 76.0  # 105 - 29 = 76s (01:16)
    assert part1[2]["start_sec"] == 2004.0  # 2033 - 29 = 2004s (33:24)

    desc = build_youtube_description(
        channel="TenzinNiznet",
        uploaded_at="2026-12-15T18:00:00Z",
        part_index=1,
        part_count=2,
        start_sec=0.0,
        end_sec=10800.0,
        muted_ranges=[(120.0, 240.0)],
        site_domain="tenzinvods.com",
        stream_title="Big Stream",
        chapters=part1,
    )
    assert "Chapters:" in desc
    assert "0:00 Just Chatting" in desc
    assert "1:16 GTA 6" in desc
    assert "33:24 Arc Raiders" in desc
    assert "(0:00 -" not in desc
    assert "Intro" not in desc
    assert "Muted" not in desc
    assert "Copyright" not in desc
    assert "unmuted" not in desc.lower()

    # Part 2 [10800 .. 12000] starts at 00:00 with Arc Raiders
    part2 = clip_chapters_to_part(vod_chapters, 10800.0, 12000.0, chat_offset_sec=29.0)
    assert len(part2) == 1
    assert part2[0]["title"] == "Arc Raiders"
    assert part2[0]["start_sec"] == 0.0


def test_wait_until_processed_polls_until_processed(tmp_path: Path):
    service = MagicMock()
    responses = [
        {"items": [{"id": "ytPart1", "status": {"uploadStatus": "uploaded"}}]},
        {"items": [{"id": "ytPart1", "status": {"uploadStatus": "uploaded"}}]},
        {"items": [{"id": "ytPart1", "status": {"uploadStatus": "processed"}}]},
    ]
    service.videos.return_value.list.return_value.execute.side_effect = responses
    sleeps: list[float] = []

    client = YouTubeClient(
        token_path=tmp_path / "token.json",
        client_secrets_path=tmp_path / "client_secrets.json",
        service=service,
        sleep_fn=sleeps.append,
    )
    status = client.wait_until_processed("ytPart1", timeout_sec=120.0, poll_interval_sec=10.0)
    assert status == "processed"
    assert len(sleeps) == 2
    assert service.videos.return_value.list.call_count == 3
