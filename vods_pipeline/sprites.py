"""Fast keyframe timeline thumbnail sprite-sheet generator for VOD hover scrubbing."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def generate_vod_sprites(
    video_source: Path | str,
    thumbs_dir: Path,
    vod_id: str,
    *,
    interval_sec: int = 20,
    thumb_w: int = 160,
    thumb_h: int = 90,
    cols: int = 10,
    rows: int = 10,
    ffmpeg_bin: str = "ffmpeg",
) -> dict[str, Any]:
    """Generate tiled JPEG sprite sheets + sprite_<vod_id>.json manifest in thumbs_dir."""
    clean_id = str(vod_id).strip()
    thumbs_dir = Path(thumbs_dir)
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = shutil.which(ffmpeg_bin) or ffmpeg_bin
    src_str = str(video_source)

    tmp_dir = thumbs_dir / f".tmp_sprites_{clean_id}"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    try:
        pattern = tmp_dir / f"sprite_{clean_id}_%03d.jpg"
        vf = f"fps=1/{int(interval_sec)},scale={int(thumb_w)}:{int(thumb_h)},format=yuvj420p,tile={int(cols)}x{int(rows)}"
        cmd = [
            ffmpeg_exe,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-skip_frame",
            "nokey",
        ]
        if src_str.startswith("http://") or src_str.startswith("https://"):
            cmd += ["-user_agent", "Mozilla/5.0 tenzinvods/1.0"]
        cmd += [
            "-i",
            src_str,
            "-an",
            "-vf",
            vf,
            "-q:v",
            "5",
            str(pattern),
        ]
        subprocess.run(cmd, check=True)

        generated = sorted(tmp_dir.glob(f"sprite_{clean_id}_*.jpg"))
        if not generated:
            raise RuntimeError(f"No sprite sheets produced for VOD {clean_id}")

        # Remove any old sheets for this VOD before moving new ones in
        for old in thumbs_dir.glob(f"sprite_{clean_id}_*.jpg"):
            try:
                old.unlink()
            except OSError:
                pass

        sheet_urls: list[str] = []
        for sheet in generated:
            dest = thumbs_dir / sheet.name
            os.replace(sheet, dest)
            sheet_urls.append(f"/thumbs/{dest.name}")

        manifest = {
            "ok": True,
            "vod_id": clean_id,
            "interval_sec": int(interval_sec),
            "thumb_w": int(thumb_w),
            "thumb_h": int(thumb_h),
            "cols": int(cols),
            "rows": int(rows),
            "sheets": sheet_urls,
        }
        manifest_path = thumbs_dir / f"sprite_{clean_id}.json"
        tmp_manifest = thumbs_dir / f".sprite_{clean_id}.json.tmp"
        tmp_manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_manifest, manifest_path)
        logger.info("Generated %d timeline sprite sheet(s) for VOD %s", len(sheet_urls), clean_id)
        return manifest
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
