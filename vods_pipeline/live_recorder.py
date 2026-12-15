"""Live Twitch stream recorder via streamlink for unmuted VOD capture."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

_TWITCH_GQL_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"


class LiveRecorderError(RuntimeError):
    """Raised when live recording or remuxing fails."""


@dataclass(frozen=True)
class LiveStreamInfo:
    stream_id: str
    channel: str
    title: str
    game: str
    started_at: str


def check_channel_live(channel: str) -> Optional[LiveStreamInfo]:
    """Check via Twitch public GQL whether a channel is currently live."""
    login = (channel or "").strip().lstrip("@").lower()
    if not login:
        return None

    body = json.dumps({
        "query": (
            "query($login: String!) { "
            "user(login: $login) { "
            "displayName stream { id title createdAt game { name } } "
            "} }"
        ),
        "variables": {"login": login},
    }).encode("utf-8")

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
    except Exception as exc:
        logger.debug("Live status probe failed for %s: %s", login, exc)
        return None

    user = ((payload or {}).get("data") or {}).get("user") or {}
    stream = user.get("stream")
    if not isinstance(stream, dict) or not stream.get("id"):
        return None

    game_obj = stream.get("game") or {}
    return LiveStreamInfo(
        stream_id=str(stream["id"]),
        channel=str(user.get("displayName") or channel),
        title=str(stream.get("title") or ""),
        game=str(game_obj.get("name") or ""),
        started_at=str(stream.get("createdAt") or ""),
    )


class LiveStreamRecorder:
    """Records a live Twitch stream directly via streamlink for unmuted audio."""

    def __init__(
        self,
        streamlink_bin: str = "streamlink",
        ffmpeg_bin: str = "ffmpeg",
    ) -> None:
        self.streamlink_bin = streamlink_bin
        self.ffmpeg_bin = ffmpeg_bin

    def record_to_mp4(
        self,
        channel: str,
        output_dir: Path,
        *,
        progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
        stop_check: Optional[Callable[[], bool]] = None,
    ) -> Path:
        """Record live Twitch broadcast until stream ends, then remux to raw.mp4."""
        login = channel.strip().lstrip("@").lower()
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        ts_path = output_dir / "live.ts"
        mp4_path = output_dir / "raw.mp4"

        if ts_path.exists():
            ts_path.unlink()

        cmd = [
            self.streamlink_bin,
            "--twitch-disable-ads",
            "--hls-live-restart",
            "--retry-streams",
            "10",
            "--retry-max",
            "5",
            "--force",
            "-o",
            str(ts_path),
            f"https://www.twitch.tv/{login}",
            "best",
        ]

        logger.info("Starting live unmuted recording for %s -> %s", login, ts_path)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )

        last_ts = time.monotonic()
        last_bytes = 0
        try:
            while proc.poll() is None:
                if stop_check is not None and stop_check():
                    logger.info("Stop requested during live recording; terminating streamlink")
                    proc.terminate()
                    break
                time.sleep(2.0)
                if progress_callback is not None and ts_path.exists():
                    now = time.monotonic()
                    cur_bytes = ts_path.stat().st_size
                    dt = max(0.1, now - last_ts)
                    speed = max(0.0, (cur_bytes - last_bytes) / dt)
                    last_ts = now
                    last_bytes = cur_bytes
                    try:
                        progress_callback({
                            "bytes_done": cur_bytes,
                            "speed_bps": speed,
                        })
                    except Exception:
                        pass
            _, stderr = proc.communicate(timeout=30)
        except Exception as exc:
            try:
                proc.kill()
            except Exception:
                pass
            raise LiveRecorderError(f"Live recording failed for {login}: {exc}") from exc

        if not ts_path.exists() or ts_path.stat().st_size < 1024 * 1024:
            raise LiveRecorderError(
                f"Live recording produced no usable video ({ts_path}): {(stderr or '')[-300:]}"
            )

        logger.info(
            "Live stream ended for %s (%d bytes captured); remuxing to %s",
            login,
            ts_path.stat().st_size,
            mp4_path,
        )
        ffmpeg_exe = shutil.which(self.ffmpeg_bin) or self.ffmpeg_bin
        remux_cmd = [
            ffmpeg_exe,
            "-y",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-i",
            str(ts_path),
            "-c",
            "copy",
            "-bsf:a",
            "aac_adtstoasc",
            "-movflags",
            "+faststart",
            str(mp4_path),
        ]
        res = subprocess.run(remux_cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0 or not mp4_path.exists() or mp4_path.stat().st_size == 0:
            raise LiveRecorderError(
                f"Failed to remux live recording to mp4 (exit {res.returncode}): {(res.stderr or '')[-400:]}"
            )

        try:
            ts_path.unlink()
        except OSError:
            pass

        return mp4_path
