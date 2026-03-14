from __future__ import annotations

import random
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from audio_randomize import (
    AudioRandomizeError,
    DashboardStats,
    export_shuffled_audio,
    get_output_codec,
    run_command,
    Segment,
    SegmentAnalysis,
    build_dashboard_stats,
    build_segments,
    parse_astats_output,
    render_dashboard,
    shuffle_kept_segments,
)


class SegmentBuilderTests(unittest.TestCase):
    def test_build_fixed_segments_keeps_tail(self) -> None:
        segments = build_segments(
            total_duration_ms=550,
            mode="fixed",
            chunk_ms=200,
            rng=random.Random(1),
        )
        self.assertEqual(
            segments,
            [
                Segment(index=0, start_ms=0, duration_ms=200),
                Segment(index=1, start_ms=200, duration_ms=200),
                Segment(index=2, start_ms=400, duration_ms=150),
            ],
        )

    def test_build_random_segments_is_seeded(self) -> None:
        first = build_segments(
            total_duration_ms=1000,
            mode="random",
            min_ms=100,
            max_ms=250,
            rng=random.Random(42),
        )
        second = build_segments(
            total_duration_ms=1000,
            mode="random",
            min_ms=100,
            max_ms=250,
            rng=random.Random(42),
        )
        self.assertEqual(first, second)


class AnalysisParsingTests(unittest.TestCase):
    def test_parse_astats_output_tracks_longest_silence_and_average_rms(self) -> None:
        output = "\n".join(
            [
                "frame:0    pts:0       pts_time:0",
                "lavfi.astats.Overall.RMS_level=-50.0",
                "frame:1    pts:10      pts_time:0.01",
                "lavfi.astats.Overall.RMS_level=-42.0",
                "frame:2    pts:20      pts_time:0.02",
                "lavfi.astats.Overall.RMS_level=-20.0",
                "frame:3    pts:30      pts_time:0.03",
                "lavfi.astats.Overall.RMS_level=-39.0",
            ]
        )
        longest_silence_ms, rms_dbfs = parse_astats_output(output, silence_threshold_db=-35.0)
        self.assertEqual(longest_silence_ms, 20)
        self.assertAlmostEqual(rms_dbfs, -37.75)


class DashboardTests(unittest.TestCase):
    def test_build_dashboard_stats_aggregates_kept_balance(self) -> None:
        analyses = [
            SegmentAnalysis(Segment(0, 0, 100), longest_silence_ms=0, rms_dbfs=-31.0, keep=True),
            SegmentAnalysis(Segment(1, 100, 100), longest_silence_ms=0, rms_dbfs=-25.0, keep=True),
            SegmentAnalysis(Segment(2, 200, 100), longest_silence_ms=90, rms_dbfs=-10.0, keep=False),
        ]
        stats = build_dashboard_stats("sample.mp3", "fixed", analyses)
        self.assertEqual(stats.kept_segments, 2)
        self.assertEqual(stats.kept_duration_ms, 200)
        self.assertEqual(
            stats.balance_rows,
            (
                ("<= -30 dBFS", 1, "50.0%"),
                ("-30 to -24 dBFS", 1, "50.0%"),
                ("-24 to -18 dBFS", 0, "0.0%"),
                ("-18 to -12 dBFS", 0, "0.0%"),
                (">  -12 dBFS", 0, "0.0%"),
            ),
        )

    def test_render_dashboard_matches_expected_sections(self) -> None:
        stats = DashboardStats(
            input_path="sample.mp3",
            mode="random",
            total_segments=10,
            total_duration_ms=1000,
            kept_segments=6,
            kept_duration_ms=700,
            balance_rows=(
                ("<= -30 dBFS", 1, "16.7%"),
                ("-30 to -24 dBFS", 2, "33.3%"),
                ("-24 to -18 dBFS", 3, "50.0%"),
                ("-18 to -12 dBFS", 0, "0.0%"),
                (">  -12 dBFS", 0, "0.0%"),
            ),
        )
        output = render_dashboard(stats)
        self.assertIn("Audio Shuffle Analysis", output)
        self.assertIn("sample.mp3", output)
        self.assertIn("6 segments kept   (60.0%)", output)
        self.assertIn("0.70s kept         (70.0%)", output)

    def test_shuffle_kept_segments_ignores_dropped(self) -> None:
        analyses = [
            SegmentAnalysis(Segment(0, 0, 100), 0, -20.0, True),
            SegmentAnalysis(Segment(1, 100, 100), 100, -20.0, False),
            SegmentAnalysis(Segment(2, 200, 100), 0, -20.0, True),
        ]
        kept = shuffle_kept_segments(analyses, random.Random(2))
        self.assertEqual(len(kept), 2)
        self.assertTrue(all(item.keep for item in kept))


class RunCommandTests(unittest.TestCase):
    def test_run_command_decodes_non_utf8_output_with_replacement(self) -> None:
        completed = subprocess.CompletedProcess(
            args=["fake"],
            returncode=0,
            stdout="ok",
            stderr="",
        )
        with mock.patch("audio_randomize.subprocess.run", return_value=completed) as run_mock:
            result = run_command(["fake"])
        self.assertEqual(result.stdout, "ok")
        self.assertEqual(run_mock.call_args.kwargs["errors"], "replace")


class ExportTests(unittest.TestCase):
    def test_get_output_codec_supports_wav(self) -> None:
        self.assertEqual(get_output_codec(Path("out.wav")), "pcm_s16le")

    def test_get_output_codec_rejects_mp3_without_lame(self) -> None:
        with mock.patch("audio_randomize.ffmpeg_supports_encoder", return_value=False):
            with self.assertRaisesRegex(AudioRandomizeError, "MP3 output is not available"):
                get_output_codec(Path("out.mp3"))

    def test_get_output_codec_rejects_unknown_extension(self) -> None:
        with self.assertRaisesRegex(AudioRandomizeError, "Unsupported output format"):
            get_output_codec(Path("out.flac"))

    def test_export_shuffled_audio_uses_absolute_output_path(self) -> None:
        analysis = SegmentAnalysis(Segment(0, 0, 100), 0, -20.0, True)
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            output_path = temp_path / "nested" / "out.wav"
            commands = []

            def fake_run(command, cwd=None):
                commands.append((command, cwd))
                return subprocess.CompletedProcess(args=command, returncode=0, stdout="", stderr="")

            with mock.patch("audio_randomize.ensure_ffmpeg_tools"), mock.patch(
                "audio_randomize.get_output_codec", return_value="pcm_s16le"
            ), mock.patch(
                "audio_randomize.extract_segment"
            ), mock.patch("audio_randomize.run_command", side_effect=fake_run):
                export_shuffled_audio("input.mp3", str(output_path), [analysis])

            self.assertEqual(len(commands), 1)
            command, _ = commands[0]
            self.assertEqual(command[-1], str(output_path.resolve()))


if __name__ == "__main__":
    unittest.main()
