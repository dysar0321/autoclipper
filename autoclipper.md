# autoclipper

`autoclipper` is a local, free, offline-first Python CLI that turns a long-form video into short vertical clips suitable for Shorts, Reels, and TikTok. It transcribes locally with `faster-whisper`, scores candidate moments with audio energy plus a local Ollama model, detects a speaker face with OpenCV for vertical reframing, and burns word-timed ASS captions with FFmpeg.

The default workflow needs no API key and does not upload video or transcripts. A hosted OpenAI-compatible model is supported only as an explicit configuration option. When Ollama is unavailable, the program warns and falls back to neutral text ratings so audio scoring and the rest of the pipeline can still run.

## Requirements

A recent Python 3.10+ installation, FFmpeg with `ffmpeg` and `ffprobe` on `PATH`, and enough free disk space for a temporary decoded audio track and exported clips are required. A CPU laptop can use the `base` Whisper model; `tiny` is faster and `small` is usually more accurate but slower. NVIDIA users can select CUDA if their faster-whisper/CTranslate2 installation supports it.

| Component | Purpose | Required by default |
|---|---|---:|
| FFmpeg / FFprobe | Decode, crop, scale, caption, and encode video | Yes |
| faster-whisper | Local word-level transcription | Yes |
| librosa | RMS audio-energy analysis | Yes |
| OpenCV | Face detection and crop-centering | Yes |
| Ollama | Local text-quality scoring | Recommended; fallback exists |
| yt-dlp | YouTube URL download | Only for URL input |

## Installation

Install FFmpeg using your operating system's package manager. On Debian or Ubuntu:

```bash
sudo apt update
sudo apt install -y ffmpeg
```

Create a virtual environment and install the Python packages:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

For local text scoring, install Ollama from [ollama.com](https://ollama.com), start its local service, and pull a model:

```bash
ollama pull llama3.1:8b
```

The first Whisper invocation downloads the selected model into the local faster-whisper cache. After that, transcription can run without network access. If you need a smaller download, use `--whisper-model tiny`.

## Usage

The simplest invocation is:

```bash
python autoclipper.py --input video.mp4 --clips 10 --output ./output
```

A local Matroska or QuickTime file is also accepted:

```bash
python autoclipper.py --input recording.mkv --whisper-model small --output ./output
```

You may provide a YouTube URL when you have the rights or permission to download and reuse the content:

```bash
python autoclipper.py --input 'https://www.youtube.com/watch?v=VIDEO_ID' --output ./output
```

Useful options include `--device cuda --compute-type float16` for a compatible GPU, `--no-llm` for a completely Ollama-free run, and `--config config.yaml` to adjust thresholds and visual style. The CLI enforces a processing cap from the YAML configuration; the default is 90 minutes of source video. The configured minimum and maximum clip lengths default to 20 and 90 seconds.

## Outputs

The output directory contains `clip_01.mp4` through `clip_10.mp4` when ten valid segments are available, plus `summary.json`. Each MP4 is encoded as H.264/AAC at 1080×1920 with a fast-start flag for local playback and upload. If the video does not contain enough separated candidate moments, the CLI exports fewer clips and explains that condition on stderr rather than duplicating or heavily overlapping segments.

`summary.json` records the source, source duration, each clip's start and end time in seconds, transcript snippet, combined score, audio score, text score, the four text ratings, and the selected crop position. This makes the ranking inspectable and supports later manual review.

## How the pipeline works

The complete audio is transcribed with word timestamps. Timestamp gaps and sentence-ending punctuation form candidate boundaries, and candidates outside the configured 20–90 second range are discarded or split. Librosa computes RMS energy and emphasizes moments with elevated volume or reactions. Ollama receives each transcript candidate and returns JSON ratings for hook strength, emotional peak, humor, and quotability. The weighted audio and text scores are ranked, then a greedy selector enforces non-overlap and a minimum gap so clips are distributed through the source.

OpenCV samples each selected interval and uses its bundled frontal-face cascade to estimate a stable speaker center. The video is cropped to a 9:16 window around that center; if no face is found, the crop uses the source center. Word timestamps are written to an ASS subtitle file in grouped karaoke events and burned into the final video with FFmpeg.

## Configuration

`config.yaml` is a working example. Adjust `min_clip_seconds`, `max_clip_seconds`, `min_gap_seconds`, and `max_processing_minutes` for the source material. `scoring_weights` controls the audio/text balance, while `text_weights` controls the four LLM dimensions. ASS colors use the conventional `&HAABBGGRR` format. The caption `margin_v` is measured in the 1920-pixel output coordinate system.

To use an optional OpenAI-compatible endpoint, configure:

```yaml
llm:
  provider: openai_compatible
  url: https://your-endpoint.example/v1/chat/completions
  model: your-model
```

Then set `AUTOCLIPPER_API_KEY` in the environment. This is not required for the offline workflow, and the video itself is never sent by this adapter—only the transcript segment is submitted.

## Troubleshooting

If FFmpeg is missing, install it and verify `ffmpeg -version` and `ffprobe -version`. If Ollama is missing or its model is not pulled, use `ollama serve` followed by `ollama pull llama3.1:8b`, or rerun with `--no-llm`. If the process is too slow on CPU, choose `--whisper-model tiny`; if quality is insufficient, choose `small`. If no clips are selected, reduce the minimum length or minimum gap in the YAML file, while keeping the result useful for posting.

YouTube downloading is intentionally delegated to `yt-dlp` and is limited to a single URL without a playlist. Follow the copyright, terms-of-service, and permission requirements for any content you download.
