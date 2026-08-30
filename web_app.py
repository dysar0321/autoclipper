"""Local FastAPI interface for manually editing and exporting Autoclipper clips."""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import autoclipper as pipeline

# Load .env if python-dotenv is available — silently skip if not installed.
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env", override=False)
except ImportError:
    pass

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "web_data"
UPLOADS = DATA / "uploads"
JOBS = DATA / "jobs"
for directory in (UPLOADS, JOBS):
    directory.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Autoclipper Local")
app.mount("/media", StaticFiles(directory=str(DATA)), name="media")
app.mount("/static", StaticFiles(directory=str(ROOT / "web_static")), name="static")

sources: dict[str, Path] = {}
jobs: dict[str, dict] = {}
lock = threading.Lock()


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

class SuggestRequest(BaseModel):
    count: int = Field(default=3, ge=1, le=20)
    prompt: str = ""
    whisper_model: Literal["tiny", "base", "small"] = "base"
    caption_preset: Literal["mrbeast", "clean", "yellow"] = "mrbeast"
    crop_margin: float = Field(default=0.25, ge=0, le=0.6)
    use_groq: bool = False
    groq_api_key: str = ""
    layout_mode: Literal["fit", "crop"] = "fit"
    background_fill: Literal["blur", "black"] = "blur"


class ClipRange(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    label: str = ""


class ProcessRequest(BaseModel):
    clips: list[ClipRange] = Field(min_length=1, max_length=20)
    prompt: str = ""
    whisper_model: Literal["tiny", "base", "small"] = "base"
    caption_preset: Literal["mrbeast", "clean", "yellow"] = "mrbeast"
    crop_margin: float = Field(default=0.25, ge=0, le=0.6)
    use_groq: bool = False
    groq_api_key: str = ""
    layout_mode: Literal["fit", "crop"] = "fit"
    background_fill: Literal["blur", "black"] = "blur"
    clip_title: str = ""   # optional headline shown in the upper free zone (fit mode only)


# ---------------------------------------------------------------------------
# Job helpers
# ---------------------------------------------------------------------------

def update(job_id: str, **values: object) -> None:
    with lock:
        jobs[job_id].update(values)
        (JOBS / f"{job_id}.json").write_text(json.dumps(jobs[job_id], indent=2), encoding="utf-8")


def new_job(kind: str, source_id: str, prompt: str) -> str:
    job_id = uuid.uuid4().hex[:12]
    jobs[job_id] = {
        "id": job_id, "kind": kind, "source_id": source_id, "prompt": prompt,
        "state": "queued", "stage": "Waiting", "progress": 0,
        "error": "", "clips": [], "transcription_mode": "",
    }
    update(job_id)
    return job_id


def _resolve_groq_key(request_key: str) -> str:
    """Return the API key: request body wins, then env var, then empty string."""
    return request_key.strip() or os.environ.get("GROQ_API_KEY", "").strip()


# ---------------------------------------------------------------------------
# Caption presets and prompt config
# ---------------------------------------------------------------------------

CAPTION_PRESETS = {
    "mrbeast": {"font_size": 88, "primary_color": "&H00FFFFFF", "highlight_color": "&H0000FF00", "outline": 6, "pop_scale": 118, "words_per_event": 1},
    "clean":   {"font_size": 66, "primary_color": "&H00FFFFFF", "highlight_color": "&H00FFFFFF", "outline": 3, "pop_scale": 105, "words_per_event": 3},
    "yellow":  {"font_size": 88, "primary_color": "&H0000FFFF", "highlight_color": "&H000000FF", "outline": 6, "pop_scale": 118, "words_per_event": 1},
}

# Map Groq parse_prompt color names to ASS hex values (already handled inside
# groq_client, but we also accept them here as a safety net).
_COLOR_MAP = {
    "white":  "&H00FFFFFF",
    "yellow": "&H0000FFFF",
    "green":  "&H0000FF00",
    "red":    "&H000000FF",
    "black":  "&H00000000",
    "blue":   "&H00FF0000",
}


def _apply_groq_prompt_overrides(cfg: dict, captions: bool, parsed: dict) -> tuple[dict, bool]:
    """Merge Groq-parsed settings over the current cfg and captions flag."""
    caption = cfg["caption"]

    if parsed.get("captions_enabled") is False:
        captions = False

    preset = parsed.get("caption_style_preset")
    if preset and preset in CAPTION_PRESETS:
        caption.update(CAPTION_PRESETS[preset])

    for field, key in (("caption_color", "primary_color"), ("highlight_color", "highlight_color")):
        val = parsed.get(field)
        if val:
            caption[key] = _COLOR_MAP.get(val.lower(), val)

    notes = parsed.get("notes", "") or ""
    # Re-run the lightweight keyword pass on the notes field so users can still
    # say "no highlight" inside a structured prompt.
    _apply_keyword_overrides(caption, notes)

    return cfg, captions


def _apply_keyword_overrides(caption: dict, text: str) -> None:
    """Apply simple keyword overrides — used for both raw prompts and Groq notes."""
    t = text.lower()
    if "bold" in t:
        caption["outline"] = 3
    if "yellow" in t:
        caption["primary_color"] = "&H0000FFFF"
    if "no highlight" in t or "no highlight colors" in t:
        caption["highlight_keywords"] = False
    if "shake" in t or "rotation" in t or "jitter" in t:
        caption["jitter"] = True
    if "top of screen" in t or "top captions" in t:
        caption["margin_v"] = 1450


def config_for_prompt(
    prompt: str,
    caption_preset: str = "mrbeast",
    crop_margin: float = 0.25,
    groq_api_key: str = "",
    use_groq: bool = False,
    layout_mode: str = "fit",
    background_fill: str = "blur",
) -> tuple[dict, bool]:
    cfg = copy.deepcopy(pipeline.DEFAULTS)
    cfg["crop_margin"] = crop_margin
    cfg["layout_mode"] = layout_mode
    cfg["background_fill"] = background_fill
    cfg["caption"].update(CAPTION_PRESETS[caption_preset])

    text = prompt.lower()
    captions = not any(phrase in text for phrase in ("no captions", "without captions", "remove captions"))

    # Try Groq structured parsing first when enabled.
    if use_groq and groq_api_key and prompt.strip():
        try:
            import groq_client
            parsed = groq_client.parse_prompt(prompt, groq_api_key)
            if parsed:
                cfg, captions = _apply_groq_prompt_overrides(cfg, captions, parsed)
                return cfg, captions
        except Exception as exc:
            print(f"[groq] config_for_prompt failed: {exc}; falling back to keyword parsing.", flush=True)

    # Keyword / regex fallback (always runs when Groq is off or fails).
    _apply_keyword_overrides(cfg["caption"], prompt)
    return cfg, captions


# ---------------------------------------------------------------------------
# Transcription helper
# ---------------------------------------------------------------------------

def transcribe_for_job(
    job_id: str,
    source: Path,
    model: str,
    groq_api_key: str = "",
    use_groq: bool = False,
) -> tuple[list[pipeline.Word], str]:
    """Transcribe and update job stage. Returns (words, mode)."""
    if use_groq and groq_api_key:
        update(job_id, state="running", stage="Transcribing via Groq Whisper", progress=10)
    else:
        update(job_id, state="running", stage="Transcribing locally (faster-whisper)", progress=10)

    words, mode = pipeline.transcribe_with_groq(
        source, model, "cpu", "int8",
        groq_api_key=groq_api_key if use_groq else "",
    )
    update(job_id, transcription_mode=mode)
    return words, mode


def words_for_segment(words: list[pipeline.Word], start: float, end: float) -> str:
    return " ".join(word.word for word in words if word.end >= start and word.start <= end).strip()


# ---------------------------------------------------------------------------
# Workers
# ---------------------------------------------------------------------------

def suggest_worker(job_id: str, source: Path, request: SuggestRequest) -> None:
    try:
        groq_key = _resolve_groq_key(request.groq_api_key)
        cfg, _ = config_for_prompt(
            request.prompt, request.caption_preset, request.crop_margin,
            groq_api_key=groq_key, use_groq=request.use_groq,
            layout_mode=request.layout_mode, background_fill=request.background_fill,
        )
        words, mode = transcribe_for_job(
            job_id, source, request.whisper_model,
            groq_api_key=groq_key, use_groq=request.use_groq,
        )
        duration = pipeline.video_duration(source)
        update(job_id, stage="Finding candidate moments", progress=45)
        candidates = pipeline.build_candidates(words, duration, cfg)
        pipeline.audio_scores(source, candidates, int(cfg["audio_sample_rate"]))
        update(job_id, stage="Scoring suggestions", progress=65)
        try:
            pipeline.score_candidates(candidates, cfg, True, request.prompt)
        except RuntimeError:
            pipeline.score_candidates(candidates, cfg, False)
        selected = pipeline.select_segments(candidates, request.count, float(cfg["min_gap_seconds"]))
        clips = [
            {"start": round(item.start, 2), "end": round(item.end, 2),
             "label": "Suggested clip", "transcript": item.text, "score": round(item.score, 2)}
            for item in selected
        ]
        update(job_id, state="complete", stage=f"Suggestions ready (transcribed via {mode})", progress=100, clips=clips)
    except Exception as exc:
        update(job_id, state="error", stage="Suggestion failed", error=str(exc))


def process_worker(job_id: str, source: Path, request: ProcessRequest) -> None:
    try:
        groq_key = _resolve_groq_key(request.groq_api_key)
        cfg, captions = config_for_prompt(
            request.prompt, request.caption_preset, request.crop_margin,
            groq_api_key=groq_key, use_groq=request.use_groq,
            layout_mode=request.layout_mode, background_fill=request.background_fill,
        )
        duration = pipeline.video_duration(source)
        if any(item.end > duration or item.start >= item.end for item in request.clips):
            raise RuntimeError("Each clip must be inside the source video and have an end after its start.")

        words, mode = transcribe_for_job(
            job_id, source, request.whisper_model,
            groq_api_key=groq_key, use_groq=request.use_groq,
        )

        output = JOBS / job_id / "output"
        output.mkdir(parents=True, exist_ok=True)
        result_clips: list[dict] = []

        with tempfile.TemporaryDirectory(prefix="autoclipper-web-ass-") as temporary:
            for index, item in enumerate(request.clips, 1):
                progress = 20 + int((index - 1) / len(request.clips) * 75)
                update(job_id, stage=f"Exporting clip {index} of {len(request.clips)} [{mode}]", progress=progress)

                segment = pipeline.Segment(item.start, item.end, words_for_segment(words, item.start, item.end))

                # Ask Groq to identify emphasis words for this clip (one call per clip).
                emphasis_indices: set[int] | None = None
                if captions and request.use_groq and groq_key and segment.text.strip():
                    try:
                        import groq_client
                        result = groq_client.detect_emphasis(segment.text, groq_key)
                        if result:
                            # Convert clip-relative word indices to global word-list indices.
                            clip_words = [w for w in words if w.end >= item.start and w.start <= item.end]
                            global_offset = next(
                                (i for i, w in enumerate(words) if w is clip_words[0]),
                                0,
                            ) if clip_words else 0
                            emphasis_indices = {e["index"] + global_offset for e in result}
                    except Exception as exc:
                        print(f"[groq] detect_emphasis clip {index} failed: {exc}", flush=True)

                pipeline.export_clip(
                    source, segment, words, index, output, cfg, Path(temporary),
                    captions=captions, crop_margin=request.crop_margin,
                    emphasis_indices=emphasis_indices,
                    layout_mode=request.layout_mode,
                    clip_title=request.clip_title,
                )
                result_clips.append({
                    "start": item.start, "end": item.end,
                    "label": item.label or f"Clip {index}",
                    "transcript": segment.text,
                    "file": f"/media/jobs/{job_id}/output/clip_{index:02d}.mp4",
                })

        update(
            job_id, state="complete",
            stage=f"Exports ready (transcribed via {mode})",
            progress=100, clips=result_clips,
        )
    except Exception as exc:
        update(job_id, state="error", stage="Processing failed", error=str(exc))


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/")
def home() -> FileResponse:
    return FileResponse(ROOT / "web_static" / "index.html")


@app.post("/api/upload")
async def upload_source(video: UploadFile = File(...)) -> dict:
    extension = Path(video.filename or "video.mp4").suffix.lower()
    if extension not in pipeline.VIDEO_EXTENSIONS:
        raise HTTPException(400, "Please upload an MP4, MOV, MKV, WebM, or AVI file.")
    source_id = uuid.uuid4().hex[:12]
    path = UPLOADS / f"{source_id}{extension}"
    with path.open("wb") as handle:
        shutil.copyfileobj(video.file, handle)
    try:
        duration = pipeline.video_duration(path)
    except Exception:
        path.unlink(missing_ok=True)
        raise HTTPException(400, "The uploaded file could not be read as a video.")
    sources[source_id] = path
    return {"source_id": source_id, "name": video.filename, "duration": duration, "url": f"/media/uploads/{path.name}"}


def source_or_404(source_id: str) -> Path:
    path = sources.get(source_id)
    if path is None or not path.exists():
        raise HTTPException(404, "Video not found. Upload it again to start a new session.")
    return path


@app.post("/api/sources/{source_id}/suggest")
def suggest(source_id: str, request: SuggestRequest) -> dict:
    job_id = new_job("suggest", source_id, request.prompt)
    threading.Thread(target=suggest_worker, args=(job_id, source_or_404(source_id), request), daemon=True).start()
    return {"job_id": job_id}


@app.post("/api/sources/{source_id}/process")
def process(source_id: str, request: ProcessRequest) -> dict:
    job_id = new_job("process", source_id, request.prompt)
    threading.Thread(target=process_worker, args=(job_id, source_or_404(source_id), request), daemon=True).start()
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str) -> dict:
    if job_id not in jobs:
        raise HTTPException(404, "Job not found")
    return jobs[job_id]


@app.get("/api/jobs/{job_id}/events")
def job_events(job_id: str) -> StreamingResponse:
    def stream():
        while True:
            if job_id not in jobs:
                return
            yield f"data: {json.dumps(jobs[job_id])}\n\n"
            if jobs[job_id]["state"] in {"complete", "error"}:
                return
            time.sleep(1)
    return StreamingResponse(stream(), media_type="text/event-stream")


@app.get("/api/jobs/{job_id}/download-all")
def download_all(job_id: str) -> FileResponse:
    output = JOBS / job_id / "output"
    if not output.exists():
        raise HTTPException(404, "Exports are not ready")
    archive = JOBS / job_id / "autoclipper-clips.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for clip in output.glob("*.mp4"):
            bundle.write(clip, clip.name)
    return FileResponse(archive, filename="autoclipper-clips.zip")
