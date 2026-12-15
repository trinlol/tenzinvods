"""Unit tests for vods_common.config and vods_common.store."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# Allow running `pytest vods/tests/test_store.py` from repo root without editable install
VODS_ROOT = Path(__file__).resolve().parents[1]
if str(VODS_ROOT) not in sys.path:
    sys.path.insert(0, str(VODS_ROOT))

from vods_common import CatalogStore, Settings  # noqa: E402


class TestSettings:
    def test_defaults_from_empty_env(self) -> None:
        settings = Settings.from_env({})
        assert settings.site_domain == "vods.trin.wtf"
        assert settings.site_title == "TenzinNiznet VOD Archive"
        assert settings.twitch_channel == "TenzinNiznet"
        assert settings.seed_vod_id is None
        assert settings.max_part_seconds == 10800
        assert settings.part_max_seconds == 10800
        assert settings.grace_seconds == 10800
        assert settings.target_privacy == "unlisted"
        assert settings.poll_interval_seconds == 1800
        assert settings.max_vod_age_days == 7
        assert settings.db_path == Path("/data/vods.db")
        assert settings.catalog_path == Path("/data/catalog.json")
        assert settings.thumbs_dir == Path("/data/thumbs")

    def test_env_overrides_and_aliases(self, tmp_path: Path) -> None:
        settings = Settings.from_env(
            {
                "SITE_DOMAIN": "archive.example.org",
                "SITE_TITLE": "Custom Archive",
                "TWITCH_CHANNEL": "OtherChannel",
                "SEED_VOD_ID": "2953075682",
                "PART_MAX_SECONDS": "7200",
                "GRACE_SECONDS": "7380",
                "TARGET_PRIVACY": "PRIVATE",
                "POLL_INTERVAL_SECONDS": "600",
                "MAX_VOD_AGE_DAYS": "14",
                "ADMIN_TOKEN": "secret-token",
                "DATA_DIR": str(tmp_path / "data"),
                "STAGING_DIR": str(tmp_path / "staging"),
                "SECRETS_DIR": str(tmp_path / "secrets"),
            }
        )
        assert settings.site_domain == "archive.example.org"
        assert settings.site_title == "Custom Archive"
        assert settings.twitch_channel == "OtherChannel"
        assert settings.seed_vod_id == "2953075682"
        assert settings.max_part_seconds == 7200
        assert settings.grace_seconds == 7380
        assert settings.target_privacy == "private"
        assert settings.poll_interval_seconds == 600
        assert settings.max_vod_age_days == 14
        assert settings.admin_token == "secret-token"
        assert settings.thumbs_dir == tmp_path / "data" / "thumbs"
        assert settings.site_meta() == {
            "domain": "archive.example.org",
            "title": "Custom Archive",
            "channel": "OtherChannel",
        }

    def test_invalid_settings_raise(self) -> None:
        with pytest.raises(ValueError):
            Settings.from_env({"TARGET_PRIVACY": "friends"})
        with pytest.raises(ValueError):
            Settings.from_env({"MAX_PART_SECONDS": "10800", "GRACE_SECONDS": "10000"})
        with pytest.raises(ValueError):
            Settings.from_env({"POLL_INTERVAL_SECONDS": "0"})
        with pytest.raises(ValueError):
            Settings.from_env({"MAX_VOD_AGE_DAYS": "-1"})
        assert Settings.from_env({"MAX_VOD_AGE_DAYS": "0"}).max_vod_age_days == 0
        # GRACE_SECONDS defaults to MAX_PART_SECONDS when unset
        custom_part = Settings.from_env({"MAX_PART_SECONDS": "7200"})
        assert custom_part.max_part_seconds == 7200
        assert custom_part.grace_seconds == 7200


class TestCatalogStore:
    def test_wal_mode_idempotent_init_and_reopen(self, tmp_path: Path) -> None:
        db_path = tmp_path / "data" / "vods.db"
        store1 = CatalogStore(db_path)
        assert store1.ping() is True
        assert store1.get_journal_mode() == "wal"

        store1.upsert_vod(
            "2953075682",
            channel="TenzinNiznet",
            title="Long Stream",
            game="Just Chatting",
            uploaded_at="2026-12-08T18:30:00Z",
            duration_sec=22541.0,
        )

        # Re-open same DB idempotently
        store2 = CatalogStore(db_path)
        assert store2.get_journal_mode() == "wal"
        assert store2.count_vods() == 1
        vod = store2.get_vod("2953075682")
        assert vod is not None
        assert vod["title"] == "Long Stream"

    def test_multipart_catalog_order_and_atomic_export(self, tmp_path: Path) -> None:
        settings = Settings.from_env({"DATA_DIR": str(tmp_path / "data")})
        store = CatalogStore.from_settings(settings)

        store.upsert_vod(
            "10001",
            channel="TenzinNiznet",
            title="Older Broadcast",
            game="Variety",
            uploaded_at="2026-12-07T12:00:00Z",
            duration_sec=5400.0,
            status="uploaded",
        )
        store.upsert_vod(
            "2953075682",
            channel="TenzinNiznet",
            title="6h Marathon",
            game="Elden Ring",
            uploaded_at="2026-12-08T18:30:00Z",
            duration_sec=22541.0,
            view_count=412,
            twitch_url="https://www.twitch.tv/videos/2953075682",
            thumbnail_file="2953075682.jpg",
            status="uploading",
        )

        # Insert parts out of order to verify ordering by part_index ASC
        store.upsert_part(
            "2953075682",
            3,
            part_count=3,
            start_sec=21600.0,
            end_sec=22541.0,
            duration_sec=941.0,
            local_path="/staging/2953075682/part_002.mp4",
            state="pending",
        )
        store.upsert_part(
            "2953075682",
            1,
            part_count=3,
            start_sec=0.0,
            end_sec=10800.0,
            duration_sec=10800.0,
            local_path="/staging/2953075682/part_000.mp4",
            youtube_id="yt_part1",
            youtube_url="https://youtu.be/yt_part1",
            privacy_status="unlisted",
            state="ready",
        )
        store.upsert_part(
            "2953075682",
            2,
            part_count=3,
            start_sec=10800.0,
            end_sec=21600.0,
            duration_sec=10800.0,
            local_path="/staging/2953075682/part_001.mp4",
            youtube_id="yt_part2",
            youtube_url="https://youtu.be/yt_part2",
            privacy_status="private",
            state="private_pending",
        )

        catalog_file = store.export_catalog()
        assert catalog_file == settings.catalog_path
        assert catalog_file.exists()

        data = json.loads(catalog_file.read_text(encoding="utf-8"))
        assert data["site"]["domain"] == "vods.trin.wtf"
        assert data["generated_at"].endswith("Z")
        assert [v["vod_id"] for v in data["vods"]] == ["2953075682", "10001"]

        parts = data["vods"][0]["parts"]
        assert [p["part_index"] for p in parts] == [1, 2, 3]
        # Internal fields like local_path are omitted from public catalog
        assert "local_path" not in parts[0]

        # Internal lookup retains local_path
        internal_parts = store.get_parts("2953075682", include_internal=True)
        assert internal_parts[2]["local_path"] == "/staging/2953075682/part_002.mp4"

    def test_state_transitions_privacy_sync_and_quota_deferral(self, tmp_path: Path) -> None:
        store = CatalogStore(tmp_path / "vods.db")
        store.upsert_vod("2953075682", channel="TenzinNiznet", title="Test VOD")

        store.replace_vod_parts(
            "2953075682",
            [
                {
                    "part_index": 1,
                    "part_count": 2,
                    "start_sec": 0.0,
                    "end_sec": 10800.0,
                    "duration_sec": 10800.0,
                    "local_path": "/staging/2953075682/part_000.mp4",
                },
                {
                    "part_index": 2,
                    "part_count": 2,
                    "start_sec": 10800.0,
                    "end_sec": 18000.0,
                    "duration_sec": 7200.0,
                    "local_path": "/staging/2953075682/part_001.mp4",
                },
            ],
        )

        # Part 1 uploads as forced-private -> private_pending; local_path cleared
        store.update_part_upload(
            "2953075682",
            1,
            youtube_id="yt_aaa111",
            youtube_url="https://youtu.be/yt_aaa111",
            privacy_status="private",
            state="private_pending",
        )
        # Part 2 hits quota -> quota_deferred with retry_after; local_path preserved
        store.update_part_state(
            "2953075682",
            2,
            "quota_deferred",
            retry_after="2026-12-10T08:05:00Z",
        )

        pending_vods = store.list_pending_vods()
        assert len(pending_vods) == 1
        assert pending_vods[0]["parts"][0]["local_path"] == ""
        assert pending_vods[0]["parts"][1]["state"] == "quota_deferred"
        assert pending_vods[0]["parts"][1]["retry_after"] == "2026-12-10T08:05:00Z"
        assert pending_vods[0]["parts"][1]["local_path"] == "/staging/2953075682/part_001.mp4"

        # Privacy sync promotes part 1
        private_parts = store.list_private_pending_parts()
        assert [p["youtube_id"] for p in private_parts] == ["yt_aaa111"]

        updated = store.update_part_privacy_by_youtube_id(
            "yt_aaa111", state="ready", privacy_status="unlisted"
        )
        assert updated is True
        assert store.update_part_privacy_by_youtube_id("yt_missing", state="ready") is False
        assert store.list_private_pending_parts() == []

        store.set_vod_status("2953075682", "uploaded")
        vod = store.get_vod("2953075682")
        assert vod is not None
        assert vod["status"] == "uploaded"
        assert vod["parts"][0]["state"] == "ready"
        assert vod["parts"][0]["privacy_status"] == "unlisted"

        counts = store.get_status_counts()
        assert counts["vods"]["uploaded"] == 1
        assert counts["parts"]["ready"] == 1
        assert counts["parts"]["quota_deferred"] == 1

    def test_sync_request_flag_and_pipeline_runs(self, tmp_path: Path) -> None:
        store = CatalogStore(tmp_path / "vods.db")
        assert store.is_sync_requested() is False

        ts = store.request_sync()
        assert ts.endswith("Z")
        assert store.is_sync_requested() is True

        store.clear_sync_request()
        assert store.is_sync_requested() is False

        run_id = store.start_pipeline_run()
        store.finish_pipeline_run(
            run_id,
            status="ok",
            vods_discovered=2,
            parts_uploaded=3,
            parts_promoted=1,
            summary="Processed backfill",
        )
        runs = store.list_pipeline_runs(limit=5)
        assert len(runs) == 1
        assert runs[0]["id"] == run_id
        assert runs[0]["vods_discovered"] == 2
        assert runs[0]["parts_uploaded"] == 3
        assert runs[0]["parts_promoted"] == 1
        assert runs[0]["status"] == "ok"

    def test_invalid_status_or_state_rejected(self, tmp_path: Path) -> None:
        store = CatalogStore(tmp_path / "vods.db")
        with pytest.raises(ValueError):
            store.upsert_vod("1", channel="TenzinNiznet", title="Bad", status="bogus")
        store.upsert_vod("1", channel="TenzinNiznet", title="Good")
        with pytest.raises(ValueError):
            store.upsert_part(
                "1", 1, part_count=1, start_sec=0, end_sec=10, duration_sec=10, state="bogus"
            )
