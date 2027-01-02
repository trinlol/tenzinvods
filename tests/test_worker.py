"""Integration-style unit tests for vods_pipeline.worker (mocking yt-dlp/ffmpeg/YouTube)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

from vods_common import CatalogStore, Settings
from vods_pipeline.splitter import PartSpec, SplitResult
from vods_pipeline.twitch import DiscoveredVod, DownloadResult
from vods_pipeline.worker import PipelineWorker
from vods_pipeline.youtube_client import QuotaExceededError, UploadResult


def _make_settings(tmp_path: Path, *, max_vod_age_days: int = 7) -> Settings:
    return Settings(
        site_domain="vods.trin.wtf",
        site_title="TenzinNiznet VOD Archive",
        twitch_channel="TenzinNiznet",
        seed_vod_id=None,
        max_part_seconds=10800,
        grace_seconds=10800,
        target_privacy="unlisted",
        poll_interval_seconds=60,
        max_vod_age_days=max_vod_age_days,
        data_dir=tmp_path / "data",
        thumbs_dir=tmp_path / "data" / "thumbs",
        staging_dir=tmp_path / "staging",
        secrets_dir=tmp_path / "secrets",
    )


def _seed_discovered_vod() -> DiscoveredVod:
    return DiscoveredVod(
        vod_id="2953075682",
        channel="TenzinNiznet",
        title="Small changes may go unnoticed today",
        game="Just Chatting",
        uploaded_at="2026-12-08T18:30:00Z",
        duration_sec=22541.0,
        view_count=14089,
        twitch_url="https://www.twitch.tv/videos/2953075682",
    )


class TestPipelineWorker:
    def test_end_to_end_seed_vod_splits_uploads_cleans_and_exports_catalog(
        self, tmp_path: Path
    ):
        """AE1 + R3 + R7 + R8: Process seed VOD 2953075682 end-to-end."""
        settings = _make_settings(tmp_path)
        settings.ensure_dirs()
        store = CatalogStore.from_settings(settings)

        vod = _seed_discovered_vod()
        twitch = MagicMock()
        twitch.fetch_vod_metadata.return_value = vod
        twitch.discover_archives.return_value = []

        def fake_download(vod_id, staging_dir, thumbs_dir=None, twitch_url=None):
            staging_dir.mkdir(parents=True, exist_ok=True)
            raw = staging_dir / "raw.mp4"
            raw.write_bytes(b"raw-video")
            thumb = thumbs_dir / f"{vod_id}.jpg"
            thumb.write_bytes(b"thumb")
            return DownloadResult(vod_id=vod_id, video_path=raw, thumbnail_path=thumb)

        twitch.download_vod.side_effect = fake_download

        def fake_split(raw_path, output_dir, **_kwargs):
            p0 = output_dir / "part_000.mp4"
            p1 = output_dir / "part_001.mp4"
            p2 = output_dir / "part_002.mp4"
            for p in (p0, p1, p2):
                p.write_bytes(b"segment-bytes")
            return SplitResult(
                source_duration_sec=22541.0,
                was_segmented=True,
                parts=[
                    PartSpec(1, 3, 0.0, 10800.0, 10800.0, p0),
                    PartSpec(2, 3, 10800.0, 21600.0, 10800.0, p1),
                    PartSpec(3, 3, 21600.0, 22541.0, 941.0, p2),
                ],
            )

        splitter = MagicMock()
        splitter.split_video.side_effect = fake_split

        uploaded_files_existed_before_upload: list[bool] = []
        uploaded_titles: list[str] = []
        uploaded_descriptions: list[str] = []

        def fake_upload(video_path, *, title, description, part_index, **_kwargs):
            uploaded_files_existed_before_upload.append(Path(video_path).exists())
            uploaded_titles.append(title)
            uploaded_descriptions.append(description)
            # raw.mp4 must already be deleted before any upload begins
            assert not (settings.staging_dir / "2953075682" / "raw.mp4").exists()
            return UploadResult(
                youtube_id=f"yt_part_{part_index}",
                youtube_url=f"https://www.youtube.com/watch?v=yt_part_{part_index}",
                privacy_status="unlisted",
                part_state="ready",
            )

        youtube = MagicMock()
        youtube.upload_video.side_effect = fake_upload
        youtube.fetch_privacy_statuses.return_value = {}

        worker = PipelineWorker(
            settings=settings,
            store=store,
            twitch=twitch,
            splitter=splitter,
            youtube=youtube,
        )
        summary = worker.run_cycle(seed_vod_id="2953075682")

        assert summary["status"] == "ok"
        assert summary["vods_discovered"] == 1
        assert summary["parts_uploaded"] == 3
        assert uploaded_files_existed_before_upload == [True, True, True]
        assert uploaded_titles == [
            "TenzinNiznet Twitch LIVE VOD - 8 December 2026 Part 1",
            "TenzinNiznet Twitch LIVE VOD - 8 December 2026 Part 2",
            "TenzinNiznet Twitch LIVE VOD - 8 December 2026 Part 3",
        ]
        assert all(
            "Small changes may go unnoticed today" in d for d in uploaded_descriptions
        )
        # Part 3 receives links to Parts 1 & 2 during upload; Parts 1 & 2 get cross-linked afterward
        assert "Part 1: https://www.youtube.com/watch?v=yt_part_1" in uploaded_descriptions[2]
        assert "Part 2: https://www.youtube.com/watch?v=yt_part_2" in uploaded_descriptions[2]
        assert youtube.update_video_description.call_count == 2
        p1_updated_id, p1_updated_desc = youtube.update_video_description.call_args_list[0].args
        p2_updated_id, p2_updated_desc = youtube.update_video_description.call_args_list[1].args
        assert p1_updated_id == "yt_part_1"
        assert "Part 2: https://www.youtube.com/watch?v=yt_part_2" in p1_updated_desc
        assert "Part 3: https://www.youtube.com/watch?v=yt_part_3" in p1_updated_desc
        assert "Part 1:" not in p1_updated_desc
        assert p2_updated_id == "yt_part_2"
        assert "Part 1: https://www.youtube.com/watch?v=yt_part_1" in p2_updated_desc
        assert "Part 3: https://www.youtube.com/watch?v=yt_part_3" in p2_updated_desc
        assert "Part 2:" not in p2_updated_desc
        assert all("Just Chatting" not in d for d in uploaded_descriptions)
        assert all(
            d.startswith("TenzinNiznet VOD Archive") for d in uploaded_descriptions
        )

        # Staging directory cleaned up after all parts uploaded
        assert not (settings.staging_dir / "2953075682").exists()

        # SQLite + catalog.json reflect all 3 ready parts
        stored = store.get_vod("2953075682")
        assert stored is not None
        assert stored["status"] == "uploaded"
        assert stored["thumbnail_file"] == "2953075682.jpg"
        assert len(stored["parts"]) == 3
        assert [p["youtube_id"] for p in stored["parts"]] == [
            "yt_part_1",
            "yt_part_2",
            "yt_part_3",
        ]
        assert all(p["state"] == "ready" for p in stored["parts"])

        catalog = json.loads(settings.catalog_path.read_text(encoding="utf-8"))
        assert len(catalog["vods"]) == 1
        assert catalog["vods"][0]["vod_id"] == "2953075682"

    def test_quota_exceeded_on_part_2_preserves_files_and_resumes_without_reupload(
        self, tmp_path: Path
    ):
        """AE4: Part 1 uploaded & deleted; Part 2 hits quotaExceeded; Parts 2-3 kept & resumed."""
        settings = _make_settings(tmp_path)
        settings.ensure_dirs()
        store = CatalogStore.from_settings(settings)

        vod = _seed_discovered_vod()
        twitch = MagicMock()
        twitch.fetch_vod_metadata.return_value = vod
        twitch.discover_archives.return_value = []

        def fake_download(vod_id, staging_dir, thumbs_dir=None, twitch_url=None):
            staging_dir.mkdir(parents=True, exist_ok=True)
            raw = staging_dir / "raw.mp4"
            raw.write_bytes(b"raw")
            return DownloadResult(vod_id=vod_id, video_path=raw)

        twitch.download_vod.side_effect = fake_download

        def fake_split(raw_path, output_dir, **_kwargs):
            p0 = output_dir / "part_000.mp4"
            p1 = output_dir / "part_001.mp4"
            p2 = output_dir / "part_002.mp4"
            for p in (p0, p1, p2):
                p.write_bytes(b"seg")
            return SplitResult(
                source_duration_sec=22541.0,
                was_segmented=True,
                parts=[
                    PartSpec(1, 3, 0.0, 10800.0, 10800.0, p0),
                    PartSpec(2, 3, 10800.0, 21600.0, 10800.0, p1),
                    PartSpec(3, 3, 21600.0, 22541.0, 941.0, p2),
                ],
            )

        splitter = MagicMock()
        splitter.split_video.side_effect = fake_split

        youtube = MagicMock()
        youtube.fetch_privacy_statuses.return_value = {}
        youtube.upload_video.side_effect = [
            UploadResult(
                "yt_1", "https://www.youtube.com/watch?v=yt_1", "unlisted", "ready"
            ),
            QuotaExceededError("quota", retry_after="2026-12-10T08:05:00Z"),
        ]

        current_time = [datetime(2026, 12, 9, 20, 0, 0, tzinfo=timezone.utc)]
        worker = PipelineWorker(
            settings=settings,
            store=store,
            twitch=twitch,
            splitter=splitter,
            youtube=youtube,
            now_fn=lambda: current_time[0],
        )

        # Cycle 1: Part 1 succeeds, Part 2 hits quota
        res1 = worker.run_cycle(seed_vod_id="2953075682")
        assert res1["parts_uploaded"] == 1

        vod_staging = settings.staging_dir / "2953075682"
        assert not (vod_staging / "raw.mp4").exists()
        assert not (vod_staging / "part_000.mp4").exists()
        assert (vod_staging / "part_001.mp4").exists()
        assert (vod_staging / "part_002.mp4").exists()

        parts = store.get_parts("2953075682", include_internal=True)
        assert parts[0]["state"] == "ready"
        assert parts[1]["state"] == "quota_deferred"
        assert parts[1]["retry_after"] == "2026-12-10T08:05:00Z"
        assert parts[2]["state"] == "quota_deferred"

        # Cycle 2 (before retry_after): does NOT attempt upload or re-download
        res2 = worker.run_cycle()
        assert res2["parts_uploaded"] == 0
        assert twitch.download_vod.call_count == 1
        assert splitter.split_video.call_count == 1

        # Cycle 3 (after retry_after): resumes directly with parts 2 & 3, skipping part 1
        current_time[0] = datetime(2026, 12, 10, 8, 10, 0, tzinfo=timezone.utc)
        youtube.upload_video.side_effect = [
            UploadResult(
                "yt_2", "https://www.youtube.com/watch?v=yt_2", "unlisted", "ready"
            ),
            UploadResult(
                "yt_3", "https://www.youtube.com/watch?v=yt_3", "unlisted", "ready"
            ),
        ]
        res3 = worker.run_cycle()
        assert res3["parts_uploaded"] == 2
        assert twitch.download_vod.call_count == 1
        assert splitter.split_video.call_count == 1
        assert not vod_staging.exists()

        final_vod = store.get_vod("2953075682")
        assert final_vod is not None
        assert final_vod["status"] == "uploaded"
        assert [p["youtube_id"] for p in final_vod["parts"]] == ["yt_1", "yt_2", "yt_3"]

    def test_privacy_sync_promotes_private_pending_to_ready(self, tmp_path: Path):
        """AE3 + F2: videos.list returning unlisted promotes private_pending -> ready."""
        settings = _make_settings(tmp_path)
        settings.ensure_dirs()
        store = CatalogStore.from_settings(settings)

        store.upsert_vod(
            "2953075682",
            channel="TenzinNiznet",
            title="Vaulted Stream",
            status="uploaded",
        )
        store.upsert_part(
            "2953075682",
            1,
            part_count=2,
            start_sec=0.0,
            end_sec=10800.0,
            duration_sec=10800.0,
            youtube_id="yt_locked_1",
            youtube_url="https://www.youtube.com/watch?v=yt_locked_1",
            privacy_status="private",
            state="private_pending",
        )
        store.upsert_part(
            "2953075682",
            2,
            part_count=2,
            start_sec=10800.0,
            end_sec=20000.0,
            duration_sec=9200.0,
            youtube_id="yt_locked_2",
            youtube_url="https://www.youtube.com/watch?v=yt_locked_2",
            privacy_status="private",
            state="private_pending",
        )
        store.request_sync()

        youtube = MagicMock()
        youtube.fetch_privacy_statuses.return_value = {
            "yt_locked_1": "unlisted",
            "yt_locked_2": "private",
        }

        worker = PipelineWorker(
            settings=settings,
            store=store,
            twitch=MagicMock(),
            splitter=MagicMock(),
            youtube=youtube,
        )
        summary = worker.run_cycle(sync_privacy_only=True)

        assert summary["parts_promoted"] == 1
        assert store.is_sync_requested() is False

        parts = store.get_parts("2953075682")
        assert parts[0]["state"] == "ready"
        assert parts[0]["privacy_status"] == "unlisted"
        assert parts[1]["state"] == "private_pending"
        assert parts[1]["privacy_status"] == "private"

    def test_worker_without_youtube_token_discovers_without_crashing_or_downloading(
        self, tmp_path: Path
    ):
        """Worker starts cleanly before one-time OAuth setup without crash-looping."""
        settings = _make_settings(tmp_path)
        settings.ensure_dirs()
        store = CatalogStore.from_settings(settings)

        twitch = MagicMock()
        twitch.fetch_vod_metadata.return_value = _seed_discovered_vod()
        twitch.discover_archives.return_value = []

        worker = PipelineWorker(
            settings=settings,
            store=store,
            twitch=twitch,
            splitter=MagicMock(),
        )
        summary = worker.run_cycle(seed_vod_id="2953075682")

        assert summary["status"] == "ok"
        assert summary["vods_discovered"] == 1
        assert summary["parts_uploaded"] == 0
        twitch.download_vod.assert_not_called()
        vod = store.get_vod("2953075682")
        assert vod is not None
        assert vod["status"] == "discovered"

    def test_discover_new_vods_enforces_7_day_cutoff(self, tmp_path: Path):
        """Keeps VODs within MAX_VOD_AGE_DAYS (7d) and skips older ones."""
        settings = _make_settings(tmp_path, max_vod_age_days=7)
        settings.ensure_dirs()
        store = CatalogStore.from_settings(settings)

        now = datetime(2026, 4, 17, 12, 0, 0, tzinfo=timezone.utc)
        recent_vod = DiscoveredVod(
            vod_id="1001",
            channel="TenzinNiznet",
            title="Recent Stream",
            game="Just Chatting",
            uploaded_at="2026-04-15T18:00:00Z",
            duration_sec=3600.0,
            view_count=100,
            twitch_url="https://www.twitch.tv/videos/1001",
        )
        boundary_vod = DiscoveredVod(
            vod_id="1002",
            channel="TenzinNiznet",
            title="Exact 7-Day Boundary Stream",
            game="Just Chatting",
            uploaded_at="2026-04-10T12:00:00Z",
            duration_sec=3600.0,
            view_count=50,
            twitch_url="https://www.twitch.tv/videos/1002",
        )
        old_vod = DiscoveredVod(
            vod_id="1003",
            channel="TenzinNiznet",
            title="Old Backlog Stream",
            game="Just Chatting",
            uploaded_at="2026-04-10T11:59:59Z",
            duration_sec=3600.0,
            view_count=200,
            twitch_url="https://www.twitch.tv/videos/1003",
        )

        twitch = MagicMock()
        twitch.discover_archives.return_value = [recent_vod, boundary_vod, old_vod]

        worker = PipelineWorker(
            settings=settings,
            store=store,
            twitch=twitch,
            splitter=MagicMock(),
            now_fn=lambda: now,
        )
        added = worker.discover_new_vods()

        assert added == 2
        assert store.get_vod("1001") is not None
        assert store.get_vod("1002") is not None
        assert store.get_vod("1003") is None

    def test_discover_new_vods_zero_disables_age_cutoff(self, tmp_path: Path):
        """MAX_VOD_AGE_DAYS=0 disables the age filter and keeps all discovered VODs."""
        settings = _make_settings(tmp_path, max_vod_age_days=0)
        settings.ensure_dirs()
        store = CatalogStore.from_settings(settings)

        now = datetime(2026, 4, 17, 12, 0, 0, tzinfo=timezone.utc)
        recent_vod = DiscoveredVod(
            vod_id="2001",
            channel="TenzinNiznet",
            title="Recent Stream",
            game="Just Chatting",
            uploaded_at="2026-04-15T18:00:00Z",
            duration_sec=3600.0,
            view_count=100,
            twitch_url="https://www.twitch.tv/videos/2001",
        )
        very_old_vod = DiscoveredVod(
            vod_id="2002",
            channel="TenzinNiznet",
            title="Very Old Stream",
            game="Just Chatting",
            uploaded_at="2026-01-01T00:00:00Z",
            duration_sec=3600.0,
            view_count=500,
            twitch_url="https://www.twitch.tv/videos/2002",
        )

        twitch = MagicMock()
        twitch.discover_archives.return_value = [recent_vod, very_old_vod]

        worker = PipelineWorker(
            settings=settings,
            store=store,
            twitch=twitch,
            splitter=MagicMock(),
            now_fn=lambda: now,
        )
        added = worker.discover_new_vods()

        assert added == 2
        assert store.get_vod("2001") is not None
        assert store.get_vod("2002") is not None

    def test_explicit_seed_vod_bypasses_age_cutoff(self, tmp_path: Path):
        """Explicit --seed-vod still seeds an older VOD when manually requested."""
        settings = _make_settings(tmp_path, max_vod_age_days=7)
        settings.ensure_dirs()
        store = CatalogStore.from_settings(settings)

        now = datetime(2026, 4, 17, 12, 0, 0, tzinfo=timezone.utc)
        old_seed = DiscoveredVod(
            vod_id="3001",
            channel="TenzinNiznet",
            title="Manually Requested Old VOD",
            game="Just Chatting",
            uploaded_at="2026-03-01T12:00:00Z",
            duration_sec=7200.0,
            view_count=300,
            twitch_url="https://www.twitch.tv/videos/3001",
        )

        twitch = MagicMock()
        twitch.fetch_vod_metadata.return_value = old_seed
        twitch.discover_archives.return_value = []

        worker = PipelineWorker(
            settings=settings,
            store=store,
            twitch=twitch,
            splitter=MagicMock(),
            now_fn=lambda: now,
        )
        assert worker.seed_vod("3001") is True
        assert store.get_vod("3001") is not None

    def test_single_part_vod_uses_title_without_part_suffix(self, tmp_path: Path):
        """Single-part VOD (<=3h) uploads with '{channel} VOD {YYYY-MM-DD}'."""
        settings = _make_settings(tmp_path)
        settings.ensure_dirs()
        store = CatalogStore.from_settings(settings)

        short_vod = DiscoveredVod(
            vod_id="4001",
            channel="TenzinNiznet",
            title="Short Stream",
            game="Just Chatting",
            uploaded_at="2026-12-08T18:30:00Z",
            duration_sec=10800.0,
            view_count=50,
            twitch_url="https://www.twitch.tv/videos/4001",
        )
        twitch = MagicMock()
        twitch.fetch_vod_metadata.return_value = short_vod
        twitch.discover_archives.return_value = []

        def fake_download(vod_id, staging_dir, thumbs_dir=None, twitch_url=None):
            staging_dir.mkdir(parents=True, exist_ok=True)
            raw = staging_dir / "raw.mp4"
            raw.write_bytes(b"raw-video")
            return DownloadResult(vod_id=vod_id, video_path=raw)

        twitch.download_vod.side_effect = fake_download

        def fake_split(raw_path, output_dir, **_kwargs):
            p0 = output_dir / "part_000.mp4"
            p0.write_bytes(b"single-part")
            return SplitResult(
                source_duration_sec=10800.0,
                was_segmented=False,
                parts=[PartSpec(1, 1, 0.0, 10800.0, 10800.0, p0)],
            )

        splitter = MagicMock()
        splitter.split_video.side_effect = fake_split

        uploaded_titles: list[str] = []

        def fake_upload(video_path, *, title, **_kwargs):
            uploaded_titles.append(title)
            return UploadResult(
                youtube_id="yt_single",
                youtube_url="https://www.youtube.com/watch?v=yt_single",
                privacy_status="unlisted",
                part_state="ready",
            )

        youtube = MagicMock()
        youtube.upload_video.side_effect = fake_upload
        youtube.fetch_privacy_statuses.return_value = {}

        worker = PipelineWorker(
            settings=settings,
            store=store,
            twitch=twitch,
            splitter=splitter,
            youtube=youtube,
        )
        summary = worker.run_cycle(seed_vod_id="4001")
        assert summary["status"] == "ok"
        assert summary["parts_uploaded"] == 1
        assert uploaded_titles == ["TenzinNiznet Twitch LIVE VOD - 8 December 2026"]


def test_record_only_never_downloads_vods(tmp_path: Path):
    settings = Settings(
        record_only=True,
        data_dir=tmp_path / "data",
        thumbs_dir=tmp_path / "data" / "thumbs",
        chats_dir=tmp_path / "data" / "chats",
        staging_dir=tmp_path / "staging",
        secrets_dir=tmp_path / "secrets",
    )
    settings.ensure_dirs()
    store = CatalogStore.from_settings(settings)
    store.upsert_vod(
        "888001", channel="TenzinNiznet", title="Missed Stream", status="discovered"
    )

    twitch = MagicMock()
    splitter = MagicMock()
    youtube = MagicMock()
    youtube.fetch_privacy_statuses.return_value = {}

    worker = PipelineWorker(
        settings=settings,
        store=store,
        twitch=twitch,
        splitter=splitter,
        youtube=youtube,
    )
    summary = worker.run_cycle()
    assert summary["status"] == "ok"
    twitch.discover_archives.assert_not_called()
    twitch.download_vod.assert_not_called()


def test_global_block_status_and_discord_alert_dedupe(tmp_path: Path, monkeypatch):
    from datetime import datetime, timezone
    from unittest.mock import patch
    from vods_pipeline.youtube_client import YouTubeClient
    import vods_pipeline.worker as worker_mod

    # 1. Verify YouTubeClient.fetch_global_block_statuses distinguishes global vs partial blocks
    fake_service = MagicMock()
    fake_service.videos().list().execute.return_value = {
        "items": [
            {
                "id": "ytGlobal01",
                "snippet": {"title": "Part 1"},
                "status": {"uploadStatus": "processed"},
                "contentDetails": {"regionRestriction": {"blocked": [f"C{i}" for i in range(249)]}},
            },
            {
                "id": "ytPartial2",
                "snippet": {"title": "Part 2"},
                "status": {"uploadStatus": "processed"},
                "contentDetails": {"regionRestriction": {"blocked": ["BY", "RU"]}},
            },
            {
                "id": "ytClean003",
                "snippet": {"title": "Part 3"},
                "status": {"uploadStatus": "processed"},
                "contentDetails": {},
            },
        ]
    }
    yt_client = YouTubeClient(tmp_path / "token.json", tmp_path / "secrets.json")
    with patch.object(yt_client, "_get_service", return_value=fake_service):
        statuses = yt_client.fetch_global_block_statuses(
            ["ytGlobal01", "ytPartial2", "ytClean003"], global_threshold=180
        )

    assert statuses["ytGlobal01"]["is_global_block"] is True
    assert statuses["ytGlobal01"]["blocked_count"] == 249
    assert statuses["ytPartial2"]["is_global_block"] is False
    assert statuses["ytPartial2"]["blocked_count"] == 2
    assert statuses["ytClean003"]["is_global_block"] is False

    # 2. Verify worker alerts Discord ONCE for globally blocked part and ignores partial blocks
    settings = Settings(
        site_domain="tenzinvods.com",
        discord_webhook_url="https://discord.com/api/webhooks/123/abc",
        data_dir=tmp_path / "data",
        thumbs_dir=tmp_path / "data" / "thumbs",
        chats_dir=tmp_path / "data" / "chats",
        staging_dir=tmp_path / "staging",
        secrets_dir=tmp_path / "secrets",
    )
    settings.ensure_dirs()
    settings.token_path.write_text("{}", encoding="utf-8")
    store = CatalogStore.from_settings(settings)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    store.upsert_vod(
        "990011",
        channel="TenzinNiznet",
        title="Test Stream",
        uploaded_at=now_iso,
        status="uploaded",
    )
    store.replace_vod_parts(
        "990011",
        [
            {"part_index": 1, "part_count": 2, "start_sec": 0.0, "end_sec": 10800.0, "youtube_id": "ytGlobal01", "state": "ready"},
            {"part_index": 2, "part_count": 2, "start_sec": 10800.0, "end_sec": 20000.0, "youtube_id": "ytPartial2", "state": "ready"},
        ],
    )

    youtube = MagicMock()
    youtube.fetch_global_block_statuses.return_value = statuses
    sent_alerts = []

    def fake_send(webhook_url, **kwargs):
        sent_alerts.append((webhook_url, kwargs))
        return True

    monkeypatch.setattr(worker_mod, "send_discord_global_block_alert", fake_send)

    worker = PipelineWorker(
        settings=settings,
        store=store,
        twitch=MagicMock(),
        splitter=MagicMock(),
        youtube=youtube,
    )
    assert worker.check_youtube_global_blocks() == 1
    assert len(sent_alerts) == 1
    assert sent_alerts[0][1]["youtube_id"] == "ytGlobal01"
    assert sent_alerts[0][1]["blocked_count"] == 249

    # Second call should NOT re-alert for ytGlobal01
    assert worker.check_youtube_global_blocks() == 0
    assert len(sent_alerts) == 1


def test_copyright_premute_toggle_disabled_by_default(tmp_path: Path, monkeypatch):
    import vods_pipeline.worker as worker_mod

    assert Settings.from_env({}).enable_copyright_premute is False
    assert Settings.from_env({"ENABLE_COPYRIGHT_PREMUTE": "true"}).enable_copyright_premute is True

    settings = Settings(
        data_dir=tmp_path / "data",
        thumbs_dir=tmp_path / "data" / "thumbs",
        chats_dir=tmp_path / "data" / "chats",
        staging_dir=tmp_path / "staging",
        secrets_dir=tmp_path / "secrets",
        enable_copyright_premute=False,
    )
    settings.ensure_dirs()
    settings.token_path.write_text("{}", encoding="utf-8")
    store = CatalogStore.from_settings(settings)

    vod_dir = settings.staging_dir / "881122"
    vod_dir.mkdir(parents=True, exist_ok=True)
    part_file = vod_dir / "part_000.mp4"
    part_file.write_bytes(b"fake-video-bytes")

    store.upsert_vod("881122", channel="TenzinNiznet", title="Premute Test", status="uploading")
    store.replace_vod_parts(
        "881122",
        [
            {
                "part_index": 1,
                "part_count": 1,
                "start_sec": 0.0,
                "end_sec": 600.0,
                "duration_sec": 600.0,
                "local_path": str(part_file),
                "state": "pending",
            }
        ],
    )

    mute_calls = []
    monkeypatch.setattr(
        worker_mod,
        "fetch_twitch_muted_segments",
        lambda *_a, **_kw: mute_calls.append("fetch") or [(0.0, 120.0)],
    )
    monkeypatch.setattr(
        worker_mod,
        "apply_muted_overlays_to_part",
        lambda *_a, **_kw: mute_calls.append("apply"),
    )

    youtube = MagicMock()
    youtube.upload_video.return_value = MagicMock(
        youtube_id="ytUnmuted1",
        youtube_url="https://www.youtube.com/watch?v=ytUnmuted1",
        privacy_status="public",
        part_state="ready",
    )
    youtube.set_thumbnail.return_value = True
    youtube.add_to_playlist.return_value = True

    worker = PipelineWorker(
        settings=settings,
        store=store,
        twitch=MagicMock(),
        splitter=MagicMock(),
        youtube=youtube,
    )
    # Exercise real (non-injected) Phase 3 path for premute check
    worker._injected_youtube = False
    monkeypatch.setattr(worker_mod, "extract_thumbnail_frame", lambda *_a, **_kw: None)
    monkeypatch.setattr(worker_mod, "find_peak_chat_timestamp", lambda *_a, **_kw: None)

    uploaded, hit_quota = worker.process_vod(store.get_vod("881122"))
    assert uploaded == 1
    assert hit_quota is False
    assert mute_calls == []


def test_match_live_archive_skips_already_tracked_old_vod_and_retries(tmp_path: Path):
    from vods_pipeline.live_recorder import LiveStreamInfo
    from vods_pipeline.twitch import DiscoveredVod

    settings = Settings(
        data_dir=tmp_path / "data",
        thumbs_dir=tmp_path / "data" / "thumbs",
        chats_dir=tmp_path / "data" / "chats",
        staging_dir=tmp_path / "staging",
        secrets_dir=tmp_path / "secrets",
    )
    settings.ensure_dirs()
    store = CatalogStore.from_settings(settings)

    # Yesterday's VOD is already in the catalog as uploaded
    store.upsert_vod(
        "2974366061",
        channel="tenzinniznet",
        title="Old VOD",
        uploaded_at="2026-12-31T21:15:57Z",
        status="uploaded",
    )

    old_archive = DiscoveredVod(
        vod_id="2974366061",
        channel="tenzinniznet",
        title="Old VOD",
        game="Just Chatting",
        uploaded_at="2026-12-31T21:15:57Z",
        duration_sec=16133.0,
        view_count=100,
        twitch_url="https://www.twitch.tv/videos/2974366061",
        thumbnail_url="https://static-cdn.jtvnw.net/cf_vods/x/abc_tenzinniznet_323113233627_1/thumb.jpg",
    )
    new_archive = DiscoveredVod(
        vod_id="2975334190",
        channel="tenzinniznet",
        title="doug doug challenge! in austin tx",
        game="Just Chatting",
        uploaded_at="2027-01-01T23:02:06Z",
        duration_sec=15264.0,
        view_count=200,
        twitch_url="https://www.twitch.tv/videos/2975334190",
        thumbnail_url="https://static-cdn.jtvnw.net/cf_vods/x/def_tenzinniznet_321926503516_2/thumb.jpg",
    )

    live = LiveStreamInfo(
        stream_id="321926503516",
        channel="TenzinNiznet",
        title="doug doug challenge! in austin tx",
        game="Just Chatting",
        started_at="2027-01-01T23:02:06Z",
    )

    # Case 1: Attempt 1 only sees old VOD, attempt 2 sees the newly published VOD
    twitch = MagicMock()
    twitch.discover_archives.side_effect = [
        [old_archive],
        [new_archive, old_archive],
    ]
    worker = PipelineWorker(
        settings=settings,
        store=store,
        twitch=twitch,
        splitter=MagicMock(),
        youtube=MagicMock(),
    )
    matched = worker._match_live_archive(live, max_attempts=3, retry_delay_sec=0.01)
    assert matched is not None
    assert matched.vod_id == "2975334190"
    assert twitch.discover_archives.call_count == 2

    # Case 2: Twitch never publishes the new VOD (e.g. unpublished/deleted) -> returns None
    # instead of colliding with old_archive or an untracked archive from 24h earlier
    stale_untracked = DiscoveredVod(
        vod_id="2970000001",
        channel="tenzinniznet",
        title="Way Older Untracked VOD",
        game="Just Chatting",
        uploaded_at="2026-12-29T12:00:00Z",
        duration_sec=3600.0,
        view_count=50,
        twitch_url="https://www.twitch.tv/videos/2970000001",
    )
    twitch2 = MagicMock()
    twitch2.discover_archives.return_value = [old_archive, stale_untracked]
    worker2 = PipelineWorker(
        settings=settings,
        store=store,
        twitch=twitch2,
        splitter=MagicMock(),
        youtube=MagicMock(),
    )
    assert worker2._match_live_archive(live, max_attempts=2, retry_delay_sec=0.01) is None
