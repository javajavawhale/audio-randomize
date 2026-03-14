# audio-randomize

Audio tools for slicing a source file into short segments, dropping sparse segments, and
shuffling the remainder into a denser output.

Supported formats in this environment:

- Input: `WAV`, `MP3`
- Output: `WAV`
- `MP3` output is not currently available here because this `ffmpeg` build does not include
  `libmp3lame`.

The scripts do not hard-check input extensions, so other formats may work if `ffmpeg` and
`ffprobe` can read them. Only `WAV` and `MP3` input are documented and supported by this project.

## Setup

This project expects `mise` for tool management.

```bash
mise install
```

## Usage

Analyze a file before choosing thresholds:

```bash
mise exec -- python3 analyze_segments.py \
  --input samples/loop.mp3 \
  --mode random \
  --min-ms 80 \
  --max-ms 240 \
  --seed 42 \
  --silence-threshold-db -35 \
  --max-silence-ms 40
```

Shuffle the kept segments into a new output file:

```bash
mise exec -- python3 shuffle_audio.py \
  --input samples/loop.mp3 \
  --output out.wav \
  --mode random \
  --min-ms 80 \
  --max-ms 240 \
  --seed 42 \
  --silence-threshold-db -35 \
  --max-silence-ms 40
```

For fixed-size slicing, replace the random arguments with `--mode fixed --chunk-ms 250`.

For a first smoke test, prefer a short sample and `.wav` output. `.mp3` output requires an
`ffmpeg` build with `libmp3lame`.

## Filtering model

Segments are always created first, then filtered.

- A segment is split according to `fixed` or `random` mode.
- The segment is scanned in short windows and each window gets an RMS dBFS level.
- Consecutive windows at or below `--silence-threshold-db` count as silence.
- If the longest silent run inside a segment exceeds `--max-silence-ms`, that segment is dropped.
- Only kept segments contribute to the output file and to the analysis dashboard.

## Analysis output

`analyze_segments.py` prints a compact dashboard:

- `Input`: file, mode, segment count, and total length
- `Keep`: kept segment count and kept duration
- `Balance`: RMS dBFS distribution of kept segments only

Example:

```text
Audio Shuffle Analysis
======================

Input
-----
samples/loop.mp3
random / 28 segments / 8.42s

Keep
----
19 segments kept   (67.9%)
5.63s kept         (66.9%)

Balance (kept segments, RMS dBFS)
---------------------------------
<= -30 dBFS          2  (10.5%)
-30 to -24 dBFS      4  (21.1%)
-24 to -18 dBFS      9  (47.4%)
-18 to -12 dBFS      3  (15.8%)
>  -12 dBFS          1   (5.3%)
```
