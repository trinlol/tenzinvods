"""Unit tests for live stream recorder and Cloudflare R2 HLS uploader."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from vods_common import CatalogStore, Settings
from vods_pipeline.r2_uploader import R2HlsUploader


def test_store_persists_and_exports_hls_url(tmp_path: Path):
    settings = Settings(
        data_dir=tmp_path / "data",
        thumbs_dir=tmp_path / "data" / "thumbs",
        chats_dir=tmp_path / "data" / "chats",
        staging_dir=tmp_path / "staging",
        secrets_dir=tmp_path / "secrets",
    )
    settings.ensure_dirs()
    store = CatalogStore.from_settings(settings)
    store.upsert_vod("999001", channel="TenzinNiznet", title="Unmuted Stream", status="uploaded")
    store.set_vod_hls_url("999001", "https://cdn.tenzinvods.com/vods/999001/index.m3u8")

    vod = store.get_vod("999001")
    assert vod is not None
    assert vod["hls_url"] == "https://cdn.tenzinvods.com/vods/999001/index.m3u8"


def test_r2_hls_uploader_uploads_segments_then_playlist(tmp_path: Path):
    raw = tmp_path / "raw.mp4"
    raw.write_bytes(b"mp4")
    staging = tmp_path / "staging"
    staging.mkdir()

    uploaded_keys: list[str] = []

    fake_s3 = MagicMock()
    fake_s3.upload_file.side_effect = lambda _path, _bucket, key, ExtraArgs=None: uploaded_keys.append(key)

    uploader = R2HlsUploader(
        account_id="acc123",
        access_key_id="ak",
        secret_access_key="sk",
        bucket="tenzin-vods",
        public_base_url="https://cdn.tenzinvods.com/",
        max_workers=2,
    )
    uploader._s3_client = fake_s3

    def fake_package(_raw, hls_dir: Path):
        hls_dir.mkdir(parents=True, exist_ok=True)
        s0 = hls_dir / "seg_00000.ts"
        s1 = hls_dir / "seg_00001.ts"
        pl = hls_dir / "index.m3u8"
        s0.write_bytes(b"a" * 100)
        s1.write_bytes(b"b" * 100)
        pl.write_text("#EXTM3U\n", encoding="utf-8")
        return pl, [s0, s1]

    with patch.object(uploader, "package_hls", side_effect=fake_package):
        url = uploader.publish_vod_hls("999001", raw, staging)

    assert url == "https://cdn.tenzinvods.com/vods/999001/index.m3u8"
    assert uploaded_keys[-1] == "vods/999001/index.m3u8"
    assert set(uploaded_keys[:2]) == {"vods/999001/seg_00000.ts", "vods/999001/seg_00001.ts"}
    assert not (staging / "hls_out").exists()
