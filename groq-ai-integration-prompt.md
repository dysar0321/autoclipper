# Integration Prompt: Add Groq AI to Autoclipper

Copy this into your coding assistant alongside your current working codebase (apply after the crop-fix + viral captions upgrade).

---

## Prompt

Integrate the Groq API (using a user-supplied `GROQ_API_KEY`) into the autoclipper pipeline to replace/augment three specific steps. Keep everything else (ffmpeg cutting, cropping, ASS caption rendering, animation) exactly as-is — this is an AI-swap for specific steps, not a rewrite.

### 1. Transcription via Groq Whisper
- Replace the local `faster-whisper` call with a call to Groq's `whisper-large-v3` (or `whisper-large-v3-turbo` for speed) model via their `/openai/v1/audio/transcriptions` endpoint.
- Request **word-level timestamps** (Groq supports `timestamp_granularities=["word"]` in verbose JSON response format) — this is critical, the whole caption/karaoke system depends on word-level timing.
- Keep `faster-whisper` as a local fallback: if no `GROQ_API_KEY` is set, or the API call fails/times out, fall back to the existing local transcription path automatically. Log which path was used.
- Handle Groq's file size/duration limits — chunk the audio if the source exceeds their per-request limit, transcribe each chunk, then merge the word timestamps back into one continuous timeline (offsetting timestamps by each chunk's start time).

### 2. Prompt parsing into structured settings
- Take the user's free-text pre-processing prompt (e.g. "bold yellow captions, cut dead air, keep it centered on the left speaker") and send it to a Groq-hosted Llama model (e.g. `llama-3.1-8b-instant` for speed, or `llama-3.3-70b-versatile` for better instruction-following) with a system prompt instructing it to return **strict JSON only**, matching a fixed schema, e.g.:
```json
{
  "caption_style_preset": "MrBeast Bold | Clean Minimal | Yellow Pop | custom",
  "caption_color": "hex or named color, null if not specified",
  "highlight_color": "hex or named color, null if not specified",
  "trim_silence": true,
  "crop_focus": "auto | left_speaker | right_speaker | center",
  "pacing": "punchy | normal | relaxed",
  "captions_enabled": true,
  "notes": "any instruction that doesn't map to a known field, passed through as free text"
}
```
- Parse the returned JSON (strip markdown code fences if present, wrap in try/catch), validate it against the schema, and merge it over the selected caption preset defaults — the LLM output should override only the fields the user actually mentioned; anything not addressed in the prompt should keep the preset's default rather than being overwritten with a guess.
- If the Groq call fails or returns invalid JSON, fall back to the existing keyword/regex parsing so the pipeline never breaks because of an API hiccup.

### 3. Emphasis-word detection for captions
- For each clip's transcript segment, send the text to Groq (same Llama model as above) with a prompt asking it to identify which words should be visually emphasized in viral-style captions — the punchline, the surprising number, the emotionally loaded word, the payoff — similar to how a human editor would choose which word to punch up.
- Ask for the response as a JSON list of word indices or exact word matches (with their position in the sentence, to handle repeated words correctly), e.g.:
```json
{"emphasis_words": [{"word": "insane", "index": 7}, {"word": "$50,000", "index": 12}]}
```
- Feed this into the existing `.ass` caption generator so those specific words get the accent color/scale-pop treatment, replacing (or supplementing) the current ALL-CAPS/number-only detection logic.
- Cap this to one Groq call per clip (not per word) to keep latency and usage reasonable.

### 4. Config & UI
- Add a settings field in the web UI for the user to paste their `GROQ_API_KEY` (stored locally only, e.g. in a local `.env` file or local config — never sent anywhere except Groq's API).
- Add a toggle: "Use Groq AI" (on/off) — when off, the pipeline runs 100% locally as before (local Whisper, regex prompt parsing, ALL-CAPS emphasis detection). This keeps the tool fully functional and free even without a key.
- Show which mode is active in the processing view (e.g. "Transcribing via Groq" vs "Transcribing locally") so it's clear what's happening and easy to debug.
- Log Groq API errors clearly (auth failure, rate limit, timeout) with a user-facing message rather than a silent failure or crash.

### Implementation notes
- Wrap all three Groq calls in a small `groq_client.py` module with clear functions: `transcribe(audio_path) -> word_timestamps`, `parse_prompt(user_prompt, preset_defaults) -> settings_dict`, `detect_emphasis(segment_text) -> emphasis_words`. Keep them isolated so any one of the three can fail independently without breaking the others.
- Respect Groq's current rate limits for the free tier — add basic retry-with-backoff on 429s, and batch/space out calls if processing many clips in one job.
- Test each of the three integrations independently on a single short clip before running a full batch, so a bad API response doesn't burn through a whole job's processing time.

### Deliverables
- `groq_client.py` with the three functions above, plus local fallbacks for each.
- Updated pipeline code calling into `groq_client.py` where appropriate, controlled by the "Use Groq AI" toggle.
- Settings UI for the API key + toggle.
- One test run comparing local-only mode vs Groq-enabled mode on the same clip, confirming captions/timing/emphasis look correct in both.

---

## Notes for you (not part of the prompt)
- Keep the local fallback wired in for real, not just as a stub — Groq's free tier has real rate limits, and you don't want the whole tool to break the moment you hit them mid-batch.
- Start by testing transcription alone before layering in the prompt-parsing and emphasis-detection calls — that's the highest-value swap and the easiest to verify (just compare a Groq transcript to a local Whisper transcript on the same clip).
- Since this is personal use, storing the API key in a local `.env` file is fine — just make sure it's in your `.gitignore` if you ever push this to GitHub.
