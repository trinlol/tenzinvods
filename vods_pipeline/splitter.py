"""Lossless ffmpeg video splitter with ffprobe duration and disk-space guards."""

from __future__ import annotations

import csv
import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_MAX_PART_SECONDS = 10800
DEFAULT_GRACE_SECONDS = 10800
DEFAULT_DISK_SPACE_MULTIPLIER = 2.2


class SplitterError(RuntimeError):
    """Base error for video probing and splitting failures."""


class InsufficientDiskSpaceError(SplitterError):
    """Raised when staging storage lacks required headroom before splitting."""


@dataclass(frozen=True)
class PartSpec:
    """Metadata and local file location for a single split (or single-part) segment."""

    part_index: int
    part_count: int
    start_sec: float
    end_sec: float
    duration_sec: float
    local_path: Path


@dataclass(frozen=True)
class SplitResult:
    """Outcome of probing and preparing uploadable video part(s)."""

    source_duration_sec: float
    parts: list[PartSpec]
    was_segmented: bool


def probe_duration(video_path: Path, ffprobe_bin: str = "ffprobe") -> float:
    """Probe the media container duration in seconds via ffprobe."""
    video_path = Path(video_path)
    if not video_path.exists():
        raise SplitterError(f"Video file does not exist: {video_path}")

    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(video_path),
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SplitterError(f"Failed to execute ffprobe: {exc}") from exc

    if proc.returncode != 0:
        raise SplitterError(
            f"ffprobe failed (exit {proc.returncode}): {(proc.stderr or '').strip()}"
        )

    raw_val = (proc.stdout or "").strip()
    try:
        duration = float(raw_val)
    except ValueError as exc:
        raise SplitterError(f"Invalid ffprobe duration output: {raw_val!r}") from exc

    if duration <= 0:
        raise SplitterError(f"Non-positive media duration reported: {duration}")

    return duration


def check_disk_space(
    raw_path: Path,
    target_dir: Path,
    multiplier: float = DEFAULT_DISK_SPACE_MULTIPLIER,
) -> None:
    """Ensure target_dir has at least multiplier * raw_path.size free bytes."""
    raw_path = Path(raw_path)
    target_dir = Path(target_dir)
    if not raw_path.exists():
        raise SplitterError(f"Raw video does not exist: {raw_path}")

    raw_size = raw_path.stat().st_size
    required_bytes = int(raw_size * multiplier)
    usage = shutil.disk_usage(target_dir)
    if usage.free < required_bytes:
        raise InsufficientDiskSpaceError(
            f"Insufficient free disk space in {target_dir}: "
            f"need {required_bytes} bytes ({multiplier}x of {raw_size}), "
            f"only {usage.free} bytes free"
        )


def parse_parts_csv(csv_path: Path, output_dir: Path, *, start_offset_sec: float = 0.0) -> list[PartSpec]:
    """Parse ffmpeg's segment_list CSV (filename,start_sec,end_sec) and verify files."""
    csv_path = Path(csv_path)
    output_dir = Path(output_dir)
    if not csv_path.exists():
        raise SplitterError(f"Segment list CSV missing: {csv_path}")

    parsed_rows: list[tuple[Path, float, float]] = []
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        for row_num, row in enumerate(reader, start=1):
            if not row or all(not cell.strip() for cell in row):
                continue
            if len(row) < 3:
                raise SplitterError(
                    f"Malformed parts.csv row {row_num}: expected 3 columns, got {row!r}"
                )
            filename = row[0].strip()
            try:
                start_sec = float(row[1].strip()) + float(start_offset_sec)
                end_sec = float(row[2].strip()) + float(start_offset_sec)
            except ValueError as exc:
                raise SplitterError(
                    f"Invalid timestamps in parts.csv row {row_num}: {row!r}"
                ) from exc

            part_path = Path(filename)
            if not part_path.is_absolute():
                part_path = output_dir / part_path

            if not part_path.exists() or part_path.stat().st_size == 0:
                raise SplitterError(
                    f"Split segment missing or empty: {part_path}"
                )

            parsed_rows.append((part_path, start_sec, end_sec))

    if not parsed_rows:
        raise SplitterError(f"Segment list CSV contained no parts: {csv_path}")

    part_count = len(parsed_rows)
    specs: list[PartSpec] = []
    for idx, (part_path, start_sec, end_sec) in enumerate(parsed_rows, start=1):
        duration_sec = max(0.0, end_sec - start_sec)
        specs.append(
            PartSpec(
                part_index=idx,
                part_count=part_count,
                start_sec=start_sec,
                end_sec=end_sec,
                duration_sec=duration_sec,
                local_path=part_path,
            )
        )

    return specs


class VideoSplitter:
    """Lossless ffmpeg stream-copy splitter for Twitch VODs."""

    def __init__(
        self,
        ffmpeg_bin: str = "ffmpeg",
        ffprobe_bin: str = "ffprobe",
        max_part_seconds: int = DEFAULT_MAX_PART_SECONDS,
        grace_seconds: int | None = None,
        disk_space_multiplier: float = DEFAULT_DISK_SPACE_MULTIPLIER,
    ) -> None:
        self.ffmpeg_bin = ffmpeg_bin
        self.ffprobe_bin = ffprobe_bin
        self.max_part_seconds = max_part_seconds
        self.grace_seconds = (
            max_part_seconds if grace_seconds is None else grace_seconds
        )
        self.disk_space_multiplier = disk_space_multiplier

    def split_video(
        self,
        raw_path: Path,
        output_dir: Path,
        max_part_seconds: int | None = None,
        grace_seconds: int | None = None,
        *,
        trim_start_sec: float = 0.0,
    ) -> SplitResult:
        """Prepare a raw VOD into one or more lossless faststart MP4 parts.

        Does NOT delete raw_path; the caller should unlink raw_path only after
        persisting the verified SplitResult.
        """
        raw_path = Path(raw_path)
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        if not raw_path.exists() or raw_path.stat().st_size == 0:
            raise SplitterError(f"Raw video missing or empty: {raw_path}")

        max_seg = max_part_seconds if max_part_seconds is not None else self.max_part_seconds
        grace = grace_seconds if grace_seconds is not None else self.grace_seconds

        duration = probe_duration(raw_path, ffprobe_bin=self.ffprobe_bin)
        check_disk_space(raw_path, output_dir, multiplier=self.disk_space_multiplier)

        offset = max(0.0, float(trim_start_sec or 0.0))
        if offset >= duration - 30.0:
            offset = 0.0
        effective_duration = duration - offset
        seek_args = ["-ss", f"{offset:.3f}"] if offset > 0.0 else []
        if offset > 0.0:
            logger.info(
                "Cutting opening intro [0.0s -> %.1fs] once from start of YouTube output (remaining %.1fs)",
                offset,
                effective_duration,
            )

        if effective_duration <= grace:
            logger.info(
                "Duration %.1fs <= grace window %ds; remuxing single-part without segmenting",
                effective_duration,
                grace,
            )
            part_path = output_dir / "part_000.mp4"
            cmd = [
                self.ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "warning",
                *seek_args,
                "-i",
                str(raw_path),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0",
                "-c",
                "copy",
                "-avoid_negative_ts",
                "make_zero",
                "-movflags",
                "+faststart",
                str(part_path),
            ]
            self._run_ffmpeg(cmd)
            if not part_path.exists() or part_path.stat().st_size == 0:
                raise SplitterError(
                    f"Single-part output missing or empty: {part_path}"
                )

            part = PartSpec(
                part_index=1,
                part_count=1,
                start_sec=offset,
                end_sec=duration,
                duration_sec=effective_duration,
                local_path=part_path,
            )
            return SplitResult(
                source_duration_sec=duration,
                parts=[part],
                was_segmented=False,
            )

        logger.info(
            "Duration %.1fs > grace window %ds; splitting losslessly into <=%ds segments",
            effective_duration,
            grace,
            max_seg,
        )
        parts_csv = output_dir / "parts.csv"
        pattern = output_dir / "part_%03d.mp4"
        cmd = [
            self.ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "warning",
            *seek_args,
            "-i",
            str(raw_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-c",
            "copy",
            "-avoid_negative_ts",
            "make_zero",
            "-f",
            "segment",
            "-segment_time",
            str(max_seg),
            "-reset_timestamps",
            "1",
            "-segment_format_options",
            "movflags=+faststart",
            "-segment_list",
            str(parts_csv),
            "-segment_list_type",
            "csv",
            str(pattern),
        ]
        self._run_ffmpeg(cmd)
        parts = parse_parts_csv(parts_csv, output_dir, start_offset_sec=offset)
        return SplitResult(
            source_duration_sec=duration,
            parts=parts,
            was_segmented=True,
        )

    def _run_ffmpeg(self, cmd: list[str]) -> None:
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, check=False
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise SplitterError(f"Failed to execute ffmpeg: {exc}") from exc

        if proc.returncode != 0:
            raise SplitterError(
                f"ffmpeg failed (exit {proc.returncode}): {(proc.stderr or '').strip()}"
            )
