# Build Prompt: Autoclipper Web App (v2)

Copy this into Claude Code, Cursor, or your coding assistant to upgrade the existing CLI tool into a local web app.

---

## Prompt

Convert the existing `autoclipper` CLI tool into a local web application with a proper UI, running fully on localhost (Flask or FastAPI backend + a simple HTML/JS or React frontend — pick FastAPI + a lightweight React frontend for the best UI flexibility). Keep everything free and local: no paid APIs, no cloud hosting required.

### New requirements to implement

**1. Manual timestamp selection (replace auto-detection as the primary flow)**
- Add a video player in the UI (HTML5 `<video>` tag) that loads the uploaded/selected source file.
- Let the user scrub through the video and mark **in/out points** for each clip — either by:
  - Typing start/end timestamps directly (mm:ss or hh:mm:ss format), or
  - Clicking "Set start" / "Set end" buttons while the video is playing/paused at the desired point.
- Support adding multiple clip ranges in a list (add/remove/reorder), each with an optional label.
- Keep the old auto-detection scoring pipeline (Whisper + audio energy + LLM scoring) as an **optional "Suggest clips" button** — when clicked, it runs the existing detection logic and pre-fills the timestamp list with suggested ranges, which the user can then edit, delete, or add to manually before confirming. Auto-detection should never run silently or replace the user's own picks.

**2. Pre-processing prompt field**
- Add a text input/textarea in the UI, shown before the "Process" button, where the user can type instructions for how this batch of clips should be handled — e.g. caption style ("bold yellow captions"), tone ("keep it punchy, cut dead air"), focus ("prioritize the reaction shots"), or crop behavior ("keep it centered on the left speaker").
- Pass this prompt into the pipeline in two ways:
  - If Ollama/LLM scoring is being used (for auto-suggest or for smart-trimming), inject the user's prompt as additional system context so the LLM's judgment respects it.
  - Use it directly to set caption styling options and reframing behavior where the prompt maps to a concrete setting (e.g. detect keywords like "no captions," "bold," "top of screen" and apply them).
- Store the prompt with the job so it's visible in the job history/summary later.

**3. Web UI / UX**
- Pages/views needed:
  - **Upload/select source**: drag-and-drop or file picker for local video files; optional YouTube URL field using `yt-dlp`.
  - **Clip editor**: video player + timestamp list + "Suggest clips" button + prompt textarea, as described above.
  - **Processing view**: live progress (transcribing → reframing → captioning → exporting), using WebSockets or server-sent events so the user isn't staring at a blank screen — show per-clip progress if possible.
  - **Results view**: grid of the finished clips with inline video preview, individual download buttons, a "download all as zip" button, and the transcript snippet/timestamp shown under each clip.
- Keep the visual design clean and modern — dark mode by default fits this use case well. Use a simple, distinct layout (not a generic Bootstrap template): clear typography, a real color identity, and good empty/loading states.
- Run entirely on localhost (e.g. `uvicorn app:app --reload` on port 8000) — no need for auth or multi-user support since this is for personal use.

**4. Keep everything else from the original spec**
- Local Whisper (`faster-whisper`) transcription with word-level timestamps.
- ffmpeg-based cutting, 16:9→9:16 reframing (OpenCV face tracking with center-crop fallback).
- Burned-in styled captions from Whisper word timestamps via ASS subtitles.
- Local Ollama LLM for optional scoring/suggestions — no paid API required by default, but structure it so a paid API key can optionally be swapped in via a settings panel.
- Export finished clips to a local `output/` folder, downloadable directly from the UI.

### Architecture suggestion
- **Backend**: FastAPI serving both the API and the built frontend. Endpoints for: upload video, run "suggest clips," submit final clip list + prompt for processing, poll/stream job progress, list/download results.
- **Frontend**: React (or plain HTML/JS if you want to avoid a build step) with a video player component, a timestamp editor component, and a results grid.
- **Background processing**: run the actual clipping pipeline in a background task/worker (e.g. FastAPI `BackgroundTasks` or a simple task queue) so the UI stays responsive and can show live progress.
- **Storage**: everything local — uploaded videos, intermediate files, and final clips live in local folders; no database needed beyond a simple JSON/SQLite job log for history.

### Deliverables
- `backend/` (FastAPI app, pipeline code reused/refactored from the original CLI)
- `frontend/` (React app or static HTML/JS)
- `requirements.txt` / `package.json`
- `README.md` with setup + run instructions (`pip install -r requirements.txt`, `npm install && npm run build` if React, then `uvicorn app:app`)
- Reuse as much of the existing working pipeline code as possible — this is a UI/UX and workflow upgrade, not a rewrite of the video processing logic.

---

## Notes for you (not part of the prompt)
- Since you already have a working CLI version, tell your coding assistant to **refactor**, not rewrite — feed it your existing script(s) as context so it wraps the working pipeline in the new API/UI rather than reimplementing transcription/cutting/captioning from scratch. That'll save a lot of debugging time and credits/tokens.
- If you want zero frontend build complexity, plain HTML + vanilla JS (no React) works fine here and is faster to get running — only worth React if you want a snappier, more app-like feel.
- The "Suggest clips" button pattern (auto-detect prefills, user edits) is the cleanest way to keep the AI helpful without taking control away from you, per your request.
