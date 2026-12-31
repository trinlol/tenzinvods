"""Tests for vods_web Flask backend and broadcast tape-archive frontend shell."""

from __future__ import annotations

from pathlib import Path

import pytest

from vods_common import CatalogStore, Settings
from vods_web.server import create_app


@pytest.fixture()
def web_env(tmp_path: Path):
    data_dir = tmp_path / "data"
    thumbs_dir = data_dir / "thumbs"
    staging_dir = tmp_path / "staging"
    secrets_dir = tmp_path / "secrets"
    for d in (data_dir, thumbs_dir, staging_dir, secrets_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Write a tiny valid JPEG header thumbnail fixture
    (thumbs_dir / "2953075682.jpg").write_bytes(
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\xff\xd9"
    )

    settings = Settings(
        site_domain="vods.trin.wtf",
        site_title="TenzinNiznet VOD Archive",
        twitch_channel="TenzinNiznet",
        admin_token="secret-operator-token-123",
        admin_twitch_users=("trindotwtf", "tenzinniznet"),
        data_dir=data_dir,
        thumbs_dir=thumbs_dir,
        staging_dir=staging_dir,
        secrets_dir=secrets_dir,
    )
    store = CatalogStore.from_settings(settings)

    # Seed multi-part VOD 2953075682 (6h 15m 41s = 22541s -> 3 parts, part 3 private_pending)
    store.upsert_vod(
        "2953075682",
        channel="TenzinNiznet",
        title="Small changes may go unnoticed today, but one day you'll look back.",
        game="Just Chatting",
        uploaded_at="2026-12-08T18:30:00Z",
        duration_sec=22541.0,
        view_count=14089,
        twitch_url="https://www.twitch.tv/videos/2953075682",
        thumbnail_file="2953075682.jpg",
        status="uploaded",
    )
    store.replace_vod_parts(
        "2953075682",
        [
            {
                "part_index": 1,
                "part_count": 3,
                "start_sec": 0.0,
                "end_sec": 10800.0,
                "duration_sec": 10800.0,
                "youtube_id": "ytPartOne01",
                "youtube_url": "https://www.youtube.com/watch?v=ytPartOne01",
                "privacy_status": "unlisted",
                "state": "ready",
            },
            {
                "part_index": 2,
                "part_count": 3,
                "start_sec": 10800.0,
                "end_sec": 21600.0,
                "duration_sec": 10800.0,
                "youtube_id": "ytPartTwo02",
                "youtube_url": "https://www.youtube.com/watch?v=ytPartTwo02",
                "privacy_status": "unlisted",
                "state": "ready",
            },
            {
                "part_index": 3,
                "part_count": 3,
                "start_sec": 21600.0,
                "end_sec": 22541.0,
                "duration_sec": 941.0,
                "youtube_id": "ytPartThr03",
                "youtube_url": "https://www.youtube.com/watch?v=ytPartThr03",
                "privacy_status": "private",
                "state": "private_pending",
            },
        ],
    )

    # Seed single-part VOD
    store.upsert_vod(
        "2950000001",
        channel="TenzinNiznet",
        title="Short Cozy Stream",
        game="Minecraft",
        uploaded_at="2026-12-06T20:00:00Z",
        duration_sec=7200.0,
        view_count=5100,
        twitch_url="https://www.twitch.tv/videos/2950000001",
        thumbnail_file="",
        status="uploaded",
    )
    store.replace_vod_parts(
        "2950000001",
        [
            {
                "part_index": 1,
                "part_count": 1,
                "start_sec": 0.0,
                "end_sec": 7200.0,
                "duration_sec": 7200.0,
                "youtube_id": "ytSingle001",
                "youtube_url": "https://www.youtube.com/watch?v=ytSingle001",
                "privacy_status": "unlisted",
                "state": "ready",
            }
        ],
    )

    app = create_app(settings=settings, store=store)
    app.testing = True
    return app, app.test_client(), store, settings


def test_health_endpoint(web_env):
    _, client, _, _ = web_env
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data == {"ok": True, "db": "ok", "vod_count": 2}


def test_index_and_vod_deep_link_render_shell(web_env):
    _, client, _, _ = web_env

    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "TenzinNiznet VOD Archive" in html
    assert "vods.trin.wtf" in html
    assert "/static/archive.css" in html
    assert "/static/archive.js" in html

    deep = client.get("/vod/2953075682")
    assert deep.status_code == 200
    deep_html = deep.get_data(as_text=True)
    assert 'data-initial-vod="2953075682"' in deep_html


def test_static_assets_served(web_env):
    _, client, _, _ = web_env
    css_resp = client.get("/static/archive.css")
    assert css_resp.status_code == 200
    assert "#18191c" in css_resp.get_data(as_text=True)

    js_resp = client.get("/static/archive.js")
    assert js_resp.status_code == 200
    assert "youtube-nocookie.com/embed/" in js_resp.get_data(as_text=True)


def test_public_catalog_and_single_vod_endpoints(web_env):
    _, client, _, _ = web_env

    cat_resp = client.get("/api/catalog")
    assert cat_resp.status_code == 200
    assert cat_resp.headers.get("Cache-Control") == "no-store"
    payload = cat_resp.get_json()
    assert payload["site"] == {
        "domain": "vods.trin.wtf",
        "title": "TenzinNiznet VOD Archive",
        "channel": "TenzinNiznet",
    }
    assert len(payload["vods"]) == 2
    first = payload["vods"][0]
    assert first["vod_id"] == "2953075682"
    assert len(first["parts"]) == 3
    assert "local_path" not in first["parts"][0]

    vod_resp = client.get("/api/vods/2953075682")
    assert vod_resp.status_code == 200
    assert vod_resp.get_json()["vod_id"] == "2953075682"

    missing_resp = client.get("/api/vods/nonexistent-id")
    assert missing_resp.status_code == 404


def test_thumbnails_endpoint_valid_and_traversal_blocked(web_env):
    _, client, _, _ = web_env

    ok_resp = client.get("/thumbs/2953075682.jpg")
    assert ok_resp.status_code == 200
    assert ok_resp.data.startswith(b"\xff\xd8\xff")

    missing = client.get("/thumbs/missing.jpg")
    assert missing.status_code == 404

    invalid_ext = client.get("/thumbs/vods.db")
    assert invalid_ext.status_code == 404

    traversal = client.get("/thumbs/..%2Fvods.db")
    assert traversal.status_code == 404


def test_admin_endpoints_require_valid_bearer_token(web_env):
    _, client, _, _ = web_env

    # Missing token
    assert client.get("/api/admin/status").status_code == 401
    assert client.post("/api/admin/sync-request").status_code == 401
    assert (
        client.post(
            "/api/admin/parts/ytPartThr03/privacy", json={"state": "ready"}
        ).status_code
        == 401
    )

    # Wrong token
    bad_headers = {"Authorization": "Bearer wrong-token"}
    assert client.get("/api/admin/status", headers=bad_headers).status_code == 401
    assert (
        client.post("/api/admin/sync-request", headers=bad_headers).status_code == 401
    )
    assert (
        client.post(
            "/api/admin/parts/ytPartThr03/privacy",
            json={"state": "ready"},
            headers=bad_headers,
        ).status_code
        == 401
    )


def test_admin_status_sync_and_privacy_override(web_env):
    _, client, store, settings = web_env
    headers = {"Authorization": f"Bearer {settings.admin_token}"}

    # 1. Status endpoint
    run_id = store.start_pipeline_run()
    store.finish_pipeline_run(
        run_id, status="ok", vods_discovered=1, parts_uploaded=3, summary="ok"
    )

    status_resp = client.get("/api/admin/status", headers=headers)
    assert status_resp.status_code == 200
    status_data = status_resp.get_json()
    assert status_data["ok"] is True
    assert status_data["counts"]["vods"]["uploaded"] == 2
    assert status_data["counts"]["parts"]["ready"] == 3
    assert status_data["counts"]["parts"]["private_pending"] == 1
    assert status_data["sync_requested"] is False
    assert isinstance(status_data["staging_disk_free_bytes"], int)
    assert len(status_data["pipeline_runs"]) == 1

    # 2. Sync request endpoint
    sync_resp = client.post("/api/admin/sync-request", headers=headers)
    assert sync_resp.status_code == 200
    assert sync_resp.get_json()["sync_requested"] is True
    assert store.is_sync_requested() is True

    # 3. Manual privacy override endpoint
    bad_state = client.post(
        "/api/admin/parts/ytPartThr03/privacy",
        json={"state": "invalid_state"},
        headers=headers,
    )
    assert bad_state.status_code == 400

    not_found = client.post(
        "/api/admin/parts/unknownYtId/privacy",
        json={"state": "ready"},
        headers=headers,
    )
    assert not_found.status_code == 404

    ok_override = client.post(
        "/api/admin/parts/ytPartThr03/privacy",
        json={"state": "ready"},
        headers=headers,
    )
    assert ok_override.status_code == 200
    assert ok_override.get_json() == {
        "ok": True,
        "youtube_id": "ytPartThr03",
        "state": "ready",
        "privacy_status": "unlisted",
    }

    # Verify catalog immediately reflects promotion
    vod_after = client.get("/api/vods/2953075682").get_json()
    part3 = [p for p in vod_after["parts"] if p["part_index"] == 3][0]
    assert part3["state"] == "ready"
    assert part3["privacy_status"] == "unlisted"
    assert settings.catalog_path.is_file()


def test_admin_endpoints_reject_when_admin_token_unconfigured(tmp_path: Path):
    settings = Settings(
        admin_token="",
        data_dir=tmp_path / "data",
        thumbs_dir=tmp_path / "data" / "thumbs",
        staging_dir=tmp_path / "staging",
        secrets_dir=tmp_path / "secrets",
    )
    settings.ensure_dirs()
    store = CatalogStore.from_settings(settings)
    app = create_app(settings=settings, store=store)
    client = app.test_client()

    assert client.get("/api/admin/status").status_code == 401
    assert (
        client.get(
            "/api/admin/status", headers={"Authorization": "Bearer "}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/admin/sync-request", headers={"Authorization": "Bearer anything"}
        ).status_code
        == 401
    )


def test_empty_catalog_health_and_api(tmp_path: Path):
    settings = Settings(
        data_dir=tmp_path / "data",
        thumbs_dir=tmp_path / "data" / "thumbs",
        staging_dir=tmp_path / "staging",
        secrets_dir=tmp_path / "secrets",
    )
    settings.ensure_dirs()
    store = CatalogStore.from_settings(settings)
    app = create_app(settings=settings, store=store)
    client = app.test_client()

    health = client.get("/health")
    assert health.status_code == 200
    assert health.get_json() == {"ok": True, "db": "ok", "vod_count": 0}

    cat = client.get("/api/catalog")
    assert cat.status_code == 200
    assert cat.get_json()["vods"] == []


def test_chat_endpoint_serves_gzip_and_blocks_invalid_id(tmp_path):
    import gzip
    import json
    from vods_common import CatalogStore, Settings
    from vods_web.server import create_app

    settings = Settings(
        data_dir=tmp_path / "data",
        thumbs_dir=tmp_path / "data" / "thumbs",
        chats_dir=tmp_path / "data" / "chats",
        staging_dir=tmp_path / "staging",
        secrets_dir=tmp_path / "secrets",
        admin_token="test-token",
    )
    settings.ensure_dirs()
    store = CatalogStore.from_settings(settings)

    payload = {
        "v": 1,
        "vod_id": "2956922207",
        "count": 1,
        "comments": [[5.0, "NuVant", "#FF4500", ["hi"]]],
    }
    gz_file = settings.chats_dir / "2956922207.json.gz"
    gz_file.write_bytes(gzip.compress(json.dumps(payload).encode("utf-8")))

    app = create_app(settings=settings, store=store)
    client = app.test_client()

    # Valid gzipped chat (plain client)
    resp = client.get("/api/vods/2956922207/chat")
    assert resp.status_code == 200
    assert resp.get_json()["count"] == 1

    # Valid gzipped chat (gzip client)
    resp_gz = client.get(
        "/api/vods/2956922207/chat", headers={"Accept-Encoding": "gzip"}
    )
    assert resp_gz.status_code == 200
    assert resp_gz.headers.get("Content-Encoding") == "gzip"
    assert json.loads(gzip.decompress(resp_gz.data))["vod_id"] == "2956922207"

    # Missing chat
    assert client.get("/api/vods/9999999999/chat").status_code == 404

    # Invalid ID / path traversal blocked
    assert client.get("/api/vods/..%2Fsecret/chat").status_code == 404
    assert client.get("/api/vods/not-a-number/chat").status_code == 404

    # Full VOD chat log HTML viewer page renders for existing VOD and 404s for missing/invalid
    store.upsert_vod(
        vod_id="2956922207",
        channel="TenzinNiznet",
        title="Test Chat Log Stream",
        game="Just Chatting",
        duration_sec=3600,
        uploaded_at="2026-12-15T00:00:00Z",
        twitch_url="https://www.twitch.tv/videos/2956922207",
    )
    r_log_page = client.get("/vod/2956922207/chat")
    assert r_log_page.status_code == 200
    assert b"Test Chat Log Stream" in r_log_page.data
    assert client.get("/vod/9999999999/chat").status_code == 404
    assert client.get("/vod/not-a-number/chat").status_code == 404


def test_legal_pages_render(tmp_path):
    from vods_common import CatalogStore, Settings
    from vods_web.server import create_app

    settings = Settings(
        site_domain="tenzinvods.com",
        data_dir=tmp_path / "data",
        thumbs_dir=tmp_path / "data" / "thumbs",
        chats_dir=tmp_path / "data" / "chats",
        staging_dir=tmp_path / "staging",
        secrets_dir=tmp_path / "secrets",
    )
    settings.ensure_dirs()
    app = create_app(settings=settings, store=CatalogStore.from_settings(settings))
    client = app.test_client()

    r_priv = client.get("/privacy-policy")
    assert r_priv.status_code == 200
    assert b"Privacy Policy" in r_priv.data
    assert b"tenzinvods.com" in r_priv.data

    r_tos = client.get("/terms-of-service")
    assert r_tos.status_code == 200
    assert b"Terms of Service" in r_tos.data
    assert b"tenzinvods.com" in r_tos.data

    import html

    r_faq = client.get("/faq")
    assert r_faq.status_code == 200
    faq_text = html.unescape(r_faq.get_data(as_text=True))
    assert "How long is each VOD stored for?" in faq_text
    assert "foreseeable future" in faq_text
    assert "Why are YouTube uploads muted or missing parts of the stream?" in faq_text
    assert "Why can't I see any videos on the YouTube channel?" in faq_text
    assert "Can I download part or the entire unmuted VOD?" in faq_text
    assert "https://github.com/yt-dlp/yt-dlp" in faq_text
    assert "tenzinvods.com" in faq_text

    # Home page footer links to the FAQ page
    assert b'href="/faq"' in client.get("/").data


def test_visitor_country_header_injected(web_env):
    _, client, _, _ = web_env
    r_us = client.get("/", headers={"CF-IPCountry": "US"})
    assert r_us.status_code == 200
    assert 'data-country="US"' in r_us.get_data(as_text=True)

    r_gb = client.get("/", headers={"CF-IPCountry": "GB"})
    assert r_gb.status_code == 200
    assert 'data-country="GB"' in r_gb.get_data(as_text=True)

    r_de = client.get("/vod/2953075682", headers={"CF-IPCountry": "DE"})
    assert r_de.status_code == 200
    assert 'data-country="DE"' in r_de.get_data(as_text=True)


def test_progress_endpoint(web_env):
    from vods_common.progress import write_progress

    _, client, _, settings = web_env

    # Idle by default
    r0 = client.get("/api/progress")
    assert r0.status_code == 200
    assert r0.get_json()["active"] is False

    # Active upload progress reported
    write_progress(
        settings.data_dir,
        active=True,
        stage="uploading",
        vod_id="2956922207",
        title="Test Stream",
        percent=42.5,
        speed_bps=12_500_000,
        bytes_done=500_000_000,
        bytes_total=1_200_000_000,
        detail="Uploading Part 1/2",
    )
    r1 = client.get("/api/progress")
    assert r1.status_code == 200
    body = r1.get_json()
    assert body["active"] is True
    assert body["stage"] == "uploading"
    assert body["percent"] == 42.5
    assert body["speed_bps"] == 12_500_000


def test_live_endpoint(web_env, monkeypatch):
    import vods_web.server as srv

    _, client, _, _ = web_env

    monkeypatch.setattr(
        srv,
        "fetch_twitch_live_status",
        lambda ch: {
            "live": True,
            "channel": ch,
            "url": f"https://www.twitch.tv/{ch.lower()}",
            "title": "Live Test Stream",
            "game": "Just Chatting",
            "viewers": 1450,
        },
    )
    resp = client.get("/api/live")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["live"] is True
    assert body["game"] == "Just Chatting"
    assert body["viewers"] == 1450


def test_emotes_endpoint(web_env, monkeypatch):
    import vods_web.server as srv

    _, client, _, _ = web_env

    monkeypatch.setattr(
        srv,
        "fetch_third_party_emotes",
        lambda ch: {
            "channel": ch,
            "user_id": "108586685",
            "count": 2,
            "emotes": {
                "OOOO": "https://cdn.7tv.app/emote/abc/2x.webp",
                "LimeD": "https://cdn.7tv.app/emote/def/2x.webp",
            },
        },
    )
    resp = client.get("/api/emotes")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["count"] == 2
    assert body["emotes"]["OOOO"] == "https://cdn.7tv.app/emote/abc/2x.webp"


def test_vod_download_endpoint(web_env):
    _, client, store, _ = web_env

    # VOD without hls_url returns 404 download_unavailable
    r_missing = client.get("/api/vods/2953075682/download")
    assert r_missing.status_code == 404
    assert r_missing.get_json()["error"] == "download_unavailable"

    # Invalid VOD ID blocked
    assert client.get("/api/vods/not-a-number/download").status_code == 404

    # HLS segment range parsing helper slices accurately
    import io
    from vods_web import server as web_server

    playlist = (
        "#EXTM3U\n"
        "#EXT-X-VERSION:3\n"
        "#EXTINF:10.0,\nseg_000.ts\n"
        "#EXTINF:10.0,\nseg_001.ts\n"
        "#EXTINF:10.0,\nseg_002.ts\n"
        "#EXTINF:10.0,\nseg_003.ts\n"
    ).encode("utf-8")

    class _FakePlResp(io.BytesIO):
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    orig_urlopen = web_server.urllib.request.urlopen
    try:
        web_server.urllib.request.urlopen = lambda req, timeout=15: _FakePlResp(playlist)
        all_segs = web_server._parse_hls_segments("https://cdn.example.com/vods/1/index.m3u8")
        assert len(all_segs) == 4
        assert all_segs[0] == "https://cdn.example.com/vods/1/seg_000.ts"
        sliced = web_server._parse_hls_segments(
            "https://cdn.example.com/vods/1/index.m3u8", start_sec=12.0, end_sec=25.0
        )
        assert sliced == [
            "https://cdn.example.com/vods/1/seg_001.ts",
            "https://cdn.example.com/vods/1/seg_002.ts",
        ]
    finally:
        web_server.urllib.request.urlopen = orig_urlopen


def test_twitch_admin_delete_permissions(web_env, monkeypatch):
    import vods_web.server as srv

    _, client, store, _ = web_env
    monkeypatch.setenv("TWITCH_CLIENT_ID", "test-twitch-client-id")

    def fake_validate(token: str, expected_client_id: str = ""):
        mapping = {
            "tok-trin": {
                "login": "trindotwtf",
                "user_id": "130787130",
                "client_id": expected_client_id,
            },
            "tok-tenzin": {
                "login": "tenzinniznet",
                "user_id": "108586685",
                "client_id": expected_client_id,
            },
            "tok-viewer": {
                "login": "randomviewer123",
                "user_id": "999999",
                "client_id": expected_client_id,
            },
        }
        return mapping.get(token)

    monkeypatch.setattr(srv, "validate_twitch_oauth_token", fake_validate)

    # 1. Anonymous user -> is_admin False, delete -> 401
    r_anon = client.get("/api/admin/me")
    assert r_anon.status_code == 200
    assert r_anon.get_json()["is_admin"] is False
    assert client.delete("/api/admin/vods/2953075682").status_code == 401

    # 2. Normal logged-in Twitch viewer -> is_admin False, delete -> 403
    r_viewer = client.get(
        "/api/admin/me", headers={"Authorization": "Bearer tok-viewer"}
    )
    assert r_viewer.status_code == 200
    assert r_viewer.get_json()["authenticated"] is True
    assert r_viewer.get_json()["is_admin"] is False
    assert (
        client.delete(
            "/api/admin/vods/2953075682",
            headers={"Authorization": "Bearer tok-viewer"},
        ).status_code
        == 403
    )

    # 3. Both trindotwtf and tenzinniznet have is_admin True
    for tok, expected_login in [
        ("tok-trin", "trindotwtf"),
        ("tok-tenzin", "tenzinniznet"),
    ]:
        r_adm = client.get("/api/admin/me", headers={"Authorization": f"Bearer {tok}"})
        assert r_adm.status_code == 200
        assert r_adm.get_json()["is_admin"] is True
        assert r_adm.get_json()["login"] == expected_login

    # 4. Delete by trindotwtf removes VOD from DB, catalog, and local thumbs
    r_del = client.delete(
        "/api/admin/vods/2953075682",
        headers={"Authorization": "Bearer tok-trin"},
        json={"delete_youtube": True},
    )
    assert r_del.status_code == 200
    del_body = r_del.get_json()
    assert del_body["ok"] is True
    assert del_body["deleted_by"] == "trindotwtf"
    assert store.get_vod("2953075682") is None
    assert client.get("/api/vods/2953075682").status_code == 404


def test_sprites_api_endpoint(web_env):
    _, client, _, settings = web_env
    # Missing manifest returns 404
    assert client.get("/api/vods/2953075682/sprites").status_code == 404

    # Present manifest returns 200 with sheet URLs
    (settings.thumbs_dir / "sprite_2953075682_001.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    (settings.thumbs_dir / "sprite_2953075682.json").write_text(
        '{"ok": true, "vod_id": "2953075682", "interval_sec": 20, "thumb_w": 160, "thumb_h": 90, "cols": 10, "rows": 10, "sheets": ["/thumbs/sprite_2953075682_001.jpg"]}',
        encoding="utf-8",
    )
    resp = client.get("/api/vods/2953075682/sprites")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert data["sheets"] == ["/thumbs/sprite_2953075682_001.jpg"]
    assert client.get("/thumbs/sprite_2953075682_001.jpg").status_code == 200


def test_youtube_playlists_endpoint(web_env):
    _, client, store, _ = web_env

    resp = client.get("/api/youtube-playlists")
    assert resp.status_code == 200
    assert resp.get_json() == {"playlists": []}

    store.set_kv_state(
        "youtube_playlist:2026-12",
        '{"month": "2026-12", "title": "December 2026", '
        '"playlist_id": "PL_DEC", "url": "https://www.youtube.com/playlist?list=PL_DEC", '
        '"privacy_status": "public"}',
    )
    store.set_kv_state(
        "youtube_playlist:2027-01",
        '{"month": "2027-01", "title": "January 2027", '
        '"playlist_id": "PL_JAN", "url": "https://www.youtube.com/playlist?list=PL_JAN", '
        '"privacy_status": "public"}',
    )

    resp = client.get("/api/youtube-playlists")
    assert resp.status_code == 200
    playlists = resp.get_json()["playlists"]
    assert [p["month"] for p in playlists] == ["2027-01", "2026-12"]
    assert playlists[1]["title"] == "December 2026"
    assert playlists[1]["url"] == "https://www.youtube.com/playlist?list=PL_DEC"


def test_faq_editor_permissions_and_persistence(web_env, monkeypatch):
    from vods_web import server as web_server

    _, client, _, _ = web_env
    monkeypatch.delenv("FAQ_EDITOR_USERS", raising=False)
    monkeypatch.setenv("TWITCH_CLIENT_ID", "test-twitch-client-id")

    # Public /faq and /faq/edit render cleanly
    r_faq = client.get("/faq")
    assert r_faq.status_code == 200
    assert b"Cloudflare-Backblaze Bandwidth Alliance" in r_faq.data
    assert b"https://github.com/trinlol/tenzinvods" in r_faq.data
    assert client.get("/faq/edit").status_code == 200

    # Unauthenticated PUT is rejected with 401
    r_unauth = client.put("/api/admin/faq", json={"items": [{"question": "Q", "answer": "A"}]})
    assert r_unauth.status_code == 401

    # Mock Twitch OAuth token validation for different users
    def fake_validate(token, expected_client_id=""):
        mapping = {
            "tok-trin": {"login": "trindotwtf", "user_id": "1", "client_id": expected_client_id},
            "tok-other": {"login": "tenzinniznet", "user_id": "2", "client_id": expected_client_id},
        }
        return mapping.get(token)

    monkeypatch.setattr(web_server, "validate_twitch_oauth_token", fake_validate)

    # Non-editor Twitch user (even tenzinniznet) gets can_edit_faq=False and 403 on PUT
    r_me_other = client.get("/api/admin/me", headers={"Authorization": "Bearer tok-other"})
    assert r_me_other.status_code == 200
    assert r_me_other.get_json()["can_edit_faq"] is False

    r_forbid = client.put(
        "/api/admin/faq",
        headers={"Authorization": "Bearer tok-other"},
        json={"items": [{"question": "Hacked", "answer": "No"}]},
    )
    assert r_forbid.status_code == 403

    # TRINdotwtf gets can_edit_faq=True and can update FAQ with safe link rendering & XSS escaping
    r_me_trin = client.get("/api/admin/me", headers={"Authorization": "Bearer tok-trin"})
    assert r_me_trin.status_code == 200
    assert r_me_trin.get_json()["can_edit_faq"] is True

    r_save = client.put(
        "/api/admin/faq",
        headers={"Authorization": "Bearer tok-trin"},
        json={
            "items": [
                {
                    "question": "Custom Heading <script>alert(1)</script>",
                    "answer": "Check [our repo](https://github.com/trinlol/tenzinvods) & <b>safe</b>\nSecond line",
                }
            ]
        },
    )
    assert r_save.status_code == 200
    assert r_save.get_json()["ok"] is True

    r_faq_updated = client.get("/faq")
    assert r_faq_updated.status_code == 200
    assert b"<script>alert(1)</script>" not in r_faq_updated.data
    assert b"&lt;script&gt;alert(1)&lt;/script&gt;" in r_faq_updated.data
    assert b'<a href="https://github.com/trinlol/tenzinvods" target="_blank" rel="noopener noreferrer">our repo</a>' in r_faq_updated.data
    assert b"<br>Second line" in r_faq_updated.data

    # Reset restores defaults
    r_reset = client.put(
        "/api/admin/faq",
        headers={"Authorization": "Bearer tok-trin"},
        json={"reset": True},
    )
    assert r_reset.status_code == 200
    assert len(r_reset.get_json()["items"]) >= 5


def test_admin_security_hardening(web_env, monkeypatch):
    from vods_web import server as web_server

    _, client, _, _ = web_env
    monkeypatch.delenv("FAQ_EDITOR_USERS", raising=False)

    # 1. Security headers present on pages
    r_home = client.get("/")
    assert r_home.headers.get("X-Frame-Options") == "SAMEORIGIN"
    assert r_home.headers.get("X-Content-Type-Options") == "nosniff"

    # 2. Fail closed when TWITCH_CLIENT_ID is unset
    monkeypatch.delenv("TWITCH_CLIENT_ID", raising=False)
    monkeypatch.setattr(
        web_server,
        "validate_twitch_oauth_token",
        lambda tok, expected_client_id="": {
            "login": "trindotwtf",
            "user_id": "1",
            "client_id": expected_client_id,
        },
    )
    assert (
        client.delete(
            "/api/admin/vods/2953075682",
            headers={"Authorization": "Bearer tok-trin"},
        ).status_code
        == 401
    )

    # 3. Twitch user literally named "operator" must NOT get operator/FAQ/delete rights
    monkeypatch.setenv("TWITCH_CLIENT_ID", "real-client-id")
    monkeypatch.setattr(
        web_server,
        "validate_twitch_oauth_token",
        lambda tok, expected_client_id="": (
            {"login": "operator", "user_id": "999", "client_id": expected_client_id}
            if tok == "tok-operator-twitch"
            else {"login": "trindotwtf", "user_id": "1", "client_id": expected_client_id}
            if tok == "tok-trin"
            else None
        ),
    )
    r_op_me = client.get(
        "/api/admin/me", headers={"Authorization": "Bearer tok-operator-twitch"}
    )
    assert r_op_me.status_code == 200
    op_data = r_op_me.get_json()
    assert op_data["authenticated"] is True
    assert op_data["is_admin"] is False
    assert op_data["can_edit_faq"] is False
    assert (
        client.put(
            "/api/admin/faq",
            headers={"Authorization": "Bearer tok-operator-twitch"},
            json={"items": [{"question": "Pwn", "answer": "No"}]},
        ).status_code
        == 403
    )
    assert (
        client.delete(
            "/api/admin/vods/2953075682",
            headers={"Authorization": "Bearer tok-operator-twitch"},
        ).status_code
        == 403
    )

    # 4. Cross-origin Origin header blocked on mutating admin endpoints even with valid token
    assert (
        client.delete(
            "/api/admin/vods/2953075682",
            headers={
                "Authorization": "Bearer tok-trin",
                "Origin": "https://evil.example.com",
            },
        ).status_code
        == 403
    )
    assert (
        client.put(
            "/api/admin/faq",
            headers={
                "Authorization": "Bearer tok-trin",
                "Origin": "https://evil.example.com",
            },
            json={"items": [{"question": "CSRF", "answer": "Blocked"}]},
        ).status_code
        == 403
    )


def test_streamer_logs_endpoint_filters_and_sorts(web_env, monkeypatch):
    from vods_web import server as web_server

    _, client, _, _ = web_env

    def fake_http_get_json(url: str, timeout: float = 10.0):
        if "/channel/tenzinniznet/" in url:
            return {
                "messages": [
                    {
                        "id": "m1",
                        "type": 1,
                        "channel": "tenzinniznet",
                        "displayName": "TenzinNiznet",
                        "text": "No love today boys",
                        "timestamp": "2026-12-15T20:11:14.980Z",
                        "tags": {"emotes": ""},
                    },
                    {
                        "id": "m_sys",
                        "type": 4,
                        "channel": "tenzinniznet",
                        "displayName": "TenzinNiznet",
                        "text": "system notice should be skipped",
                        "timestamp": "2026-12-15T21:00:00.000Z",
                        "tags": {},
                    },
                ]
            }
        if "/channel/erobb221/" in url:
            return {
                "messages": [
                    {
                        "id": "m2",
                        "type": 1,
                        "channel": "erobb221",
                        "displayName": "TenzinNiznet",
                        "text": "tenziJUQQIN hello",
                        "timestamp": "2026-12-15T20:55:45.000Z",
                        "tags": {"emotes": "emotesv2_abc:0-10"},
                    }
                ]
            }
        raise RuntimeError("not found")

    monkeypatch.setenv("STREAMER_LOG_CHANNELS", "tenzinniznet,erobb221")
    monkeypatch.setattr(web_server, "_http_get_json", fake_http_get_json)

    resp = client.get("/api/streamer-logs")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    msgs = data["messages"]
    assert len(msgs) == 2
    assert msgs[0]["channel"] == "erobb221"
    assert msgs[0]["emotes"] == [{"id": "emotesv2_abc", "start": 0, "end": 10}]
    assert msgs[1]["channel"] == "tenzinniznet"
    assert all(m["id"] != "m_sys" for m in msgs)


def test_clips_storage_and_api_endpoint(web_env, monkeypatch):
    from vods_web import server as web_server

    _, client, store, _ = web_env

    sample_clips = [
        {
            "clip_id": "101",
            "slug": "FirstClipSlug",
            "title": "Funny moment in GTA",
            "url": "https://www.twitch.tv/tenzinniznet/clip/FirstClipSlug",
            "embed_url": "https://clips.twitch.tv/embed?clip=FirstClipSlug",
            "thumbnail_url": "https://static-cdn.jtvnw.net/clip1.jpg",
            "curator_login": "c_l_o_b",
            "curator_name": "c_l_o_b",
            "game": "Grand Theft Auto VI",
            "view_count": 50,
            "duration_sec": 30,
            "vod_id": "2953075682",
            "vod_offset_sec": 1200,
            "created_at": "2026-12-15T01:00:00Z",
        },
        {
            "clip_id": "102",
            "slug": "SecondClipSlug",
            "title": "Brand new clip",
            "url": "https://www.twitch.tv/tenzinniznet/clip/SecondClipSlug",
            "embed_url": "https://clips.twitch.tv/embed?clip=SecondClipSlug",
            "thumbnail_url": "https://static-cdn.jtvnw.net/clip2.jpg",
            "curator_login": "rolungs",
            "curator_name": "rolungs",
            "game": "Just Chatting",
            "view_count": 5,
            "duration_sec": 15,
            "vod_id": "2953075682",
            "vod_offset_sec": 2400,
            "created_at": "2026-12-15T04:00:00Z",
        },
    ]

    monkeypatch.setattr(
        web_server,
        "fetch_twitch_clips",
        lambda channel, period="LAST_DAY", max_pages=3, page_size=50: sample_clips,
    )

    # Refresh ingests and persists clips into SQLite
    r_ref = client.get("/api/clips?refresh=1&sort=newest")
    assert r_ref.status_code == 200
    body = r_ref.get_json()
    assert body["ok"] is True
    assert body["total_count"] == 2
    assert [c["slug"] for c in body["clips"]] == ["SecondClipSlug", "FirstClipSlug"]

    # Sort by views works
    r_views = client.get("/api/clips?sort=views")
    assert [c["slug"] for c in r_views.get_json()["clips"]] == [
        "FirstClipSlug",
        "SecondClipSlug",
    ]

    # Search by clipper or title works
    r_search = client.get("/api/clips?q=c_l_o_b")
    assert [c["slug"] for c in r_search.get_json()["clips"]] == ["FirstClipSlug"]

    # Re-upserting with higher views updates without duplicating
    updated = dict(sample_clips[0], view_count=120)
    assert store.upsert_clips([updated]) == 0
    clips_after, total_after = store.list_clips(sort="views")
    assert total_after == 2
    assert clips_after[0]["view_count"] == 120

    # Clip download rejects unknown/invalid slugs with 404
    assert client.get("/api/clips/UnknownClipSlug/download").status_code == 404
    assert client.get("/api/clips/bad!slug/download").status_code == 404

    # Clip download streams saved clip as attachment MP4
    import io

    class _FakeResp(io.BytesIO):
        def __init__(self, payload: bytes):
            super().__init__(payload)
            self.headers = {"Content-Length": str(len(payload))}

    monkeypatch.setattr(
        web_server,
        "resolve_twitch_clip_mp4_url",
        lambda slug: "https://d1ndex63qxojbr.cloudfront.net/fake.mp4?sig=x&token=y",
    )
    monkeypatch.setattr(
        web_server.urllib.request,
        "urlopen",
        lambda req, timeout=15: _FakeResp(b"FAKE_MP4_BYTES"),
    )
    r_dl = client.get("/api/clips/FirstClipSlug/download")
    assert r_dl.status_code == 200
    assert r_dl.data == b"FAKE_MP4_BYTES"
    assert "attachment" in (r_dl.headers.get("Content-Disposition") or "")
    assert "FirstClipSlug.mp4" in (r_dl.headers.get("Content-Disposition") or "")


def test_api_badges_returns_and_caches_twitch_badges(web_env, monkeypatch):
    import vods_web.server as web_server

    _app, _client, store, settings = web_env
    calls = {"n": 0}

    def fake_fetch(channel: str):
        calls["n"] += 1
        return {
            "channel": channel,
            "count": 2,
            "badges": {
                "moderator/1": ["https://static-cdn.jtvnw.net/badges/v1/mod/2", "Moderator"],
                "subscriber/12": ["https://static-cdn.jtvnw.net/badges/v1/sub12/2", "1-Year Subscriber"],
            },
        }

    monkeypatch.setattr(web_server, "fetch_twitch_badges", fake_fetch)
    app = create_app(settings=settings, store=store)
    client = app.test_client()

    r1 = client.get("/api/badges")
    assert r1.status_code == 200
    body = r1.get_json()
    assert body["count"] == 2
    assert body["badges"]["moderator/1"][1] == "Moderator"
    assert body["badges"]["subscriber/12"][1] == "1-Year Subscriber"
    assert "max-age=3600" in (r1.headers.get("Cache-Control") or "")

    # Second call should serve from in-memory cache without re-fetching
    r2 = client.get("/api/badges")
    assert r2.status_code == 200
    assert calls["n"] == 1
    assert (settings.db_path.parent / "badges_cache.json").is_file()


def test_api_streamer_logs_syncs_across_workers_and_no_store(web_env, monkeypatch):
    import json
    import os
    import vods_web.server as web_server

    _app, _client, store, settings = web_env
    first_payload = {
        "user": settings.twitch_channel.lower(),
        "count": 1,
        "messages": [{"id": "m1", "channel": "tenzinniznet", "text": "older msg", "timestamp": "2026-12-16T10:00:00Z"}],
    }
    second_payload = {
        "user": settings.twitch_channel.lower(),
        "count": 1,
        "messages": [{"id": "m2", "channel": "tenzinniznet", "text": "newest msg", "timestamp": "2026-12-16T11:30:00Z"}],
    }

    monkeypatch.setattr(web_server, "fetch_streamer_chat_logs", lambda ch: first_payload)
    worker_a = create_app(settings=settings, store=store).test_client()
    worker_b = create_app(settings=settings, store=store).test_client()

    # Worker A fetches initial logs and writes disk cache; Worker B warms from disk
    ra1 = worker_a.get("/api/streamer-logs")
    assert ra1.status_code == 200
    assert ra1.headers.get("Cache-Control") == "no-store"
    assert ra1.get_json()["messages"][0]["id"] == "m1"

    rb1 = worker_b.get("/api/streamer-logs")
    assert rb1.get_json()["messages"][0]["id"] == "m1"

    # Simulate another worker writing newer messages to disk with a newer mtime
    cache_file = settings.db_path.parent / "streamer_logs_cache.json"
    cache_file.write_text(json.dumps(second_payload), encoding="utf-8")
    st = cache_file.stat()
    os.utime(cache_file, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

    # Worker B must immediately pick up the newer disk cache instead of serving stale memory
    rb2 = worker_b.get("/api/streamer-logs")
    assert rb2.status_code == 200
    assert rb2.headers.get("Cache-Control") == "no-store"
    assert rb2.get_json()["messages"][0]["id"] == "m2"

    # A partial/degraded refresh returning only older messages must MERGE and never lose newer messages
    older_partial = {
        "user": settings.twitch_channel.lower(),
        "count": 1,
        "messages": [{"id": "m0", "channel": "zoil", "text": "old fallback msg", "timestamp": "2026-12-01T10:00:00Z"}],
    }
    fetch_calls = {"n": 0}

    def counting_fetch(ch):
        fetch_calls["n"] += 1
        return older_partial

    monkeypatch.setattr(web_server, "fetch_streamer_chat_logs", counting_fetch)
    # Age out the 10s cooldown via backdated disk mtime + fresh app instance (still under 60s TTL)
    st2 = cache_file.stat()
    os.utime(cache_file, ns=(st2.st_atime_ns, st2.st_mtime_ns - 20_000_000_000))
    worker_c = create_app(settings=settings, store=store).test_client()

    # Non-admin ?refresh=1 is ignored (cannot abuse Rustlog)
    r_pub = worker_c.get("/api/streamer-logs?refresh=1")
    assert r_pub.status_code == 200
    assert fetch_calls["n"] == 0

    # Admin ?refresh=1 runs synchronously and merges without losing newer messages
    rc = worker_c.get(
        "/api/streamer-logs?refresh=1",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
    )
    assert rc.status_code == 200
    assert fetch_calls["n"] == 1
    ids = [m["id"] for m in rc.get_json()["messages"]]
    assert ids[0] == "m2"
    assert "m0" in ids


def test_privacy_and_terms_editor_permissions_and_persistence(web_env, monkeypatch):
    import vods_web.server as web_server

    _, client, _, _ = web_env
    monkeypatch.delenv("FAQ_EDITOR_USERS", raising=False)
    monkeypatch.setenv("TWITCH_CLIENT_ID", "test-twitch-client-id")

    # Edit pages render and public GET endpoints return default sections
    assert client.get("/privacy-policy/edit").status_code == 200
    assert client.get("/terms-of-service/edit").status_code == 200
    assert client.get("/api/legal/unknown").status_code == 404
    assert client.put("/api/admin/legal/unknown", json={"items": []}).status_code == 404

    r_priv_api = client.get("/api/legal/privacy")
    assert r_priv_api.status_code == 200
    assert len(r_priv_api.get_json()["items"]) >= 5

    r_terms_api = client.get("/api/legal/terms")
    assert r_terms_api.status_code == 200
    assert len(r_terms_api.get_json()["items"]) >= 5

    # Unauthenticated PUT rejected
    assert client.put("/api/admin/legal/privacy", json={"items": [{"question": "Q", "answer": "A"}]}).status_code == 401
    assert client.put("/api/admin/legal/terms", json={"items": [{"question": "Q", "answer": "A"}]}).status_code == 401

    def fake_validate(token, expected_client_id=""):
        return {
            "tok-trin": {"login": "trindotwtf", "user_id": "1", "client_id": expected_client_id},
            "tok-other": {"login": "tenzinniznet", "user_id": "2", "client_id": expected_client_id},
        }.get(token)

    monkeypatch.setattr(web_server, "validate_twitch_oauth_token", fake_validate)

    # Non-editor gets 403
    assert client.put(
        "/api/admin/legal/privacy",
        headers={"Authorization": "Bearer tok-other"},
        json={"items": [{"question": "Q", "answer": "A"}]},
    ).status_code == 403

    # trindotwtf can update Privacy Policy and Terms of Service, XSS is escaped, and reset restores defaults
    r_save_priv = client.put(
        "/api/admin/legal/privacy",
        headers={"Authorization": "Bearer tok-trin"},
        json={"items": [{"question": "Custom Privacy", "answer": "Check [Example](https://example.com) <script>bad()</script>"}]},
    )
    assert r_save_priv.status_code == 200
    html_priv = client.get("/privacy-policy").get_data(as_text=True)
    assert "Custom Privacy" in html_priv
    assert 'href="https://example.com"' in html_priv
    assert "<script>bad()</script>" not in html_priv

    r_save_terms = client.put(
        "/api/admin/legal/terms",
        headers={"Authorization": "Bearer tok-trin"},
        json={"items": [{"question": "Custom Terms", "answer": "Be nice on the site."}]},
    )
    assert r_save_terms.status_code == 200
    html_terms = client.get("/terms-of-service").get_data(as_text=True)
    assert "Custom Terms" in html_terms
    assert "Be nice on the site." in html_terms

    # Reset restores defaults
    r_reset = client.put(
        "/api/admin/legal/privacy",
        headers={"Authorization": "Bearer tok-trin"},
        json={"reset": True},
    )
    assert r_reset.status_code == 200
    assert r_reset.get_json()["reset"] is True
    assert "Information We Collect" in client.get("/privacy-policy").get_data(as_text=True)


def test_site_visits_counter_and_trindotwtf_only_visibility(web_env, monkeypatch):
    import vods_web.server as web_server

    _, client, _, _ = web_env
    monkeypatch.setenv("TWITCH_CLIENT_ID", "test-twitch-client-id")

    def fake_validate(token, expected_client_id=""):
        return {
            "tok-trin": {"login": "trindotwtf", "user_id": "1", "client_id": expected_client_id},
            "tok-tenzin": {"login": "tenzinniznet", "user_id": "2", "client_id": expected_client_id},
            "tok-viewer": {"login": "randomviewer", "user_id": "3", "client_id": expected_client_id},
        }.get(token)

    monkeypatch.setattr(web_server, "validate_twitch_oauth_token", fake_validate)

    # Bot requests do not increment visits
    assert client.get("/", headers={"User-Agent": "Googlebot/2.1"}).status_code == 200
    assert client.get("/", headers={"User-Agent": "curl/8.4.0"}).status_code == 200

    # Two distinct browser visitors increment visits once each; rapid duplicate is deduped
    assert client.get("/", headers={"User-Agent": "Mozilla/5.0 Chrome/120", "CF-Connecting-IP": "1.1.1.1"}).status_code == 200
    assert client.get("/", headers={"User-Agent": "Mozilla/5.0 Chrome/120", "CF-Connecting-IP": "1.1.1.1"}).status_code == 200
    assert client.get("/vod/2953075682", headers={"User-Agent": "Mozilla/5.0 Firefox/130", "CF-Connecting-IP": "2.2.2.2"}).status_code == 200

    # trindotwtf sees exact site_visits count
    r_trin = client.get("/api/admin/me", headers={"Authorization": "Bearer tok-trin"})
    assert r_trin.status_code == 200
    assert r_trin.get_json()["site_visits"] == 2

    # tenzinniznet, normal viewers, and anonymous callers do NOT receive site_visits
    for hdrs in (
        {"Authorization": "Bearer tok-tenzin"},
        {"Authorization": "Bearer tok-viewer"},
        {},
    ):
        r = client.get("/api/admin/me", headers=hdrs)
        assert r.status_code == 200
        assert "site_visits" not in r.get_json()
