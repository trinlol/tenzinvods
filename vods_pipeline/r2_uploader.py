"""Lossless HLS packager and concurrent Cloudflare R2 uploader for unmuted VODs."""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


class R2UploadError(RuntimeError):
    """Raised when HLS packaging or Cloudflare R2 upload fails."""


class R2HlsUploader:
    """Segments raw.mp4 losslessly into HLS and uploads to Cloudflare R2."""

    def __init__(
        self,
        *,
        account_id: str = "",
        endpoint_url: str = "",
        access_key_id: str,
        secret_access_key: str,
        bucket: str,
        public_base_url: str,
        ffmpeg_bin: str = "ffmpeg",
        max_workers: int = 6,
    ) -> None:
        self.account_id = account_id
        self.endpoint_url = endpoint_url.rstrip("/") if endpoint_url else (f"https://{account_id}.r2.cloudflarestorage.com" if account_id else "")
        self.access_key_id = access_key_id
        self.secret_access_key = secret_access_key
        self.bucket = bucket
        self.public_base_url = public_base_url.rstrip("/")
        self.ffmpeg_bin = ffmpeg_bin
        self.max_workers = max(1, int(max_workers))
        self._s3_client: Any = None

    def _get_client(self) -> Any:
        if self._s3_client is None:
            import boto3
            from botocore.config import Config

            self._s3_client = boto3.client(
                "s3",
                endpoint_url=self.endpoint_url,
                aws_access_key_id=self.access_key_id,
                aws_secret_access_key=self.secret_access_key,
                region_name="auto",
                config=Config(retries={"max_attempts": 5, "mode": "standard"}),
            )
        return self._s3_client

    def package_hls(self, raw_mp4: Path, hls_dir: Path) -> tuple[Path, list[Path]]:
        """Segment raw.mp4 losslessly into 10s HLS .ts chunks + index.m3u8."""
        hls_dir = Path(hls_dir)
        if hls_dir.exists():
            shutil.rmtree(hls_dir, ignore_errors=True)
        hls_dir.mkdir(parents=True, exist_ok=True)

        playlist = hls_dir / "index.m3u8"
        seg_pattern = hls_dir / "seg_%05d.ts"
        ffmpeg_exe = shutil.which(self.ffmpeg_bin) or self.ffmpeg_bin

        cmd = [
            ffmpeg_exe,
            "-y",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-i",
            str(raw_mp4),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-c",
            "copy",
            "-hls_time",
            "10",
            "-hls_list_size",
            "0",
            "-hls_playlist_type",
            "vod",
            "-hls_segment_filename",
            str(seg_pattern),
            str(playlist),
        ]
        logger.info("Packaging lossless HLS segments for %s -> %s", raw_mp4, hls_dir)
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not playlist.is_file():
            raise R2UploadError(
                f"ffmpeg HLS packaging failed (exit {proc.returncode}): {(proc.stderr or '')[-400:]}"
            )

        segments = sorted(hls_dir.glob("seg_*.ts"))
        if not segments:
            raise R2UploadError(f"ffmpeg HLS packaging produced no .ts segments in {hls_dir}")
        return playlist, segments

    def publish_vod_hls(
        self,
        vod_id: str,
        raw_mp4: Path,
        staging_dir: Path,
        *,
        progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> str:
        """Package raw_mp4 to HLS, upload all chunks + playlist to R2, and return public URL."""
        hls_dir = Path(staging_dir) / "hls_out"
        try:
            playlist, segments = self.package_hls(Path(raw_mp4), hls_dir)
            total_bytes = sum(s.stat().st_size for s in segments) + playlist.stat().st_size
            prefix = f"vods/{vod_id}"
            client = self._get_client()

            lock = threading.Lock()
            uploaded_bytes = 0
            start_ts = time.monotonic()
            last_cb_ts = start_ts

            def _upload_one(local_file: Path, content_type: str, cache_control: str) -> int:
                key = f"{prefix}/{local_file.name}"
                client.upload_file(
                    str(local_file),
                    self.bucket,
                    key,
                    ExtraArgs={
                        "ContentType": content_type,
                        "CacheControl": cache_control,
                    },
                )
                return local_file.stat().st_size

            with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                futures = [
                    pool.submit(
                        _upload_one,
                        seg,
                        "video/mp2t",
                        "public, max-age=31536000, immutable",
                    )
                    for seg in segments
                ]
                for fut in as_completed(futures):
                    sz = fut.result()
                    with lock:
                        uploaded_bytes += sz
                        now = time.monotonic()
                        if progress_callback is not None and (now - last_cb_ts >= 1.0 or uploaded_bytes >= total_bytes):
                            last_cb_ts = now
                            elapsed = max(0.1, now - start_ts)
                            pct = min(99.0, (uploaded_bytes / total_bytes) * 100.0) if total_bytes > 0 else 0.0
                            try:
                                progress_callback({
                                    "percent": pct,
                                    "bytes_done": uploaded_bytes,
                                    "bytes_total": total_bytes,
                                    "speed_bps": uploaded_bytes / elapsed,
                                })
                            except Exception:
                                pass

            # Upload index.m3u8 LAST so the VOD only goes live once every segment exists
            _upload_one(playlist, "application/vnd.apple.mpegurl", "public, max-age=300")

            public_url = f"{self.public_base_url}/{prefix}/index.m3u8"
            logger.info("Published unmuted HLS to Cloudflare R2: %s (%d segments)", public_url, len(segments))
            return public_url
        finally:
            shutil.rmtree(hls_dir, ignore_errors=True)

    def delete_vod(self, vod_id: str) -> int:
        """Delete all HLS playlist and segment objects under vods/<vod_id>/ in S3/B2."""
        vod_id_clean = str(vod_id).strip()
        if not vod_id_clean:
            return 0
        prefix = f"vods/{vod_id_clean}/"
        client = self._get_client()
        paginator = client.get_paginator("list_objects_v2")
        deleted_count = 0
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            contents = page.get("Contents") or []
            if not contents:
                continue
            keys = [{"Key": obj["Key"]} for obj in contents if obj.get("Key")]
            for i in range(0, len(keys), 1000):
                batch = keys[i : i + 1000]
                client.delete_objects(
                    Bucket=self.bucket,
                    Delete={"Objects": batch, "Quiet": True},
                )
                deleted_count += len(batch)
        logger.info("Deleted %d B2/R2 objects under %s", deleted_count, prefix)
        return deleted_count
