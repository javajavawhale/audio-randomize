#!/usr/bin/env python3
from __future__ import annotations

import argparse
import random
import sys

from audio_randomize import (
    AudioRandomizeError,
    analyze_segments,
    build_segments,
    ensure_input_file,
    export_shuffled_audio,
    get_duration_ms,
    shuffle_kept_segments,
    validate_common_args,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Slice audio into segments, filter sparse segments, and shuffle the remainder."
    )
    parser.add_argument("--input", required=True, help="Input WAV/MP3 path")
    parser.add_argument(
        "--output",
        required=True,
        help="Output audio path (.wav supported here; .mp3 requires ffmpeg libmp3lame support)",
    )
    parser.add_argument("--mode", required=True, choices=("fixed", "random"))
    parser.add_argument("--seed", type=int, default=None, help="Optional RNG seed")
    parser.add_argument(
        "--silence-threshold-db",
        type=float,
        required=True,
        help="Windows at or below this RMS dBFS count as silence",
    )
    parser.add_argument(
        "--max-silence-ms",
        type=int,
        required=True,
        help="Drop any segment whose longest silent run exceeds this many ms",
    )
    parser.add_argument("--chunk-ms", type=int, help="Segment size for fixed mode")
    parser.add_argument("--min-ms", type=int, help="Minimum segment size for random mode")
    parser.add_argument("--max-ms", type=int, help="Maximum segment size for random mode")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        ensure_input_file(args.input)
        validate_common_args(args.seed, args.silence_threshold_db, args.max_silence_ms)
        total_duration_ms = get_duration_ms(args.input)
        rng = random.Random(args.seed)
        segments = build_segments(
            total_duration_ms=total_duration_ms,
            mode=args.mode,
            chunk_ms=args.chunk_ms,
            min_ms=args.min_ms,
            max_ms=args.max_ms,
            rng=rng,
        )
        analyses = analyze_segments(
            input_path=args.input,
            segments=segments,
            silence_threshold_db=args.silence_threshold_db,
            max_silence_ms=args.max_silence_ms,
        )
        kept_segments = shuffle_kept_segments(analyses, rng)
        export_shuffled_audio(args.input, args.output, kept_segments)
        return 0
    except AudioRandomizeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
