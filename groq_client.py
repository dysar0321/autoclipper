"""Groq AI integration for Autoclipper.

Three isolated functions replace or augment specific pipeline steps:
  transcribe()       — Groq Whisper for word-level transcription
  parse_prompt()     — Groq Llama for structured settings from free-text prompt
  detect_emphasis()  — Groq Llama for per-clip emphasis word detection

Each function accepts the Groq API key explicitly and has a clearly-labelled
local fallback so any one call can fail independently without breaking the
rest of the pipeline.  All network calls are wrapped with retry-with-backoff
on rate-limit (429) responses.
"""
from __future__ import annotations

import json
import re
import sys
import time
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

GROQ_BASE = "https://api.groq.com"
TRANSCRIBE_ENDPOINT = f"{GROQ_BASE}/openai/v1/audio/transcriptions"
CHAT_ENDPOINT       = f"{GROQ_BASE}/openai/v1/chat/completions"

# Groq currently limits audio files to 25 MB / ~10 min per request.
CHUNK_DURATION_SECONDS = 540   # 9 minutes — safe margin below the 10 min cap
MAX_FILE_BYTES         = 24 * 1024 * 1024   # 24 MB (leave a little headroom)

LLAMA_FAST  = "openai/gpt-oss-20b"
LLAMA_SMART = "openai/gpt-oss-120b"
WHISPER_MODEL = "whisper-large-v3-turbo"   # fast; swap to whisper-large-v3 for quality


def _groq_request(url: str, data: bytes, headers: dict, timeout: int = 120) -> dict:
    """POST to a Groq endpoint with retry-with-backoff on 429."""
    import ssl, certifi
    ctx = ssl.create_default_context(cafile=certifi.where())
    # Cloudflare (used by Groq) blocks the default Python urllib user-agent.
    headers = {"User-Agent": "groq-python/0.11.0", **headers}
    backoff = 2.0
    for attempt in range(4):
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < 3:
                retry_after = float(exc.headers.get("retry-after", backoff))
                print(f"[groq] rate-limited; retrying in {retry_after:.1f}s…", file=sys.stderr)
                time.sleep(retry_after)
                backoff *= 2
                continue
            body = exc.read().decode(errors="replace")
            raise RuntimeError(f"Groq HTTP {exc.code}: {body}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            if attempt < 3:
                time.sleep(backoff)
                backoff *= 2
                continue
            raise RuntimeError(f"Groq request failed after retries: {exc}") from exc
    raise RuntimeError("Groq request failed after maximum retries")


def _groq_chat(messages: list[dict], api_key: str, model: str = LLAMA_FAST, timeout: int = 60) -> str:
    """Call Groq chat completions and return the assistant message content."""
    payload = json.dumps({
        "model": model,
        "messages": messages,
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }).encode()
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    body = _groq_request(CHAT_ENDPOINT, payload, headers, timeout=timeout)
    return body["choices"][0]["message"]["content"]


def _parse_json_safe(text: str) -> dict:
    """Strip markdown fences and parse JSON; return {} on failure."""
    cleaned = re.sub(r"```(?:json)?\s*|\s*```", "", text).strip()
    match = re.search(r"\{.*\}", cleaned, re.S)
    if not match:
        return {}
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}


# ---------------------------------------------------------------------------
# 1. Transcription
# ---------------------------------------------------------------------------

def _extract_audio_chunk(video: Path, start: float, duration: float, out: Path) -> None:
    """Decode a time slice of the source to a compressed audio file via ffmpeg."""
    import shutil, subprocess, os
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        for d in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"):
            cand = Path(d) / "ffmpeg"
            if cand.is_file() and os.access(cand, os.X_OK):
                ffmpeg = str(cand)
                break
    if not ffmpeg:
        try:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except (ImportError, RuntimeError):
            pass
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found — cannot extract audio for Groq transcription")
    cmd = [
        ffmpeg, "-y",
        "-ss", f"{start:.3f}",
        "-i", str(video),
        "-t", f"{duration:.3f}",
        "-vn",                          # strip video
        "-ac", "1",                     # mono
        "-ar", "16000",                 # 16 kHz is sufficient for speech
        "-c:a", "libmp3lame",           # MP3 so the file stays small
        "-b:a", "64k",
        str(out),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def _transcribe_chunk(audio_path: Path, api_key: str, offset: float) -> list[dict]:
    """POST one audio chunk to Groq and return word objects with offset timestamps."""
    with audio_path.open("rb") as fh:
        audio_bytes = fh.read()

    # Build a multipart/form-data body by hand — no external library needed.
    boundary = "----AutoclipperGroqBoundary"
    parts: list[bytes] = []

    def field(name: str, value: str) -> bytes:
        return (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n"
        ).encode()

    parts.append(field("model", WHISPER_MODEL))
    parts.append(field("response_format", "verbose_json"))
    parts.append(field("timestamp_granularities[]", "word"))
    parts.append(field("language", "en"))
    parts.append((
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{audio_path.name}"\r\n'
        f"Content-Type: audio/mpeg\r\n\r\n"
    ).encode() + audio_bytes + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())

    body = b"".join(parts)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }
    response = _groq_request(TRANSCRIBE_ENDPOINT, body, headers, timeout=180)

    words = []
    for w in response.get("words") or []:
        word_text = w.get("word", "").strip()
        start = float(w.get("start", 0.0)) + offset
        end   = float(w.get("end",   0.0)) + offset
        if word_text and end > start:
            words.append({"word": word_text, "start": start, "end": end})
    return words


def transcribe(video: Path, api_key: str) -> list[dict] | None:
    """Transcribe *video* via Groq Whisper and return word-level dicts.

    Returns a list of {"word", "start", "end"} dicts on success, or None if
    the call fails (caller should fall back to local faster-whisper).

    Audio is chunked into ≤9-minute slices to stay within Groq's per-request
    limits; timestamps are offset so the final list covers the full timeline.
    """
    if not api_key:
        return None

    import subprocess, shutil, os

    # Determine total duration via ffprobe / ffmpeg.
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(video)],
            capture_output=True, text=True,
        )
        try:
            total_duration = float(result.stdout.strip())
        except ValueError:
            total_duration = None
    else:
        total_duration = None

    if total_duration is None:
        # Fallback: try to infer from ffmpeg stderr
        result = subprocess.run(
            ["ffmpeg", "-i", str(video)], capture_output=True, text=True
        )
        m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
        if m:
            h, mi, s = m.groups()
            total_duration = int(h) * 3600 + int(mi) * 60 + float(s)

    if total_duration is None:
        print("[groq] Could not determine video duration; skipping Groq transcription.", file=sys.stderr)
        return None

    # Build chunk list.
    chunks: list[tuple[float, float]] = []
    cursor = 0.0
    while cursor < total_duration:
        end = min(cursor + CHUNK_DURATION_SECONDS, total_duration)
        chunks.append((cursor, end - cursor))
        cursor = end

    print(f"[groq] Transcribing via Groq Whisper ({len(chunks)} chunk(s))…", file=sys.stderr)

    all_words: list[dict] = []
    try:
        with tempfile.TemporaryDirectory(prefix="autoclipper-groq-audio-") as tmp:
            for i, (start, duration) in enumerate(chunks, 1):
                chunk_path = Path(tmp) / f"chunk_{i:02d}.mp3"
                print(f"[groq]   chunk {i}/{len(chunks)} ({start:.0f}s – {start+duration:.0f}s)", file=sys.stderr)
                _extract_audio_chunk(video, start, duration, chunk_path)
                words = _transcribe_chunk(chunk_path, api_key, offset=start)
                all_words.extend(words)
    except Exception as exc:
        print(f"[groq] Transcription failed: {exc}\n[groq] Falling back to local Whisper.", file=sys.stderr)
        return None

    print(f"[groq] Transcription complete — {len(all_words)} words.", file=sys.stderr)
    return all_words


# ---------------------------------------------------------------------------
# 2. Prompt parsing
# ---------------------------------------------------------------------------

# These are the only fields the LLM is allowed to set — anything outside this
# schema is ignored so a bad response can't corrupt the pipeline config.
PROMPT_SCHEMA_FIELDS = {
    "caption_style_preset",   # "mrbeast" | "clean" | "yellow" | "custom"
    "caption_color",          # ASS hex or named color, or null
    "highlight_color",        # ASS hex or named color, or null
    "trim_silence",           # bool
    "crop_focus",             # "auto" | "left_speaker" | "right_speaker" | "center"
    "pacing",                 # "punchy" | "normal" | "relaxed"
    "captions_enabled",       # bool
    "notes",                  # free text pass-through
}

VALID_PRESETS   = {"mrbeast", "clean", "yellow", "custom"}
VALID_CROP      = {"auto", "left_speaker", "right_speaker", "center"}
VALID_PACING    = {"punchy", "normal", "relaxed"}

_SYSTEM_PARSE_PROMPT = """\
You are a video editing assistant. The user describes how they want their short-form video clip to look and feel.
Extract ONLY the settings the user explicitly mentioned and return strict JSON matching this schema:

{
  "caption_style_preset": "mrbeast | clean | yellow | custom | null",
  "caption_color":  "ASS color hex like &H00FFFFFF or null",
  "highlight_color": "ASS color hex or null",
  "trim_silence": true | false | null,
  "crop_focus": "auto | left_speaker | right_speaker | center | null",
  "pacing": "punchy | normal | relaxed | null",
  "captions_enabled": true | false | null,
  "notes": "any instruction that does not map to a known field, or null"
}

Rules:
- Set a field ONLY if the user explicitly mentioned it. Use null for everything else.
- For colors, map common names: white→&H00FFFFFF, yellow→&H0000FFFF, green→&H0000FF00, red→&H000000FF, black→&H00000000.
- Return ONLY the JSON object, no explanation."""


def parse_prompt(user_prompt: str, api_key: str, model: str = LLAMA_FAST) -> dict | None:
    """Parse *user_prompt* into a validated settings dict via Groq Llama.

    Returns a dict with only the fields the LLM explicitly set (null fields
    stripped), or None on failure (caller falls back to regex parsing).
    """
    if not api_key or not user_prompt.strip():
        return None

    try:
        messages = [
            {"role": "system", "content": _SYSTEM_PARSE_PROMPT},
            {"role": "user",   "content": user_prompt},
        ]
        raw = _groq_chat(messages, api_key, model=model)
        parsed = _parse_json_safe(raw)
    except Exception as exc:
        print(f"[groq] parse_prompt failed: {exc}\n[groq] Falling back to regex parsing.", file=sys.stderr)
        return None

    # Validate and strip null / out-of-schema fields.
    result: dict[str, Any] = {}
    for key, value in parsed.items():
        if key not in PROMPT_SCHEMA_FIELDS or value is None:
            continue
        if key == "caption_style_preset" and value not in VALID_PRESETS:
            continue
        if key == "crop_focus" and value not in VALID_CROP:
            continue
        if key == "pacing" and value not in VALID_PACING:
            continue
        result[key] = value

    print(f"[groq] parse_prompt → {result}", file=sys.stderr)
    return result or None


# ---------------------------------------------------------------------------
# 3. Emphasis-word detection
# ---------------------------------------------------------------------------

_SYSTEM_EMPHASIS_PROMPT = """\
You are a short-form video caption editor. Identify words in the transcript that should be visually emphasised in viral-style captions — punchlines, surprising numbers, emotionally loaded words, payoff moments.

Return ONLY a JSON object:
{"emphasis_words": [{"word": "<exact word>", "index": <0-based position in the word list>}]}

Rules:
- Include at most 5 emphasis words per transcript.
- Prefer numbers, dollar amounts, superlatives, dramatic verbs, and words in ALL CAPS.
- Use the exact word string as it appears in the transcript, including punctuation.
- Return an empty list if nothing stands out.
- Return ONLY the JSON object, no explanation."""


def detect_emphasis(segment_text: str, api_key: str, model: str = LLAMA_FAST) -> list[dict] | None:
    """Return a list of {"word", "index"} dicts for emphasis words in *segment_text*.

    Returns None on failure — caller keeps the existing ALL-CAPS / number
    heuristic.  One call per clip segment, not per word.
    """
    if not api_key or not segment_text.strip():
        return None

    word_list = segment_text.split()
    indexed = " ".join(f"[{i}]{w}" for i, w in enumerate(word_list))

    try:
        messages = [
            {"role": "system", "content": _SYSTEM_EMPHASIS_PROMPT},
            {"role": "user",   "content": f"Transcript:\n{indexed}"},
        ]
        raw = _groq_chat(messages, api_key, model=model)
        parsed = _parse_json_safe(raw)
    except Exception as exc:
        print(f"[groq] detect_emphasis failed: {exc}\n[groq] Falling back to heuristic emphasis.", file=sys.stderr)
        return None

    items = parsed.get("emphasis_words") or []
    if not isinstance(items, list):
        return None

    result = []
    for item in items:
        if not isinstance(item, dict):
            continue
        word = item.get("word", "").strip()
        try:
            index = int(item["index"])
        except (KeyError, TypeError, ValueError):
            continue
        if word and 0 <= index < len(word_list):
            result.append({"word": word, "index": index})

    print(f"[groq] detect_emphasis → {[r['word'] for r in result]}", file=sys.stderr)
    return result or None
