/* Autoclipper — web UI controller */
'use strict';

document.addEventListener('DOMContentLoaded', function () {

const $ = id => document.getElementById(id);
const video = $('video');

// ── Utilities ────────────────────────────────────────────────────────────
function time(v) {
  v = Math.max(0, Number(v) || 0);
  return `${String(Math.floor(v / 3600)).padStart(2, '0')}:${String(Math.floor(v / 60) % 60).padStart(2, '0')}:${String(Math.floor(v % 60)).padStart(2, '0')}`;
}
function seconds(s) {
  if (typeof s === 'number') return s;
  return String(s).split(':').map(Number).reduce((n, x) => n * 60 + x, 0);
}

// ── Clip ranges ───────────────────────────────────────────────────────────
function addRange(start = 0, end = 30, label = '') {
  const r = document.createElement('div');
  r.className = 'range';
  r.innerHTML = `<input value="${time(start)}" aria-label="Start"><input value="${time(end)}" aria-label="End"><input value="${label}" placeholder="Label (optional)"><button type="button" aria-label="Remove">×</button>`;
  r.querySelector('button').onclick = () => r.remove();
  $('ranges').append(r);
}
function ranges() {
  return [...document.querySelectorAll('.range')].map(r => {
    const i = r.querySelectorAll('input');
    return { start: seconds(i[0].value), end: seconds(i[1].value), label: i[2].value };
  }).filter(x => x.end > x.start);
}

// ── Groq toggle ───────────────────────────────────────────────────────────
$('useGroq').onchange = e => {
  $('groqFields').hidden = !e.target.checked;
  updateModeBadge();
};
$('groqKey').oninput = updateModeBadge;

function updateModeBadge() {
  const on = $('useGroq').checked;
  const hasKey = $('groqKey').value.trim().startsWith('gsk_');
  const badge = $('modeBadge');
  if (!on) {
    badge.textContent = 'OFF — fully local';
    badge.className = 'modeBadge';
  } else if (!hasKey) {
    badge.textContent = 'ON — paste your key above';
    badge.className = 'modeBadge warn';
  } else {
    badge.textContent = 'ON — Groq active';
    badge.className = 'modeBadge active';
  }
}

// ── Layout / fill toggle ──────────────────────────────────────────────────
let layoutMode = 'fit';
let bgFill = 'blur';

function setLayoutMode(mode) {
  layoutMode = mode;
  document.querySelectorAll('.layoutBtn[data-mode]').forEach(b => {
    b.classList.toggle('active', b.dataset.mode === mode);
  });
  $('fillLabel').hidden = (mode !== 'fit');
  $('cropMarginLabel').hidden = (mode !== 'crop');
}

function setBgFill(fill) {
  bgFill = fill;
  document.querySelectorAll('.layoutBtn[data-fill]').forEach(b => {
    b.classList.toggle('active', b.dataset.fill === fill);
  });
}

document.querySelectorAll('.layoutBtn[data-mode]').forEach(btn => {
  btn.addEventListener('click', function (e) {
    e.preventDefault();
    e.stopPropagation();
    setLayoutMode(this.dataset.mode);
  });
});

document.querySelectorAll('.layoutBtn[data-fill]').forEach(btn => {
  btn.addEventListener('click', function (e) {
    e.preventDefault();
    e.stopPropagation();
    setBgFill(this.dataset.fill);
  });
});

// Set initial state to match HTML defaults
setLayoutMode('fit');
setBgFill('blur');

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
async function upload() {
  const f = $('file').files[0];
  if (!f) return;
  $('uploadStatus').textContent = 'Uploading…';
  const d = new FormData();
  d.append('video', f);
  const r = await fetch('/api/upload', { method: 'POST', body: d });
  const j = await r.json();
  if (!r.ok) { $('uploadStatus').textContent = j.detail; return; }
  sourceId = j.source_id;
  video.src = j.url;
  $('editor').hidden = false;
  $('uploadStatus').textContent = `Ready: ${j.name} (${time(j.duration)})`;
  addRange(0, Math.min(30, j.duration));
}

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
      badge.textContent = j.transcription_mode === 'groq' ? '⚡ Groq' : '💻 Local';
      badge.className = j.transcription_mode === 'groq' ? 'modeBadge active' : 'modeBadge';
    }
    if (j.state === 'complete') { es.close(); done(j); }
    if (j.state === 'error')    { es.close(); alert(j.error); }
  };
}

// ── Controls ──────────────────────────────────────────────────────────────
let sourceId = null, pendingStart = null;

$('file').onchange = upload;
video.ontimeupdate = () => $('clock').textContent = time(video.currentTime);
$('setStart').onclick = () => { pendingStart = video.currentTime; };
$('setEnd').onclick = () => {
  if (pendingStart !== null) { addRange(pendingStart, video.currentTime); pendingStart = null; }
};
$('add').onclick = () => addRange(video.currentTime, Math.min(video.duration, video.currentTime + 30));
$('cropMargin').oninput = e => {
  const v = Number(e.target.value);
  $('cropLabel').textContent = `${v < 0.15 ? 'Tight' : v > 0.4 ? 'Wide' : 'Balanced'} (${Math.round(v * 100)}%)`;
};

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
        <video controls src="${c.file}"></video>
        <strong>${c.label}</strong>
        <p>${time(c.start)} – ${time(c.end)}<br>${c.transcript || 'No transcript available.'}</p>
        <a class="button" href="${c.file}" download>Download</a>
      </article>`
    ).join('');
  });
};

}); // end DOMContentLoaded
