import { isYouTubeUrl } from '../shared/classify';
import { displayBaseName, directDownloadName } from '../shared/filename';
import { formatBitrate, formatBytes, formatDuration, formatResolution, formatSpeed } from '../shared/format';
import type { DirectEntry, StartJobRequest } from '../shared/messages';
import { scanPageVideos } from '../shared/scan';
import type { DashAnalysis, DomVideo, HlsAnalysis, Job, MediaCandidate } from '../shared/types';

const app = document.getElementById('app')!;

interface SpeedSample {
  bytes: number;
  t: number;
  speed?: number;
}

interface PopupState {
  tabId?: number;
  pageUrl: string;
  pageTitle: string;
  loading: boolean;
  notice?: string;
  candidates: MediaCandidate[];
  openIdx: number | null;
  selected: Record<string, string>;
  startErrors: Record<string, string>;
  starting: Record<string, boolean>;
  jobs: Job[];
  direct: DirectEntry[];
  directInfo: Record<number, chrome.downloads.DownloadItem>;
  speeds: Map<string, SpeedSample>;
  showPermissions: boolean;
}

const state: PopupState = {
  pageUrl: '',
  pageTitle: '',
  loading: true,
  candidates: [],
  openIdx: null,
  selected: {},
  startErrors: {},
  starting: {},
  jobs: [],
  direct: [],
  directInfo: {},
  speeds: new Map(),
  showPermissions: false,
};

const KIND_LABEL: Record<string, string> = { mp4: 'MP4', webm: 'WebM', hls: 'HLS', dash: 'DASH' };

function bg<T = any>(message: unknown): Promise<T> {
  return chrome.runtime.sendMessage(message) as Promise<T>;
}

function esc(value: unknown): string {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => {
    switch (ch) {
      case '&': return '&amp;';
      case '<': return '&lt;';
      case '>': return '&gt;';
      case '"': return '&quot;';
      default: return '&#39;';
    }
  });
}

function isWebPage(): boolean {
  return /^https?:/i.test(state.pageUrl) && state.tabId != null;
}

function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return '';
  }
}

// ---------- speed sampling (bytes delta between polls) ----------

function speedFor(key: string, bytes: number): number {
  const now = performance.now();
  const prev = state.speeds.get(key);
  if (!prev || bytes < prev.bytes) {
    state.speeds.set(key, { bytes, t: now, speed: prev?.speed });
    return prev?.speed ?? 0;
  }
  const dt = (now - prev.t) / 1000;
  if (dt < 0.25) return prev.speed ?? 0;
  const instant = (bytes - prev.bytes) / dt;
  const speed = prev.speed ? prev.speed * 0.6 + instant * 0.4 : instant;
  state.speeds.set(key, { bytes, t: now, speed });
  return speed;
}

// ---------- actions ----------

async function injectScan(tabId: number): Promise<DomVideo[]> {
  try {
    const results = await chrome.scripting.executeScript({ target: { tabId }, func: scanPageVideos });
    return (results?.[0]?.result as { items?: DomVideo[] } | undefined)?.items ?? [];
  } catch {
    return [];
  }
}

async function loadCandidates(): Promise<void> {
  if (state.tabId == null) return;
  const domItems = await injectScan(state.tabId);
  try {
    const resp = await bg<{ candidates?: MediaCandidate[] }>({
      type: 'getTabMedia',
      tabId: state.tabId,
      domItems,
      pageTitle: state.pageTitle,
    });
    state.candidates = resp?.candidates ?? [];
  } catch {
    state.candidates = [];
  }
}

async function rescan(): Promise<void> {
  state.loading = true;
  state.openIdx = null;
  render();
  await loadCandidates();
  state.loading = false;
  render();
  void poll();
}

async function downloadDirect(c: MediaCandidate): Promise<void> {
  if (state.starting[c.url]) return;
  state.starting[c.url] = true;
  delete state.startErrors[c.url];
  renderMedia();
  try {
    const filename = directDownloadName(c.name, c.kind === 'webm' ? 'webm' : 'mp4', state.pageTitle);
    const id = await chrome.downloads.download({ url: c.url, filename, saveAs: false });
    await bg({ type: 'trackDownload', id, name: filename });
    await poll();
  } catch (e) {
    state.startErrors[c.url] = e instanceof Error ? e.message : String(e);
  } finally {
    state.starting[c.url] = false;
    renderMedia();
  }
}

async function startStream(c: MediaCandidate, variant: string | undefined): Promise<void> {
  if (state.starting[c.url]) return;
  state.starting[c.url] = true;
  delete state.startErrors[c.url];
  renderMedia();
  try {
    const request: StartJobRequest =
      c.kind === 'hls'
        ? { kind: 'hls', url: c.url, variantUrl: variant, rawName: c.name, pageTitle: state.pageTitle }
        : { kind: 'dash', url: c.url, repId: String(variant ?? ''), rawName: c.name, pageTitle: state.pageTitle };
    const resp = await bg<{ ok?: boolean; error?: string }>({ type: 'startJob', request });
    if (!resp?.ok) {
      state.startErrors[c.url] = resp?.error ?? 'Could not start the download';
    } else {
      state.openIdx = null;
      await poll();
    }
  } catch (e) {
    state.startErrors[c.url] = e instanceof Error ? e.message : String(e);
  } finally {
    state.starting[c.url] = false;
    renderMedia();
  }
}

let polling = false;

async function poll(): Promise<void> {
  if (polling) return;
  polling = true;
  try {
    const [jobsResp, directResp] = await Promise.all([
      bg<{ jobs?: Job[] }>({ type: 'getJobs' }).catch(() => ({ jobs: [] })),
      bg<{ items?: DirectEntry[] }>({ type: 'getDirectDownloads' }).catch(() => ({ items: [] })),
    ]);
    state.jobs = jobsResp?.jobs ?? [];
    const entries = directResp?.items ?? [];
    const found = await Promise.all(
      entries.map((e) => chrome.downloads.search({ id: e.id }).catch(() => [] as chrome.downloads.DownloadItem[])),
    );
    const info: Record<number, chrome.downloads.DownloadItem> = {};
    const keep: DirectEntry[] = [];
    for (let i = 0; i < entries.length; i++) {
      const entry = entries[i];
      const item = found[i]?.[0];
      if (!item) continue;
      if (item.state === 'complete') {
        void bg({ type: 'untrackDownload', id: entry.id });
        continue;
      }
      info[entry.id] = item;
      keep.push(entry);
    }
    state.direct = keep;
    state.directInfo = info;
    renderDownloads();
  } finally {
    polling = false;
  }
}

// ---------- rendering ----------

function headerHtml(): string {
  return `<header>
    <img class="logo" src="${chrome.runtime.getURL('icons/icon48.png')}" alt="" width="30" height="30" />
    <div class="titles">
      <h1>Video Download Helper</h1>
      <div class="host">${esc(hostOf(state.pageUrl))}</div>
    </div>
    <button class="icon-btn" data-action="rescan" title="Scan this page again" aria-label="Rescan">
      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/></svg>
    </button>
  </header>`;
}

const PERMISSIONS: [string, string][] = [
  ['webRequest', 'Passively observes network responses to spot media URLs, MIME types and sizes. It cannot block or modify requests.'],
  ['Host access (http/https)', 'Lets the extension see those requests and fetch playlists/segments from the media server when you ask it to download.'],
  ['scripting', 'Runs a one-time scan of <video>/<source> tags in the active tab when you open the popup.'],
  ['downloads', 'Saves the files you ask for through Chrome’s download manager.'],
  ['storage', 'Keeps the per-tab media list and job state in session storage only.'],
  ['offscreen', 'Hosts the bundled ffmpeg.wasm worker that merges HLS/DASH segments. It works fully offline.'],
];

function permsHtml(): string {
  return `<ul class="perms">${PERMISSIONS.map(([name, why]) => `<li><b>${esc(name)}</b><span>${esc(why)}</span></li>`).join('')}</ul>`;
}

function footerHtml(): string {
  return `<footer>
    <div class="foot-row">
      <span class="privacy">
        <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>
        Nothing is uploaded anywhere. No analytics, no remote code.
      </span>
      <button class="link" data-action="toggle-perms">${state.showPermissions ? 'Hide permissions' : 'Permissions'}</button>
    </div>
    ${state.showPermissions ? permsHtml() : ''}
  </footer>`;
}

function variantLabel(v: { height?: number; width?: number; bandwidth?: number }, id?: string): string {
  const parts: string[] = [];
  if (v.height) parts.push(`${v.height}p`);
  else if (id) parts.push(`Track ${id}`);
  else parts.push('Auto');
  const rate = formatBitrate(v.bandwidth);
  if (rate) parts.push(rate);
  return parts.join(' · ');
}

function qualityPanel(c: MediaCandidate, idx: number): string {
  const analysis = c.analysis;
  if (!analysis) return '';
  const err = state.startErrors[c.url];
  if (analysis.kind === 'hls' && !analysis.isMaster) {
    const dur = formatDuration(analysis.durationSec);
    return `<div class="panel">
      <div class="panel-head">Single quality${dur ? ` · ${esc(dur)}` : ''}</div>
      <div class="panel-actions">
        <button class="btn primary" data-action="start" data-idx="${idx}" ${state.starting[c.url] ? 'disabled' : ''}>
          ${state.starting[c.url] ? 'Starting…' : 'Download MP4'}
        </button>
      </div>
      ${err ? `<div class="note bad">${esc(err)}</div>` : ''}
    </div>`;
  }
  const variants =
    analysis.kind === 'hls'
      ? analysis.variants.map((v) => ({ value: v.url, label: variantLabel(v) }))
      : analysis.variants.map((v) => ({ value: v.id, label: variantLabel(v, v.id) }));
  if (!variants.length) return '';
  const current = state.selected[c.url] ?? variants[0].value;
  const rows = variants
    .map(
      (v, i) => `<label class="variant" data-variant-idx="${i}">
        <input type="radio" name="variant-${idx}" value="${esc(v.value)}" data-variant-for="${idx}" ${v.value === current ? 'checked' : ''} />
        <span class="radio-dot"></span>
        <span class="variant-label">${esc(v.label)}</span>
      </label>`,
    )
    .join('');
  const dashNote =
    analysis.kind === 'dash' && !analysis.hasAudio ? `<div class="note muted">No audio track is listed in this manifest.</div>` : '';
  return `<div class="panel">
    <div class="panel-head">Choose quality</div>
    <div class="variants">${rows}</div>
    ${dashNote}
    <div class="panel-actions">
      <button class="btn primary" data-action="start" data-idx="${idx}" ${state.starting[c.url] ? 'disabled' : ''}>
        ${state.starting[c.url] ? 'Starting…' : 'Download MP4'}
      </button>
    </div>
    ${err ? `<div class="note bad">${esc(err)}</div>` : ''}
  </div>`;
}

function candidateCard(c: MediaCandidate, idx: number): string {
  const title = displayBaseName(c.name, state.pageTitle);
  const bits: string[] = [];
  const res = formatResolution(c.width, c.height);
  if (res) bits.push(res);
  if ((c.kind === 'mp4' || c.kind === 'webm') && c.size) bits.push(formatBytes(c.size));
  if (c.durationSec) bits.push(formatDuration(c.durationSec));
  bits.push(c.source === 'dom' ? 'from page' : 'from network');

  const isStream = c.kind === 'hls' || c.kind === 'dash';
  const open = state.openIdx === idx;
  let action = '';
  if (c.unsupported) {
    action = `<span class="chip bad">Not supported</span>`;
  } else if (!isStream) {
    const starting = !!state.starting[c.url];
    action = `<button class="btn primary" data-action="download" data-idx="${idx}" ${starting ? 'disabled' : ''}>${starting ? 'Starting…' : 'Download'}</button>`;
  } else {
    action = `<button class="btn ${open ? '' : 'ghost'}" data-action="toggle-quality" data-idx="${idx}">${open ? 'Hide' : 'Choose quality'}</button>`;
  }
  const closedError = !open && state.startErrors[c.url] && !c.unsupported ? `<div class="note bad">${esc(state.startErrors[c.url])}</div>` : '';
  return `<div class="card ${open ? 'open' : ''}">
    <div class="card-main">
      <span class="kind ${c.kind}">${KIND_LABEL[c.kind] ?? c.kind.toUpperCase()}</span>
      <div class="card-body">
        <div class="name" title="${esc(c.name)}">${esc(title)}</div>
        <div class="meta" title="${esc(bits.join(' · '))}">${esc(bits.join(' · '))}</div>
      </div>
      <div class="card-action">${action}</div>
    </div>
    ${c.unsupported ? `<div class="note bad">${esc(c.unsupported)}</div>` : ''}
    ${closedError}
    ${open ? qualityPanel(c, idx) : ''}
  </div>`;
}

function renderMedia(): void {
  const el = document.getElementById('media');
  if (!el) return;
  if (!state.candidates.length) {
    el.innerHTML = `<div class="empty">
      <div class="empty-title">No videos found on this page yet</div>
      <div>Start playing the video (or let the page load it), then press rescan.</div>
    </div>`;
    return;
  }
  el.innerHTML = state.candidates.map((c, i) => candidateCard(c, i)).join('');
}

function jobRow(j: Job): string {
  const key = `job:${j.id}`;
  const speed = j.status === 'fetching' ? speedFor(key, j.bytes) : 0;
  let barCls = 'bar-fill';
  let pct = 0;
  let indeterminate = false;
  let meta = '';
  let action = '';
  let cancelId = '';
  if (j.status === 'fetching') {
    pct = j.totalSegments ? (j.doneSegments / j.totalSegments) * 100 : 0;
    meta = `${j.doneSegments}/${j.totalSegments} segments · ${formatBytes(j.bytes)}${speed > 0 ? ' · ' + formatSpeed(speed) : ''}`;
    cancelId = j.id;
  } else if (j.status === 'muxing') {
    indeterminate = true;
    meta = 'Merging with ffmpeg…';
    cancelId = j.id;
  } else if (j.status === 'saving') {
    indeterminate = true;
    meta = 'Saving file…';
  } else if (j.status === 'done') {
    pct = 100;
    barCls += ' ok';
    meta = `Saved · ${formatBytes(j.bytes)}`;
  } else if (j.status === 'canceled') {
    pct = 0;
    barCls += ' muted';
    meta = 'Canceled';
  } else if (j.status === 'error') {
    pct = 100;
    barCls += ' bad';
    meta = j.error ?? 'Failed';
  }
  if (cancelId) action = `<button class="btn small" data-action="cancel-job" data-id="${esc(cancelId)}">Cancel</button>`;
  const style = indeterminate ? '' : `width:${Math.max(0, Math.min(100, pct)).toFixed(1)}%`;
  return `<div class="dl-row ${j.status}">
    <div class="dl-top">
      <div class="dl-name" title="${esc(j.name)}">${esc(j.name)}</div>
      ${action}
    </div>
    <div class="bar"><div class="${barCls}${indeterminate ? ' indeterminate' : ''}" style="${style}"></div></div>
    <div class="dl-meta ${j.status === 'error' ? 'bad-text' : ''}">${esc(meta)}</div>
  </div>`;
}

function directRow(entry: DirectEntry, info: chrome.downloads.DownloadItem): string {
  const bytes = info.bytesReceived ?? 0;
  const total = info.totalBytes ?? 0;
  const speed = speedFor(`direct:${entry.id}`, bytes);
  if (info.state === 'interrupted') {
    const meta = info.error ? `Failed: ${info.error}` : 'Failed';
    return `<div class="dl-row error">
      <div class="dl-top">
        <div class="dl-name" title="${esc(entry.name)}">${esc(entry.name)}</div>
        <button class="btn small" data-action="dismiss-direct" data-id="${entry.id}">Dismiss</button>
      </div>
      <div class="bar"><div class="bar-fill bad" style="width:100%"></div></div>
      <div class="dl-meta bad-text">${esc(meta)}</div>
    </div>`;
  }
  const pct = total > 0 ? (bytes / total) * 100 : 0;
  const amount = total > 0 ? `${formatBytes(bytes)} / ${formatBytes(total)}` : formatBytes(bytes);
  const meta = `${amount}${speed > 0 ? ' · ' + formatSpeed(speed) : ''}`;
  return `<div class="dl-row in_progress">
    <div class="dl-top">
      <div class="dl-name" title="${esc(entry.name)}">${esc(entry.name)}</div>
      <button class="btn small" data-action="cancel-direct" data-id="${entry.id}">Cancel</button>
    </div>
    <div class="bar"><div class="bar-fill" style="width:${Math.max(0, Math.min(100, pct)).toFixed(1)}%"></div></div>
    <div class="dl-meta">${esc(meta)}</div>
  </div>`;
}

function renderDownloads(): void {
  const el = document.getElementById('downloads');
  const head = document.getElementById('dl-head');
  if (!el || !head) return;
  const rows: string[] = [];
  for (const j of state.jobs) rows.push(jobRow(j));
  for (const entry of state.direct) {
    const info = state.directInfo[entry.id];
    if (info) rows.push(directRow(entry, info));
  }
  head.classList.toggle('hidden', rows.length === 0);
  el.innerHTML = rows.join('');
}

function render(): void {
  const showList = !state.loading && !state.notice && isWebPage();
  app.innerHTML = `${headerHtml()}
    <main>
      ${state.loading ? `<div class="empty"><div class="empty-title">Scanning this page…</div></div>` : ''}
      ${!state.loading && state.notice ? `<div class="banner">${esc(state.notice)}</div>` : ''}
      ${!state.loading && !state.notice && !isWebPage() ? `<div class="empty"><div class="empty-title">Not a web page</div><div>Open an http/https page to find its videos.</div></div>` : ''}
      ${showList ? `<div class="section-head"><span>Media on this page</span><span class="count">${state.candidates.length}</span></div><div id="media"></div>` : ''}
      <div class="section-head hidden" id="dl-head"><span>Downloads</span></div>
      <div id="downloads"></div>
    </main>
    ${footerHtml()}`;
  renderMedia();
  renderDownloads();
}

// ---------- events ----------

function pickVariant(c: MediaCandidate): string | undefined {
  const analysis = c.analysis;
  if (!analysis) return undefined;
  if (analysis.kind === 'hls') {
    if (!analysis.isMaster) return undefined;
    return state.selected[c.url] ?? analysis.variants[0]?.url;
  }
  return state.selected[c.url] ?? analysis.variants[0]?.id;
}

app.addEventListener('click', (ev) => {
  const target = (ev.target as HTMLElement | null)?.closest<HTMLElement>('[data-action]');
  if (!target) return;
  const action = target.dataset.action;
  const idx = target.dataset.idx != null ? Number(target.dataset.idx) : undefined;
  const candidate = idx != null ? state.candidates[idx] : undefined;
  switch (action) {
    case 'rescan':
      void rescan();
      break;
    case 'toggle-quality':
      if (idx != null) {
        state.openIdx = state.openIdx === idx ? null : idx;
        renderMedia();
      }
      break;
    case 'download':
      if (candidate) void downloadDirect(candidate);
      break;
    case 'start':
      if (candidate) void startStream(candidate, pickVariant(candidate));
      break;
    case 'toggle-perms':
      state.showPermissions = !state.showPermissions;
      render();
      break;
    case 'cancel-job':
      if (target.dataset.id) {
        target.setAttribute('disabled', '');
        void bg({ type: 'cancelJob', id: target.dataset.id }).then(() => poll());
      }
      break;
    case 'cancel-direct':
      if (target.dataset.id) {
        void chrome.downloads.cancel(Number(target.dataset.id)).then(() => poll());
      }
      break;
    case 'dismiss-direct':
      if (target.dataset.id) {
        void bg({ type: 'untrackDownload', id: Number(target.dataset.id) }).then(() => poll());
      }
      break;
  }
});

app.addEventListener('change', (ev) => {
  const input = ev.target as HTMLInputElement | null;
  if (!input || input.dataset?.variantFor == null) return;
  const candidate = state.candidates[Number(input.dataset.variantFor)];
  if (candidate) state.selected[candidate.url] = input.value;
});

// ---------- boot ----------

async function init(): Promise<void> {
  const params = new URLSearchParams(location.search);
  const overrideTabId = Number(params.get('tabId')) || undefined;
  let tab: chrome.tabs.Tab | undefined;
  try {
    if (overrideTabId) tab = await chrome.tabs.get(overrideTabId);
    else [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  } catch {
    tab = undefined;
  }
  state.tabId = tab?.id;
  state.pageUrl = tab?.url ?? '';
  state.pageTitle = tab?.title ?? '';
  if (!isWebPage()) {
    state.loading = false;
    render();
    return;
  }
  if (isYouTubeUrl(state.pageUrl)) {
    state.notice = 'YouTube is not supported.';
    state.loading = false;
    render();
    return;
  }
  await loadCandidates();
  state.loading = false;
  render();
  window.setInterval(() => void poll(), 600);
  void poll();
}

void init();
