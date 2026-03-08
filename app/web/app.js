/* ================================================================
   Video Downloader – Frontend
   ================================================================ */

// DOM refs
const output = document.getElementById("output");
const statusPill = document.getElementById("status-pill");
const jobIdInput = document.getElementById("job-id-input");
const lastJobButton = document.getElementById("last-job-button");
const lastFileLink = document.getElementById("last-file-link");

// Progress bar
const progressSection = document.getElementById("progress-section");
const progressTitle = document.getElementById("progress-title");
const progressStatus = document.getElementById("progress-status");
const progressFill = document.getElementById("progress-fill");
const progressPercent = document.getElementById("progress-percent");
const progressJobId = document.getElementById("progress-job-id");

// Preview
const previewSection = document.getElementById("preview-section");
const previewKind = document.getElementById("preview-kind");
const previewStage = document.getElementById("preview-stage");
const previewVideo = document.getElementById("preview-video");
const previewAudio = document.getElementById("preview-audio");
const previewActions = document.getElementById("preview-actions");
const previewDownloadLink = document.getElementById("preview-download-link");
const previewMeta = document.getElementById("preview-meta");

// History
const historyEmpty = document.getElementById("history-empty");
const historyList = document.getElementById("history-list");
const clearHistoryButton = document.getElementById("clear-history-button");

const HISTORY_KEY = "video-dl-history";
const activePollers = new Map();

let lastJobId = "";
let lastFileUrl = "";
let historyItems = loadHistory();

// ---- Utilities ----

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function formatDuration(seconds) {
  if (!seconds) return "";
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

function setStatus(label) {
  statusPill.textContent = label;
  statusPill.dataset.state = label;
}

function showJson(data) {
  output.textContent = JSON.stringify(data, null, 2);
}

function rememberJob(data) {
  if (data && data.job_id) {
    lastJobId = data.job_id;
    if (jobIdInput) jobIdInput.value = data.job_id;
  }
  if (data && data.download_url) {
    lastFileUrl = data.download_url;
    lastFileLink.href = data.download_url;
    lastFileLink.classList.remove("hidden");
  }
}

// ---- Progress bar ----

function showProgress(data) {
  if (!data || !data.job_id) return;
  progressSection.classList.remove("hidden");
  progressTitle.textContent = data.title || "Processing...";
  const pct = data.progress_percent || 0;
  progressFill.style.width = pct + "%";
  progressFill.dataset.state = data.status || "";
  progressPercent.textContent = pct + "%";
  progressJobId.textContent = data.job_id;
  progressStatus.textContent = data.status || "queued";
  progressStatus.dataset.state = data.status || "queued";
}

function hideProgress() {
  progressSection.classList.add("hidden");
}

// ---- Preview ----

function updatePreview(fileUrl, item = {}) {
  if (!fileUrl) {
    previewSection.classList.add("hidden");
    previewVideo.classList.add("hidden");
    previewAudio.classList.add("hidden");
    previewVideo.removeAttribute("src");
    previewAudio.removeAttribute("src");
    previewActions.classList.add("hidden");
    previewKind.textContent = "No file";
    previewMeta.innerHTML = "";
    return;
  }

  previewSection.classList.remove("hidden");
  const isAudio = fileUrl.toLowerCase().endsWith(".mp3") || item.output === "mp3";
  previewKind.textContent = isAudio ? "Audio" : "Video";

  if (isAudio) {
    previewAudio.src = fileUrl;
    previewAudio.classList.remove("hidden");
    previewVideo.classList.add("hidden");
    previewVideo.removeAttribute("src");
  } else {
    previewVideo.src = fileUrl;
    previewVideo.classList.remove("hidden");
    previewAudio.classList.add("hidden");
    previewAudio.removeAttribute("src");
  }

  previewActions.classList.remove("hidden");
  previewDownloadLink.href = fileUrl;
  previewMeta.innerHTML = "";
  const chips = [
    item.title,
    item.duration ? formatDuration(item.duration) : "",
    item.output === "mp3" ? "MP3" : "MP4",
    item.expires_at ? `Exp ${new Date(item.expires_at).toLocaleString()}` : "",
  ].filter(Boolean);
  for (const chip of chips) {
    const el = document.createElement("span");
    el.className = "meta-chip";
    el.textContent = chip;
    previewMeta.appendChild(el);
  }
}

// ---- History ----

function loadHistory() {
  try { return JSON.parse(localStorage.getItem(HISTORY_KEY) || "[]"); }
  catch { return []; }
}

function saveHistory() {
  localStorage.setItem(HISTORY_KEY, JSON.stringify(historyItems.slice(0, 20)));
}

function updateHistory(partial) {
  if (!partial || !partial.job_id) return;
  const idx = historyItems.findIndex(i => i.job_id === partial.job_id);
  const next = { created_at: new Date().toISOString(), ...(idx >= 0 ? historyItems[idx] : {}), ...partial };
  if (idx >= 0) historyItems.splice(idx, 1);
  historyItems.unshift(next);
  historyItems = historyItems.slice(0, 20);
  saveHistory();
  renderHistory();
}

function renderHistory() {
  historyList.innerHTML = "";
  historyEmpty.classList.toggle("hidden", historyItems.length > 0);
  for (const item of historyItems) {
    const el = document.createElement("article");
    el.className = "history-item";
    const title = item.title || item.source_url || item.job_id || "Untitled";
    const status = item.status || "unknown";
    const pct = item.progress_percent || 0;
    const dur = item.duration ? formatDuration(item.duration) : "";
    const fmt = item.output === "mp3" ? "MP3" : item.output === "video" ? "MP4" : (item.output || "");
    const time = item.created_at ? new Date(item.created_at).toLocaleString() : "";
    const isActive = ["queued", "processing"].includes(status);
    const showBar = isActive || (status === "completed" && pct < 100);

    let actionsHtml = `<button class="btn-secondary btn-sm" data-action="lookup" data-job-id="${escapeHtml(item.job_id)}">Status</button>`;
    if (item.download_url) {
      actionsHtml += ` <a class="btn-secondary btn-sm btn-link" href="${escapeHtml(item.download_url)}" target="_blank" rel="noreferrer">Download</a>`;
    }
    actionsHtml += ` <button class="btn-ghost btn-sm" data-action="delete" data-job-id="${escapeHtml(item.job_id)}">&#10005;</button>`;

    el.innerHTML = `
      <div class="hist-info">
        <div class="hist-title">${escapeHtml(title)}</div>
        <div class="hist-meta">
          ${fmt ? `<span class="hist-chip">${escapeHtml(fmt)}</span>` : ""}
          ${dur ? `<span class="hist-chip">${escapeHtml(dur)}</span>` : ""}
          ${time ? `<span class="hist-chip">${escapeHtml(time)}</span>` : ""}
        </div>
      </div>
      <span class="hist-status" data-state="${escapeHtml(status)}">${escapeHtml(status)}</span>
      ${showBar ? `<div class="hist-progress"><div class="hist-progress-fill" style="width:${pct}%"></div></div>` : ""}
      <div class="hist-actions">${actionsHtml}</div>
    `;
    historyList.appendChild(el);
  }
}

// ---- API helpers ----

async function getJson(url, options = {}) {
  const r = await fetch(url, options);
  const d = await r.json();
  if (!r.ok && r.status !== 202) throw new Error(d.detail || d.error || "Request failed");
  return d;
}

async function fetchFile(jobId, seed = {}) {
  const fileData = await getJson(`/api/v1/file/${jobId}`);
  const merged = { ...seed, ...fileData };
  showJson(merged);
  rememberJob(merged);
  updatePreview(merged.download_url, merged);
  updateHistory(merged);
  setStatus(merged.status || "completed");
  return merged;
}

function stopPolling(jobId) {
  const h = activePollers.get(jobId);
  if (h) { clearTimeout(h); activePollers.delete(jobId); }
}

async function pollJob(jobId) {
  stopPolling(jobId);
  try {
    const s = await getJson(`/api/v1/status/${jobId}`);
    showJson(s);
    rememberJob(s);
    updateHistory(s);
    showProgress(s);
    setStatus(s.status || "ok");

    if (s.status === "completed") {
      await fetchFile(jobId, s);
      stopPolling(jobId);
      setTimeout(hideProgress, 2000);
      return;
    }
    if (["failed", "expired"].includes(s.status)) {
      updatePreview("", s);
      stopPolling(jobId);
      return;
    }
    activePollers.set(jobId, setTimeout(() => pollJob(jobId), 2000));
  } catch (err) {
    output.textContent = err.message;
    setStatus("error");
  }
}

async function handleJsonRequest(url, options = {}) {
  setStatus("loading");
  lastFileLink.classList.add("hidden");
  updatePreview("");
  const r = await fetch(url, options);
  const d = await r.json();
  showJson(d);
  rememberJob(d);
  updateHistory(d);
  const ok = r.ok || r.status === 202;
  setStatus(ok ? (d.status || "ok") : "error");
  if (!ok) throw new Error(d.detail || d.error || "Request failed");
  return d;
}

// ---- Form handlers ----

document.getElementById("download-url-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.currentTarget);
  hideProgress();
  const data = await handleJsonRequest("/api/v1/download", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url: fd.get("url"), output: fd.get("output") }),
  }).catch(err => { output.textContent = err.message; setStatus("error"); return null; });
  if (data && data.job_id) { showProgress(data); pollJob(data.job_id); }
});

document.getElementById("analyze-url-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.currentTarget);
  await handleJsonRequest("/api/v1/analyze", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url: fd.get("url") }),
  }).catch(err => { output.textContent = err.message; });
});

document.getElementById("analyze-upload-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  await handleJsonRequest("/api/v1/analyze/upload", {
    method: "POST",
    body: new FormData(e.currentTarget),
  }).catch(err => { output.textContent = err.message; });
});

document.getElementById("download-upload-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  hideProgress();
  const data = await handleJsonRequest("/api/v1/download/upload", {
    method: "POST",
    body: new FormData(e.currentTarget),
  }).catch(err => { output.textContent = err.message; setStatus("error"); return null; });
  if (data && data.job_id) { showProgress(data); pollJob(data.job_id); }
});

document.getElementById("job-lookup-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const jobId = String(new FormData(e.currentTarget).get("job_id") || "").trim();
  if (!jobId) return;
  const s = await getJson(`/api/v1/status/${jobId}`).catch(err => {
    output.textContent = err.message; setStatus("error"); return null;
  });
  if (!s) return;
  showJson(s); rememberJob(s); updateHistory(s); setStatus(s.status || "ok");
  if (s.status === "completed") {
    await fetchFile(jobId, s).catch(err => { output.textContent = err.message; setStatus("error"); });
    return;
  }
  showProgress(s);
  pollJob(jobId);
});

// ---- History actions (event delegation) ----

historyList.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-action]");
  if (!btn) return;
  const action = btn.dataset.action;
  const jobId = btn.dataset.jobId;
  if (!jobId) return;

  if (action === "delete") {
    historyItems = historyItems.filter(i => i.job_id !== jobId);
    saveHistory();
    renderHistory();
    return;
  }

  if (action === "lookup") {
    if (jobIdInput) jobIdInput.value = jobId;
    const s = await getJson(`/api/v1/status/${jobId}`).catch(err => {
      output.textContent = err.message; setStatus("error"); return null;
    });
    if (!s) return;
    showJson(s); rememberJob(s); updateHistory(s); setStatus(s.status || "ok");
    if (s.status === "completed") {
      await fetchFile(jobId, s).catch(err => { output.textContent = err.message; setStatus("error"); });
      return;
    }
    showProgress(s);
    pollJob(jobId);
  }
});

clearHistoryButton.addEventListener("click", () => {
  historyItems = [];
  saveHistory();
  renderHistory();
});

// ---- Transcribe tabs ----

document.querySelectorAll(".tab-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
    btn.classList.add("active");
    const panel = document.getElementById(btn.dataset.tab);
    if (panel) panel.classList.add("active");
  });
});

// ---- Transcribe result helpers ----

const transcribeResult = document.getElementById("transcribe-result");
const transcribeLang = document.getElementById("transcribe-lang");
const transcribeDuration = document.getElementById("transcribe-duration");
const transcribeSrt = document.getElementById("transcribe-srt");
const transcribeVtt = document.getElementById("transcribe-vtt");
const transcribeTxt = document.getElementById("transcribe-txt");

function showTranscribeResult(data) {
  if (!data) return;
  transcribeResult.classList.remove("hidden");
  transcribeLang.textContent = data.language ? `Language: ${data.language}` : "";
  transcribeDuration.textContent = data.duration ? `Duration: ${formatDuration(data.duration)}` : "";
  transcribeSrt.href = data.srt_url || "#";
  transcribeSrt.classList.toggle("hidden", !data.srt_url);
  transcribeVtt.href = data.vtt_url || "#";
  transcribeVtt.classList.toggle("hidden", !data.vtt_url);
  transcribeTxt.href = data.txt_url || "#";
  transcribeTxt.classList.toggle("hidden", !data.txt_url);
}

function hideTranscribeResult() {
  transcribeResult.classList.add("hidden");
}

async function pollTranscribeJob(jobId) {
  stopPolling(jobId);
  try {
    const s = await getJson(`/api/v1/status/${jobId}`);
    showJson(s);
    rememberJob(s);
    showProgress(s);
    setStatus(s.status || "ok");

    if (s.status === "completed") {
      // Fetch the transcribe-specific data from file endpoint, but also show SRT links
      const fileData = await getJson(`/api/v1/file/${jobId}`);
      const merged = { ...s, ...fileData };
      showJson(merged);
      // Build SRT/VTT/TXT URLs from the download_url (which is .srt)
      if (merged.download_url) {
        const base = merged.download_url.replace(/\.srt$/, "");
        showTranscribeResult({
          language: s.error_message,  // language stored in error_message field
          duration: s.duration,
          srt_url: merged.download_url,
          vtt_url: base + ".vtt",
          txt_url: base + ".txt",
        });
      }
      stopPolling(jobId);
      setTimeout(hideProgress, 2000);
      return;
    }
    if (["failed", "expired"].includes(s.status)) {
      stopPolling(jobId);
      return;
    }
    activePollers.set(jobId, setTimeout(() => pollTranscribeJob(jobId), 3000));
  } catch (err) {
    output.textContent = err.message;
    setStatus("error");
  }
}

// ---- Transcribe form: from Job ID ----

document.getElementById("transcribe-job-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.currentTarget);
  hideProgress();
  hideTranscribeResult();
  const data = await handleJsonRequest("/api/v1/transcribe", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      job_id: fd.get("job_id"),
      language: fd.get("language") || null,
    }),
  }).catch(err => { output.textContent = err.message; setStatus("error"); return null; });
  if (data && data.job_id) { showProgress(data); pollTranscribeJob(data.job_id); }
});

// ---- Transcribe form: from URL ----

document.getElementById("transcribe-url-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.currentTarget);
  hideProgress();
  hideTranscribeResult();
  const data = await handleJsonRequest("/api/v1/transcribe/url", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      url: fd.get("url"),
      language: fd.get("language") || null,
    }),
  }).catch(err => { output.textContent = err.message; setStatus("error"); return null; });
  if (data && data.job_id) { showProgress(data); pollTranscribeJob(data.job_id); }
});

// ---- Init ----

renderHistory();

if (historyItems[0]?.download_url) {
  rememberJob(historyItems[0]);
  updatePreview(historyItems[0].download_url, historyItems[0]);
}
