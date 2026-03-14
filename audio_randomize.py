#!/usr/bin/env python3
from __future__ import annotations

import math
import random
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


ANALYSIS_WINDOW_MS = 10
BALANCE_BUCKETS = (
    ("<= -30 dBFS", None, -30.0),
    ("-30 to -24 dBFS", -30.0, -24.0),
    ("-24 to -18 dBFS", -24.0, -18.0),
    ("-18 to -12 dBFS", -18.0, -12.0),
    (">  -12 dBFS", -12.0, None),
)


class AudioRandomizeError(RuntimeError):
    pass


@dataclass(frozen=True)
class Segment:
    index: int
    start_ms: int
    duration_ms: int


@dataclass(frozen=True)
class SegmentAnalysis:
    segment: Segment
    longest_silence_ms: int
    rms_dbfs: float
    keep: bool


@dataclass(frozen=True)
class DashboardStats:
    input_path: str
    mode: str
    total_segments: int
    total_duration_ms: int
    kept_segments: int
    kept_duration_ms: int
    balance_rows: tuple[tuple[str, int, str], ...]


def ensure_ffmpeg_tools() -> None:
    missing = [tool for tool in ("ffmpeg", "ffprobe") if shutil.which(tool) is None]
    if missing:
        joined = ", ".join(missing)
        raise AudioRandomizeError(
            f"Missing required tools: {joined}. Install project tools with `mise install`."
        )


def ensure_input_file(path: str) -> Path:
    input_path = Path(path)
    if not input_path.is_file():
        raise AudioRandomizeError(f"Input file not found: {path}")
    return input_path


def get_duration_ms(path: str) -> int:
    ensure_ffmpeg_tools()
    input_path = ensure_input_file(path)
    command = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(input_path),
    ]
    result = run_command(command)
    text = result.stdout.strip()
    if not text:
        raise AudioRandomizeError(f"Could not read duration for {path}")
    try:
        seconds = float(text)
    except ValueError as exc:
        raise AudioRandomizeError(f"Unexpected duration from ffprobe: {text}") from exc
    duration_ms = int(round(seconds * 1000))
    if duration_ms <= 0:
        raise AudioRandomizeError(f"Input audio has no usable duration: {path}")
    return duration_ms


def validate_common_args(seed: int | None, silence_threshold_db: float, max_silence_ms: int) -> None:
    if seed is not None and not isinstance(seed, int):
        raise AudioRandomizeError("seed must be an integer when provided")
    if max_silence_ms < 0:
        raise AudioRandomizeError("--max-silence-ms must be >= 0")
    if not math.isfinite(silence_threshold_db):
        raise AudioRandomizeError("--silence-threshold-db must be finite")


def build_segments(
    *,
    total_duration_ms: int,
    mode: str,
    chunk_ms: int | None = None,
    min_ms: int | None = None,
    max_ms: int | None = None,
    rng: random.Random,
) -> list[Segment]:
    if total_duration_ms <= 0:
        raise AudioRandomizeError("total_duration_ms must be > 0")
    if mode == "fixed":
        if chunk_ms is None or chunk_ms <= 0:
            raise AudioRandomizeError("--chunk-ms must be > 0 for fixed mode")
        return build_fixed_segments(total_duration_ms, chunk_ms)
    if mode == "random":
        if min_ms is None or min_ms <= 0:
            raise AudioRandomizeError("--min-ms must be > 0 for random mode")
        if max_ms is None or max_ms < min_ms:
            raise AudioRandomizeError("--max-ms must be >= --min-ms for random mode")
        return build_random_segments(total_duration_ms, min_ms, max_ms, rng)
    raise AudioRandomizeError(f"Unsupported mode: {mode}")


def build_fixed_segments(total_duration_ms: int, chunk_ms: int) -> list[Segment]:
    segments: list[Segment] = []
    start_ms = 0
    index = 0
    while start_ms < total_duration_ms:
        duration_ms = min(chunk_ms, total_duration_ms - start_ms)
        segments.append(Segment(index=index, start_ms=start_ms, duration_ms=duration_ms))
        start_ms += duration_ms
        index += 1
    return segments


def build_random_segments(
    total_duration_ms: int,
    min_ms: int,
    max_ms: int,
    rng: random.Random,
) -> list[Segment]:
    segments: list[Segment] = []
    start_ms = 0
    index = 0
    while start_ms < total_duration_ms:
        remaining_ms = total_duration_ms - start_ms
        if remaining_ms <= max_ms:
            duration_ms = remaining_ms
        else:
            duration_ms = rng.randint(min_ms, max_ms)
        segments.append(Segment(index=index, start_ms=start_ms, duration_ms=duration_ms))
        start_ms += duration_ms
        index += 1
    return segments


def analyze_segments(
    input_path: str,
    segments: Sequence[Segment],
    silence_threshold_db: float,
    max_silence_ms: int,
) -> list[SegmentAnalysis]:
    analyses: list[SegmentAnalysis] = []
    for segment in segments:
        longest_silence_ms, rms_dbfs = analyze_segment(
            input_path=input_path,
            start_ms=segment.start_ms,
            duration_ms=segment.duration_ms,
            silence_threshold_db=silence_threshold_db,
        )
        analyses.append(
            SegmentAnalysis(
                segment=segment,
                longest_silence_ms=longest_silence_ms,
                rms_dbfs=rms_dbfs,
                keep=longest_silence_ms <= max_silence_ms,
            )
        )
    return analyses


def analyze_segment(
    *,
    input_path: str,
    start_ms: int,
    duration_ms: int,
    silence_threshold_db: float,
) -> tuple[int, float]:
    ensure_ffmpeg_tools()
    if duration_ms <= 0:
        raise AudioRandomizeError("segment duration must be > 0")
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-ss",
        format_seconds(start_ms),
        "-t",
        format_seconds(duration_ms),
        "-i",
        input_path,
        "-af",
        (
            f"aresample=1000,asetnsamples=n={ANALYSIS_WINDOW_MS},"
            f"astats=metadata=1:reset=1:length={ANALYSIS_WINDOW_MS / 1000:.3f},"
            "ametadata=print:file=-"
        ),
        "-f",
        "null",
        "-",
    ]
    result = run_command(command)
    return parse_astats_output(result.stdout, silence_threshold_db)


def parse_astats_output(output: str, silence_threshold_db: float) -> tuple[int, float]:
    values: list[float] = []
    for line in output.splitlines():
        if "lavfi.astats.Overall.RMS_level=" not in line:
            continue
        _, value_text = line.rsplit("=", 1)
        value_text = value_text.strip()
        if value_text in {"-inf", "inf", "nan"}:
            value = -120.0
        else:
            try:
                value = float(value_text)
            except ValueError:
                continue
        values.append(value)
    if not values:
        raise AudioRandomizeError("Could not extract RMS windows from ffmpeg output")

    longest_run = 0
    current_run = 0
    for value in values:
        if value <= silence_threshold_db:
            current_run += ANALYSIS_WINDOW_MS
            longest_run = max(longest_run, current_run)
        else:
            current_run = 0

    finite_values = [value for value in values if math.isfinite(value)]
    if not finite_values:
        rms_dbfs = -120.0
    else:
        rms_dbfs = sum(finite_values) / len(finite_values)
    return longest_run, rms_dbfs


def shuffle_kept_segments(
    analyses: Sequence[SegmentAnalysis],
    rng: random.Random,
) -> list[SegmentAnalysis]:
    kept = [analysis for analysis in analyses if analysis.keep]
    if not kept:
        raise AudioRandomizeError("No segments remain after applying the silence filter")
    rng.shuffle(kept)
    return kept


def render_dashboard(stats: DashboardStats) -> str:
    kept_segment_ratio = percent(stats.kept_segments, stats.total_segments)
    kept_duration_ratio = percent(stats.kept_duration_ms, stats.total_duration_ms)
    lines = [
        "Audio Shuffle Analysis",
        "======================",
        "",
        "Input",
        "-----",
        stats.input_path,
        (
            f"{stats.mode} / {stats.total_segments} segments / "
            f"{format_duration(stats.total_duration_ms)}"
        ),
        "",
        "Keep",
        "----",
        f"{stats.kept_segments} segments kept   ({kept_segment_ratio})",
        f"{format_duration(stats.kept_duration_ms)} kept         ({kept_duration_ratio})",
        "",
        "Balance (kept segments, RMS dBFS)",
        "---------------------------------",
    ]
    for label, count, ratio in stats.balance_rows:
        lines.append(f"{label:<18} {count:>3}  ({ratio})")
    return "\n".join(lines)


def build_dashboard_stats(
    input_path: str,
    mode: str,
    analyses: Sequence[SegmentAnalysis],
) -> DashboardStats:
    total_segments = len(analyses)
    total_duration_ms = sum(item.segment.duration_ms for item in analyses)
    kept = [item for item in analyses if item.keep]
    kept_segments = len(kept)
    kept_duration_ms = sum(item.segment.duration_ms for item in kept)
    balance_rows = tuple(summarize_balance(kept))
    return DashboardStats(
        input_path=input_path,
        mode=mode,
        total_segments=total_segments,
        total_duration_ms=total_duration_ms,
        kept_segments=kept_segments,
        kept_duration_ms=kept_duration_ms,
        balance_rows=balance_rows,
    )


def summarize_balance(analyses: Sequence[SegmentAnalysis]) -> list[tuple[str, int, str]]:
    total = len(analyses)
    counts = [0] * len(BALANCE_BUCKETS)
    for analysis in analyses:
        bucket_index = bucket_for_rms(analysis.rms_dbfs)
        counts[bucket_index] += 1
    rows: list[tuple[str, int, str]] = []
    for (label, _, _), count in zip(BALANCE_BUCKETS, counts, strict=True):
        rows.append((label, count, percent(count, total)))
    return rows


def bucket_for_rms(rms_dbfs: float) -> int:
    for index, (_, lower, upper) in enumerate(BALANCE_BUCKETS):
        if lower is None and rms_dbfs <= upper:
            return index
        if upper is None and rms_dbfs > lower:
            return index
        if lower is not None and upper is not None and lower < rms_dbfs <= upper:
            return index
    return len(BALANCE_BUCKETS) - 1


def export_shuffled_audio(
    input_path: str,
    output_path: str,
    kept_segments: Sequence[SegmentAnalysis],
) -> None:
    ensure_ffmpeg_tools()
    output_file = Path(output_path).resolve()
    codec = get_output_codec(output_file)
    output_parent = output_file.parent
    output_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="audio-randomize-") as temp_dir_name:
        temp_dir = Path(temp_dir_name)
        list_path = temp_dir / "concat.txt"
        segment_paths: list[Path] = []
        for order_index, analysis in enumerate(kept_segments):
            segment_path = temp_dir / f"segment-{order_index:04d}.wav"
            extract_segment(
                input_path=input_path,
                output_path=str(segment_path),
                start_ms=analysis.segment.start_ms,
                duration_ms=analysis.segment.duration_ms,
            )
            segment_paths.append(segment_path)

        lines = [f"file '{path.name}'" for path in segment_paths]
        list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        command = [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_path),
            "-c:a",
            codec,
            "-y",
            str(output_file),
        ]
        run_command(command, cwd=str(temp_dir))


def get_output_codec(output_file: Path) -> str:
    suffix = output_file.suffix.lower()
    if suffix == ".wav":
        return "pcm_s16le"
    if suffix == ".mp3":
        if ffmpeg_supports_encoder("libmp3lame"):
            return "libmp3lame"
        raise AudioRandomizeError(
            "MP3 output is not available in this environment: ffmpeg was built without "
            "libmp3lame. Use a .wav output path instead."
        )
    raise AudioRandomizeError(
        f"Unsupported output format: {output_file.suffix or '<none>'}. "
        "Use a .wav output path. MP3 output requires libmp3lame."
    )


def ffmpeg_supports_encoder(encoder_name: str) -> bool:
    result = run_command(["ffmpeg", "-hide_banner", "-encoders"])
    pattern = re.compile(rf"^\s*[VAS]\S*\s+{re.escape(encoder_name)}(?:\s|$)")
    return any(pattern.search(line) for line in result.stdout.splitlines())


def extract_segment(
    *,
    input_path: str,
    output_path: str,
    start_ms: int,
    duration_ms: int,
) -> None:
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-ss",
        format_seconds(start_ms),
        "-t",
        format_seconds(duration_ms),
        "-i",
        input_path,
        "-acodec",
        "pcm_s16le",
        "-ar",
        "44100",
        "-ac",
        "2",
        "-y",
        output_path,
    ]
    run_command(command)


def run_command(command: Sequence[str], cwd: str | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise AudioRandomizeError(f"Command not found: {command[0]}") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        stdout = (exc.stdout or "").strip()
        details = stderr or stdout or "unknown ffmpeg error"
        raise AudioRandomizeError(f"Command failed: {' '.join(command)}\n{details}") from exc


def format_seconds(milliseconds: int) -> str:
    return f"{milliseconds / 1000:.3f}"


def format_duration(milliseconds: int) -> str:
    return f"{milliseconds / 1000:.2f}s"


def percent(part: int, whole: int) -> str:
    if whole <= 0:
        return "0.0%"
    return f"{(part / whole) * 100:.1f}%"
