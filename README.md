# autoclipper

`autoclipper` is a local, free, offline-first Python CLI that turns a long-form video into short vertical clips suitable for Shorts, Reels, and TikTok.

It transcribes locally with `faster-whisper`, scores candidate moments with audio energy plus a local Ollama model, detects a speaker face with OpenCV for vertical reframing, and burns word-timed ASS captions with FFmpeg.

The default workflow needs no API key and does not upload video or transcripts. A hosted OpenAI-compatible model is supported only as an explicit configuration option. When Ollama is unavailable, the program warns and falls back to neutral text ratings so audio scoring and the rest of the pipeline can still run.

## Requirements

- Python 3.10+
- FFmpeg and ffprobe on `PATH`
- Free disk space for decoded audio and exported clips
- CPU or NVIDIA-compatible GPU for faster-whisper

### Core dependencies

- FFmpeg / FFprobe
- faster-whisper
- librosa
- OpenCV
- Ollama (recommended; fallback supported)
- yt-dlp (only for YouTube URL input)

## Installation

Install FFmpeg with your system package manager, then create a virtual environment and install the project requirements:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

For local text scoring, install Ollama and pull a model:

```bash
ollama pull llama3.1:8b
```

## Usage

### Local web app

The web app makes manual clip selection the primary flow. Upload a video, use the player to set start/end points, optionally ask for suggestions, then export the exact ranges you chose.

```bash
python -m pip install -r requirements.txt
uvicorn web_app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` in your browser. All uploads, jobs, and results remain in the local `web_data/` directory.

Basic local video run:

```bash
python autoclipper.py --input video.mp4 --clips 10 --output ./output
```

Local recording with a better Whisper model:

```bash
python autoclipper.py --input recording.mkv --whisper-model small --output ./output
```

YouTube URL input:

```bash
python autoclipper.py --input 'https://www.youtube.com/watch?v=VIDEO_ID' --output ./output
```

Useful options:

- `--device cuda --compute-type float16` for GPU
- `--no-llm` to disable Ollama entirely
- `--config config.yaml` for tuning thresholds and visual style

## Configuration

The project ships with `config.yaml`, which controls clip length, gap rules, scoring weight, and caption styling.

Example:

```yaml
min_clip_seconds: 20
max_clip_seconds: 90
min_gap_seconds: 8
sentence_gap_seconds: 1.0
silence_gap_seconds: 1.25
max_processing_minutes: 90
```

To use an OpenAI-compatible endpoint instead of Ollama, configure:

```yaml
llm:
  provider: openai_compatible
  url: https://your-endpoint.example/v1/chat/completions
  model: your-model
```

Then set `AUTOCLIPPER_API_KEY` in the environment.

## Outputs

The output directory contains `clip_01.mp4` through `clip_N.mp4`, plus `summary.json`.
Each clip is exported as a 1080×1920 MP4 with H.264/AAC encoding, and the summary file records the transcript, scores, crop position, and timing metadata for each selected clip.

## Troubleshooting

- If FFmpeg is missing: install it and confirm `ffmpeg -version` and `ffprobe -version`
- If Ollama is missing: run `ollama serve` and `ollama pull llama3.1:8b`
- If the run is too slow on CPU: use `--whisper-model tiny`
- If no clips are selected: reduce the minimum clip length or minimum gap in `config.yaml`

## Notes

- YouTube downloads are intentionally delegated to `yt-dlp` and should only be used for rights-cleared material.
- The default path is fully local/offline.
- The software falls back gracefully if Ollama is unavailable.
