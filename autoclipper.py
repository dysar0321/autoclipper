#!/usr/bin/env python3
"""Offline-first automatic short-form video clipper.

The default path uses faster-whisper and a local Ollama model. The optional
HTTP LLM adapter can point at an OpenAI-compatible endpoint without changing
the rest of the pipeline.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Iterable

try:
    import yaml
except ImportError:
    yaml = None

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".webm", ".avi"}


@dataclass
class Word:
    word: str
    start: float
    end: float


@dataclass
class Segment:
    start: float
    end: float
    text: str
    energy: float = 0.0
    hook: float = 5.0
    emotion: float = 5.0
    humor: float = 5.0
    quotability: float = 5.0
    score: float = 0.0
    crop_x: int = 0


DEFAULTS = {
    "min_clip_seconds": 20,
    "max_clip_seconds": 90,
    "min_gap_seconds": 8,
    "sentence_gap_seconds": 1.0,
    "silence_gap_seconds": 1.25,
    "max_processing_minutes": 90,
    "audio_sample_rate": 22050,
    "crop_margin": 0.25,
    "layout_mode": "fit",          # "fit" = letterbox (default) | "crop" = face-tracked crop
    "background_fill": "blur",     # "blur" | "black" — fill behind the horizontal video in fit mode
    "scoring_weights": {"audio": 0.35, "text": 0.65},
    "text_weights": {"hook": 0.30, "emotion": 0.25, "humor": 0.20, "quotability": 0.25},
    "caption": {
        "font_name": "Montserrat ExtraBold",
        "font_size": 88,
        "primary_color": "&H00FFFFFF",
        "highlight_color": "&H0000FF00",
        "outline_color": "&H00000000",
        "back_color": "&H00000000",
        "outline": 6,
        "shadow": 0,
        "margin_v": 410,
        "words_per_event": 4,       # 3–5 word chunks; overridden by caption_group_min/max
        "caption_group_min": 3,     # minimum words per caption chunk
        "caption_group_max": 5,     # maximum words per caption chunk
        "pop_scale": 118,
        "jitter": False,
        "highlight_keywords": True,
    },
    "ollama": {"url": "http://127.0.0.1:11434/api/generate", "model": "llama3.1:8b"},
    "llm": {"provider": "ollama", "url": "", "model": ""},
}


def deep_merge(base: dict, override: dict) -> dict:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load_config(path: str | None) -> dict:
    if not path:
        return DEFAULTS
    if yaml is None:
        raise RuntimeError("PyYAML is required when --config is used; install requirements.txt")
    with open(path, "r", encoding="utf-8") as handle:
        custom = yaml.safe_load(handle) or {}
    return deep_merge(DEFAULTS, custom)


def resolve_caption_font(requested: str) -> str:
    """Return the best available bold font, falling back gracefully.

    Priority: requested name → Montserrat ExtraBold → Anton → Impact → Arial.
    Searches ~/Library/Fonts, /Library/Fonts, and /System/Library/Fonts (and
    Supplemental) so fonts installed at user or system level are both found.
    """
    font_dirs = [
        Path.home() / "Library" / "Fonts",
        Path("/Library/Fonts"),
        Path("/System/Library/Fonts"),
        Path("/System/Library/Fonts/Supplemental"),
    ]
    # Map display names to the filename stems to search for (case-insensitive).
    candidates = [
        requested,
        "Montserrat ExtraBold",
        "Anton",
        "Impact",
        "Arial Bold",
        "Arial",
    ]
    name_to_stem: dict[str, list[str]] = {
        "Montserrat ExtraBold": ["montserrat-extrabold", "montserrat_extrabold", "montserratextrabold"],
        "Anton": ["anton"],
        "Impact": ["impact"],
        "Arial Bold": ["arial bold", "arial-bold"],
        "Arial": ["arial"],
    }

    def _find_font_file(display_name: str) -> bool:
        stems = name_to_stem.get(display_name, [display_name.lower().replace(" ", "-"), display_name.lower().replace(" ", "")])
        for font_dir in font_dirs:
            if not font_dir.exists():
                continue
            for f in font_dir.iterdir():
                lower = f.name.lower()
                if any(s in lower for s in stems) and f.suffix.lower() in (".ttf", ".otf", ".ttc"):
                    return True
        return False

    for name in candidates:
        if _find_font_file(name):
            if name != requested:
                print(f"Caption font '{requested}' not found; using '{name}' instead.", file=sys.stderr)
            return name

    # Absolute last resort — libass will substitute something.
    print(f"Caption font '{requested}' not found; falling back to Arial.", file=sys.stderr)
    return "Arial"


def find_binary(name: str) -> str | None:
    """Locate executables even when a desktop app inherits a minimal PATH."""
    found = shutil.which(name)
    if found:
        return found
    for directory in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"):
        candidate = Path(directory) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    if name == "ffmpeg":
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except (ImportError, RuntimeError):
            return None
    return None


def require_binary(name: str) -> str:
    binary = find_binary(name)
    if binary is None:
        if name == "ffmpeg":
            raise RuntimeError(
                "FFmpeg is unavailable. Install the project dependencies with "
                "`python -m pip install -r requirements.txt`, then restart Autoclipper."
            )
        raise RuntimeError(f"Required executable '{name}' was not found on PATH. Install it first.")
    return binary


def run(command: list[str], *, capture: bool = False) -> subprocess.CompletedProcess:
    if command and command[0] in {"ffmpeg", "ffprobe", "yt-dlp"}:
        command = [require_binary(command[0]), *command[1:]]
    return subprocess.run(command, check=True, text=True, capture_output=capture)


def video_duration(path: Path) -> float:
    ffprobe = find_binary("ffprobe")
    if ffprobe:
        result = run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)], capture=True)
        return float(result.stdout.strip())
    # FFmpeg returns a non-zero status when invoked only to inspect input.
    result = subprocess.run([require_binary("ffmpeg"), "-i", str(path)], text=True, capture_output=True)
    match = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if not match:
        raise RuntimeError("Could not determine the input video's duration")
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def download_youtube(url: str, workdir: Path) -> Path:
    require_binary("yt-dlp")
    output = workdir / "source.%(ext)s"
    run(["yt-dlp", "--no-playlist", "-f", "bv*+ba/b", "--merge-output-format", "mp4", "-o", str(output), url])
    files = [p for p in workdir.glob("source.*") if p.suffix.lower() in VIDEO_EXTENSIONS]
    if not files:
        raise RuntimeError("yt-dlp completed but no local video file was found")
    return files[0]


def transcribe(path: Path, model_name: str, device: str, compute_type: str) -> list[Word]:
    """Transcribe using local faster-whisper (always available, no API key needed)."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError("faster-whisper is not installed; run pip install -r requirements.txt") from exc
    model = WhisperModel(model_name, device=device, compute_type=compute_type)
    segments, _ = model.transcribe(str(path), word_timestamps=True, vad_filter=True, beam_size=5)
    words: list[Word] = []
    for segment in segments:
        for item in segment.words or []:
            if item.word and item.start is not None and item.end is not None:
                words.append(Word(item.word.strip(), float(item.start), float(item.end)))
    return words


def transcribe_with_groq(
    path: Path,
    model_name: str,
    device: str,
    compute_type: str,
    groq_api_key: str = "",
) -> tuple[list[Word], str]:
    """Transcribe preferring Groq Whisper when a key is provided.

    Returns (words, mode) where mode is "groq" or "local" so callers can
    surface which path was taken in the UI / logs.

    Falls back to local faster-whisper automatically if:
    - no API key is given
    - groq_client.transcribe() returns None (network error, rate limit, etc.)
    """
    if groq_api_key:
        try:
            import groq_client
            groq_words = groq_client.transcribe(path, groq_api_key)
            if groq_words is not None:
                words = [Word(w["word"], w["start"], w["end"]) for w in groq_words]
                print(f"[groq] Using Groq transcription ({len(words)} words).", file=sys.stderr)
                return words, "groq"
        except Exception as exc:
            print(f"[groq] transcribe_with_groq error: {exc}\n[groq] Falling back to local Whisper.", file=sys.stderr)

    print("[local] Transcribing with faster-whisper…", file=sys.stderr)
    return transcribe(path, model_name, device, compute_type), "local"


def sentence_boundary(text: str) -> bool:
    return bool(re.search(r"[.!?][\"')\]]?$", text.strip()))


def build_candidates(words: list[Word], duration: float, cfg: dict) -> list[Segment]:
    if not words:
        return []
    min_len, max_len = float(cfg["min_clip_seconds"]), float(cfg["max_clip_seconds"])
    silence = float(cfg["silence_gap_seconds"])
    sentence_gap = float(cfg["sentence_gap_seconds"])
    boundaries = [0]
    for i in range(1, len(words)):
        gap = words[i].start - words[i - 1].end
        if gap >= silence or (gap >= sentence_gap and sentence_boundary(words[i - 1].word)):
            boundaries.append(i)
    boundaries.append(len(words))
    candidates: list[Segment] = []
    for start_i, end_i in zip(boundaries, boundaries[1:]):
        chunk = words[start_i:end_i]
        if not chunk:
            continue
        start, end = chunk[0].start, chunk[-1].end
        if end - start < min_len:
            continue
        if end - start <= max_len:
            candidates.append(Segment(start, end, " ".join(w.word for w in chunk)))
            continue
        # Split long runs at the closest sentence/word boundary to max length.
        cursor = 0
        while cursor < len(chunk):
            target = chunk[cursor].start + max_len
            split = cursor + 1
            for j in range(cursor + 1, len(chunk)):
                if chunk[j].end > target:
                    break
                if sentence_boundary(chunk[j - 1].word):
                    split = j
            if split == cursor + 1:
                while split < len(chunk) and chunk[split].end - chunk[cursor].start <= max_len:
                    split += 1
                split -= 1
            part = chunk[cursor:split]
            if part and part[-1].end - part[0].start >= min_len:
                candidates.append(Segment(part[0].start, part[-1].end, " ".join(w.word for w in part)))
            cursor = max(split, cursor + 1)
    return candidates


def audio_scores(video: Path, candidates: list[Segment], sample_rate: int) -> None:
    try:
        import librosa
        import numpy as np
    except ImportError as exc:
        raise RuntimeError("librosa and numpy are required for audio scoring") from exc
    # SoundFile (used by librosa) cannot read many MP4 containers directly.
    # Decode audio through our resolved FFmpeg executable into a portable WAV.
    with tempfile.NamedTemporaryFile(prefix="autoclipper-audio-", suffix=".wav", delete=False) as handle:
        audio_path = Path(handle.name)
    try:
        run([
            "ffmpeg", "-y", "-i", str(video), "-vn", "-ac", "1",
            "-ar", str(sample_rate), "-f", "wav", str(audio_path),
        ])
        audio, _ = librosa.load(str(audio_path), sr=sample_rate, mono=True)
    finally:
        audio_path.unlink(missing_ok=True)
    rms = librosa.feature.rms(y=audio, frame_length=2048, hop_length=512)[0]
    if len(rms) == 0:
        return
    times = librosa.frames_to_time(range(len(rms)), sr=sample_rate, hop_length=512)
    baseline = float(np.median(rms)) + 1e-8
    raw = []
    for seg in candidates:
        mask = (times >= seg.start) & (times <= seg.end)
        value = float(np.percentile(rms[mask], 85) / baseline) if mask.any() else 1.0
        raw.append(value)
    lo, hi = min(raw, default=1.0), max(raw, default=1.0)
    for seg, value in zip(candidates, raw):
        seg.energy = max(0.0, min(10.0, 10.0 * (value - lo) / (hi - lo))) if hi > lo else 5.0


def clamp_score(value: Any) -> float:
    try:
        return max(1.0, min(10.0, float(value)))
    except (TypeError, ValueError):
        return 5.0


def parse_json_object(text: str) -> dict:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return {}
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}


def score_text_ollama(text: str, cfg: dict, instruction: str = "") -> dict:
    prompt = ("Rate this transcript segment for short-form video. Return ONLY valid JSON with integer values 1-10 "
              "for hook_strength, emotional_peak, humor, quotability. Consider whether it starts strongly, has a "
              "clear emotional/reaction peak, is funny, and contains a memorable line."
              + (f"\n\nUser editing direction (follow when relevant):\n{instruction}" if instruction.strip() else "")
              + "\n\nTranscript:\n" + text)
    llm_cfg = cfg.get("llm", {})
    if llm_cfg.get("provider") == "openai_compatible":
        url = llm_cfg.get("url") or os.environ.get("AUTOCLIPPER_LLM_URL", "")
        model = llm_cfg.get("model") or os.environ.get("AUTOCLIPPER_LLM_MODEL", "")
        key = os.environ.get("AUTOCLIPPER_API_KEY", "")
        if not url:
            raise RuntimeError("openai_compatible provider requires llm.url or AUTOCLIPPER_LLM_URL")
        payload = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0}
        request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        with urllib.request.urlopen(request, timeout=120) as response:
            body = json.loads(response.read().decode())
        return parse_json_object(body["choices"][0]["message"]["content"])
    url = cfg.get("ollama", {}).get("url", DEFAULTS["ollama"]["url"])
    model = cfg.get("ollama", {}).get("model", DEFAULTS["ollama"]["model"])
    payload = {"model": model, "prompt": prompt, "stream": False, "format": "json", "options": {"temperature": 0}}
    request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            body = json.loads(response.read().decode())
        return parse_json_object(body.get("response", ""))
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError("Ollama is unavailable. Start it and pull the configured model, or use --no-llm.") from exc


def score_candidates(candidates: list[Segment], cfg: dict, use_llm: bool, instruction: str = "") -> None:
    tw = cfg["text_weights"]
    sw = cfg["scoring_weights"]
    for index, seg in enumerate(candidates, 1):
        if use_llm:
            ratings = score_text_ollama(seg.text, cfg, instruction)
            seg.hook = clamp_score(ratings.get("hook_strength"))
            seg.emotion = clamp_score(ratings.get("emotional_peak"))
            seg.humor = clamp_score(ratings.get("humor"))
            seg.quotability = clamp_score(ratings.get("quotability"))
        text_score = seg.hook * tw["hook"] + seg.emotion * tw["emotion"] + seg.humor * tw["humor"] + seg.quotability * tw["quotability"]
        seg.score = sw["audio"] * seg.energy + sw["text"] * text_score
        print(f"Scored candidate {index}/{len(candidates)}", file=sys.stderr)


def select_segments(candidates: list[Segment], count: int, min_gap: float) -> list[Segment]:
    chosen: list[Segment] = []
    for candidate in sorted(candidates, key=lambda item: item.score, reverse=True):
        if all(candidate.end + min_gap <= other.start or other.end + min_gap <= candidate.start for other in chosen):
            chosen.append(candidate)
            if len(chosen) >= count:
                break
    return sorted(chosen, key=lambda item: item.start)


def detect_crop_region(video: Path, start: float, duration: float, output_width: int, output_height: int, margin: float = 0.25) -> tuple[int, int, int]:
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("opencv-python is required for vertical reframing") from exc
    cap = cv2.VideoCapture(str(video))
    cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000)
    frame_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or 1920
    frame_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 1080
    cascade_factory = getattr(cv2, "CascadeClassifier", None)
    cascade_path = getattr(getattr(cv2, "data", None), "haarcascades", "")
    if cascade_factory is None or not cascade_path:
        # Some newer OpenCV builds omit the legacy Haar cascade API. Centering
        # the crop remains a safe and useful fallback for vertical exports.
        cap.release()
        crop_width = int(frame_height * output_width / output_height)
        return max(0, (frame_width - crop_width) // 2), crop_width, frame_height
    cascade = cascade_factory(cascade_path + "haarcascade_frontalface_default.xml")
    faces_seen: list[tuple[int, int, int, int]] = []
    for _ in range(8):
        ok, frame = cap.read()
        if not ok:
            break
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(40, 40))
        if len(faces):
            x, y, w, h = max(faces, key=lambda box: box[2] * box[3])
            faces_seen.append((x, y, w, h))
        cap.set(cv2.CAP_PROP_POS_MSEC, (start + duration * (_ + 1) / 8) * 1000)
    cap.release()
    crop_width = int(frame_height * output_width / output_height)
    if not faces_seen:
        return max(0, (frame_width - crop_width) // 2), crop_width, frame_height
    # This remains a natural 9:16 slice of the source. Padding only affects
    # horizontal placement; it never shrinks the crop and creates extra zoom.
    x, _y, w, h = faces_seen[len(faces_seen) // 2]
    padding = max(w, h) * max(0.0, min(margin, 0.6))
    desired_center = x + w / 2
    min_center = x + w + padding - crop_width / 2
    max_center = x - padding + crop_width / 2
    if min_center <= max_center:
        desired_center = max(min_center, min(max_center, desired_center))
    crop_x = int(round(desired_center - crop_width / 2))
    return max(0, min(frame_width - crop_width, crop_x)), crop_width, frame_height


def detect_crop_x(video: Path, start: float, duration: float, output_width: int, output_height: int, margin: float = 0.25) -> int:
    """Compatibility wrapper returning the left edge of the natural 9:16 crop."""
    return detect_crop_region(video, start, duration, output_width, output_height, margin)[0]


def ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    remainder = seconds % 60
    centiseconds = int(round((remainder - int(remainder)) * 100))
    if centiseconds == 100:
        remainder += 1
        centiseconds = 0
    return f"{hours}:{minutes:02d}:{int(remainder):02d}.{centiseconds:02d}"


def ass_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", " ")


def is_emphasis_word(word: str) -> bool:
    plain = re.sub(r"[^A-Za-z0-9]", "", word)
    return bool(re.search(r"\d", plain) or (plain.isupper() and len(plain) > 1) or plain.lower() in {
        "never", "best", "worst", "crazy", "insane", "huge", "secret", "win", "lose", "must", "every", "million",
    })


def _build_fit_filter(
    src_w: int,
    src_h: int,
    out_w: int,
    out_h: int,
    background_fill: str,
    video_input_index: int = 0,
) -> tuple[str, int, int, int, int]:
    """Build an ffmpeg filtergraph for the letterbox (fit) layout.

    The horizontal source is scaled to fill the canvas width (out_w), then
    vertically centred in the portrait canvas (out_h).  The space above and
    below is filled with either a boxblur-scaled version of the same video or
    solid black.

    Returns (filtergraph_string, video_y, video_h, upper_zone_h, lower_zone_h)
    where:
      video_y      — top edge of the scaled video within the canvas (pixels)
      video_h      — height of the scaled video within the canvas (pixels)
      upper_zone_h — free pixels above the video (title zone)
      lower_zone_h — free pixels below the video (caption zone)
    """
    # Scale source to canvas width, preserving AR.
    scaled_h = int(out_w * src_h / src_w)
    # Ensure even numbers for libx264.
    scaled_h = scaled_h if scaled_h % 2 == 0 else scaled_h - 1
    video_y = (out_h - scaled_h) // 2
    upper_zone_h = video_y
    lower_zone_h = out_h - video_y - scaled_h

    inp = f"[{video_input_index}:v]"

    if background_fill == "blur":
        # Background: scale source to fill the full canvas (may crop), then boxblur.
        # Foreground: scale to canvas width, overlay centred.
        fg_label = "[fg]"
        bg_label = "[bg]"
        filtergraph = (
            f"{inp}scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
            f"crop={out_w}:{out_h},boxblur=20:5{bg_label};"
            f"{inp}scale={out_w}:{scaled_h}:flags=lanczos{fg_label};"
            f"{bg_label}{fg_label}overlay=0:{video_y},setsar=1"
        )
    else:
        # Solid black background via pad.
        filtergraph = (
            f"{inp}scale={out_w}:{scaled_h}:flags=lanczos,"
            f"pad={out_w}:{out_h}:0:{video_y}:black,setsar=1"
        )

    return filtergraph, video_y, scaled_h, upper_zone_h, lower_zone_h


def write_ass(
    path: Path,
    words: list[Word],
    start: float,
    end: float,
    caption: dict,
    emphasis_indices: set[int] | None = None,
    title: str = "",
    canvas_w: int = 1080,
    canvas_h: int = 1920,
    caption_zone_top: int | None = None,   # top of caption zone in canvas pixels
    caption_zone_bottom: int | None = None, # bottom of caption zone in canvas pixels
    title_zone_top: int = 0,
    title_zone_bottom: int | None = None,
) -> None:
    """Write an ASS subtitle file for the clip time range [start, end].

    Words are grouped into chunks of caption_group_min–caption_group_max words
    (breaking early on punctuation or a pause ≥ 0.4 s), displayed together.
    Each chunk gets a single pop-scale entrance animation; emphasis words within
    the chunk get the accent color while the rest stay in the primary color —
    achieved via inline \\1c override tags per word.

    title: optional one-line headline rendered statically in the upper zone.

    caption_zone_top/bottom: pixel bounds of the caption area. When None the
    legacy crop-mode position (\\pos centred at y=1510) is used.
    """
    # ── zone geometry ────────────────────────────────────────────────────
    if caption_zone_top is not None and caption_zone_bottom is not None:
        cap_cx = canvas_w // 2
        cap_cy = (caption_zone_top + caption_zone_bottom) // 2
        cap_pos = f"\\pos({cap_cx},{cap_cy})"
        cap_alignment = "\\an5"   # centred both axes around the pos point
    else:
        # Legacy: bottom-centred overlay position used in crop mode.
        cap_pos = "\\pos(540,1510)"
        cap_alignment = "\\an2"

    if title_zone_bottom is None:
        title_zone_bottom = canvas_h // 4

    # ── word grouping ────────────────────────────────────────────────────
    visible = [w for w in words if w.end >= start and w.start <= end]
    global_indices = [i for i, w in enumerate(words) if w.end >= start and w.start <= end]

    grp_min = max(1, int(caption.get("caption_group_min", 3)))
    grp_max = max(grp_min, min(8, int(caption.get("caption_group_max", 5))))

    def _should_break(idx: int) -> bool:
        """True if we should end the current chunk before word at idx."""
        if idx <= 0 or idx >= len(visible):
            return False
        # Break on punctuation at end of previous word.
        prev = visible[idx - 1].word.rstrip()
        if prev and prev[-1] in ".!?,;:":
            return True
        # Break on a pause ≥ 0.4 s.
        gap = visible[idx].start - visible[idx - 1].end
        return gap >= 0.4

    groups: list[list[int]] = []   # each inner list: indices into visible[]
    chunk: list[int] = []
    for i, _ in enumerate(visible):
        if chunk and (
            (len(chunk) >= grp_min and _should_break(i)) or
            len(chunk) >= grp_max
        ):
            groups.append(chunk)
            chunk = []
        chunk.append(i)
    if chunk:
        groups.append(chunk)

    # ── build dialogue events ────────────────────────────────────────────
    lines = []
    for g_idx, group_vis_indices in enumerate(groups):
        group = [visible[i] for i in group_vis_indices]
        if not group:
            continue
        line_start = max(0.0, group[0].start - start)
        if g_idx + 1 < len(groups):
            next_group_start = visible[groups[g_idx + 1][0]].start
            line_end = min(end - start, next_group_start - start)
        else:
            line_end = min(end - start, group[-1].end - start + 0.18)

        pop = int(caption.get("pop_scale", 118))
        rotation = ((g_idx * 17) % 5 - 2) if caption.get("jitter", False) else 0

        # Build per-word colored text with inline \\1c override per word.
        word_parts = []
        for local_j, w in enumerate(group):
            vis_idx = group_vis_indices[local_j]
            glob_idx = global_indices[vis_idx] if vis_idx < len(global_indices) else -1

            if emphasis_indices is not None:
                emph = bool(caption.get("highlight_keywords", True)) and glob_idx in emphasis_indices
            else:
                emph = bool(caption.get("highlight_keywords", True)) and is_emphasis_word(w.word)

            color = caption["highlight_color"] if emph else caption["primary_color"]
            word_parts.append(f"{{\\1c{color}}}{ass_escape(w.word)}")

        text_body = " ".join(word_parts)

        # Opening override block: position, border, shadow, entrance animation.
        open_tags = (
            f"{{{cap_alignment}{cap_pos}"
            f"\\bord{caption['outline']}\\shad{caption['shadow']}"
            f"\\fscx{pop}\\fscy{pop}\\frz{rotation}"
            f"\\t(0,110,\\fscx100\\fscy100)}}"
        )
        lines.append(
            f"Dialogue: 0,{ass_time(line_start)},{ass_time(line_end)},"
            f"Viral,,0,0,0,,{open_tags}{text_body}"
        )

    # ── optional title event ─────────────────────────────────────────────
    if title.strip():
        title_cx = canvas_w // 2
        title_cy = (title_zone_top + title_zone_bottom) // 2
        title_tags = (
            f"{{\\an5\\pos({title_cx},{title_cy})"
            f"\\fscx105\\fscy105\\t(0,200,\\fscx100\\fscy100)}}"
        )
        lines.insert(
            0,
            f"Dialogue: 1,{ass_time(0.0)},{ass_time(end - start)},"
            f"Title,,0,0,0,,{title_tags}{ass_escape(title.strip())}"
        )

    # ── header ───────────────────────────────────────────────────────────
    s = caption
    title_font_size = max(48, int(s["font_size"] * 0.72))
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {canvas_w}\nPlayResY: {canvas_h}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Viral,{s['font_name']},{s['font_size']},"
        f"{s['primary_color']},{s['highlight_color']},{s['outline_color']},"
        f"{s['back_color']},-1,0,0,0,100,100,0,0,1,"
        f"{s['outline']},{s['shadow']},2,60,60,{s['margin_v']},1\n"
        f"Style: Title,{s['font_name']},{title_font_size},"
        f"{s['primary_color']},{s['highlight_color']},{s['outline_color']},"
        f"{s['back_color']},-1,0,0,0,100,100,0,0,1,"
        f"{s['outline']},{s['shadow']},5,60,60,60,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")


def export_clip(
    video: Path,
    seg: Segment,
    words: list[Word],
    index: int,
    output: Path,
    cfg: dict,
    tempdir: Path,
    captions: bool = True,
    crop_margin: float | None = None,
    emphasis_indices: set[int] | None = None,
    layout_mode: str | None = None,
    clip_title: str = "",
) -> None:
    """Export one vertical clip.

    layout_mode:
      "fit"  (default) — letterbox: horizontal video centred in portrait canvas,
                          blurred or black fill in the surrounding bands.
      "crop"           — face-tracked crop (legacy behaviour).
    """
    out_w, out_h = 1080, 1920
    mode = layout_mode or cfg.get("layout_mode", "fit")
    fill = cfg.get("background_fill", "blur")
    destination = output / f"clip_{index:02d}.mp4"

    # ── probe source dimensions ───────────────────────────────────────────
    ffprobe = find_binary("ffprobe")
    src_w, src_h = 1920, 1080   # safe defaults
    if ffprobe:
        try:
            r = subprocess.run(
                [ffprobe, "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height",
                 "-of", "csv=p=0", str(video)],
                capture_output=True, text=True,
            )
            parts = r.stdout.strip().split(",")
            if len(parts) == 2:
                src_w, src_h = int(parts[0]), int(parts[1])
        except Exception:
            pass

    print(f"Clip {index}: source {src_w}x{src_h}, layout={mode}, fill={fill}", file=sys.stderr)

    # ── build video filter ────────────────────────────────────────────────
    if mode == "crop":
        margin = float(cfg.get("crop_margin", 0.25) if crop_margin is None else crop_margin)
        crop_x, crop_width, crop_height = detect_crop_region(
            video, seg.start, seg.end - seg.start, out_w, out_h, margin
        )
        seg.crop_x = crop_x
        print(f"Clip {index}: crop {crop_width}x{crop_height} at x={crop_x} (margin {margin:.0%})", file=sys.stderr)
        vf = f"crop=ih*9/16:ih:{crop_x}:0,scale={out_w}:{out_h}:flags=lanczos,setsar=1"
        # In crop mode captions overlay the video — legacy position.
        caption_zone_top = None
        caption_zone_bottom = None
        title_zone_top = 0
        title_zone_bottom = out_h // 5
    else:
        vf, video_y, video_h, upper_h, lower_h = _build_fit_filter(
            src_w, src_h, out_w, out_h, fill
        )
        seg.crop_x = 0

        # Caption zone: lower free space. Leave a small padding (8 %).
        pad = int(lower_h * 0.08)
        caption_zone_top = video_y + video_h + pad
        caption_zone_bottom = out_h - pad
        # Title zone: upper free space, vertically centred.
        title_pad = int(upper_h * 0.1)
        title_zone_top = title_pad
        title_zone_bottom = upper_h - title_pad
        print(
            f"Clip {index}: fit layout — video at y={video_y} h={video_h}, "
            f"title zone 0–{upper_h}, caption zone {caption_zone_top}–{caption_zone_bottom}",
            file=sys.stderr,
        )

    # ── burn captions ─────────────────────────────────────────────────────
    sub_filter: str = ""
    if captions:
        ass = tempdir / f"clip_{index:02d}.ass"
        caption_cfg = dict(cfg["caption"])
        caption_cfg["font_name"] = resolve_caption_font(caption_cfg.get("font_name", "Montserrat ExtraBold"))
        print(f"Clip {index}: caption font → {caption_cfg['font_name']}", file=sys.stderr)
        write_ass(
            ass, words, seg.start, seg.end, caption_cfg,
            emphasis_indices=emphasis_indices,
            title=clip_title,
            canvas_w=out_w, canvas_h=out_h,
            caption_zone_top=caption_zone_top,
            caption_zone_bottom=caption_zone_bottom,
            title_zone_top=title_zone_top,
            title_zone_bottom=title_zone_bottom,
        )
        safe_ass = ass.as_posix().replace("'", "\\'")
        sub_filter = f"subtitles='{safe_ass}'"

    # ── build ffmpeg command ───────────────────────────────────────────────
    # fit/blur mode produces a multi-input filtergraph (bg + fg overlay) that
    # requires -filter_complex.  crop mode and black-fill use a simple chain
    # that can use -vf.  The subtitles filter is appended to the final output
    # in either case.
    is_complex = mode == "fit" and fill == "blur"

    if is_complex:
        # vf already ends with "…,setsar=1"; append subtitles inside the chain.
        fc = vf + (f",{sub_filter}" if captions else "")
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{seg.start:.3f}", "-i", str(video),
            "-t", f"{seg.end - seg.start:.3f}",
            "-filter_complex", fc,
            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart",
            str(destination),
        ]
    else:
        simple_vf = vf + (f",{sub_filter}" if captions else "")
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{seg.start:.3f}", "-i", str(video),
            "-t", f"{seg.end - seg.start:.3f}",
            "-vf", simple_vf,
            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart",
            str(destination),
        ]

    run(cmd)


def main() -> int:
    parser = argparse.ArgumentParser(description="Automatically create vertical short clips from a long video.")
    parser.add_argument("--input", required=True, help="Local video path or YouTube URL (rights-cleared content only).")
    parser.add_argument("--clips", type=int, default=10, help="Number of clips to export (default: 10).")
    parser.add_argument("--output", default="./output", help="Output directory.")
    parser.add_argument("--config", help="YAML configuration file.")
    parser.add_argument("--whisper-model", default="base", help="faster-whisper model, e.g. tiny, base, small.")
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda"], help="Whisper device.")
    parser.add_argument("--compute-type", default="int8", help="Whisper compute type, e.g. int8, float16.")
    parser.add_argument("--no-llm", action="store_true", help="Skip Ollama and use neutral text ratings (offline fallback).")
    parser.add_argument("--keep-temp", action="store_true", help="Keep generated ASS files for debugging.")
    parser.add_argument("--crop-margin", type=float, default=None, help="Subject padding for reframing, from 0.0 (tight) to 0.6 (wide).")
    args = parser.parse_args()
    cfg = load_config(args.config)
    require_binary("ffmpeg")
    output = Path(args.output).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="autoclipper-") as tmp:
        workdir = Path(tmp)
        source = download_youtube(args.input, workdir) if re.match(r"^https?://", args.input) else Path(args.input).expanduser().resolve()
        if not source.exists() or source.suffix.lower() not in VIDEO_EXTENSIONS:
            raise RuntimeError("Input must be an existing mp4/mkv/mov/webm/avi file or a YouTube URL")
        duration = video_duration(source)
        if duration < float(cfg["min_clip_seconds"]):
            raise RuntimeError(f"Video is too short ({duration:.1f}s) for the configured minimum clip length")
        if duration > float(cfg["max_processing_minutes"]) * 60:
            raise RuntimeError(f"Video exceeds the configured processing cap of {cfg['max_processing_minutes']} minutes")
        print(f"Transcribing {source} ({duration/60:.1f} minutes)...", file=sys.stderr)
        words = transcribe(source, args.whisper_model, args.device, args.compute_type)
        candidates = build_candidates(words, duration, cfg)
        if not candidates:
            raise RuntimeError("No candidate segments met the configured clip length range")
        audio_scores(source, candidates, int(cfg["audio_sample_rate"]))
        use_llm = not args.no_llm
        try:
            score_candidates(candidates, cfg, use_llm)
        except RuntimeError as exc:
            print(f"Warning: {exc}\nFalling back to neutral text ratings; audio scoring will still work.", file=sys.stderr)
            score_candidates(candidates, cfg, False)
        selected = select_segments(candidates, max(1, args.clips), float(cfg["min_gap_seconds"]))
        if len(selected) < args.clips:
            print(f"Warning: only {len(selected)} non-overlapping clips could be selected from this video.", file=sys.stderr)
        with tempfile.TemporaryDirectory(prefix="autoclipper-ass-") as ass_tmp:
            ass_dir = Path(ass_tmp)
            for index, seg in enumerate(selected, 1):
                print(f"Exporting clip {index}/{len(selected)} ({seg.start:.1f}s–{seg.end:.1f}s)...", file=sys.stderr)
                export_clip(source, seg, words, index, output, cfg, ass_dir, crop_margin=args.crop_margin)
            if args.keep_temp:
                debug_dir = output / "ass_debug"
                debug_dir.mkdir(exist_ok=True)
                for ass_file in ass_dir.glob("*.ass"):
                    shutil.copy2(ass_file, debug_dir / ass_file.name)
        summary = []
        for index, seg in enumerate(selected, 1):
            text_score = seg.hook * cfg["text_weights"]["hook"] + seg.emotion * cfg["text_weights"]["emotion"] + seg.humor * cfg["text_weights"]["humor"] + seg.quotability * cfg["text_weights"]["quotability"]
            summary.append({"clip": f"clip_{index:02d}.mp4", "start": round(seg.start, 3), "end": round(seg.end, 3), "duration": round(seg.end - seg.start, 3), "transcript": seg.text, "score": round(seg.score, 3), "audio_energy": round(seg.energy, 3), "text_score": round(text_score, 3), "ratings": {"hook_strength": seg.hook, "emotional_peak": seg.emotion, "humor": seg.humor, "quotability": seg.quotability}, "crop_x": seg.crop_x})
        (output / "summary.json").write_text(json.dumps({"source": str(source), "duration": duration, "clips": summary}, indent=2), encoding="utf-8")
    print(f"Done. Wrote {len(selected)} clips and {output / 'summary.json'}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        raise SystemExit(130)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)
