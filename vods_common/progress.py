"""Atomic JSON progress tracker shared between vods-worker and vods-web."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

DEFAULT_PROGRESS_FILENAME = "progress.json"


def progress_file_path(data_dir: Path) -> Path:
    return Path(data_dir) / DEFAULT_PROGRESS_FILENAME


def write_progress(
    data_dir: Path,
    *,
    active: bool,
    stage: str = "idle",
    vod_id: Optional[str] = None,
    title: str = "",
    percent: Optional[float] = None,
    speed_bps: Optional[float] = None,
    bytes_done: Optional[int] = None,
    bytes_total: Optional[int] = None,
    detail: str = "",
) -> None:
    """Atomically write current pipeline progress to /data/progress.json."""
    target = progress_file_path(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "active": bool(active),
        "stage": stage,
        "vod_id": str(vod_id) if vod_id else None,
        "title": title,
        "percent": round(float(percent), 1) if percent is not None else None,
        "speed_bps": round(float(speed_bps), 1) if speed_bps is not None else None,
        "bytes_done": int(bytes_done) if bytes_done is not None else None,
        "bytes_total": int(bytes_total) if bytes_total is not None else None,
        "detail": detail,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "updated_ts": time.time(),
    }
    tmp = target.parent / f".{target.name}.tmp"
    try:
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass


def read_progress(data_dir: Path, max_age_sec: float = 90.0) -> dict[str, Any]:
    """Read current progress JSON, returning idle if missing or stale."""
    idle = {"active": False, "stage": "idle"}
    target = progress_file_path(data_dir)
    if not target.is_file():
        return idle
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return idle
        if not data.get("active"):
            return idle
        updated_ts = float(data.get("updated_ts") or 0.0)
        if updated_ts > 0 and (time.time() - updated_ts) > max_age_sec:
            return idle
        return data
    except (OSError, ValueError, TypeError):
        return idle
