# Fix Prompt: Letterbox Layout + Multi-Word Captions

Copy this into your coding assistant alongside your current working codebase.

---

## Prompt

Two bugs to fix in the autoclipper pipeline:

### 1. Stop cropping/zooming horizontal source video — use a letterboxed layout instead

The current reframing logic is cropping into the horizontal footage to force it into 9:16, which is cutting off too much and zooming in too tight. Replace this behavior entirely for the default case:

- When the source video is horizontal (16:9) and being exported vertical (9:16), **do not crop or zoom the video at all**. Instead:
  - Place the full, unmodified horizontal video (scaled to fit the vertical canvas width, e.g. 1080px wide) **vertically centered** in the 1920px-tall vertical frame, preserving its original aspect ratio. This leaves two free zones: an **upper free space above the video** and a **lower free space below the video**.
  - Reserve the **upper free space** for an optional title/headline text (e.g. a short hook or clip title, can be set manually or generated via the LLM prompt-parsing step) — this zone should render text if provided, or stay empty/background-only if not.
  - Reserve the **lower free space** for the actual burned-in word-group captions (from fix #2 below) — this is where the karaoke-style caption chunks render, not overlaid on the video itself.
  - Fill the space around/behind the horizontal video block (i.e. the side margins and any residual gap) with either solid black, a subtle blurred/scaled version of the video itself as a background (common in this style), or a solid brand color — make this configurable, default to a blurred background fill since it looks more polished than plain black bars.
- Only fall back to face-tracked cropping if the user explicitly selects a "crop to fill" mode in the UI/settings — make this an explicit toggle (`layout_mode: "fit" | "crop"`), defaulting to `"fit"` (the new letterboxed behavior) rather than defaulting to crop.
- Recalculate the ffmpeg filter chain accordingly: this will involve `scale`, `pad`, and possibly `boxblur` (for the blurred background variant) instead of the current crop-based filter — use `ffmpeg`'s `overlay` filter to composite the (optionally blurred/scaled) background with the properly-scaled foreground video.

### 2. Fix captions showing only one word at a time — group into 3–5 word chunks

Captions are currently rendering one word per frame/event, which is hard to read. Fix the `.ass` caption generator so that:

- Words are grouped into **chunks of 3–5 words** (aim for a natural phrase length — break on punctuation, natural pauses in the Whisper word timestamps, or after ~5 words, whichever comes first) rather than one word per dialogue event.
- Each chunk is displayed together on screen for the duration spanning its first word's start time to its last word's end time.
- Keep the pop/scale animation and emphasis-color highlighting from the earlier viral-caption spec, but apply it **within** each multi-word chunk — i.e. all 3–5 words are visible together, and the emphasized word(s) within that chunk get the accent color/pop treatment while the rest of the chunk stays in the base style. Do not revert to full-sentence-at-once captions — the goal is short, readable phrase groups, not single words and not long sentences.
- Make the group size configurable (e.g. `caption_group_size: 3-5` as a range, or a min/max setting) so it can be tuned without a code change.
- Since captions now render in the dedicated **lower free space** below the centered video (from fix #1) rather than overlaid on the footage, adjust the `.ass` `\pos` tags to target that zone instead of the lower-third-over-video position used previously.
- If a title/headline is set for the clip, render it in the **upper free space** above the video using a separate, distinct style from the bottom captions (e.g. static or a single gentle entrance animation rather than per-word pop, since it's a one-time headline rather than synced dialogue) — keep the two text zones visually distinct so it's clear one is a title and the other is live captions.

### Test plan
- Render one short test clip (10–15 seconds) after each fix and visually confirm before running a full batch:
  - Confirm the horizontal video is NOT cropped/zoomed and sits fully visible, vertically centered in the frame.
  - Confirm the background fill (blur or solid) looks intentional, not like an error state.
  - Confirm the upper free space correctly shows a title when one is set, and stays clean/empty when one isn't.
  - Confirm captions display 3–5 words at a time in the lower free space, update at natural phrase breaks, and don't overlap the video or the title zone.

### Deliverables
- Updated ffmpeg filter chain implementing the fit/letterbox layout as the new default, with crop mode still available as an explicit toggle.
- Updated `.ass` caption generator grouping words into 3–5 word chunks instead of single words, positioned in the new caption zone.
- One test clip confirming both fixes visually before batch processing.

---

## Notes for you (not part of the prompt)
- This layout — horizontal video pinned to the top block, captions in the space below — is a very common and recognizable format for turning horizontal podcast/stream footage into vertical shorts without losing any of the frame, so this should look clean once implemented.
- If your source footage is already vertical or near-square, the "fit" logic should still apply gracefully (little to no background fill needed) — worth testing with one horizontal and one vertical/square source clip to make sure the scaling math holds up both ways.
- The word-grouping fix is unrelated to the Groq integration — it's a bug in the local `.ass` generation logic regardless of whether Whisper timestamps came from Groq or local `faster-whisper`, so this fix should apply cleanly no matter which transcription path is active.
