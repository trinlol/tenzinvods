"""Flask + Gunicorn web server for the vods.trin.wtf broadcast tape archive."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gzip
import hashlib
import hmac
import json
import os
import re
import shutil
import threading
import subprocess
import time
import urllib.request
from functools import wraps
from pathlib import Path
from typing import Any, Callable

from flask import (
    Flask,
    Response,
    jsonify,
    render_template,
    request,
    send_from_directory,
    stream_with_context,
)
from markupsafe import Markup, escape as html_escape

from vods_common import CatalogStore, Settings
from vods_common.progress import read_progress

_SAFE_THUMB_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.(?:jpg|jpeg|png|webp)$", re.IGNORECASE
)
_SAFE_VOD_ID_RE = re.compile(r"^(?:live_)?[0-9]{1,32}$")
_ALLOWED_MANUAL_STATES = frozenset({"ready", "private_pending"})
_ALLOWED_PRIVACY_STATUSES = frozenset({"unlisted", "public", "private"})

_FAQ_KV_KEY = "site_faq_json"
_FAQ_DEFAULT_UPDATED_AT = "December 15, 2026"
_LEGAL_DEFAULT_UPDATED_AT = "December 13, 2026"
_SITE_VISITS_KV_KEY = "site_visits_total"
_VISIT_DEDUP_WINDOW_SEC = 300.0
_VISIT_VIEWER_USER = "trindotwtf"
_VISIT_BOT_UA_RE = re.compile(
    r"(?:bot|crawl|spider|slurp|curl|wget|python-urllib|httpie|uptime|monitor|pingdom|headless|lighthouse|facebookexternalhit|discordbot|twitterbot|telegrambot|slackbot|whatsapp|preview)",
    re.IGNORECASE,
)
_PRIVACY_KV_KEY = "site_privacy_json"
_TERMS_KV_KEY = "site_terms_json"
_DEFAULT_FAQ_ITEMS: tuple[dict[str, str], ...] = (
    {
        "question": "How long is each VOD stored for?",
        "answer": "There is no retention plan in place. Therefore, each new VOD will be available for the foreseeable future.",
    },
    {
        "question": "Why are YouTube uploads muted or missing parts of the stream?",
        "answer": "This is out of my control. Each newly uploaded video automatically cuts out \"blocked\" content to avoid the video getting blocked entirely. This only refers to parts of the stream that are blocked globally on YouTube, not just claimed. It's usually only around 2-3 minutes and does not refer to claimed sections.",
    },
    {
        "question": "Why can't I see any videos on the YouTube channel?",
        "answer": "You can. You need to click on the channel playlists in order to view them. They are separated by month.",
    },
    {
        "question": "Can I download part or the entire unmuted VOD?",
        "answer": "Yes. You can download the video directly from this site using the Download button on the selected video card; speeds may vary. Or you can use software like [yt-dlp](https://github.com/yt-dlp/yt-dlp) to download the video or part of the video from YouTube. We're also working on a way to let you download portions of the video directly from this site.",
    },
    {
        "question": "Info",
        "answer": "Videos are hosted and shared via Cloudflare R2 & Backblaze B2. Served through Cloudflare CDN as part of the Cloudflare-Backblaze Bandwidth Alliance.\nIf you wish to replicate this, check out the GitHub repo - [github.com/trinlol/tenzinvods](https://github.com/trinlol/tenzinvods).",
    },
)

_FAQ_LINK_RE = re.compile(
    r"\[([^\]]{1,200})\]\(((?:https?://|mailto:)[^\s)]{1,500})\)|(?<!\()(https?://[^\s<>()\"']{1,500})"
)


def _format_faq_answer_html(text: str) -> Markup:
    """Safely render FAQ answer text with clickable links and line breaks (XSS-safe)."""
    raw = str(text or "")
    out: list[str] = []
    pos = 0
    for match in _FAQ_LINK_RE.finditer(raw):
        if match.start() > pos:
            out.append(str(html_escape(raw[pos : match.start()])))
        if match.group(1) is not None and match.group(2) is not None:
            label = str(html_escape(match.group(1)))
            href = str(html_escape(match.group(2)))
            out.append(
                f'<a href="{href}" target="_blank" rel="noopener noreferrer">{label}</a>'
            )
        else:
            url = match.group(3) or ""
            trailing = ""
            while url and url[-1] in ".,;:!?)":
                trailing = url[-1] + trailing
                url = url[:-1]
            safe_url = str(html_escape(url))
            out.append(
                f'<a href="{safe_url}" target="_blank" rel="noopener noreferrer">{safe_url}</a>'
                f"{html_escape(trailing)}"
            )
        pos = match.end()
    if pos < len(raw):
        out.append(str(html_escape(raw[pos:])))
    return Markup("".join(out).replace("\r\n", "\n").replace("\n", "<br>"))


def _faq_editor_users() -> frozenset[str]:
    """Return allowed Twitch usernames for editing the FAQ (defaults to trindotwtf)."""
    raw = (os.environ.get("FAQ_EDITOR_USERS") or "").strip()
    if not raw:
        return frozenset({"trindotwtf"})
    users = frozenset(
        u.strip().lstrip("@").lower()
        for u in raw.split(",")
        if u.strip().lstrip("@")
    )
    return users or frozenset({"trindotwtf"})


def _get_staging_free_bytes(staging_dir: Path) -> int | None:
    """Return free disk bytes on the staging volume, or None if unavailable."""
    try:
        target = staging_dir if staging_dir.exists() else staging_dir.parent
        if not target.exists():
            return None
        return int(shutil.disk_usage(target).free)
    except OSError:
        return None


def _is_valid_bearer(auth_header: str | None, expected_token: str) -> bool:
    """Verify Authorization: Bearer <token> using constant-time comparison."""
    if not expected_token or not auth_header:
        return False
    parts = auth_header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    provided = parts[1].strip()
    if not provided:
        return False
    return hmac.compare_digest(provided, expected_token)


_TWITCH_TOKEN_CACHE: dict[str, tuple[float, dict[str, str]]] = {}
_TWITCH_TOKEN_CACHE_LOCK = threading.Lock()
_TWITCH_TOKEN_CACHE_TTL_SEC = 60.0


def _extract_bearer_token(auth_header: str | None) -> str:
    if not auth_header:
        return ""
    parts = auth_header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1].strip()


def validate_twitch_oauth_token(
    token: str, expected_client_id: str = ""
) -> dict[str, str] | None:
    """Validate a Twitch user OAuth token via id.twitch.tv/oauth2/validate."""
    clean = (token or "").strip()
    if not clean or len(clean) > 256:
        return None
    cache_key = hashlib.sha256(clean.encode("utf-8")).hexdigest()
    now = time.monotonic()
    with _TWITCH_TOKEN_CACHE_LOCK:
        cached = _TWITCH_TOKEN_CACHE.get(cache_key)
        if cached is not None and now < cached[0]:
            info = cached[1]
            if expected_client_id and info.get("client_id") != expected_client_id:
                return None
            return info

    req = urllib.request.Request(
        "https://id.twitch.tv/oauth2/validate",
        headers={
            "Authorization": f"OAuth {clean}",
            "User-Agent": "tenzinvods/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

    login = str((payload or {}).get("login") or "").strip().lower()
    user_id = str((payload or {}).get("user_id") or "").strip()
    client_id = str((payload or {}).get("client_id") or "").strip()
    try:
        expires_in = int((payload or {}).get("expires_in") or 0)
    except (TypeError, ValueError):
        expires_in = 0
    if not login or not client_id or expires_in <= 0:
        return None
    if expected_client_id and client_id != expected_client_id:
        return None

    result = {"login": login, "user_id": user_id, "client_id": client_id}
    ttl = min(_TWITCH_TOKEN_CACHE_TTL_SEC, float(expires_in))
    with _TWITCH_TOKEN_CACHE_LOCK:
        if len(_TWITCH_TOKEN_CACHE) > 256:
            _TWITCH_TOKEN_CACHE.clear()
        _TWITCH_TOKEN_CACHE[cache_key] = (now + ttl, result)
    return result


_TWITCH_GQL_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"
_LIVE_CACHE_TTL_SEC = 60.0


def fetch_twitch_live_status(channel: str) -> dict[str, Any]:
    """Query Twitch public GQL for live status of a channel (unauthenticated)."""
    login = (channel or "").strip().lstrip("@").lower()
    base = {
        "live": False,
        "channel": channel,
        "url": f"https://www.twitch.tv/{login}" if login else "https://www.twitch.tv",
    }
    if not login:
        return base

    body = json.dumps(
        {
            "query": (
                "query($login: String!) { "
                "user(login: $login) { "
                "displayName profileImageURL(width: 150) "
                "roles { isPartner } followers { totalCount } "
                "stream { id title viewersCount createdAt "
                "freeformTags { name } "
                "game { name boxArtURL(width: 72, height: 96) } } "
                "} }"
            ),
            "variables": {"login": login},
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        "https://gql.twitch.tv/gql",
        data=body,
        headers={
            "Client-ID": _TWITCH_GQL_CLIENT_ID,
            "Content-Type": "application/json",
            "User-Agent": "tenzinvods/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return base

    user = ((payload or {}).get("data") or {}).get("user") or {}
    roles_obj = user.get("roles") or {}
    followers_obj = user.get("followers") or {}
    avatar_url = str(user.get("profileImageURL") or "")
    is_partner = bool(roles_obj.get("isPartner"))
    followers_cnt = int(followers_obj.get("totalCount") or 0)

    stream = user.get("stream")
    if not isinstance(stream, dict):
        return {
            **base,
            "channel": str(user.get("displayName") or channel),
            "avatar": avatar_url,
            "is_partner": is_partner,
            "followers": followers_cnt,
        }

    game_obj = stream.get("game") or {}
    raw_tags = stream.get("freeformTags") or []
    tags = [
        str(t.get("name") or "").strip()
        for t in raw_tags
        if isinstance(t, dict) and str(t.get("name") or "").strip()
    ][:6]

    return {
        "live": True,
        "channel": str(user.get("displayName") or channel),
        "url": f"https://www.twitch.tv/{login}",
        "title": str(stream.get("title") or ""),
        "game": str(game_obj.get("name") or ""),
        "game_box_art": str(game_obj.get("boxArtURL") or ""),
        "avatar": avatar_url,
        "is_partner": is_partner,
        "followers": followers_cnt,
        "tags": tags,
        "viewers": int(stream.get("viewersCount") or 0),
        "started_at": str(stream.get("createdAt") or ""),
    }


_EMOTES_CACHE_TTL_SEC = 900.0


def _http_get_json(url: str, timeout: float = 10.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "tenzinvods/1.0",
            "Accept-Encoding": "gzip",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))


def _resolve_twitch_user_id(channel: str) -> str:
    login = (channel or "").strip().lstrip("@").lower()
    if not login:
        return ""
    body = json.dumps(
        {
            "query": "query($login: String!) { user(login: $login) { id } }",
            "variables": {"login": login},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://gql.twitch.tv/gql",
        data=body,
        headers={
            "Client-ID": _TWITCH_GQL_CLIENT_ID,
            "Content-Type": "application/json",
            "User-Agent": "tenzinvods/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return str(
            (((payload or {}).get("data") or {}).get("user") or {}).get("id") or ""
        )
    except Exception:
        return ""


def fetch_third_party_emotes(channel: str) -> dict[str, Any]:
    """Fetch 7TV, BTTV, and FFZ global + channel emotes for a Twitch channel."""
    emotes: dict[str, str] = {}
    user_id = _resolve_twitch_user_id(channel)

    # 1. BTTV global
    try:
        for e in (
            _http_get_json("https://api.betterttv.net/3/cached/emotes/global") or []
        ):
            code = e.get("code")
            eid = e.get("id")
            if code and eid:
                emotes[str(code)] = f"https://cdn.betterttv.net/emote/{eid}/2x"
    except Exception:
        pass

    # 2. 7TV global
    try:
        data = _http_get_json("https://7tv.io/v3/emote-sets/global") or {}
        for e in data.get("emotes") or []:
            name = e.get("name")
            eid = e.get("id")
            if name and eid:
                emotes[str(name)] = f"https://cdn.7tv.app/emote/{eid}/2x.webp"
    except Exception:
        pass

    if user_id:
        # 3. FFZ channel
        try:
            data = (
                _http_get_json(f"https://api.frankerfacez.com/v1/room/id/{user_id}")
                or {}
            )
            for em_set in (data.get("sets") or {}).values():
                for e in em_set.get("emoticons") or []:
                    name = e.get("name")
                    urls = e.get("urls") or {}
                    url = urls.get("2") or urls.get("1") or urls.get("4")
                    if name and url:
                        if str(url).startswith("//"):
                            url = "https:" + str(url)
                        emotes[str(name)] = str(url)
        except Exception:
            pass

        # 4. BTTV channel
        try:
            data = (
                _http_get_json(
                    f"https://api.betterttv.net/3/cached/users/twitch/{user_id}"
                )
                or {}
            )
            for group in ("channelEmotes", "sharedEmotes"):
                for e in data.get(group) or []:
                    code = e.get("code")
                    eid = e.get("id")
                    if code and eid:
                        emotes[str(code)] = f"https://cdn.betterttv.net/emote/{eid}/2x"
        except Exception:
            pass

        # 5. 7TV channel: load all user emote sets as fallbacks, then active Twitch set (highest priority)
        try:
            data = _http_get_json(f"https://7tv.io/v3/users/twitch/{user_id}") or {}
            active_set = data.get("emote_set") or {}
            active_set_id = str(active_set.get("id") or "")
            stv_user_id = str(((data.get("user") or {}).get("id")) or "").strip()

            if stv_user_id:
                try:
                    u_data = _http_get_json(f"https://7tv.io/v3/users/{stv_user_id}", timeout=12.0) or {}
                    extra_ids = [
                        str((s_meta or {}).get("id") or "").strip()
                        for s_meta in (u_data.get("emote_sets") or [])
                    ]
                    extra_ids = [sid for sid in extra_ids if sid and sid != active_set_id]
                    if extra_ids:
                        def _load_set(sid: str) -> list[dict[str, Any]]:
                            try:
                                sf = _http_get_json(f"https://7tv.io/v3/emote-sets/{sid}", timeout=12.0) or {}
                                return list(sf.get("emotes") or [])
                            except Exception:
                                return []
                        with ThreadPoolExecutor(max_workers=min(4, len(extra_ids))) as pool:
                            for set_emotes in pool.map(_load_set, extra_ids):
                                for e in set_emotes:
                                    name = e.get("name")
                                    eid = e.get("id")
                                    if name and eid:
                                        emotes[str(name)] = f"https://cdn.7tv.app/emote/{eid}/2x.webp"
                except Exception:
                    pass

            for e in active_set.get("emotes") or []:
                name = e.get("name")
                eid = e.get("id")
                if name and eid:
                    emotes[str(name)] = f"https://cdn.7tv.app/emote/{eid}/2x.webp"
        except Exception:
            pass

    return {
        "channel": channel,
        "user_id": user_id,
        "count": len(emotes),
        "emotes": emotes,
    }


_BADGES_CACHE_TTL_SEC = 21600.0


def fetch_twitch_badges(channel: str) -> dict[str, Any]:
    """Fetch Twitch global and channel-specific chat badges via Twitch public GQL."""
    login = (channel or "").strip().lstrip("@").lower()
    badges: dict[str, list[str]] = {}
    if not login:
        return {"channel": channel, "count": 0, "badges": badges}

    body = json.dumps(
        {
            "query": (
                "query($login: String!) { "
                "badges { setID version title imageURL(size: DOUBLE) } "
                "user(login: $login) { "
                "broadcastBadges { setID version title imageURL(size: DOUBLE) } "
                "} }"
            ),
            "variables": {"login": login},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://gql.twitch.tv/gql",
        data=body,
        headers={
            "Client-ID": _TWITCH_GQL_CLIENT_ID,
            "Content-Type": "application/json",
            "User-Agent": "tenzinvods/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        data = (payload or {}).get("data") or {}
        global_list = data.get("badges") or []
        channel_list = ((data.get("user") or {}).get("broadcastBadges")) or []

        for group in (global_list, channel_list):
            if not isinstance(group, list):
                continue
            for item in group:
                if not isinstance(item, dict):
                    continue
                set_id = str(item.get("setID") or "").strip()
                version = str(
                    item.get("version") if item.get("version") is not None else ""
                ).strip()
                url = str(item.get("imageURL") or "").strip()
                title = str(item.get("title") or set_id).strip()
                if set_id and version and url:
                    badges[f"{set_id}/{version}"] = [url, title]
    except Exception:
        pass

    return {
        "channel": channel,
        "count": len(badges),
        "badges": badges,
    }


_STREAMER_LOGS_CACHE_TTL_SEC = 60.0
_DEFAULT_STREAMER_LOG_CHANNELS: tuple[str, ...] = (
    "tenzinniznet",
    "erobb221",
    "zoil",
    "nymn",
    "knut",
    "qtcinderella",
    "agent00",
    "xqc",
    "jasontheween",
    "cinna",
    "extraemily",
    "simply",
    "pokelawls",
    "alinity",
    "cyr",
    "shroud",
    "emiru",
    "maya",
    "forsen",
    "fanfan",
    "lacari",
    "esfandtv",
    "mizkif",
    "clintstevens",
    "brittt",
    "nmplol",
    "squeex",
    "russell",
    "dareon",
    "wakewilder",
    "arther",
    "katchii",
    "sodapoppin",
    "tyler1",
    "ludwig",
    "pokimane",
    "hasanabi",
    "willneff",
)


def _parse_irc_emotes_tag(raw_tag: str) -> list[dict[str, Any]]:
    """Parse Twitch IRC emotes tag ('id:start-end,start2-end2/id2:s-e') into sorted spans."""
    spans: list[dict[str, Any]] = []
    if not raw_tag:
        return spans
    for entry in str(raw_tag).split("/"):
        if ":" not in entry:
            continue
        eid, positions = entry.split(":", 1)
        eid = eid.strip()
        if not eid:
            continue
        for rng in positions.split(","):
            if "-" not in rng:
                continue
            s_raw, e_raw = rng.split("-", 1)
            try:
                s_i, e_i = int(s_raw), int(e_raw)
                if 0 <= s_i <= e_i:
                    spans.append({"id": eid, "start": s_i, "end": e_i})
            except ValueError:
                continue
    spans.sort(key=lambda item: item["start"])
    return spans


def _resolve_log_channels(primary_channel: str) -> list[str]:
    """Build deduplicated list of Twitch channels to query for streamer chat logs."""
    raw = (os.environ.get("STREAMER_LOG_CHANNELS") or "").strip()
    seen: set[str] = set()
    out: list[str] = []

    def _add(name: str) -> None:
        clean = (name or "").strip().lstrip("#@").lower()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)

    _add(primary_channel)
    if raw:
        for ch in raw.split(","):
            _add(ch)
    else:
        for ch in _DEFAULT_STREAMER_LOG_CHANNELS:
            _add(ch)
    return out


def fetch_streamer_chat_logs(
    username: str,
    channels: list[str] | None = None,
    per_channel_limit: int = 12,
    max_messages: int = 100,
) -> dict[str, Any]:
    """Fetch recent Twitch chat messages sent by `username` across channels via public Rustlog.

    Queries logs.ivr.fi first (fast, ~0.5-1s for major channels) and falls back
    to logs.spanix.team (wider channel index, slower queries, throttled to 3
    concurrent requests with a 20s timeout) when a channel isn't indexed on ivr.fi.
    """
    clean_user = (username or "").strip().lstrip("@").lower()
    target_channels = channels if channels is not None else _resolve_log_channels(clean_user)
    if not clean_user or not target_channels:
        return {
            "ok": True,
            "user": clean_user,
            "fetched_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "channels": [],
            "messages": [],
        }

    spanix_sem = threading.Semaphore(3)

    def _parse_rustlog_messages(ch: str, raw_msgs: list[Any]) -> list[dict[str, Any]]:
        parsed: list[dict[str, Any]] = []
        for m in raw_msgs:
            if not isinstance(m, dict):
                continue
            # type 1 = PRIVMSG (actual typed message; skip timeouts/raids/anniversary notices)
            msg_type = m.get("type")
            if msg_type is not None and msg_type != 1:
                continue
            text = str(m.get("text") or "").strip()
            ts = str(m.get("timestamp") or "").strip()
            if not text or not ts:
                continue
            tags = m.get("tags") if isinstance(m.get("tags"), dict) else {}
            parsed.append(
                {
                    "id": str(m.get("id") or f"{ch}:{ts}:{text[:24]}"),
                    "channel": str(m.get("channel") or ch).strip().lower(),
                    "display_name": str(m.get("displayName") or username).strip(),
                    "text": text,
                    "timestamp": ts,
                    "emotes": _parse_irc_emotes_tag(str(tags.get("emotes") or "")),
                }
            )
        return parsed

    def _fetch_channel(ch: str) -> list[dict[str, Any]]:
        # 1. Try logs.ivr.fi first (fast for major channels; skip if primary channel is known-only on spanix)
        providers: tuple[tuple[str, float, bool], ...] = (
            ("https://logs.ivr.fi", 8.0, False),
            ("https://logs.spanix.team", 20.0, True),
        )
        for base, timeout_sec, throttle in providers:
            url = (
                f"{base}/channel/{ch}/user/{clean_user}"
                f"?reverse&json&limit={per_channel_limit}"
            )
            try:
                if throttle:
                    with spanix_sem:
                        payload = _http_get_json(url, timeout=timeout_sec)
                else:
                    payload = _http_get_json(url, timeout=timeout_sec)
            except Exception:
                continue
            raw_msgs = (payload or {}).get("messages") if isinstance(payload, dict) else None
            if not isinstance(raw_msgs, list):
                continue
            return _parse_rustlog_messages(ch, raw_msgs)
        return []

    all_msgs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    workers = max(1, min(10, len(target_channels)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for ch_msgs in pool.map(_fetch_channel, target_channels):
            for msg in ch_msgs:
                mid = msg["id"]
                if mid in seen_ids:
                    continue
                seen_ids.add(mid)
                all_msgs.append(msg)

    all_msgs.sort(key=lambda m: m["timestamp"], reverse=True)
    trimmed = all_msgs[:max_messages]

    ch_counts: dict[str, int] = {}
    for msg in trimmed:
        c = msg["channel"]
        ch_counts[c] = ch_counts.get(c, 0) + 1
    channel_summary = [
        {"channel": c, "count": cnt}
        for c, cnt in sorted(ch_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    return {
        "ok": True,
        "user": clean_user,
        "fetched_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "channels": channel_summary,
        "messages": trimmed,
    }


_CLIPS_POLL_INTERVAL_SEC = 180.0
_ALLOWED_CLIP_PERIODS = frozenset({"LAST_DAY", "LAST_WEEK", "LAST_MONTH", "ALL_TIME"})
_SAFE_CLIP_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]{4,128}$")
_TWITCH_CLIP_TOKEN_HASH = (
    "36b89d2507fce29e5ca551df756d27c1cfe079e2609642b4390aa4c35796eb11"
)
_ALLOWED_CLIP_CDN_SUFFIXES = (
    ".cloudfront.net",
    ".twitch.tv",
    ".ttvnw.net",
    ".jtvnw.net",
)


def resolve_twitch_clip_mp4_url(slug: str) -> str:
    """Resolve the highest-quality signed MP4 URL for a Twitch clip slug via public GQL."""
    clean_slug = (slug or "").strip()
    if not _SAFE_CLIP_SLUG_RE.match(clean_slug):
        return ""
    body = json.dumps(
        {
            "operationName": "VideoAccessToken_Clip",
            "variables": {"slug": clean_slug},
            "extensions": {
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": _TWITCH_CLIP_TOKEN_HASH,
                }
            },
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://gql.twitch.tv/gql",
        data=body,
        headers={
            "Client-ID": _TWITCH_GQL_CLIENT_ID,
            "Content-Type": "application/json",
            "User-Agent": "tenzinvods/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return ""

    clip_obj = ((payload or {}).get("data") or {}).get("clip") or {}
    quals = clip_obj.get("videoQualities") or []
    tok = clip_obj.get("playbackAccessToken") or {}
    sig = str(tok.get("signature") or "").strip()
    val = str(tok.get("value") or "").strip()
    if not quals or not sig or not val:
        return ""

    def _q_sort(item: dict[str, Any]) -> int:
        try:
            return int(item.get("quality") or 0)
        except (TypeError, ValueError):
            return 0

    best = sorted(
        [q for q in quals if isinstance(q, dict) and q.get("sourceURL")],
        key=_q_sort,
        reverse=True,
    )
    if not best:
        return ""

    source_url = str(best[0]["sourceURL"]).strip()
    from urllib.parse import quote, urlparse

    parsed = urlparse(source_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not any(
        host.endswith(suf) for suf in _ALLOWED_CLIP_CDN_SUFFIXES
    ):
        return ""

    sep = "&" if "?" in source_url else "?"
    return f"{source_url}{sep}sig={quote(sig)}&token={quote(val)}"


def fetch_twitch_clips(
    channel: str,
    *,
    period: str = "LAST_DAY",
    max_pages: int = 3,
    page_size: int = 50,
) -> list[dict[str, Any]]:
    """Fetch recent Twitch clips for `channel` via public Twitch GQL."""
    login = (channel or "").strip().lstrip("@").lower()
    if not login:
        return []
    safe_period = period if period in _ALLOWED_CLIP_PERIODS else "LAST_DAY"
    query = (
        "query($login: String!, $first: Int!, $after: Cursor, $period: ClipsPeriod!) { "
        "user(login: $login) { "
        "clips(first: $first, after: $after, criteria: { period: $period }) { "
        "pageInfo { hasNextPage } "
        "edges { cursor node { "
        "id slug title url embedURL thumbnailURL viewCount durationSeconds "
        "createdAt videoOffsetSeconds "
        "curator { login displayName } "
        "game { name } "
        "video { id } "
        "} } } } }"
    )

    collected: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()
    cursor: str | None = None

    for _ in range(max(1, min(10, int(max_pages)))):
        body = json.dumps(
            {
                "query": query,
                "variables": {
                    "login": login,
                    "first": max(1, min(100, int(page_size))),
                    "after": cursor,
                    "period": safe_period,
                },
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "https://gql.twitch.tv/gql",
            data=body,
            headers={
                "Client-ID": _TWITCH_GQL_CLIENT_ID,
                "Content-Type": "application/json",
                "User-Agent": "tenzinvods/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception:
            break

        clips_conn = (((payload or {}).get("data") or {}).get("user") or {}).get("clips") or {}
        edges = clips_conn.get("edges") or []
        if not edges:
            break

        last_cursor: str | None = None
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            last_cursor = edge.get("cursor") or last_cursor
            node = edge.get("node")
            if not isinstance(node, dict):
                continue
            slug = str(node.get("slug") or "").strip()
            url = str(node.get("url") or "").strip()
            if not slug or not url or slug in seen_slugs:
                continue
            seen_slugs.add(slug)
            curator = node.get("curator") or {}
            game = node.get("game") or {}
            video = node.get("video") or {}
            collected.append(
                {
                    "clip_id": str(node.get("id") or slug).strip(),
                    "slug": slug,
                    "title": str(node.get("title") or slug).strip(),
                    "url": url,
                    "embed_url": str(node.get("embedURL") or f"https://clips.twitch.tv/embed?clip={slug}").strip(),
                    "thumbnail_url": str(node.get("thumbnailURL") or "").strip(),
                    "curator_login": str(curator.get("login") or "").strip().lower(),
                    "curator_name": str(curator.get("displayName") or curator.get("login") or "").strip(),
                    "game": str(game.get("name") or "").strip(),
                    "view_count": int(node.get("viewCount") or 0),
                    "duration_sec": int(round(float(node.get("durationSeconds") or 0))),
                    "vod_id": str(video.get("id") or "").strip(),
                    "vod_offset_sec": node.get("videoOffsetSeconds"),
                    "created_at": str(node.get("createdAt") or "").strip(),
                }
            )

        has_next = bool((clips_conn.get("pageInfo") or {}).get("hasNextPage"))
        if not has_next or not last_cursor or last_cursor == cursor:
            break
        cursor = last_cursor

    return collected


def _parse_hls_segments(
    hls_url: str,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> list[str]:
    """Fetch an HLS VOD playlist and return segment URLs overlapping [start_sec, end_sec]."""
    from urllib.parse import urljoin

    req = urllib.request.Request(
        hls_url, headers={"User-Agent": "Mozilla/5.0 tenzinvods/1.0"}
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        text = resp.read().decode("utf-8", errors="replace")

    segments: list[tuple[float, float, str]] = []
    cur_t = 0.0
    pending_dur = 0.0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF:"):
            try:
                pending_dur = float(line.split(":", 1)[1].split(",", 1)[0].strip())
            except ValueError:
                pending_dur = 0.0
            continue
        if line.startswith("#"):
            continue
        seg_url = urljoin(hls_url, line)
        seg_end = cur_t + max(0.0, pending_dur)
        segments.append((cur_t, seg_end, seg_url))
        cur_t = seg_end
        pending_dur = 0.0

    if start_sec is None and end_sec is None:
        return [u for _, _, u in segments]

    lo = max(0.0, float(start_sec)) if start_sec is not None else 0.0
    hi = float(end_sec) if end_sec is not None else float("inf")
    return [u for s_t, e_t, u in segments if e_t > lo and s_t < hi]


def _format_hms_filename(sec: float) -> str:
    total = max(0, int(round(sec)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}-{m:02d}-{s:02d}"


def _dir_size_bytes(path: Path) -> int:
    total = 0
    try:
        if not path.exists():
            return 0
        for item in path.rglob("*"):
            try:
                if item.is_file():
                    total += item.stat().st_size
            except OSError:
                continue
    except OSError:
        return 0
    return total


def _detect_visitor_country() -> str:
    """Detect visitor ISO-3166 alpha-2 country code from Cloudflare CF-IPCountry header."""
    cf_country = (request.headers.get("CF-IPCountry") or "").strip().upper()
    if len(cf_country) == 2 and cf_country.isalpha() and cf_country not in ("XX", "T1"):
        return cf_country
    accept_lang = (request.headers.get("Accept-Language") or "").lower()
    if "en-us" in accept_lang.split(",")[0]:
        return "US"
    return "GB"


def create_app(
    settings: Settings | None = None,
    store: CatalogStore | None = None,
) -> Flask:
    """Create and configure the Flask application for vods-web."""
    cfg = settings or Settings.from_env()
    catalog_store = store or CatalogStore.from_settings(cfg)

    pkg_dir = Path(__file__).resolve().parent
    flask_app = Flask(
        __name__,
        template_folder=str(pkg_dir / "templates"),
        static_folder=str(pkg_dir / "static"),
        static_url_path="/static",
    )
    flask_app.config["VODS_SETTINGS"] = cfg
    flask_app.config["VODS_STORE"] = catalog_store

    _auth_fail_lock = threading.Lock()
    _auth_fail_log: dict[str, list[float]] = {}
    _AUTH_FAIL_WINDOW_SEC = 300.0
    _AUTH_FAIL_MAX_ATTEMPTS = 20

    def _client_ip() -> str:
        return (
            request.headers.get("CF-Connecting-IP")
            or request.remote_addr
            or "unknown"
        ).strip()

    def _is_auth_rate_limited() -> bool:
        ip = _client_ip()
        now = time.monotonic()
        with _auth_fail_lock:
            stamps = [
                t for t in _auth_fail_log.get(ip, [])
                if (now - t) < _AUTH_FAIL_WINDOW_SEC
            ]
            if stamps:
                _auth_fail_log[ip] = stamps
            else:
                _auth_fail_log.pop(ip, None)
            return len(stamps) >= _AUTH_FAIL_MAX_ATTEMPTS

    def _record_auth_failure() -> None:
        ip = _client_ip()
        now = time.monotonic()
        with _auth_fail_lock:
            if len(_auth_fail_log) > 1024:
                _auth_fail_log.clear()
            stamps = [
                t for t in _auth_fail_log.get(ip, [])
                if (now - t) < _AUTH_FAIL_WINDOW_SEC
            ]
            stamps.append(now)
            _auth_fail_log[ip] = stamps

    def _is_same_origin_request() -> bool:
        """If browser sends an Origin header on a mutating admin call, verify host matches."""
        origin = (request.headers.get("Origin") or "").strip()
        if not origin:
            return True
        try:
            from urllib.parse import urlparse

            parsed = urlparse(origin)
            origin_host = (parsed.netloc or "").lower()
            req_host = (request.host or "").lower()
            return bool(origin_host and origin_host == req_host)
        except Exception:
            return False

    def require_admin(fn: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if _is_auth_rate_limited():
                return jsonify({"ok": False, "error": "rate_limited"}), 429
            if request.method in ("POST", "PUT", "PATCH", "DELETE") and not _is_same_origin_request():
                return jsonify({"ok": False, "error": "cross_origin_forbidden"}), 403
            auth_header = request.headers.get("Authorization")
            if not _is_valid_bearer(auth_header, cfg.admin_token):
                _record_auth_failure()
                return jsonify({"ok": False, "error": "unauthorized"}), 401
            return fn(*args, **kwargs)

        return wrapper

    @flask_app.after_request
    def _security_headers(resp: Response) -> Response:
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=(), payment=()",
        )
        resp.headers.setdefault(
            "Cross-Origin-Opener-Policy", "same-origin-allow-popups"
        )
        return resp

    # ------------------------------------------------------------------
    # Frontend HTML Shell Routes
    # ------------------------------------------------------------------

    def _asset_version() -> str:
        try:
            css_t = (pkg_dir / "static" / "archive.css").stat().st_mtime
            js_t = (pkg_dir / "static" / "archive.js").stat().st_mtime
            seas_p = pkg_dir / "static" / "seasonal.js"
            seas_t = seas_p.stat().st_mtime if seas_p.exists() else 0.0
            return str(int(max(css_t, js_t, seas_t)))
        except OSError:
            return "1"

    _visit_dedup_lock = threading.Lock()
    _visit_dedup: dict[str, float] = {}

    def _record_site_visit() -> None:
        """Increment privacy-safe total site visits (no cookies, no stored IPs, bot-filtered)."""
        if request.method != "GET":
            return
        ua = (request.headers.get("User-Agent") or "").strip()
        if not ua or _VISIT_BOT_UA_RE.search(ua):
            return
        fp = hashlib.sha256(f"{_client_ip()}|{ua}".encode("utf-8", "ignore")).hexdigest()[:24]
        now_m = time.monotonic()
        with _visit_dedup_lock:
            last_seen = _visit_dedup.get(fp)
            if last_seen is not None and (now_m - last_seen) < _VISIT_DEDUP_WINDOW_SEC:
                return
            _visit_dedup[fp] = now_m
            if len(_visit_dedup) > 4000:
                cutoff = now_m - _VISIT_DEDUP_WINDOW_SEC
                for k in [key for key, ts in _visit_dedup.items() if ts < cutoff]:
                    _visit_dedup.pop(k, None)
        try:
            catalog_store.increment_kv_counter(_SITE_VISITS_KV_KEY, 1)
        except Exception:
            pass

    @flask_app.get("/")
    def index() -> str:
        _record_site_visit()
        return render_template(
            "index.html",
            site_title=cfg.site_title,
            site_domain=cfg.site_domain,
            twitch_channel=cfg.twitch_channel,
            playback_source=cfg.playback_source,
            initial_vod_id=None,
            visitor_country=_detect_visitor_country(),
            twitch_client_id=(os.environ.get("TWITCH_CLIENT_ID") or "").strip(),
            asset_version=_asset_version(),
        )

    @flask_app.get("/vod/<vod_id>")
    def vod_detail(vod_id: str) -> str:
        _record_site_visit()
        return render_template(
            "index.html",
            site_title=cfg.site_title,
            site_domain=cfg.site_domain,
            twitch_channel=cfg.twitch_channel,
            playback_source=cfg.playback_source,
            initial_vod_id=vod_id,
            visitor_country=_detect_visitor_country(),
            twitch_client_id=(os.environ.get("TWITCH_CLIENT_ID") or "").strip(),
            asset_version=_asset_version(),
        )

    @flask_app.get("/vod/<vod_id>/chat")
    def vod_chat_log_page(vod_id: str) -> tuple[Response, int] | str:
        if not _SAFE_VOD_ID_RE.match(vod_id):
            return jsonify({"ok": False, "error": "invalid_vod_id"}), 404
        vod = catalog_store.get_vod(vod_id, include_internal=False)
        if vod is None:
            return jsonify({"ok": False, "error": "vod_not_found"}), 404
        _record_site_visit()
        raw_date = str(vod.get("uploaded_at") or "").strip()
        vod_date = ""
        if raw_date:
            try:
                dt = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                vod_date = dt.strftime("%d/%m/%Y")
            except ValueError:
                vod_date = raw_date[:10]
        return render_template(
            "vod_chat_log.html",
            site_title=cfg.site_title,
            site_domain=cfg.site_domain,
            twitch_channel=cfg.twitch_channel,
            vod_id=vod_id,
            vod_title=str(vod.get("title") or f"Stream {vod_id}"),
            vod_date=vod_date,
            chat_offset_sec=float(vod.get("chat_offset_sec") or 0.0),
            asset_version=_asset_version(),
        )

    @flask_app.get("/auth/twitch/callback")
    def twitch_auth_callback() -> Response:
        expected_cid = (os.environ.get("TWITCH_CLIENT_ID") or "").strip()
        expected_cid_json = json.dumps(expected_cid)
        html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Signing in with Twitch...</title>
  <style>
    body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; background: #18191c; color: #f1f3f5; font-family: system-ui, sans-serif; }}
    p {{ font-size: 0.95rem; color: #b8bec8; }}
  </style>
</head>
<body>
  <p id="status">Completing Twitch sign-in...</p>
  <script>
  (async function () {{
    const statusEl = document.getElementById('status');
    const expectedClientId = {expected_cid_json};
    const allowedReturns = new Set([
      '/faq', '/faq/edit',
      '/privacy-policy', '/privacy-policy/edit',
      '/terms-of-service', '/terms-of-service/edit'
    ]);
    const safeReturn = (raw) => allowedReturns.has(raw) ? raw : '/';
    const returnTo = safeReturn(sessionStorage.getItem('twitch_oauth_return') || '/');
    sessionStorage.removeItem('twitch_oauth_return');
    try {{
      const hash = new URLSearchParams(window.location.hash.replace(/^#/, ''));
      try {{ history.replaceState(null, '', '/auth/twitch/callback'); }} catch (_) {{}}
      const token = (hash.get('access_token') || '').trim();
      const state = (hash.get('state') || '').trim();
      const expected = (sessionStorage.getItem('twitch_oauth_state') || '').trim();
      sessionStorage.removeItem('twitch_oauth_state');

      if (!token || !expected || !state || state !== expected || !expectedClientId) {{
        statusEl.textContent = 'Sign-in cancelled or invalid state. Redirecting...';
        setTimeout(() => {{ window.location.replace(returnTo); }}, 1000);
        return;
      }}

      const resp = await fetch('https://id.twitch.tv/oauth2/validate', {{
        headers: {{ Authorization: 'OAuth ' + token }}
      }});
      if (!resp.ok) throw new Error('Token validation failed');
      const info = await resp.json();
      if (!info || !info.login || info.client_id !== expectedClientId) {{
        throw new Error('Invalid Twitch token');
      }}

      localStorage.setItem('vods_twitch_auth', JSON.stringify({{
        token: token,
        login: String(info.login).toLowerCase(),
        expiresAt: Date.now() + (Number(info.expires_in || 3600) * 1000)
      }}));
      window.location.replace(returnTo);
    }} catch (err) {{
      statusEl.textContent = 'Twitch sign-in failed. Redirecting...';
      setTimeout(() => {{ window.location.replace(returnTo); }}, 1200);
    }}
  }})();
  </script>
</body>
</html>"""
        resp = Response(html, mimetype="text/html")
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
            "connect-src https://id.twitch.tv; base-uri 'none'; frame-ancestors 'none'"
        )
        return resp

    def _default_privacy_items() -> list[dict[str, str]]:
        return [
            {
                "question": "Overview",
                "answer": f"{cfg.site_title} ({cfg.site_domain}) is a read-only archive of past Twitch streams for {cfg.twitch_channel}.",
            },
            {
                "question": "Information We Collect",
                "answer": "Watching archived VODs and reading chat requires no account or login. We do not use advertising trackers or analytics cookies, and we do not collect, store, or sell personal data on our servers.",
            },
            {
                "question": "Optional Twitch Login",
                "answer": (
                    f"If you choose to log in with Twitch, your Twitch username and OAuth access token are stored solely in your own browser's localStorage and are never stored on {cfg.site_domain} servers. "
                    "You can sign out and clear this token at any time. Use of Twitch login is also governed by [Twitch's Privacy Notice](https://www.twitch.tv/p/legal/privacy-notice/)."
                ),
            },
            {
                "question": "Embedded Services",
                "answer": (
                    "YouTube: Videos play via YouTube's privacy-enhanced embed player (youtube-nocookie.com), governed by Google's [Privacy Policy](https://policies.google.com/privacy) and the [YouTube Terms of Service](https://www.youtube.com/t/terms).\n"
                    "Twitch CDN: Chat replays load emote and badge images from static-cdn.jtvnw.net.\n"
                    "Cloudflare: Traffic is routed through Cloudflare for HTTPS and security protection."
                ),
            },
            {
                "question": "YouTube API Services",
                "answer": "YouTube API Services are used solely by the site's automated backend to upload archived streams. Visitors never sign in with Google on this site.",
            },
            {
                "question": "Contact",
                "answer": "For privacy or takedown requests, contact [tenzinniznetclips@gmail.com](mailto:tenzinniznetclips@gmail.com).",
            },
        ]

    def _default_terms_items() -> list[dict[str, str]]:
        return [
            {
                "question": "Overview",
                "answer": f"By using {cfg.site_title} ({cfg.site_domain}), you agree to these terms.",
            },
            {
                "question": "Purpose",
                "answer": f"This site provides a non-commercial archive of past Twitch streams and chat replays for {cfg.twitch_channel}.",
            },
            {
                "question": "Video Hosting",
                "answer": "Videos are hosted via Cloudflare R2 / Backblaze B2 and YouTube. Watching embedded YouTube videos is also subject to the [YouTube Terms of Service](https://www.youtube.com/t/terms).",
            },
            {
                "question": "Live Chat",
                "answer": "Messages sent in Twitch live chat are transmitted directly to Twitch and are subject to [Twitch's Terms of Service](https://www.twitch.tv/p/legal/terms-of-service/), Community Guidelines, and channel moderation rules.",
            },
            {
                "question": "Content & Copyright",
                "answer": f"Streams belong to {cfg.twitch_channel} and respective rights holders. Copyright inquiries can be submitted through YouTube or directly to the channel team.",
            },
            {
                "question": "Disclaimer",
                "answer": 'This archive is provided "as is" without warranties regarding availability or uptime.',
            },
        ]

    _EDITABLE_PAGES: dict[str, dict[str, Any]] = {
        "faq": {
            "kv_key": _FAQ_KV_KEY,
            "default_updated_at": _FAQ_DEFAULT_UPDATED_AT,
            "defaults": lambda: [dict(item) for item in _DEFAULT_FAQ_ITEMS],
            "page_title": "FAQ",
            "edit_title": "Edit FAQ",
            "short_name": "FAQ",
            "edit_label": "Edit FAQ",
            "view_label": "View FAQ",
            "doc_code": "FAQ",
            "view_path": "/faq",
            "edit_path": "/faq/edit",
            "api_get_path": "/api/faq",
            "api_save_path": "/api/admin/faq",
        },
        "privacy": {
            "kv_key": _PRIVACY_KV_KEY,
            "default_updated_at": _LEGAL_DEFAULT_UPDATED_AT,
            "defaults": _default_privacy_items,
            "page_title": "Privacy Policy",
            "edit_title": "Edit Privacy Policy",
            "short_name": "Privacy Policy",
            "edit_label": "Edit Policy",
            "view_label": "View Policy",
            "doc_code": "PRIVACY",
            "view_path": "/privacy-policy",
            "edit_path": "/privacy-policy/edit",
            "api_get_path": "/api/legal/privacy",
            "api_save_path": "/api/admin/legal/privacy",
        },
        "terms": {
            "kv_key": _TERMS_KV_KEY,
            "default_updated_at": _LEGAL_DEFAULT_UPDATED_AT,
            "defaults": _default_terms_items,
            "page_title": "Terms of Service",
            "edit_title": "Edit Terms of Service",
            "short_name": "Terms of Service",
            "edit_label": "Edit Terms",
            "view_label": "View Terms",
            "doc_code": "TERMS",
            "view_path": "/terms-of-service",
            "edit_path": "/terms-of-service/edit",
            "api_get_path": "/api/legal/terms",
            "api_save_path": "/api/admin/legal/terms",
        },
    }

    def _get_editable_page_data(page_key: str) -> tuple[str, list[dict[str, str]]]:
        meta = _EDITABLE_PAGES[page_key]
        default_items = meta["defaults"]()
        default_updated = meta["default_updated_at"]
        raw = catalog_store.get_kv_state(meta["kv_key"])
        if not raw:
            return default_updated, default_items
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return default_updated, default_items
        if not isinstance(parsed, dict):
            return default_updated, default_items
        raw_items = parsed.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            return default_updated, default_items
        clean_items: list[dict[str, str]] = []
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            q = str(entry.get("question") or "").strip()
            a = str(entry.get("answer") or "").strip()
            if q and a:
                clean_items.append({"question": q, "answer": a})
        if not clean_items:
            return default_updated, default_items
        updated_at = str(parsed.get("updated_at") or default_updated).strip()
        return updated_at, clean_items

    def _save_editable_page_data(
        page_key: str, items: list[dict[str, str]]
    ) -> tuple[str, list[dict[str, str]]]:
        meta = _EDITABLE_PAGES[page_key]
        now = datetime.now(timezone.utc)
        updated_at = f"{now.strftime('%B')} {now.day}, {now.year}"
        payload = {"updated_at": updated_at, "items": items}
        catalog_store.set_kv_state(
            meta["kv_key"], json.dumps(payload, ensure_ascii=False)
        )
        return updated_at, items

    def _render_editable_page(page_key: str, *, edit_mode: bool = False) -> str:
        meta = _EDITABLE_PAGES[page_key]
        updated_at, items = _get_editable_page_data(page_key)
        rendered_items = [
            {
                "question": it["question"],
                "answer_html": _format_faq_answer_html(it["answer"]),
            }
            for it in items
        ]
        return render_template(
            "legal.html",
            site_title=cfg.site_title,
            site_domain=cfg.site_domain,
            twitch_channel=cfg.twitch_channel,
            page_title=meta["edit_title"] if edit_mode else meta["page_title"],
            doc_code=f"{meta['doc_code']}_EDIT" if edit_mode else meta["doc_code"],
            doc_type=f"{page_key}_edit" if edit_mode else page_key,
            page_key=page_key,
            is_edit_mode=edit_mode,
            page_short_name=meta["short_name"],
            edit_label=meta["edit_label"],
            view_label=meta["view_label"],
            view_path=meta["view_path"],
            edit_path=meta["edit_path"],
            api_get_path=meta["api_get_path"],
            api_save_path=meta["api_save_path"],
            page_items=rendered_items,
            page_updated_at=updated_at,
            twitch_client_id=(os.environ.get("TWITCH_CLIENT_ID") or "").strip(),
            asset_version=_asset_version(),
        )

    @flask_app.get("/privacy-policy")
    def privacy_policy() -> str:
        return _render_editable_page("privacy", edit_mode=False)

    @flask_app.get("/privacy-policy/edit")
    def privacy_policy_edit() -> str:
        return _render_editable_page("privacy", edit_mode=True)

    @flask_app.get("/terms-of-service")
    def terms_of_service() -> str:
        return _render_editable_page("terms", edit_mode=False)

    @flask_app.get("/terms-of-service/edit")
    def terms_of_service_edit() -> str:
        return _render_editable_page("terms", edit_mode=True)

    @flask_app.get("/faq")
    def faq() -> str:
        return _render_editable_page("faq", edit_mode=False)

    @flask_app.get("/faq/edit")
    def faq_edit() -> str:
        return _render_editable_page("faq", edit_mode=True)

    @flask_app.get("/api/faq")
    def api_faq() -> Response:
        updated_at, items = _get_editable_page_data("faq")
        resp = jsonify({"ok": True, "updated_at": updated_at, "items": items})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @flask_app.get("/api/legal/<page_key>")
    def api_legal_page(page_key: str) -> tuple[Response, int] | Response:
        key = (page_key or "").strip().lower()
        if key not in _EDITABLE_PAGES:
            return jsonify({"ok": False, "error": "not_found"}), 404
        updated_at, items = _get_editable_page_data(key)
        resp = jsonify({"ok": True, "page": key, "updated_at": updated_at, "items": items})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ------------------------------------------------------------------
    # Public Read-Only API & Assets
    # ------------------------------------------------------------------

    @flask_app.get("/favicon.ico")
    def favicon_ico() -> Response:
        resp = send_from_directory(
            pkg_dir / "static", "favicon.png", mimetype="image/png"
        )
        resp.headers.setdefault("Cache-Control", "public, max-age=86400")
        return resp

    @flask_app.get("/health")
    def health() -> tuple[Response, int]:
        try:
            db_ok = catalog_store.ping()
            vod_count = catalog_store.count_vods() if db_ok else 0
        except Exception:
            return jsonify({"ok": False, "db": "error", "vod_count": 0}), 503

        if not db_ok:
            return jsonify({"ok": False, "db": "error", "vod_count": 0}), 503
        return jsonify({"ok": True, "db": "ok", "vod_count": vod_count}), 200

    _live_cache: dict[str, Any] = {"ts": 0.0, "data": None}

    @flask_app.get("/api/live")
    def api_live() -> Response:
        now_ts = time.monotonic()
        cached = _live_cache.get("data")
        if (
            cached is not None
            and (now_ts - float(_live_cache.get("ts", 0.0))) < _LIVE_CACHE_TTL_SEC
        ):
            resp = jsonify(cached)
            resp.headers["Cache-Control"] = "public, max-age=30"
            return resp

        data = fetch_twitch_live_status(cfg.twitch_channel)
        fallback_ch = (os.environ.get("FALLBACK_LIVE_CHANNEL") or "").strip()
        if (
            not data.get("live")
            and fallback_ch
            and fallback_ch.lower() != cfg.twitch_channel.lower()
        ):
            fb = fetch_twitch_live_status(fallback_ch)
            if fb.get("live"):
                fb["is_fallback"] = True
                data = dict(data)
                data["fallback_live"] = fb
        _live_cache["ts"] = now_ts
        _live_cache["data"] = data
        resp = jsonify(data)
        resp.headers["Cache-Control"] = "public, max-age=30"
        return resp

    _emotes_cache_path = cfg.db_path.parent / "emotes_cache.json"
    _emotes_cache: dict[str, Any] = {"ts": 0.0, "data": None, "refreshing": False}
    _emotes_lock = threading.Lock()

    def _load_emotes_from_disk() -> None:
        try:
            if not _emotes_cache_path.is_file():
                return
            raw = json.loads(_emotes_cache_path.read_text(encoding="utf-8"))
            if (
                isinstance(raw, dict)
                and raw.get("channel", "").lower() == cfg.twitch_channel.lower()
                and isinstance(raw.get("emotes"), dict)
                and raw.get("emotes")
            ):
                mtime = _emotes_cache_path.stat().st_mtime
                age = max(0.0, time.time() - mtime)
                with _emotes_lock:
                    _emotes_cache["data"] = raw
                    _emotes_cache["ts"] = time.monotonic() - age
        except Exception:
            pass

    def _refresh_emotes_sync() -> dict[str, Any]:
        data = fetch_third_party_emotes(cfg.twitch_channel)
        now_ts = time.monotonic()
        with _emotes_lock:
            if data.get("emotes") or _emotes_cache.get("data") is None:
                _emotes_cache["ts"] = now_ts
                _emotes_cache["data"] = data
            _emotes_cache["refreshing"] = False
        if data.get("emotes"):
            try:
                tmp_path = _emotes_cache_path.with_suffix(".json.tmp")
                tmp_path.write_text(json.dumps(data), encoding="utf-8")
                os.replace(tmp_path, _emotes_cache_path)
            except Exception:
                pass
        return data

    def _trigger_emotes_refresh_async() -> None:
        with _emotes_lock:
            if _emotes_cache.get("refreshing"):
                return
            _emotes_cache["refreshing"] = True

        def _bg() -> None:
            try:
                _refresh_emotes_sync()
            except Exception:
                with _emotes_lock:
                    _emotes_cache["refreshing"] = False

        threading.Thread(target=_bg, name="emotes-refresh", daemon=True).start()

    _load_emotes_from_disk()
    if store is None and not os.environ.get("PYTEST_CURRENT_TEST"):
        with _emotes_lock:
            need_warm = (
                _emotes_cache.get("data") is None
                or (time.monotonic() - float(_emotes_cache.get("ts", 0.0)))
                >= _EMOTES_CACHE_TTL_SEC
            )
        if need_warm:
            _trigger_emotes_refresh_async()

    @flask_app.get("/api/emotes")
    def api_emotes() -> Response:
        now_ts = time.monotonic()
        with _emotes_lock:
            cached = _emotes_cache.get("data")
            age = now_ts - float(_emotes_cache.get("ts", 0.0))

        if cached is not None:
            if age >= _EMOTES_CACHE_TTL_SEC:
                _trigger_emotes_refresh_async()
            resp = jsonify(cached)
            resp.headers["Cache-Control"] = "public, max-age=900"
            return resp

        data = _refresh_emotes_sync()
        resp = jsonify(data)
        resp.headers["Cache-Control"] = "public, max-age=900"
        return resp

    _badges_cache_path = cfg.db_path.parent / "badges_cache.json"
    _badges_cache: dict[str, Any] = {"ts": 0.0, "data": None, "refreshing": False}
    _badges_lock = threading.Lock()

    def _load_badges_from_disk() -> None:
        try:
            if not _badges_cache_path.is_file():
                return
            raw = json.loads(_badges_cache_path.read_text(encoding="utf-8"))
            if (
                isinstance(raw, dict)
                and raw.get("channel", "").lower() == cfg.twitch_channel.lower()
                and isinstance(raw.get("badges"), dict)
                and raw.get("badges")
            ):
                age = max(0.0, time.time() - _badges_cache_path.stat().st_mtime)
                with _badges_lock:
                    _badges_cache["data"] = raw
                    _badges_cache["ts"] = time.monotonic() - age
        except Exception:
            pass

    def _refresh_badges_sync() -> dict[str, Any]:
        data = fetch_twitch_badges(cfg.twitch_channel)
        now_ts = time.monotonic()
        with _badges_lock:
            if data.get("badges") or _badges_cache.get("data") is None:
                _badges_cache["ts"] = now_ts
                _badges_cache["data"] = data
            _badges_cache["refreshing"] = False
        if data.get("badges"):
            try:
                tmp_path = _badges_cache_path.with_suffix(".json.tmp")
                tmp_path.write_text(json.dumps(data), encoding="utf-8")
                os.replace(tmp_path, _badges_cache_path)
            except Exception:
                pass
        return data

    def _trigger_badges_refresh_async() -> None:
        with _badges_lock:
            if _badges_cache.get("refreshing"):
                return
            _badges_cache["refreshing"] = True

        def _bg() -> None:
            try:
                _refresh_badges_sync()
            except Exception:
                with _badges_lock:
                    _badges_cache["refreshing"] = False

        threading.Thread(target=_bg, name="badges-refresh", daemon=True).start()

    _load_badges_from_disk()
    if store is None and not os.environ.get("PYTEST_CURRENT_TEST"):
        with _badges_lock:
            need_warm_badges = (
                _badges_cache.get("data") is None
                or (time.monotonic() - float(_badges_cache.get("ts", 0.0)))
                >= _BADGES_CACHE_TTL_SEC
            )
        if need_warm_badges:
            _trigger_badges_refresh_async()

    @flask_app.get("/api/badges")
    def api_badges() -> Response:
        now_ts = time.monotonic()
        with _badges_lock:
            cached = _badges_cache.get("data")
            age = now_ts - float(_badges_cache.get("ts", 0.0))

        if cached is not None:
            if age >= _BADGES_CACHE_TTL_SEC:
                _trigger_badges_refresh_async()
            resp = jsonify(cached)
            resp.headers["Cache-Control"] = "public, max-age=3600"
            return resp

        data = _refresh_badges_sync()
        resp = jsonify(data)
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp

    _logs_cache_path = cfg.db_path.parent / "streamer_logs_cache.json"
    _logs_cache: dict[str, Any] = {
        "ts": 0.0,
        "mtime_ns": 0,
        "data": None,
        "refreshing": False,
    }
    _logs_lock = threading.Lock()

    def _load_logs_from_disk(only_if_newer: bool = False) -> None:
        try:
            if not _logs_cache_path.is_file():
                return
            st = _logs_cache_path.stat()
            if only_if_newer:
                with _logs_lock:
                    if st.st_mtime_ns <= int(_logs_cache.get("mtime_ns") or 0):
                        return
            raw = json.loads(_logs_cache_path.read_text(encoding="utf-8"))
            if (
                isinstance(raw, dict)
                and raw.get("user", "").lower() == cfg.twitch_channel.lower()
                and isinstance(raw.get("messages"), list)
            ):
                age = max(0.0, time.time() - st.st_mtime)
                with _logs_lock:
                    if (
                        not only_if_newer
                        or st.st_mtime_ns > int(_logs_cache.get("mtime_ns") or 0)
                    ):
                        _logs_cache["data"] = raw
                        _logs_cache["ts"] = time.monotonic() - age
                        _logs_cache["mtime_ns"] = st.st_mtime_ns
        except Exception:
            pass

    def _merge_logs_payload(
        existing: dict[str, Any] | None, fresh: dict[str, Any], max_messages: int = 100
    ) -> dict[str, Any]:
        """Merge newly fetched messages with previously cached messages so partial timeouts never lose recent logs."""
        by_id: dict[str, dict[str, Any]] = {}
        for source in (existing, fresh):
            if not isinstance(source, dict):
                continue
            for m in source.get("messages") or []:
                if not isinstance(m, dict):
                    continue
                mid = str(m.get("id") or "")
                ts = str(m.get("timestamp") or "")
                if mid and ts:
                    by_id[mid] = m
        merged = sorted(
            by_id.values(),
            key=lambda m: str(m.get("timestamp") or ""),
            reverse=True,
        )[:max_messages]
        ch_counts: dict[str, int] = {}
        for msg in merged:
            c = str(msg.get("channel") or "").strip().lower()
            if c:
                ch_counts[c] = ch_counts.get(c, 0) + 1
        channel_summary = [
            {"channel": c, "count": cnt}
            for c, cnt in sorted(ch_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        return {
            "ok": True,
            "user": str(
                fresh.get("user")
                or (existing or {}).get("user")
                or cfg.twitch_channel.lower()
            ),
            "fetched_at": str(
                fresh.get("fetched_at")
                or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            ),
            "channels": channel_summary,
            "messages": merged,
        }

    def _refresh_logs_sync() -> dict[str, Any]:
        _load_logs_from_disk(only_if_newer=True)
        fresh = fetch_streamer_chat_logs(cfg.twitch_channel)
        with _logs_lock:
            existing = _logs_cache.get("data")
        data = _merge_logs_payload(existing, fresh)
        now_ts = time.monotonic()
        written_mtime_ns = 0
        if data.get("messages"):
            try:
                tmp_path = _logs_cache_path.with_suffix(
                    f".{os.getpid()}.json.tmp"
                )
                tmp_path.write_text(
                    json.dumps(data, ensure_ascii=False), encoding="utf-8"
                )
                os.replace(tmp_path, _logs_cache_path)
                written_mtime_ns = _logs_cache_path.stat().st_mtime_ns
            except Exception:
                pass
        with _logs_lock:
            if data.get("messages") or _logs_cache.get("data") is None:
                _logs_cache["ts"] = now_ts
                _logs_cache["data"] = data
                if written_mtime_ns:
                    _logs_cache["mtime_ns"] = written_mtime_ns
            _logs_cache["refreshing"] = False
        return data

    def _trigger_logs_refresh_async() -> None:
        with _logs_lock:
            if _logs_cache.get("refreshing"):
                return
            _logs_cache["refreshing"] = True

        def _bg() -> None:
            try:
                _refresh_logs_sync()
            except Exception:
                with _logs_lock:
                    _logs_cache["refreshing"] = False

        threading.Thread(target=_bg, name="streamer-logs-refresh", daemon=True).start()

    _load_logs_from_disk(only_if_newer=False)
    if store is None and not os.environ.get("PYTEST_CURRENT_TEST"):
        with _logs_lock:
            need_logs_warm = (
                _logs_cache.get("data") is None
                or (time.monotonic() - float(_logs_cache.get("ts", 0.0)))
                >= _STREAMER_LOGS_CACHE_TTL_SEC
            )
        if need_logs_warm:
            _trigger_logs_refresh_async()

        def _logs_poller_loop() -> None:
            # Stagger per-worker wakeups so only one gunicorn worker sweeps Rustlog per cycle
            time.sleep((os.getpid() % 13) * 1.5)
            while True:
                time.sleep(_STREAMER_LOGS_CACHE_TTL_SEC)
                try:
                    _load_logs_from_disk(only_if_newer=True)
                    with _logs_lock:
                        age = time.monotonic() - float(_logs_cache.get("ts", 0.0))
                        busy = bool(_logs_cache.get("refreshing"))
                    if not busy and age >= _STREAMER_LOGS_CACHE_TTL_SEC - 5.0:
                        _refresh_logs_sync()
                except Exception:
                    pass

        threading.Thread(
            target=_logs_poller_loop, name="streamer-logs-poller", daemon=True
        ).start()

    @flask_app.get("/api/streamer-logs")
    def api_streamer_logs() -> Response:
        # Sync with disk so all gunicorn workers immediately serve refreshes written by any worker
        _load_logs_from_disk(only_if_newer=True)
        now_ts = time.monotonic()
        wants_refresh = (request.args.get("refresh") or "").strip() == "1"
        force_refresh = False
        if wants_refresh:
            authenticated, is_admin, _, _ = _resolve_admin_identity()
            force_refresh = authenticated and is_admin
        with _logs_lock:
            cached = _logs_cache.get("data")
            age = now_ts - float(_logs_cache.get("ts", 0.0))

        if force_refresh and (cached is None or age >= 10.0):
            data = _refresh_logs_sync()
            resp = jsonify(data)
            resp.headers["Cache-Control"] = "no-store"
            return resp

        if cached is not None:
            if age >= _STREAMER_LOGS_CACHE_TTL_SEC:
                _trigger_logs_refresh_async()
            resp = jsonify(cached)
            resp.headers["Cache-Control"] = "no-store"
            return resp

        data = _refresh_logs_sync()
        resp = jsonify(data)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    _clips_sync_lock = threading.Lock()
    _clips_sync_state: dict[str, Any] = {"last_sync_ts": 0.0, "syncing": False}

    def _sync_clips_once(seed_week: bool = False) -> int:
        with _clips_sync_lock:
            if _clips_sync_state["syncing"]:
                return 0
            _clips_sync_state["syncing"] = True
        added = 0
        try:
            if seed_week:
                week_clips = fetch_twitch_clips(
                    cfg.twitch_channel, period="LAST_WEEK", max_pages=3
                )
                if week_clips:
                    added += catalog_store.upsert_clips(week_clips)
            day_clips = fetch_twitch_clips(
                cfg.twitch_channel, period="LAST_DAY", max_pages=3
            )
            if day_clips:
                added += catalog_store.upsert_clips(day_clips)
            with _clips_sync_lock:
                _clips_sync_state["last_sync_ts"] = time.monotonic()
        except Exception:
            pass
        finally:
            with _clips_sync_lock:
                _clips_sync_state["syncing"] = False
        return added

    if store is None and not os.environ.get("PYTEST_CURRENT_TEST"):
        def _clips_poller_loop() -> None:
            _sync_clips_once(seed_week=True)
            while True:
                time.sleep(_CLIPS_POLL_INTERVAL_SEC)
                _sync_clips_once(seed_week=False)

        threading.Thread(
            target=_clips_poller_loop, name="clips-poller", daemon=True
        ).start()

    @flask_app.get("/api/clips")
    def api_clips() -> Response:
        sort_raw = (request.args.get("sort") or "newest").strip().lower()
        sort_mode = "views" if sort_raw == "views" else "newest"
        query_str = (request.args.get("q") or "").strip()
        try:
            limit = max(1, min(300, int(request.args.get("limit") or "120")))
        except ValueError:
            limit = 120
        force_refresh = (request.args.get("refresh") or "").strip() == "1"

        with _clips_sync_lock:
            age = time.monotonic() - float(_clips_sync_state.get("last_sync_ts", 0.0))

        if force_refresh and age >= 20.0:
            _sync_clips_once(seed_week=False)
        elif age >= _CLIPS_POLL_INTERVAL_SEC and not os.environ.get("PYTEST_CURRENT_TEST"):
            threading.Thread(
                target=_sync_clips_once,
                kwargs={"seed_week": False},
                name="clips-refresh",
                daemon=True,
            ).start()

        clips, total_count = catalog_store.list_clips(
            limit=limit, sort=sort_mode, query=query_str
        )
        resp = jsonify(
            {
                "ok": True,
                "channel": cfg.twitch_channel,
                "total_count": total_count,
                "clips": clips,
            }
        )
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @flask_app.get("/api/clips/<slug>/download")
    def api_clip_download(slug: str) -> tuple[Response, int] | Response:
        if not _SAFE_CLIP_SLUG_RE.match(slug):
            return jsonify({"ok": False, "error": "invalid_clip_slug"}), 404
        clip = catalog_store.get_clip_by_slug(slug)
        if clip is None:
            return jsonify({"ok": False, "error": "clip_not_found"}), 404

        mp4_url = resolve_twitch_clip_mp4_url(slug)
        if not mp4_url:
            return jsonify({"ok": False, "error": "clip_download_unavailable"}), 502

        try:
            upstream_req = urllib.request.Request(
                mp4_url, headers={"User-Agent": "Mozilla/5.0 tenzinvods/1.0"}
            )
            upstream_resp = urllib.request.urlopen(upstream_req, timeout=15)
        except Exception:
            return jsonify({"ok": False, "error": "clip_upstream_failed"}), 502

        safe_title = re.sub(r"[^A-Za-z0-9._-]+", "_", clip.get("title") or "").strip("._-")[:60]
        filename = f"{safe_title}_{slug}.mp4" if safe_title else f"{slug}.mp4"
        content_len = upstream_resp.headers.get("Content-Length")

        def _generate():
            try:
                while True:
                    chunk = upstream_resp.read(65536)
                    if not chunk:
                        break
                    yield chunk
            finally:
                try:
                    upstream_resp.close()
                except Exception:
                    pass

        headers = {
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        }
        if content_len and content_len.isdigit():
            headers["Content-Length"] = content_len
        return Response(
            stream_with_context(_generate()),
            mimetype="video/mp4",
            headers=headers,
        )

    @flask_app.get("/api/catalog")
    def api_catalog() -> Response:
        payload = catalog_store.get_catalog(site_meta=cfg.site_meta())
        try:
            file_sizes = catalog_store.list_kv_state_by_prefix("vod_file_size:")
        except Exception:
            file_sizes = {}
        for vod in payload.get("vods") or []:
            raw_size = file_sizes.get(f"vod_file_size:{vod.get('vod_id')}")
            try:
                vod["file_size_bytes"] = int(raw_size) if raw_size else 0
            except (TypeError, ValueError):
                vod["file_size_bytes"] = 0
        resp = jsonify(payload)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @flask_app.get("/api/youtube-playlists")
    def api_youtube_playlists() -> Response:
        try:
            raw_items = catalog_store.list_kv_state_by_prefix("youtube_playlist:")
        except Exception:
            raw_items = {}
        playlists: list[dict[str, str]] = []
        for key, raw_value in (raw_items or {}).items():
            try:
                data = json.loads(raw_value or "{}")
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            playlist_id = str(data.get("playlist_id") or "").strip()
            url = str(data.get("url") or "").strip()
            if not url and playlist_id:
                url = f"https://www.youtube.com/playlist?list={playlist_id}"
            month = str(data.get("month") or str(key).split(":", 1)[-1]).strip()
            title = str(data.get("title") or "").strip()
            if not playlist_id or not url:
                continue
            playlists.append(
                {"month": month, "title": title, "playlist_id": playlist_id, "url": url}
            )
        playlists.sort(key=lambda p: p["month"], reverse=True)
        resp = jsonify({"playlists": playlists[:12]})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    _progress_sample: dict[str, Any] = {
        "vod_id": None,
        "ts": 0.0,
        "bytes": 0,
        "speed_bps": 0.0,
    }

    @flask_app.get("/api/progress")
    def api_progress() -> Response:
        data = read_progress(cfg.data_dir)
        active_vod = None
        if not data.get("active") or (
            data.get("stage") == "downloading_video" and data.get("speed_bps") is None
        ):
            try:
                for v in catalog_store.list_vods(include_internal=True):
                    if v.get("status") in ("downloading", "splitting", "uploading"):
                        active_vod = v
                        break
            except Exception:
                active_vod = None

        if active_vod is not None:
            vid = str(active_vod["vod_id"])
            status = str(active_vod.get("status") or "")
            staging_vod = Path(cfg.staging_dir) / vid
            raw_mp4 = staging_vod / "raw.mp4"
            if status == "splitting" and raw_mp4.is_file():
                raw_sz = raw_mp4.stat().st_size
                parts_sz = sum(
                    p.stat().st_size
                    for p in staging_vod.glob("part_*.mp4")
                    if p.is_file()
                )
                cur_bytes = parts_sz
            else:
                raw_sz = 0
                cur_bytes = _dir_size_bytes(staging_vod)
            now_ts = time.monotonic()

            speed_bps = _progress_sample.get("speed_bps", 0.0)
            if (
                _progress_sample.get("vod_id") == vid
                and _progress_sample.get("ts", 0.0) > 0
            ):
                dt = now_ts - float(_progress_sample["ts"])
                if dt >= 1.0:
                    delta = cur_bytes - int(_progress_sample.get("bytes", 0))
                    if delta >= 0:
                        speed_bps = delta / dt
                    _progress_sample.update(
                        {"ts": now_ts, "bytes": cur_bytes, "speed_bps": speed_bps}
                    )
            else:
                _progress_sample.update(
                    {"vod_id": vid, "ts": now_ts, "bytes": cur_bytes, "speed_bps": 0.0}
                )

            if not data.get("active"):
                est_total = (
                    int(float(active_vod.get("duration_sec") or 0) * 780_000) or None
                )
                pct = None
                if status == "downloading" and est_total and cur_bytes > 0:
                    pct = min(99.0, round((cur_bytes / est_total) * 100.0, 1))
                elif status == "splitting" and raw_sz > 0:
                    est_total = raw_sz
                    pct = min(99.0, round((cur_bytes / raw_sz) * 100.0, 1))
                elif status == "uploading":
                    cur_bytes = 0
                stage_map = {
                    "downloading": "downloading_video",
                    "splitting": "splitting",
                    "uploading": "uploading",
                }
                detail_map = {
                    "downloading": "Downloading stream from Twitch",
                    "splitting": "Splitting into 3-hour parts",
                    "uploading": "Uploading to YouTube",
                }
                data = {
                    "active": True,
                    "stage": stage_map.get(status, status),
                    "vod_id": vid,
                    "title": str(active_vod.get("title") or ""),
                    "percent": pct,
                    "speed_bps": round(float(speed_bps), 1)
                    if status == "downloading" and speed_bps > 0
                    else None,
                    "bytes_done": cur_bytes if cur_bytes > 0 else None,
                    "bytes_total": est_total if status == "downloading" else None,
                    "detail": detail_map.get(status, status),
                }
            elif data.get("stage") == "downloading_video":
                if cur_bytes > 0:
                    data["bytes_done"] = cur_bytes
                if speed_bps > 0:
                    data["speed_bps"] = round(float(speed_bps), 1)

        resp = jsonify(data)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @flask_app.get("/api/vods/<vod_id>")
    def api_vod_detail(vod_id: str) -> tuple[Response, int] | Response:
        vod = catalog_store.get_vod(vod_id, include_internal=False)
        if vod is None:
            resp = jsonify({"ok": False, "error": "vod_not_found"})
            resp.headers["Cache-Control"] = "no-store"
            return resp, 404
        resp = jsonify(vod)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    _download_sem = threading.Semaphore(2)

    @flask_app.get("/api/vods/<vod_id>/download")
    def api_vod_download(vod_id: str) -> Response | tuple[Response, int]:
        if not _SAFE_VOD_ID_RE.match(vod_id):
            return jsonify({"ok": False, "error": "invalid_vod_id"}), 404

        vod = catalog_store.get_vod(vod_id, include_internal=False)
        if vod is None:
            return jsonify({"ok": False, "error": "vod_not_found"}), 404

        hls_url = str(vod.get("hls_url") or "").strip()
        if not hls_url or not (
            hls_url.startswith("https://") or hls_url.startswith("http://")
        ):
            return jsonify({"ok": False, "error": "download_unavailable"}), 404

        if not _download_sem.acquire(blocking=False):
            return jsonify(
                {
                    "ok": False,
                    "error": "too_many_downloads",
                    "message": "Download slots busy, please try again shortly.",
                }
            ), 429

        safe_title = (
            re.sub(
                r"[^A-Za-z0-9 _.-]+", "", str(vod.get("title") or f"vod_{vod_id}")
            ).strip()[:70]
            or f"vod_{vod_id}"
        )

        start_sec: float | None = None
        end_sec: float | None = None
        raw_start = (request.args.get("start") or "").strip()
        raw_end = (request.args.get("end") or "").strip()
        try:
            if raw_start:
                start_sec = max(0.0, float(raw_start))
            if raw_end:
                end_sec = max(0.0, float(raw_end))
        except ValueError:
            _download_sem.release()
            return jsonify({"ok": False, "error": "invalid_range"}), 400

        if start_sec is not None and end_sec is not None and end_sec <= start_sec:
            _download_sem.release()
            return jsonify({"ok": False, "error": "invalid_range"}), 400

        try:
            seg_urls = _parse_hls_segments(hls_url, start_sec=start_sec, end_sec=end_sec)
        except Exception:
            _download_sem.release()
            return jsonify({"ok": False, "error": "playlist_fetch_failed"}), 502

        if not seg_urls:
            _download_sem.release()
            return jsonify({"ok": False, "error": "empty_range"}), 404

        if start_sec is not None or end_sec is not None:
            s_lbl = _format_hms_filename(start_sec or 0.0)
            e_lbl = _format_hms_filename(end_sec) if end_sec is not None else "end"
            filename = f"{safe_title}_{s_lbl}_to_{e_lbl}.mp4"
        else:
            filename = f"{safe_title}.mp4"

        ffmpeg_exe = shutil.which(cfg.ffmpeg_bin) or cfg.ffmpeg_bin

        cmd = [
            ffmpeg_exe,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "mpegts",
            "-i",
            "pipe:0",
            "-c",
            "copy",
            "-bsf:a",
            "aac_adtstoasc",
            "-movflags",
            "frag_keyframe+empty_moov+default_base_moof",
            "-f",
            "mp4",
            "pipe:1",
        ]

        def _fetch_seg(url: str) -> bytes:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0 tenzinvods/1.0"}
            )
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read()

        def _generate():
            proc = None
            stop_ev = threading.Event()
            feeder_thread = None
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=256 * 1024,
                )
                assert proc.stdin is not None
                assert proc.stdout is not None

                def _feed_segments() -> None:
                    from collections import deque

                    max_workers = 8
                    window_size = 16
                    try:
                        with ThreadPoolExecutor(max_workers=max_workers) as pool:
                            pending: deque[Any] = deque()
                            it = iter(seg_urls)
                            for _ in range(window_size):
                                try:
                                    u = next(it)
                                except StopIteration:
                                    break
                                pending.append(pool.submit(_fetch_seg, u))

                            while pending and not stop_ev.is_set():
                                fut = pending.popleft()
                                try:
                                    nxt = next(it)
                                    pending.append(pool.submit(_fetch_seg, nxt))
                                except StopIteration:
                                    pass
                                try:
                                    data = fut.result()
                                except Exception:
                                    break
                                if stop_ev.is_set():
                                    break
                                try:
                                    proc.stdin.write(data)
                                except (BrokenPipeError, OSError):
                                    break
                    finally:
                        try:
                            proc.stdin.close()
                        except Exception:
                            pass

                feeder_thread = threading.Thread(
                    target=_feed_segments, name="hls-dl-feed", daemon=True
                )
                feeder_thread.start()

                while True:
                    chunk = proc.stdout.read(256 * 1024)
                    if not chunk:
                        break
                    yield chunk
            finally:
                stop_ev.set()
                if proc is not None:
                    try:
                        if proc.poll() is None:
                            proc.terminate()
                            proc.wait(timeout=5)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                if feeder_thread is not None:
                    feeder_thread.join(timeout=2)
                _download_sem.release()

        resp = Response(stream_with_context(_generate()), mimetype="video/mp4")
        resp.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @flask_app.get("/api/vods/<vod_id>/chat")
    def api_vod_chat(vod_id: str) -> tuple[Response, int] | Response:
        if not _SAFE_VOD_ID_RE.match(vod_id):
            return jsonify({"ok": False, "error": "invalid_vod_id"}), 404

        chats_dir = Path(cfg.chats_dir)
        gz_path = chats_dir / f"{vod_id}.json.gz"
        raw_path = chats_dir / f"{vod_id}.json"

        if gz_path.is_file():
            st = gz_path.stat()
            etag = f'W/"{st.st_mtime_ns}-{st.st_size}"'
            if request.headers.get("If-None-Match") == etag:
                resp = Response(status=304)
                resp.headers["ETag"] = etag
                resp.headers["Cache-Control"] = "public, max-age=300"
                return resp
            accept_enc = (request.headers.get("Accept-Encoding") or "").lower()
            raw_bytes = gz_path.read_bytes()
            if "gzip" in accept_enc:
                resp = Response(raw_bytes, mimetype="application/json")
                resp.headers["Content-Encoding"] = "gzip"
            else:
                resp = Response(gzip.decompress(raw_bytes), mimetype="application/json")
            resp.headers["ETag"] = etag
            resp.headers["Cache-Control"] = "public, max-age=300"
            resp.headers["Vary"] = "Accept-Encoding"
            return resp

        if raw_path.is_file():
            st = raw_path.stat()
            etag = f'W/"{st.st_mtime_ns}-{st.st_size}"'
            resp = Response(raw_path.read_bytes(), mimetype="application/json")
            resp.headers["ETag"] = etag
            resp.headers["Cache-Control"] = "public, max-age=300"
            return resp

        resp = jsonify({"ok": False, "error": "chat_not_found"})
        resp.headers["Cache-Control"] = "no-store"
        return resp, 404

    @flask_app.get("/api/vods/<vod_id>/sprites")
    def api_vod_sprites(vod_id: str) -> Response | tuple[Response, int]:
        if not _SAFE_VOD_ID_RE.match(vod_id):
            return jsonify({"ok": False, "sheets": []}), 404
        manifest_path = Path(cfg.thumbs_dir) / f"sprite_{vod_id}.json"
        if not manifest_path.is_file():
            resp = jsonify({"ok": False, "sheets": []})
            resp.headers["Cache-Control"] = "no-store"
            return resp, 404
        resp = Response(manifest_path.read_bytes(), mimetype="application/json")
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @flask_app.get("/thumbs/<filename>")
    def serve_thumb(filename: str) -> Response | tuple[Response, int]:
        if not _SAFE_THUMB_RE.match(filename):
            return jsonify({"ok": False, "error": "invalid_filename"}), 404
        thumbs_dir = Path(cfg.thumbs_dir)
        target = thumbs_dir / filename
        if not target.is_file():
            return jsonify({"ok": False, "error": "thumbnail_not_found"}), 404
        resp = send_from_directory(thumbs_dir, filename)
        resp.headers.setdefault("Cache-Control", "public, max-age=86400")
        return resp

    # ------------------------------------------------------------------
    # Operator Endpoints (Bearer Token Protected)
    # ------------------------------------------------------------------

    def _resolve_admin_identity() -> tuple[bool, bool, str, str]:
        """Return (authenticated, is_admin, login, auth_method) from Bearer token."""
        auth_header = request.headers.get("Authorization")
        if _is_valid_bearer(auth_header, cfg.admin_token):
            return True, True, "operator", "admin_token"
        bearer = _extract_bearer_token(auth_header)
        if not bearer:
            return False, False, "", ""
        expected_cid = (os.environ.get("TWITCH_CLIENT_ID") or "").strip()
        # Fail closed: never accept Twitch OAuth tokens if TWITCH_CLIENT_ID is not configured
        if not expected_cid:
            return False, False, "", ""
        info = validate_twitch_oauth_token(bearer, expected_client_id=expected_cid)
        if not info:
            return False, False, "", ""
        allowed_admins = frozenset(u.lower() for u in cfg.admin_twitch_users)
        login = info["login"]
        return True, (login in allowed_admins), login, "twitch"

    def _can_edit_faq(authenticated: bool, login: str, auth_method: str) -> bool:
        if not authenticated:
            return False
        if auth_method == "admin_token":
            return True
        return auth_method == "twitch" and login.lower() in _faq_editor_users()

    def _can_view_visits(authenticated: bool, login: str, auth_method: str) -> bool:
        if not authenticated:
            return False
        if auth_method == "admin_token":
            return True
        return auth_method == "twitch" and login.lower() == _VISIT_VIEWER_USER

    @flask_app.get("/api/admin/me")
    def admin_me() -> Response:
        if _is_auth_rate_limited():
            return jsonify({"ok": False, "error": "rate_limited"}), 429
        authenticated, is_admin, login, auth_method = _resolve_admin_identity()
        can_edit_faq = _can_edit_faq(authenticated, login, auth_method)
        payload: dict[str, Any] = {
            "ok": True,
            "authenticated": authenticated,
            "is_admin": is_admin,
            "can_edit_faq": can_edit_faq,
            "login": login,
        }
        if _can_view_visits(authenticated, login, auth_method):
            payload["site_visits"] = catalog_store.get_kv_int(_SITE_VISITS_KV_KEY, 0)
        resp = jsonify(payload)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    def _handle_admin_editable_page_update(
        page_key: str,
    ) -> tuple[Response, int] | Response:
        key = (page_key or "").strip().lower()
        if key not in _EDITABLE_PAGES:
            return jsonify({"ok": False, "error": "not_found"}), 404
        if _is_auth_rate_limited():
            return jsonify({"ok": False, "error": "rate_limited"}), 429
        if not _is_same_origin_request():
            return jsonify({"ok": False, "error": "cross_origin_forbidden"}), 403
        authenticated, _, login, auth_method = _resolve_admin_identity()
        if not authenticated:
            _record_auth_failure()
            return jsonify({"ok": False, "error": "unauthorized"}), 401
        if not _can_edit_faq(authenticated, login, auth_method):
            _record_auth_failure()
            return jsonify({"ok": False, "error": "forbidden"}), 403

        meta = _EDITABLE_PAGES[key]
        body = request.get_json(silent=True) or {}
        if body.get("reset") is True:
            items = meta["defaults"]()
            updated_at, saved = _save_editable_page_data(key, items)
            flask_app.logger.warning(
                "AUDIT page_reset page=%s actor=%s method=%s ip=%s",
                key,
                login,
                auth_method,
                _client_ip(),
            )
            resp = jsonify(
                {
                    "ok": True,
                    "page": key,
                    "updated_at": updated_at,
                    "items": saved,
                    "reset": True,
                }
            )
            resp.headers["Cache-Control"] = "no-store"
            return resp

        raw_items = body.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            return jsonify(
                {
                    "ok": False,
                    "error": "invalid_items",
                    "message": "Provide at least one section.",
                }
            ), 400
        if len(raw_items) > 50:
            return jsonify(
                {
                    "ok": False,
                    "error": "too_many_items",
                    "message": "Maximum 50 sections allowed.",
                }
            ), 400

        clean_items: list[dict[str, str]] = []
        for idx, entry in enumerate(raw_items):
            if not isinstance(entry, dict):
                return jsonify({"ok": False, "error": f"invalid_item_{idx}"}), 400
            q = str(entry.get("question") or "").strip()
            a = str(entry.get("answer") or "").strip()
            if not q or not a:
                return jsonify(
                    {
                        "ok": False,
                        "error": "empty_fields",
                        "message": f"Section #{idx + 1} needs both a heading and body text.",
                    }
                ), 400
            if len(q) > 250 or len(a) > 5000:
                return jsonify(
                    {
                        "ok": False,
                        "error": "item_too_long",
                        "message": f"Section #{idx + 1} exceeds maximum text length.",
                    }
                ), 400
            clean_items.append({"question": q, "answer": a})

        updated_at, saved = _save_editable_page_data(key, clean_items)
        flask_app.logger.warning(
            "AUDIT page_update page=%s actor=%s method=%s sections=%d ip=%s",
            key,
            login,
            auth_method,
            len(saved),
            _client_ip(),
        )
        resp = jsonify({"ok": True, "page": key, "updated_at": updated_at, "items": saved})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @flask_app.route("/api/admin/faq", methods=["PUT", "POST"])
    def admin_update_faq() -> tuple[Response, int] | Response:
        return _handle_admin_editable_page_update("faq")

    @flask_app.route("/api/admin/legal/<page_key>", methods=["PUT", "POST"])
    def admin_update_legal_page(page_key: str) -> tuple[Response, int] | Response:
        return _handle_admin_editable_page_update(page_key)

    @flask_app.route("/api/admin/vods/<vod_id>", methods=["DELETE"])
    @flask_app.route("/api/admin/vods/<vod_id>/delete", methods=["POST"])
    def admin_delete_vod(vod_id: str) -> tuple[Response, int] | Response:
        if _is_auth_rate_limited():
            return jsonify({"ok": False, "error": "rate_limited"}), 429
        if not _is_same_origin_request():
            return jsonify({"ok": False, "error": "cross_origin_forbidden"}), 403
        authenticated, is_admin, admin_login, auth_method = _resolve_admin_identity()
        if not authenticated:
            _record_auth_failure()
            return jsonify({"ok": False, "error": "unauthorized"}), 401
        if not is_admin:
            _record_auth_failure()
            return jsonify({"ok": False, "error": "forbidden"}), 403
        flask_app.logger.warning(
            "AUDIT vod_delete_start vod_id=%s actor=%s method=%s ip=%s",
            vod_id,
            admin_login,
            auth_method,
            _client_ip(),
        )

        if not _SAFE_VOD_ID_RE.match(vod_id):
            return jsonify({"ok": False, "error": "invalid_vod_id"}), 400

        prog = read_progress(cfg.data_dir)
        if prog.get("active") and str(prog.get("vod_id") or "") == vod_id:
            return jsonify(
                {
                    "ok": False,
                    "error": "stream_currently_processing",
                    "message": "Cannot delete a stream while it is actively being recorded or uploaded.",
                }
            ), 409

        body = request.get_json(silent=True) or {}
        if "delete_youtube" in body:
            delete_youtube = bool(body.get("delete_youtube"))
        else:
            q_val = (request.args.get("delete_youtube") or "true").strip().lower()
            delete_youtube = q_val not in ("0", "false", "no")

        deleted_vod = catalog_store.delete_vod(vod_id)
        if deleted_vod is None:
            return jsonify({"ok": False, "error": "vod_not_found"}), 404

        try:
            catalog_store.export_catalog(site_meta=cfg.site_meta())
        except OSError:
            pass

        # Remove local thumbnail and chat files
        deleted_local_files: list[str] = []
        thumb_name = str(deleted_vod.get("thumbnail_file") or "").strip()
        candidate_paths = [
            Path(cfg.thumbs_dir) / f"{vod_id}.jpg",
            Path(cfg.chats_dir) / f"{vod_id}.json.gz",
            Path(cfg.chats_dir) / f"{vod_id}.json",
            Path(cfg.data_dir) / "chats" / f"{vod_id}.json.gz",
            Path(cfg.data_dir) / "chats" / f"{vod_id}.json",
        ]
        if thumb_name and _SAFE_THUMB_RE.match(thumb_name):
            candidate_paths.append(Path(cfg.thumbs_dir) / thumb_name)
        candidate_paths.extend(Path(cfg.thumbs_dir).glob(f"sprite_{vod_id}*"))

        seen_paths: set[Path] = set()
        for p in candidate_paths:
            if p in seen_paths:
                continue
            seen_paths.add(p)
            try:
                if p.is_file():
                    p.unlink()
                    deleted_local_files.append(p.name)
            except OSError:
                pass

        # Remove Backblaze B2 / S3 HLS segments
        deleted_b2_objects = 0
        b2_error = ""
        if cfg.r2_enabled:
            try:
                from vods_pipeline.r2_uploader import R2HlsUploader

                uploader = R2HlsUploader(
                    account_id=cfg.r2_account_id,
                    endpoint_url=cfg.effective_s3_endpoint,
                    access_key_id=cfg.r2_access_key_id,
                    secret_access_key=cfg.r2_secret_access_key,
                    bucket=cfg.r2_bucket,
                    public_base_url=cfg.r2_public_base_url,
                    ffmpeg_bin=cfg.ffmpeg_bin,
                )
                deleted_b2_objects = uploader.delete_vod(vod_id)
            except Exception as exc:
                b2_error = str(exc)

        # Optionally delete YouTube uploads
        deleted_youtube_ids: list[str] = []
        youtube_errors: list[str] = []
        if delete_youtube:
            yt_ids: list[str] = []
            for part in deleted_vod.get("parts") or []:
                yid = str(part.get("youtube_id") or "").strip()
                if yid and yid not in yt_ids:
                    yt_ids.append(yid)
            if yt_ids and Path(cfg.token_path).is_file():
                try:
                    from vods_pipeline.youtube_client import YouTubeClient

                    yt_client = YouTubeClient(
                        token_path=cfg.token_path,
                        client_secrets_path=cfg.client_secrets_path,
                    )
                    for yid in yt_ids:
                        try:
                            if yt_client.delete_video(yid):
                                deleted_youtube_ids.append(yid)
                        except Exception as exc:
                            youtube_errors.append(f"{yid}: {exc}")
                except Exception as exc:
                    youtube_errors.append(str(exc))

        resp = jsonify(
            {
                "ok": True,
                "vod_id": vod_id,
                "deleted_by": admin_login,
                "deleted_local_files": deleted_local_files,
                "deleted_b2_objects": deleted_b2_objects,
                "b2_error": b2_error,
                "deleted_youtube_ids": deleted_youtube_ids,
                "youtube_errors": youtube_errors,
            }
        )
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @flask_app.get("/api/admin/status")
    @require_admin
    def admin_status() -> Response:
        limit_raw = request.args.get("limit", "20")
        try:
            limit = max(1, min(100, int(limit_raw)))
        except ValueError:
            limit = 20

        payload = {
            "ok": True,
            "site": cfg.site_meta(),
            "counts": catalog_store.get_status_counts(),
            "sync_requested": catalog_store.is_sync_requested(),
            "staging_disk_free_bytes": _get_staging_free_bytes(cfg.staging_dir),
            "pipeline_runs": catalog_store.list_pipeline_runs(limit=limit),
        }
        resp = jsonify(payload)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @flask_app.post("/api/admin/sync-request")
    @require_admin
    def admin_sync_request() -> Response:
        requested_at = catalog_store.request_sync()
        resp = jsonify(
            {
                "ok": True,
                "sync_requested": True,
                "requested_at": requested_at,
            }
        )
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @flask_app.post("/api/admin/parts/<youtube_id>/privacy")
    @require_admin
    def admin_override_part_privacy(youtube_id: str) -> tuple[Response, int] | Response:
        body = request.get_json(silent=True) or {}
        new_state = body.get("state")
        if new_state not in _ALLOWED_MANUAL_STATES:
            return jsonify(
                {
                    "ok": False,
                    "error": "invalid_state",
                    "allowed": sorted(_ALLOWED_MANUAL_STATES),
                }
            ), 400

        privacy_status = body.get("privacy_status")
        if (
            privacy_status is not None
            and privacy_status not in _ALLOWED_PRIVACY_STATUSES
        ):
            return jsonify(
                {
                    "ok": False,
                    "error": "invalid_privacy_status",
                    "allowed": sorted(_ALLOWED_PRIVACY_STATUSES),
                }
            ), 400

        if privacy_status is None:
            privacy_status = "unlisted" if new_state == "ready" else "private"

        updated = catalog_store.update_part_privacy_by_youtube_id(
            youtube_id,
            state=new_state,
            privacy_status=privacy_status,
        )
        if not updated:
            return jsonify({"ok": False, "error": "part_not_found"}), 404

        try:
            catalog_store.export_catalog(site_meta=cfg.site_meta())
        except OSError:
            pass

        resp = jsonify(
            {
                "ok": True,
                "youtube_id": youtube_id,
                "state": new_state,
                "privacy_status": privacy_status,
            }
        )
        resp.headers["Cache-Control"] = "no-store"
        return resp

    return flask_app


class _LazyWSGIApp:
    """Defer default Flask app creation until first WSGI call (avoids import-time DB I/O)."""

    def __init__(self) -> None:
        self._instance: Flask | None = None

    def _get(self) -> Flask:
        if self._instance is None:
            self._instance = create_app()
        return self._instance

    def __call__(
        self, environ: dict[str, Any], start_response: Callable[..., Any]
    ) -> Any:
        return self._get()(environ, start_response)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._get(), name)


# Gunicorn entrypoint: `gunicorn vods_web.server:app`
app = _LazyWSGIApp()
