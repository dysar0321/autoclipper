/* Autoclipper — web UI controller */
'use strict';

document.addEventListener('DOMContentLoaded', function () {

const $ = id => document.getElementById(id);
const video = $('video');
const CLIP_COLORS = ['var(--clip-1)', 'var(--clip-2)', 'var(--clip-3)', 'var(--clip-4)', 'var(--clip-5)'];

// ── Utilities ────────────────────────────────────────────────────────────
function time(v) {
  v = Math.max(0, Number(v) || 0);
  return `${String(Math.floor(v / 3600)).padStart(2, '0')}:${String(Math.floor(v / 60) % 60).padStart(2, '0')}:${String(Math.floor(v % 60)).padStart(2, '0')}`;
}
function seconds(s) {
  if (typeof s === 'number') return s;
  return String(s).split(':').map(Number).reduce((n, x) => n * 60 + x, 0);
}
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
const duration = () => (isFinite(video.duration) && video.duration > 0 ? video.duration : 0);
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

// ── Clip ranges (the list is the source of truth; the timeline mirrors it) ──
let selectedRange = null;

function addRange(start = 0, end = 30, label = '') {
  const r = document.createElement('div');
  r.className = 'range';
  r.innerHTML =
    `<span class="swatch"></span>` +
    `<input class="label" value="${esc(label)}" placeholder="Clip label" aria-label="Label">` +
    `<input class="start" value="${time(start)}" aria-label="Start">` +
    `<input class="end" value="${time(end)}" aria-label="End">` +
    `<button type="button" class="remove" aria-label="Remove clip">` +
    `<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg></button>`;
  r.querySelector('.remove').onclick = () => {
    if (selectedRange === r) selectedRange = null;
    r.remove();
    refresh();
  };
  r.addEventListener('focusin', () => selectRange(r));
  r.querySelectorAll('input').forEach(i => i.addEventListener('input', refresh));
  $('ranges').append(r);
  selectRange(r);
  return r;
}

function rangeEls() { return [...document.querySelectorAll('#ranges .range')]; }

function readRange(r) {
  return {
    label: r.querySelector('.label').value,
    start: seconds(r.querySelector('.start').value),
    end: seconds(r.querySelector('.end').value),
  };
}

function ranges() {
  return rangeEls().map(readRange).filter(x => x.end > x.start);
}

function selectRange(r) {
  selectedRange = r;
  refresh();
}

// ── Timeline ──────────────────────────────────────────────────────────────
function renderRuler() {
  const d = duration();
  $('ruler').innerHTML = [0, .25, .5, .75, 1].map(f => `<span>${time(d * f).replace(/^00:/, '')}</span>`).join('');
  $('duration').textContent = time(d);
}

function renderTimeline() {
  const d = duration();
  const track = $('trackClips');
  track.innerHTML = '';
  rangeEls().forEach((r, i) => {
    const c = CLIP_COLORS[i % CLIP_COLORS.length];
    r.style.setProperty('--c', c);
    r.classList.toggle('selected', r === selectedRange);
    if (!d) return;
    const { start, end, label } = readRange(r);
    if (!(end > start)) return;
    const el = document.createElement('div');
    el.className = 'tClip' + (r === selectedRange ? ' selected' : '');
    el.style.setProperty('--c', c);
    el.style.left = `${(start / d) * 100}%`;
    el.style.width = `${((end - start) / d) * 100}%`;
    el.innerHTML = `<i class="tHandle l" data-edge="start"></i><span>${esc(label || `Clip ${i + 1}`)}</span><i class="tHandle r" data-edge="end"></i>`;
    el.addEventListener('pointerdown', e => startDrag(e, r, e.target.dataset.edge || 'move'));
    track.append(el);
  });
}

function renderPlayhead() {
  const d = duration();
  $('playhead').style.left = d ? `${(video.currentTime / d) * 100}%` : '0';
  $('clock').textContent = time(video.currentTime);
}

function startDrag(e, r, mode) {
  e.preventDefault();
  e.stopPropagation();
  selectRange(r);
  const rect = $('track').getBoundingClientRect();
  const d = duration();
  const orig = readRange(r);
  const x0 = e.clientX;
  const move = ev => {
    const dt = ((ev.clientX - x0) / rect.width) * d;
    let { start, end } = orig;
    if (mode === 'start') start = clamp(orig.start + dt, 0, orig.end - 1);
    else if (mode === 'end') end = clamp(orig.end + dt, orig.start + 1, d);
    else {
      const len = orig.end - orig.start;
      start = clamp(orig.start + dt, 0, d - len);
      end = start + len;
    }
    r.querySelector('.start').value = time(start);
    r.querySelector('.end').value = time(end);
    video.currentTime = mode === 'end' ? end : start;
    renderTimeline();
  };
  const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up); };
  window.addEventListener('pointermove', move);
  window.addEventListener('pointerup', up);
}

$('track').addEventListener('pointerdown', e => {
  const d = duration();
  if (!d) return;
  const rect = $('track').getBoundingClientRect();
  video.currentTime = clamp((e.clientX - rect.left) / rect.width, 0, 1) * d;
});

// ── Output preview (9:16) ─────────────────────────────────────────────────
const canvas = $('previewCanvas');
const ctx = canvas.getContext('2d');

function drawPreview() {
  const W = canvas.width, H = canvas.height;
  ctx.fillStyle = '#000';
  ctx.fillRect(0, 0, W, H);
  const vw = video.videoWidth, vh = video.videoHeight;
  if (!vw || !vh) return;
  if (layoutMode === 'crop') {
    // Centre crop as a stand-in for face tracking.
    const s = Math.max(W / vw, H / vh);
    ctx.drawImage(video, (W - vw * s) / 2, (H - vh * s) / 2, vw * s, vh * s);
    return;
  }
  if (bgFill === 'blur') {
    const s = Math.max(W / vw, H / vh);
    ctx.save();
    ctx.filter = 'blur(14px) brightness(.6)';
    ctx.drawImage(video, (W - vw * s) / 2, (H - vh * s) / 2, vw * s, vh * s);
    ctx.restore();
  }
  const s = W / vw;
  ctx.drawImage(video, 0, (H - vh * s) / 2, W, vh * s);
}

function renderPreviewText() {
  $('previewTitle').textContent = layoutMode === 'fit' ? $('clipTitle').value.trim() : '';
  $('phone').className = `phone preset-${$('captionPreset').value}`;
}

let raf = null;
function loop() {
  drawPreview();
  renderPlayhead();
  raf = video.paused ? null : requestAnimationFrame(loop);
}

function refresh() {
  renderTimeline();
  renderPlayhead();
  renderPreviewText();
  drawPreview();
  const n = ranges().length;
  $('process').disabled = !sourceId || !n;
  $('processLabel').textContent = n ? `Export ${n} clip${n === 1 ? '' : 's'}` : 'Export clips';
}

// ── Segmented controls and caption cards backed by hidden selects ────────
document.querySelectorAll('[data-target]').forEach(group => {
  const select = $(group.dataset.target);
  const sync = () => group.querySelectorAll('button').forEach(b => b.classList.toggle('active', b.dataset.value === select.value));
  group.querySelectorAll('button').forEach(b => b.addEventListener('click', () => { select.value = b.dataset.value; sync(); refresh(); }));
  sync();
});

// ── Settings drawer + Groq ────────────────────────────────────────────────
$('openSettings').onclick = () => $('settings').showModal();
$('closeSettings').onclick = () => $('settings').close();
$('settings').addEventListener('click', e => { if (e.target === $('settings')) $('settings').close(); });

$('useGroq').onchange = e => {
  $('groqFields').hidden = !e.target.checked;
  updateModeBadge();
};
$('groqKey').oninput = updateModeBadge;

function updateModeBadge() {
  const on = $('useGroq').checked;
  const hasKey = $('groqKey').value.trim().startsWith('gsk_');
  const badge = $('modeBadge');
  const text = badge.querySelector('b');
  if (!on) {
    text.textContent = 'Fully local';
    badge.className = 'modeBadge active';
  } else if (!hasKey) {
    text.textContent = 'Groq: add your key';
    badge.className = 'modeBadge warn';
  } else {
    text.textContent = 'Groq on';
    badge.className = 'modeBadge active';
  }
}
updateModeBadge();

// ── Layout / fill toggle ──────────────────────────────────────────────────
let layoutMode = 'fit';
let bgFill = 'blur';

function setLayoutMode(mode) {
  layoutMode = mode;
  document.querySelectorAll('.layoutBtn[data-mode]').forEach(b => b.classList.toggle('active', b.dataset.mode === mode));
  $('fillLabel').hidden = (mode !== 'fit');
  $('cropMarginLabel').hidden = (mode !== 'crop');
  refresh();
}

function setBgFill(fill) {
  bgFill = fill;
  document.querySelectorAll('.layoutBtn[data-fill]').forEach(b => b.classList.toggle('active', b.dataset.fill === fill));
  refresh();
}

document.querySelectorAll('.layoutBtn[data-mode]').forEach(btn => btn.addEventListener('click', () => setLayoutMode(btn.dataset.mode)));
document.querySelectorAll('.layoutBtn[data-fill]').forEach(btn => btn.addEventListener('click', () => setBgFill(btn.dataset.fill)));

// ── Options payload ───────────────────────────────────────────────────────
function options() {
  return {
    prompt:          $('prompt').value,
    whisper_model:   $('model').value,
    caption_preset:  $('captionPreset').value,
    crop_margin:     Number($('cropMargin').value),
    use_groq:        $('useGroq').checked,
    groq_api_key:    $('groqKey').value.trim(),
    layout_mode:     layoutMode,
    background_fill: bgFill,
    clip_title:      $('clipTitle').value.trim(),
  };
}

// ── Upload ────────────────────────────────────────────────────────────────
let sourceId = null, pendingStart = null;

async function upload(f) {
  if (!f) return;
  $('upload').hidden = false;
  $('editor').hidden = true;
  $('uploadStatus').textContent = `Uploading ${f.name}…`;
  const d = new FormData();
  d.append('video', f);
  const r = await fetch('/api/upload', { method: 'POST', body: d });
  const j = await r.json();
  if (!r.ok) { $('uploadStatus').textContent = j.detail; return; }
  sourceId = j.source_id;
  video.src = j.url;
  $('upload').hidden = true;
  $('editor').hidden = false;
  $('sourceName').textContent = `${j.name} · ${time(j.duration)}`;
  $('sourceName').title = 'Replace video';
  $('ranges').innerHTML = '';
  selectedRange = null;
  addRange(0, Math.min(30, j.duration));
}

$('file').onchange = () => upload($('file').files[0]);
$('sourceName').onclick = () => $('file').click();

const drop = document.querySelector('.drop');
drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('dragging'); });
drop.addEventListener('dragleave', () => drop.classList.remove('dragging'));
drop.addEventListener('drop', e => {
  e.preventDefault();
  drop.classList.remove('dragging');
  upload(e.dataTransfer.files[0]);
});

// ── Job progress watcher ──────────────────────────────────────────────────
function watch(jobId, done) {
  $('progress').hidden = false;
  $('progressMode').textContent = '';
  const es = new EventSource(`/api/jobs/${jobId}/events`);
  es.onmessage = e => {
    const j = JSON.parse(e.data);
    $('stage').textContent = j.stage;
    $('bar').style.width = `${j.progress}%`;
    $('detail').textContent = j.error || `${j.progress}%`;
    if (j.transcription_mode) {
      const badge = $('progressMode');
      badge.textContent = j.transcription_mode === 'groq' ? 'Groq' : 'Local';
      badge.className = j.transcription_mode === 'groq' ? 'pill active' : 'pill';
    }
    if (j.state === 'complete') { es.close(); done(j); }
    if (j.state === 'error')    { es.close(); alert(j.error); $('progress').hidden = true; }
  };
}

// ── Player controls ───────────────────────────────────────────────────────
function togglePlay() { video.paused ? video.play() : video.pause(); }
function markStart() {
  pendingStart = video.currentTime;
  const d = duration();
  $('pendingMark').hidden = !d;
  if (d) $('pendingMark').style.left = `${(pendingStart / d) * 100}%`;
}
function markEnd() {
  if (pendingStart === null) return;
  const a = Math.min(pendingStart, video.currentTime), b = Math.max(pendingStart, video.currentTime);
  if (b > a) addRange(a, b);
  pendingStart = null;
  $('pendingMark').hidden = true;
}

$('playPause').onclick = togglePlay;
video.onclick = togglePlay;
video.onplay = () => { $('playPause').classList.add('playing'); $('playPause').setAttribute('aria-label', 'Pause'); if (!raf) loop(); };
video.onpause = () => { $('playPause').classList.remove('playing'); $('playPause').setAttribute('aria-label', 'Play'); };
video.ontimeupdate = renderPlayhead;
video.onseeked = refresh;
video.onloadedmetadata = () => { renderRuler(); refresh(); };
video.onloadeddata = drawPreview;

$('setStart').onclick = markStart;
$('setEnd').onclick = markEnd;
$('add').onclick = () => addRange(video.currentTime, Math.min(duration() || video.currentTime + 30, video.currentTime + 30));
$('clipTitle').oninput = renderPreviewText;
$('cropMargin').oninput = e => {
  const v = Number(e.target.value);
  $('cropLabel').textContent = `${v < 0.15 ? 'Tight' : v > 0.4 ? 'Wide' : 'Balanced'} (${Math.round(v * 100)}%)`;
};

document.addEventListener('keydown', e => {
  if ($('editor').hidden || e.target.closest('input, textarea, select, dialog')) return;
  if (e.key === 'i' || e.key === 'I') markStart();
  else if (e.key === 'o' || e.key === 'O') markEnd();
  else if (e.key === ' ') { e.preventDefault(); togglePlay(); }
});

// ── Suggest ───────────────────────────────────────────────────────────────
$('suggest').onclick = async () => {
  if (!sourceId) return;
  const r = await fetch(`/api/sources/${sourceId}/suggest`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ count: 3, ...options() }),
  });
  watch((await r.json()).job_id, j => {
    $('ranges').innerHTML = '';
    selectedRange = null;
    j.clips.forEach(c => addRange(c.start, c.end, c.label));
    $('progress').hidden = true;
  });
};

// ── Process ───────────────────────────────────────────────────────────────
$('process').onclick = async () => {
  if (!sourceId || !ranges().length) return alert('Add at least one valid range.');
  const r = await fetch(`/api/sources/${sourceId}/process`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ clips: ranges(), ...options() }),
  });
  watch((await r.json()).job_id, j => {
    $('progress').hidden = true;
    $('results').hidden = false;
    $('zip').href = `/api/jobs/${j.id}/download-all`;
    $('resultGrid').innerHTML = j.clips.map(c =>
      `<article class="clip">
        <video controls preload="metadata" src="${esc(c.file)}"></video>
        <strong>${esc(c.label)}</strong>
        <p>${time(c.start)} – ${time(c.end)} · ${esc(c.transcript || 'No transcript available.')}</p>
        <a class="btn" href="${esc(c.file)}" download>Download</a>
      </article>`
    ).join('');
    $('results').scrollIntoView({ behavior: 'smooth' });
  });
};

renderRuler();
refresh();

}); // end DOMContentLoaded
