"""SQLite WAL catalog store and atomic catalog.json exporter."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from .config import Settings

VALID_VOD_STATUSES: tuple[str, ...] = (
    "discovered",
    "downloading",
    "splitting",
    "uploading",
    "uploaded",
    "failed",
)

VALID_PART_STATES: tuple[str, ...] = (
    "pending",
    "uploading",
    "private_pending",
    "ready",
    "quota_deferred",
    "failed",
)

_SYNC_REQUEST_KEY = "sync_requested"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS vods (
    vod_id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    title TEXT NOT NULL,
    game TEXT NOT NULL DEFAULT '',
    uploaded_at TEXT NOT NULL DEFAULT '',
    duration_sec REAL NOT NULL DEFAULT 0,
    view_count INTEGER NOT NULL DEFAULT 0,
    twitch_url TEXT NOT NULL DEFAULT '',
    thumbnail_file TEXT NOT NULL DEFAULT '',
    hls_url TEXT NOT NULL DEFAULT '',
    is_hidden INTEGER NOT NULL DEFAULT 0,
    intro_end_sec REAL NOT NULL DEFAULT 0,
    chat_offset_sec REAL NOT NULL DEFAULT 0,
    chapters_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'discovered',
    error_message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vod_parts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vod_id TEXT NOT NULL REFERENCES vods(vod_id) ON DELETE CASCADE,
    part_index INTEGER NOT NULL,
    part_count INTEGER NOT NULL DEFAULT 1,
    start_sec REAL NOT NULL DEFAULT 0,
    end_sec REAL NOT NULL DEFAULT 0,
    duration_sec REAL NOT NULL DEFAULT 0,
    local_path TEXT NOT NULL DEFAULT '',
    youtube_id TEXT NOT NULL DEFAULT '',
    youtube_url TEXT NOT NULL DEFAULT '',
    privacy_status TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'pending',
    retry_after TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(vod_id, part_index)
);

CREATE INDEX IF NOT EXISTS idx_vod_parts_vod_id ON vod_parts(vod_id, part_index);
CREATE INDEX IF NOT EXISTS idx_vod_parts_state ON vod_parts(state);
CREATE INDEX IF NOT EXISTS idx_vod_parts_youtube_id ON vod_parts(youtube_id);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    vods_discovered INTEGER NOT NULL DEFAULT 0,
    parts_uploaded INTEGER NOT NULL DEFAULT 0,
    parts_promoted INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    summary TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS kv_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS clips (
    clip_id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    embed_url TEXT NOT NULL DEFAULT '',
    thumbnail_url TEXT NOT NULL DEFAULT '',
    curator_login TEXT NOT NULL DEFAULT '',
    curator_name TEXT NOT NULL DEFAULT '',
    game TEXT NOT NULL DEFAULT '',
    view_count INTEGER NOT NULL DEFAULT 0,
    duration_sec INTEGER NOT NULL DEFAULT 0,
    vod_id TEXT NOT NULL DEFAULT '',
    vod_offset_sec INTEGER,
    created_at TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_clips_created_at ON clips(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_clips_views ON clips(view_count DESC, created_at DESC);
"""


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format with Z suffix."""
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _validate_vod_status(status: str) -> str:
    if status not in VALID_VOD_STATUSES:
        raise ValueError(
            f"Invalid VOD status {status!r}; expected one of {VALID_VOD_STATUSES}"
        )
    return status


def _validate_part_state(state: str) -> str:
    if state not in VALID_PART_STATES:
        raise ValueError(
            f"Invalid part state {state!r}; expected one of {VALID_PART_STATES}"
        )
    return state


def _part_row_to_dict(row: sqlite3.Row, *, include_internal: bool) -> dict[str, Any]:
    data: dict[str, Any] = {
        "part_index": int(row["part_index"]),
        "part_count": int(row["part_count"]),
        "start_sec": float(row["start_sec"]),
        "end_sec": float(row["end_sec"]),
        "duration_sec": float(row["duration_sec"]),
        "youtube_id": row["youtube_id"],
        "youtube_url": row["youtube_url"],
        "privacy_status": row["privacy_status"],
        "state": row["state"],
        "retry_after": row["retry_after"],
        "updated_at": row["updated_at"],
    }
    if include_internal:
        data["id"] = int(row["id"])
        data["vod_id"] = row["vod_id"]
        data["local_path"] = row["local_path"]
    return data


def _parse_chapters_json(raw: Any) -> list[dict[str, Any]]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return []
    if not isinstance(parsed, list):
        return []
    out: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        try:
            s = max(0.0, float(item.get("start_sec") or 0.0))
            e = max(s, float(item.get("end_sec") or s))
        except (TypeError, ValueError):
            continue
        out.append({"start_sec": s, "end_sec": e, "title": title})
    return out


def _vod_row_to_dict(row: sqlite3.Row, parts: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "vod_id": row["vod_id"],
        "channel": row["channel"],
        "title": row["title"],
        "game": row["game"],
        "uploaded_at": row["uploaded_at"],
        "duration_sec": float(row["duration_sec"]),
        "view_count": int(row["view_count"]),
        "twitch_url": row["twitch_url"],
        "thumbnail_file": row["thumbnail_file"],
        "hls_url": row["hls_url"] if "hls_url" in row.keys() else "",
        "is_hidden": bool(row["is_hidden"]) if "is_hidden" in row.keys() else False,
        "intro_end_sec": float(row["intro_end_sec"] or 0.0)
        if "intro_end_sec" in row.keys()
        else 0.0,
        "chat_offset_sec": float(row["chat_offset_sec"] or 0.0)
        if "chat_offset_sec" in row.keys()
        else 0.0,
        "chapters": _parse_chapters_json(row["chapters_json"])
        if "chapters_json" in row.keys()
        else [],
        "status": row["status"],
        "error_message": row["error_message"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "parts": parts,
    }


class CatalogStore:
    """Thread- and multi-process-safe SQLite WAL catalog store."""

    def __init__(
        self,
        db_path: Path | str,
        catalog_path: Path | str | None = None,
        site_meta: Mapping[str, str] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.catalog_path = (
            Path(catalog_path)
            if catalog_path is not None
            else (self.db_path.parent / "catalog.json")
        )
        self.site_meta: dict[str, str] = (
            dict(site_meta)
            if site_meta is not None
            else {
                "domain": "vods.trin.wtf",
                "title": "TenzinNiznet VOD Archive",
                "channel": "TenzinNiznet",
            }
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @classmethod
    def from_settings(cls, settings: Settings) -> "CatalogStore":
        return cls(
            db_path=settings.db_path,
            catalog_path=settings.catalog_path,
            site_meta=settings.site_meta(),
        )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        """Initialize SQLite schema idempotently in WAL mode."""
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)
            cols = {
                row[1] for row in conn.execute("PRAGMA table_info(vods)").fetchall()
            }
            if "hls_url" not in cols:
                conn.execute(
                    "ALTER TABLE vods ADD COLUMN hls_url TEXT NOT NULL DEFAULT ''"
                )
            if "is_hidden" not in cols:
                conn.execute(
                    "ALTER TABLE vods ADD COLUMN is_hidden INTEGER NOT NULL DEFAULT 0"
                )
            if "intro_end_sec" not in cols:
                conn.execute(
                    "ALTER TABLE vods ADD COLUMN intro_end_sec REAL NOT NULL DEFAULT 0"
                )
            if "chapters_json" not in cols:
                conn.execute("ALTER TABLE vods ADD COLUMN chapters_json TEXT NOT NULL DEFAULT '[]'")
            if "chat_offset_sec" not in cols:
                conn.execute(
                    "ALTER TABLE vods ADD COLUMN chat_offset_sec REAL NOT NULL DEFAULT 0"
                )

    def get_journal_mode(self) -> str:
        with self._connect() as conn:
            row = conn.execute("PRAGMA journal_mode").fetchone()
            return str(row[0]).lower() if row else ""

    # ------------------------------------------------------------------
    # Health & stats
    # ------------------------------------------------------------------

    def ping(self) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT 1").fetchone()
            return bool(row and row[0] == 1)

    def count_vods(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM vods").fetchone()
            return int(row["c"]) if row else 0

    def get_status_counts(self) -> dict[str, dict[str, int]]:
        vod_counts = {status: 0 for status in VALID_VOD_STATUSES}
        part_counts = {state: 0 for state in VALID_PART_STATES}
        with self._connect() as conn:
            for row in conn.execute(
                "SELECT status, COUNT(*) AS c FROM vods GROUP BY status"
            ):
                vod_counts[row["status"]] = int(row["c"])
            for row in conn.execute(
                "SELECT state, COUNT(*) AS c FROM vod_parts GROUP BY state"
            ):
                part_counts[row["state"]] = int(row["c"])
        return {"vods": vod_counts, "parts": part_counts}

    # ------------------------------------------------------------------
    # VOD operations
    # ------------------------------------------------------------------

    def vod_exists(self, vod_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM vods WHERE vod_id = ?", (str(vod_id),)
            ).fetchone()
            return row is not None

    def upsert_vod(
        self,
        vod_id: str,
        *,
        channel: str,
        title: str,
        game: str = "",
        uploaded_at: str = "",
        duration_sec: float = 0.0,
        view_count: int = 0,
        twitch_url: str = "",
        thumbnail_file: str = "",
        status: str = "discovered",
        error_message: str = "",
        chapters: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        _validate_vod_status(status)
        now = utc_now_iso()
        vod_id_str = str(vod_id)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO vods (
                    vod_id, channel, title, game, uploaded_at, duration_sec,
                    view_count, twitch_url, thumbnail_file, status, error_message,
                    chapters_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(vod_id) DO UPDATE SET
                    channel = excluded.channel,
                    title = excluded.title,
                    game = excluded.game,
                    uploaded_at = CASE WHEN excluded.uploaded_at != '' THEN excluded.uploaded_at ELSE vods.uploaded_at END,
                    duration_sec = CASE WHEN excluded.duration_sec > 0 THEN excluded.duration_sec ELSE vods.duration_sec END,
                    view_count = excluded.view_count,
                    twitch_url = CASE WHEN excluded.twitch_url != '' THEN excluded.twitch_url ELSE vods.twitch_url END,
                    thumbnail_file = CASE WHEN excluded.thumbnail_file != '' THEN excluded.thumbnail_file ELSE vods.thumbnail_file END,
                    status = excluded.status,
                    error_message = excluded.error_message,
                    chapters_json = CASE WHEN excluded.chapters_json != '[]' THEN excluded.chapters_json ELSE vods.chapters_json END,
                    updated_at = excluded.updated_at
                """,
                (
                    vod_id_str,
                    channel,
                    title,
                    game or "",
                    uploaded_at or "",
                    float(duration_sec),
                    int(view_count),
                    twitch_url or "",
                    thumbnail_file or "",
                    status,
                    error_message or "",
                    json.dumps(_parse_chapters_json(list(chapters or [])), ensure_ascii=False),
                    now,
                    now,
                ),
            )
        vod = self.get_vod(vod_id_str, include_internal=True)
        assert vod is not None
        return vod

    def set_vod_chapters(self, vod_id: str, chapters: Sequence[Mapping[str, Any]]) -> None:
        """Persist normalized game/category chapters for a VOD."""
        now = utc_now_iso()
        serialized = json.dumps(_parse_chapters_json(list(chapters or [])), ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                "UPDATE vods SET chapters_json = ?, updated_at = ? WHERE vod_id = ?",
                (serialized, now, str(vod_id)),
            )

    def set_vod_chat_offset(self, vod_id: str, chat_offset_sec: float) -> None:
        """Persist the chat sync offset (seconds to add to video currentTime) for a VOD."""
        now = utc_now_iso()
        val = float(chat_offset_sec or 0.0)
        with self._connect() as conn:
            conn.execute(
                "UPDATE vods SET chat_offset_sec = ?, updated_at = ? WHERE vod_id = ?",
                (val, now, str(vod_id)),
            )

    def set_vod_intro_end(self, vod_id: str, intro_end_sec: float) -> None:
        """Persist the detected opening intro end timestamp (in seconds) for a VOD."""
        now = utc_now_iso()
        val = max(0.0, float(intro_end_sec or 0.0))
        with self._connect() as conn:
            conn.execute(
                "UPDATE vods SET intro_end_sec = ?, updated_at = ? WHERE vod_id = ?",
                (val, now, str(vod_id)),
            )

    def set_vod_hls_url(self, vod_id: str, hls_url: str) -> None:
        """Persist the public HLS master/playlist URL for an unmuted R2 VOD."""
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                "UPDATE vods SET hls_url = ?, updated_at = ? WHERE vod_id = ?",
                (hls_url.strip(), now, str(vod_id)),
            )

    def set_vod_status(
        self,
        vod_id: str,
        status: str,
        *,
        error_message: str = "",
        thumbnail_file: str | None = None,
    ) -> None:
        _validate_vod_status(status)
        now = utc_now_iso()
        with self._connect() as conn:
            if thumbnail_file is not None:
                conn.execute(
                    """
                    UPDATE vods
                    SET status = ?, error_message = ?, thumbnail_file = ?, updated_at = ?
                    WHERE vod_id = ?
                    """,
                    (status, error_message, thumbnail_file, now, str(vod_id)),
                )
            else:
                conn.execute(
                    """
                    UPDATE vods
                    SET status = ?, error_message = ?, updated_at = ?
                    WHERE vod_id = ?
                    """,
                    (status, error_message, now, str(vod_id)),
                )

    def delete_vod(self, vod_id: str) -> dict[str, Any] | None:
        """Delete a VOD and all of its parts, returning the deleted VOD dict (or None if missing)."""
        vod_id_str = str(vod_id)
        existing = self.get_vod(vod_id_str, include_internal=True)
        if existing is None:
            return None
        with self._connect() as conn:
            conn.execute("DELETE FROM vod_parts WHERE vod_id = ?", (vod_id_str,))
            conn.execute("DELETE FROM vods WHERE vod_id = ?", (vod_id_str,))
        return existing

    def get_vod(
        self, vod_id: str, *, include_internal: bool = False
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM vods WHERE vod_id = ?", (str(vod_id),)
            ).fetchone()
            if row is None:
                return None
            part_rows = conn.execute(
                "SELECT * FROM vod_parts WHERE vod_id = ? ORDER BY part_index ASC",
                (str(vod_id),),
            ).fetchall()
        parts = [
            _part_row_to_dict(pr, include_internal=include_internal) for pr in part_rows
        ]
        return _vod_row_to_dict(row, parts)

    def list_vods(
        self,
        *,
        status: str | None = None,
        include_internal: bool = False,
        include_hidden: bool = False,
    ) -> list[dict[str, Any]]:
        if status is not None:
            _validate_vod_status(status)
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if not include_hidden:
            clauses.append("COALESCE(is_hidden, 0) = 0")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            vod_rows = conn.execute(
                f"SELECT * FROM vods {where_sql} ORDER BY uploaded_at DESC, created_at DESC",
                tuple(params),
            ).fetchall()
            part_rows = conn.execute(
                "SELECT * FROM vod_parts ORDER BY vod_id ASC, part_index ASC"
            ).fetchall()

        parts_by_vod: dict[str, list[dict[str, Any]]] = {}
        for pr in part_rows:
            parts_by_vod.setdefault(pr["vod_id"], []).append(
                _part_row_to_dict(pr, include_internal=include_internal)
            )
        return [
            _vod_row_to_dict(vr, parts_by_vod.get(vr["vod_id"], [])) for vr in vod_rows
        ]

    def list_pending_vods(self) -> list[dict[str, Any]]:
        """Return VODs that still need downloading, splitting, or part uploads (oldest first)."""
        with self._connect() as conn:
            vod_rows = conn.execute(
                """
                SELECT DISTINCT v.*
                FROM vods v
                LEFT JOIN vod_parts p ON p.vod_id = v.vod_id
                WHERE v.status IN ('discovered', 'downloading', 'splitting', 'uploading')
                   OR p.state IN ('pending', 'uploading', 'quota_deferred')
                ORDER BY v.uploaded_at ASC, v.created_at ASC
                """
            ).fetchall()
            part_rows = conn.execute(
                "SELECT * FROM vod_parts ORDER BY vod_id ASC, part_index ASC"
            ).fetchall()

        parts_by_vod: dict[str, list[dict[str, Any]]] = {}
        for pr in part_rows:
            parts_by_vod.setdefault(pr["vod_id"], []).append(
                _part_row_to_dict(pr, include_internal=True)
            )
        return [
            _vod_row_to_dict(vr, parts_by_vod.get(vr["vod_id"], [])) for vr in vod_rows
        ]

    # ------------------------------------------------------------------
    # Part operations
    # ------------------------------------------------------------------

    def upsert_part(
        self,
        vod_id: str,
        part_index: int,
        *,
        part_count: int,
        start_sec: float,
        end_sec: float,
        duration_sec: float,
        local_path: str = "",
        youtube_id: str = "",
        youtube_url: str = "",
        privacy_status: str = "",
        state: str = "pending",
        retry_after: str = "",
    ) -> dict[str, Any]:
        _validate_part_state(state)
        now = utc_now_iso()
        vod_id_str = str(vod_id)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO vod_parts (
                    vod_id, part_index, part_count, start_sec, end_sec, duration_sec,
                    local_path, youtube_id, youtube_url, privacy_status, state,
                    retry_after, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(vod_id, part_index) DO UPDATE SET
                    part_count = excluded.part_count,
                    start_sec = excluded.start_sec,
                    end_sec = excluded.end_sec,
                    duration_sec = excluded.duration_sec,
                    local_path = excluded.local_path,
                    youtube_id = CASE WHEN excluded.youtube_id != '' THEN excluded.youtube_id ELSE vod_parts.youtube_id END,
                    youtube_url = CASE WHEN excluded.youtube_url != '' THEN excluded.youtube_url ELSE vod_parts.youtube_url END,
                    privacy_status = CASE WHEN excluded.privacy_status != '' THEN excluded.privacy_status ELSE vod_parts.privacy_status END,
                    state = excluded.state,
                    retry_after = excluded.retry_after,
                    updated_at = excluded.updated_at
                """,
                (
                    vod_id_str,
                    int(part_index),
                    int(part_count),
                    float(start_sec),
                    float(end_sec),
                    float(duration_sec),
                    local_path or "",
                    youtube_id or "",
                    youtube_url or "",
                    privacy_status or "",
                    state,
                    retry_after or "",
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM vod_parts WHERE vod_id = ? AND part_index = ?",
                (vod_id_str, int(part_index)),
            ).fetchone()
        assert row is not None
        return _part_row_to_dict(row, include_internal=True)

    def replace_vod_parts(
        self,
        vod_id: str,
        parts: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """Atomically replace all parts for a VOD (used after splitting completes)."""
        now = utc_now_iso()
        vod_id_str = str(vod_id)
        with self._connect() as conn:
            conn.execute("DELETE FROM vod_parts WHERE vod_id = ?", (vod_id_str,))
            for item in parts:
                state = _validate_part_state(str(item.get("state", "pending")))
                conn.execute(
                    """
                    INSERT INTO vod_parts (
                        vod_id, part_index, part_count, start_sec, end_sec, duration_sec,
                        local_path, youtube_id, youtube_url, privacy_status, state,
                        retry_after, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        vod_id_str,
                        int(item["part_index"]),
                        int(item.get("part_count", len(parts))),
                        float(item.get("start_sec", 0.0)),
                        float(item.get("end_sec", 0.0)),
                        float(item.get("duration_sec", 0.0)),
                        str(item.get("local_path", "")),
                        str(item.get("youtube_id", "")),
                        str(item.get("youtube_url", "")),
                        str(item.get("privacy_status", "")),
                        state,
                        str(item.get("retry_after", "")),
                        now,
                    ),
                )
        return self.get_parts(vod_id_str, include_internal=True)

    def get_parts(
        self, vod_id: str, *, include_internal: bool = True
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM vod_parts WHERE vod_id = ? ORDER BY part_index ASC",
                (str(vod_id),),
            ).fetchall()
        return [_part_row_to_dict(r, include_internal=include_internal) for r in rows]

    def update_part_upload(
        self,
        vod_id: str,
        part_index: int,
        *,
        youtube_id: str,
        youtube_url: str,
        privacy_status: str,
        state: str,
        clear_local_path: bool = True,
    ) -> None:
        _validate_part_state(state)
        now = utc_now_iso()
        with self._connect() as conn:
            if clear_local_path:
                conn.execute(
                    """
                    UPDATE vod_parts
                    SET youtube_id = ?, youtube_url = ?, privacy_status = ?, state = ?,
                        local_path = '', retry_after = '', updated_at = ?
                    WHERE vod_id = ? AND part_index = ?
                    """,
                    (
                        youtube_id,
                        youtube_url,
                        privacy_status,
                        state,
                        now,
                        str(vod_id),
                        int(part_index),
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE vod_parts
                    SET youtube_id = ?, youtube_url = ?, privacy_status = ?, state = ?,
                        retry_after = '', updated_at = ?
                    WHERE vod_id = ? AND part_index = ?
                    """,
                    (
                        youtube_id,
                        youtube_url,
                        privacy_status,
                        state,
                        now,
                        str(vod_id),
                        int(part_index),
                    ),
                )

    def update_part_state(
        self,
        vod_id: str,
        part_index: int,
        state: str,
        *,
        retry_after: str = "",
        privacy_status: str | None = None,
        local_path: str | None = None,
    ) -> None:
        _validate_part_state(state)
        now = utc_now_iso()
        sets = ["state = ?", "retry_after = ?", "updated_at = ?"]
        params: list[Any] = [state, retry_after, now]
        if privacy_status is not None:
            sets.append("privacy_status = ?")
            params.append(privacy_status)
        if local_path is not None:
            sets.append("local_path = ?")
            params.append(local_path)
        params.extend([str(vod_id), int(part_index)])
        with self._connect() as conn:
            conn.execute(
                f"UPDATE vod_parts SET {', '.join(sets)} WHERE vod_id = ? AND part_index = ?",
                params,
            )

    def list_private_pending_parts(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM vod_parts
                WHERE state = 'private_pending' AND youtube_id != ''
                ORDER BY vod_id ASC, part_index ASC
                """
            ).fetchall()
        return [_part_row_to_dict(r, include_internal=True) for r in rows]

    def update_part_privacy_by_youtube_id(
        self,
        youtube_id: str,
        *,
        state: str,
        privacy_status: str | None = None,
    ) -> bool:
        _validate_part_state(state)
        now = utc_now_iso()
        with self._connect() as conn:
            if privacy_status is not None:
                cur = conn.execute(
                    """
                    UPDATE vod_parts
                    SET state = ?, privacy_status = ?, updated_at = ?
                    WHERE youtube_id = ?
                    """,
                    (state, privacy_status, now, youtube_id),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE vod_parts
                    SET state = ?, updated_at = ?
                    WHERE youtube_id = ?
                    """,
                    (state, now, youtube_id),
                )
            return cur.rowcount > 0

    def update_vod_metadata(
        self,
        vod_id: str,
        *,
        title: str | None = None,
        game: str | None = None,
        uploaded_at: str | None = None,
        twitch_url: str | None = None,
        thumbnail_file: str | None = None,
        hls_url: str | None = None,
        is_hidden: bool | None = None,
    ) -> dict[str, Any] | None:
        """Update editable metadata fields on an existing VOD."""
        vod_id_str = str(vod_id)
        existing = self.get_vod(vod_id_str, include_internal=True)
        if existing is None:
            return None
        updates: list[str] = []
        params: list[Any] = []
        if title is not None:
            updates.append("title = ?")
            params.append(str(title).strip())
        if game is not None:
            updates.append("game = ?")
            params.append(str(game).strip())
        if uploaded_at is not None:
            updates.append("uploaded_at = ?")
            params.append(str(uploaded_at).strip())
        if twitch_url is not None:
            updates.append("twitch_url = ?")
            params.append(str(twitch_url).strip())
        if thumbnail_file is not None:
            updates.append("thumbnail_file = ?")
            params.append(str(thumbnail_file).strip())
        if hls_url is not None:
            updates.append("hls_url = ?")
            params.append(str(hls_url).strip())
        if is_hidden is not None:
            updates.append("is_hidden = ?")
            params.append(1 if is_hidden else 0)
        if updates:
            updates.append("updated_at = ?")
            params.append(utc_now_iso())
            params.append(vod_id_str)
            with self._connect() as conn:
                conn.execute(
                    f"UPDATE vods SET {', '.join(updates)} WHERE vod_id = ?",
                    tuple(params),
                )
        return self.get_vod(vod_id_str, include_internal=False)

    def set_vod_hidden(self, vod_id: str, is_hidden: bool) -> dict[str, Any] | None:
        return self.update_vod_metadata(vod_id, is_hidden=is_hidden)

    # ------------------------------------------------------------------
    # Pipeline interrupt & ignored live stream flags (admin -> worker)
    # ------------------------------------------------------------------

    def request_pipeline_interrupt(
        self, vod_id: str, mode: str = "discard"
    ) -> dict[str, str]:
        if mode not in ("discard", "finish"):
            raise ValueError(f"Invalid interrupt mode: {mode!r}")
        now = utc_now_iso()
        payload = {
            "vod_id": str(vod_id or "").strip(),
            "mode": mode,
            "requested_at": now,
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kv_state (key, value, updated_at)
                VALUES ('pipeline_interrupt', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (json.dumps(payload), now),
            )
        if vod_id:
            self.ignore_live_stream(str(vod_id))
        return payload

    def get_pipeline_interrupt(
        self, vod_id: str | None = None
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM kv_state WHERE key = 'pipeline_interrupt'"
            ).fetchone()
        if not row or not row["value"]:
            return None
        try:
            data = json.loads(row["value"])
        except Exception:
            return None
        target = str(data.get("vod_id") or "")
        if vod_id is not None and target and target != str(vod_id):
            return None
        return data

    def clear_pipeline_interrupt(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM kv_state WHERE key = 'pipeline_interrupt'")

    def ignore_live_stream(self, stream_id: str) -> None:
        clean = str(stream_id or "").strip()
        if not clean:
            return
        now = utc_now_iso()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM kv_state WHERE key = 'ignored_live_streams'"
            ).fetchone()
            items: list[str] = []
            if row and row["value"]:
                try:
                    items = [str(x) for x in json.loads(row["value"]) if x]
                except Exception:
                    items = []
            if clean not in items:
                items.append(clean)
            items = items[-50:]
            conn.execute(
                """
                INSERT INTO kv_state (key, value, updated_at)
                VALUES ('ignored_live_streams', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (json.dumps(items), now),
            )

    def is_live_stream_ignored(self, stream_id: str) -> bool:
        clean = str(stream_id or "").strip()
        if not clean:
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM kv_state WHERE key = 'ignored_live_streams'"
            ).fetchone()
        if not row or not row["value"]:
            return False
        try:
            items = json.loads(row["value"])
            return clean in {str(x) for x in items}
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Sync-request flag (admin -> worker)
    # ------------------------------------------------------------------

    def request_sync(self) -> str:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kv_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (_SYNC_REQUEST_KEY, now, now),
            )
        return now

    def is_sync_requested(self) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM kv_state WHERE key = ?",
                (_SYNC_REQUEST_KEY,),
            ).fetchone()
        return bool(row and row["value"])

    def clear_sync_request(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM kv_state WHERE key = ?", (_SYNC_REQUEST_KEY,))

    # ------------------------------------------------------------------
    # Generic kv_state helpers (monthly YouTube playlists)
    # ------------------------------------------------------------------

    def set_kv_state(self, key: str, value: str) -> None:
        clean_key = str(key or "").strip()
        if not clean_key:
            return
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kv_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (clean_key, str(value or ""), now),
            )

    def get_kv_state(self, key: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM kv_state WHERE key = ?", (str(key or ""),)
            ).fetchone()
        return str(row["value"]) if row and row["value"] is not None else None

    def get_kv_int(self, key: str, default: int = 0) -> int:
        raw = self.get_kv_state(key)
        if raw is None:
            return int(default)
        try:
            return int(raw)
        except (TypeError, ValueError):
            return int(default)

    def increment_kv_counter(self, key: str, delta: int = 1) -> int:
        """Atomically increment an integer counter stored in kv_state."""
        clean_key = str(key or "").strip()
        if not clean_key:
            return 0
        inc = int(delta)
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kv_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = CAST(COALESCE(CAST(value AS INTEGER), 0) + ? AS TEXT),
                    updated_at = excluded.updated_at
                """,
                (clean_key, str(inc), now, inc),
            )
            row = conn.execute(
                "SELECT value FROM kv_state WHERE key = ?", (clean_key,)
            ).fetchone()
        try:
            return int(row["value"]) if row and row["value"] is not None else inc
        except (TypeError, ValueError):
            return inc

    def list_kv_state_by_prefix(self, prefix: str) -> dict[str, str]:
        clean_prefix = str(prefix or "")
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT key, value FROM kv_state WHERE key LIKE ? ORDER BY key DESC",
                (clean_prefix + "%",),
            ).fetchall()
        return {str(r["key"]): str(r["value"] or "") for r in rows}

    # ------------------------------------------------------------------
    # Channel clips log (permanent archive of discovered Twitch clips)
    # ------------------------------------------------------------------

    def upsert_clips(self, clips: list[dict[str, Any]]) -> int:
        """Insert newly discovered clips and update view counts/metadata on existing ones."""
        if not clips:
            return 0
        now = utc_now_iso()
        inserted = 0
        with self._connect() as conn:
            for c in clips:
                if not isinstance(c, dict):
                    continue
                clip_id = str(c.get("clip_id") or c.get("id") or "").strip()
                slug = str(c.get("slug") or "").strip()
                url = str(c.get("url") or "").strip()
                if not slug or not url:
                    continue
                if not clip_id:
                    clip_id = slug
                title = str(c.get("title") or slug).strip()
                embed_url = str(c.get("embed_url") or c.get("embedURL") or "").strip()
                thumb = str(c.get("thumbnail_url") or c.get("thumbnailURL") or "").strip()
                curator_login = str(c.get("curator_login") or "").strip().lower()
                curator_name = str(c.get("curator_name") or curator_login).strip()
                game = str(c.get("game") or "").strip()
                try:
                    view_count = max(0, int(c.get("view_count") or 0))
                except (TypeError, ValueError):
                    view_count = 0
                try:
                    duration_sec = max(0, int(round(float(c.get("duration_sec") or 0))))
                except (TypeError, ValueError):
                    duration_sec = 0
                vod_id = str(c.get("vod_id") or "").strip()
                raw_offset = c.get("vod_offset_sec")
                try:
                    vod_offset_sec = int(raw_offset) if raw_offset is not None else None
                except (TypeError, ValueError):
                    vod_offset_sec = None
                created_at = str(c.get("created_at") or now).strip()

                existing = conn.execute(
                    "SELECT clip_id FROM clips WHERE clip_id = ? OR slug = ?",
                    (clip_id, slug),
                ).fetchone()
                if existing is None:
                    inserted += 1
                    conn.execute(
                        """
                        INSERT INTO clips (
                            clip_id, slug, title, url, embed_url, thumbnail_url,
                            curator_login, curator_name, game, view_count, duration_sec,
                            vod_id, vod_offset_sec, created_at, first_seen_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            clip_id,
                            slug,
                            title,
                            url,
                            embed_url,
                            thumb,
                            curator_login,
                            curator_name,
                            game,
                            view_count,
                            duration_sec,
                            vod_id,
                            vod_offset_sec,
                            created_at,
                            now,
                            now,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE clips
                        SET title = ?,
                            thumbnail_url = CASE WHEN ? != '' THEN ? ELSE thumbnail_url END,
                            game = CASE WHEN ? != '' THEN ? ELSE game END,
                            view_count = MAX(view_count, ?),
                            duration_sec = CASE WHEN ? > 0 THEN ? ELSE duration_sec END,
                            vod_id = CASE WHEN ? != '' THEN ? ELSE vod_id END,
                            vod_offset_sec = COALESCE(?, vod_offset_sec),
                            updated_at = ?
                        WHERE clip_id = ?
                        """,
                        (
                            title,
                            thumb,
                            thumb,
                            game,
                            game,
                            view_count,
                            duration_sec,
                            duration_sec,
                            vod_id,
                            vod_id,
                            vod_offset_sec,
                            now,
                            str(existing["clip_id"]),
                        ),
                    )
        return inserted

    def list_clips(
        self,
        *,
        limit: int = 100,
        sort: str = "newest",
        query: str = "",
    ) -> tuple[list[dict[str, Any]], int]:
        """Return (matching_clips, total_saved_clips) ordered by newest or views."""
        clamped = max(1, min(500, int(limit)))
        order_sql = (
            "view_count DESC, created_at DESC"
            if sort == "views"
            else "created_at DESC, view_count DESC"
        )
        clean_q = (query or "").strip()
        with self._connect() as conn:
            total_row = conn.execute("SELECT COUNT(*) AS cnt FROM clips").fetchone()
            total_count = int(total_row["cnt"]) if total_row else 0
            if clean_q:
                like = f"%{clean_q.lower()}%"
                rows = conn.execute(
                    f"""
                    SELECT * FROM clips
                    WHERE LOWER(title) LIKE ?
                       OR LOWER(curator_name) LIKE ?
                       OR LOWER(curator_login) LIKE ?
                       OR LOWER(game) LIKE ?
                    ORDER BY {order_sql}
                    LIMIT ?
                    """,
                    (like, like, like, like, clamped),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT * FROM clips ORDER BY {order_sql} LIMIT ?",
                    (clamped,),
                ).fetchall()

        items = [
            {
                "clip_id": str(r["clip_id"]),
                "slug": str(r["slug"]),
                "title": str(r["title"]),
                "url": str(r["url"]),
                "embed_url": str(r["embed_url"] or ""),
                "thumbnail_url": str(r["thumbnail_url"] or ""),
                "curator_login": str(r["curator_login"] or ""),
                "curator_name": str(r["curator_name"] or ""),
                "game": str(r["game"] or ""),
                "view_count": int(r["view_count"] or 0),
                "duration_sec": int(r["duration_sec"] or 0),
                "vod_id": str(r["vod_id"] or ""),
                "vod_offset_sec": (
                    int(r["vod_offset_sec"])
                    if r["vod_offset_sec"] is not None
                    else None
                ),
                "created_at": str(r["created_at"]),
                "first_seen_at": str(r["first_seen_at"]),
            }
            for r in rows
        ]
        return items, total_count

    def get_clip_by_slug(self, slug: str) -> dict[str, Any] | None:
        clean_slug = str(slug or "").strip()
        if not clean_slug:
            return None
        with self._connect() as conn:
            r = conn.execute(
                "SELECT * FROM clips WHERE slug = ?", (clean_slug,)
            ).fetchone()
        if not r:
            return None
        return {
            "clip_id": str(r["clip_id"]),
            "slug": str(r["slug"]),
            "title": str(r["title"]),
            "url": str(r["url"]),
            "embed_url": str(r["embed_url"] or ""),
            "thumbnail_url": str(r["thumbnail_url"] or ""),
            "curator_login": str(r["curator_login"] or ""),
            "curator_name": str(r["curator_name"] or ""),
            "game": str(r["game"] or ""),
            "view_count": int(r["view_count"] or 0),
            "duration_sec": int(r["duration_sec"] or 0),
            "vod_id": str(r["vod_id"] or ""),
            "vod_offset_sec": (
                int(r["vod_offset_sec"])
                if r["vod_offset_sec"] is not None
                else None
            ),
            "created_at": str(r["created_at"]),
            "first_seen_at": str(r["first_seen_at"]),
        }

    # ------------------------------------------------------------------
    # Pipeline run logging
    # ------------------------------------------------------------------

    def start_pipeline_run(self) -> int:
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO pipeline_runs (started_at, status) VALUES (?, 'running')",
                (now,),
            )
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

    def finish_pipeline_run(
        self,
        run_id: int,
        *,
        status: str = "ok",
        vods_discovered: int = 0,
        parts_uploaded: int = 0,
        parts_promoted: int = 0,
        summary: str = "",
    ) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE pipeline_runs
                SET finished_at = ?, status = ?, vods_discovered = ?,
                    parts_uploaded = ?, parts_promoted = ?, summary = ?
                WHERE id = ?
                """,
                (
                    now,
                    status,
                    int(vods_discovered),
                    int(parts_uploaded),
                    int(parts_promoted),
                    summary,
                    int(run_id),
                ),
            )

    def list_pipeline_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM pipeline_runs ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "started_at": r["started_at"],
                "finished_at": r["finished_at"],
                "vods_discovered": int(r["vods_discovered"]),
                "parts_uploaded": int(r["parts_uploaded"]),
                "parts_promoted": int(r["parts_promoted"]),
                "status": r["status"],
                "summary": r["summary"],
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Catalog JSON export
    # ------------------------------------------------------------------

    def get_catalog(
        self,
        site_meta: Mapping[str, str] | None = None,
        *,
        include_hidden: bool = False,
    ) -> dict[str, Any]:
        meta = dict(site_meta) if site_meta is not None else dict(self.site_meta)
        return {
            "site": meta,
            "generated_at": utc_now_iso(),
            "vods": self.list_vods(
                include_internal=False, include_hidden=include_hidden
            ),
        }

    def export_catalog(
        self,
        catalog_path: Path | str | None = None,
        site_meta: Mapping[str, str] | None = None,
    ) -> Path:
        """Atomically write catalog.json via temp-file + os.replace."""
        target = Path(catalog_path) if catalog_path is not None else self.catalog_path
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = self.get_catalog(site_meta=site_meta)
        serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

        fd, tmp_name = tempfile.mkstemp(
            prefix=".catalog-",
            suffix=".tmp",
            dir=str(target.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(serialized)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return target
