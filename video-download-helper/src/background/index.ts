import { classifyRequest, isYouTubeUrl } from '../shared/classify';
import { mergeCandidates } from '../shared/merge';
import type { BgRequest, DirectEntry, StartJobResponse } from '../shared/messages';
import type { JobPlan } from '../shared/types';
import { buildPlan, enrichCandidates } from './analyze';
import { addMedia, clearTab, getMedia } from './registry';

const ALL_URLS = ['http://*/*', 'https://*/*'];
const DIRECT_KEY = 'directDownloads';

// ---- network detection (listeners must be registered synchronously at top level) ----

chrome.webRequest.onHeadersReceived.addListener(
  (details) => {
    void onHeaders(details);
  },
  { urls: ALL_URLS, types: ['media', 'xmlhttprequest', 'other', 'object'] },
  ['responseHeaders'],
);

// A main-frame navigation starts a new page: drop media recorded for the old page.
chrome.webRequest.onBeforeRequest.addListener(
  (details) => {
    if (details.tabId >= 0) void clearTab(details.tabId).catch(() => undefined);
  },
  { urls: ALL_URLS, types: ['main_frame'] },
);

chrome.tabs.onRemoved.addListener((tabId) => {
  void clearTab(tabId).catch(() => undefined);
});

async function onHeaders(details: chrome.webRequest.OnHeadersReceivedDetails): Promise<void> {
  if (details.tabId < 0) return;
  const documentUrl = (details as typeof details & { documentUrl?: string }).documentUrl;
  if (isYouTubeUrl(details.url) || isYouTubeUrl(details.initiator) || isYouTubeUrl(documentUrl)) return;
  let contentType: string | undefined;
  let contentLength: number | undefined;
  for (const h of details.responseHeaders ?? []) {
    const name = h.name.toLowerCase();
    if (name === 'content-type') contentType = h.value;
    else if (name === 'content-length') {
      const n = Number(h.value);
      if (isFinite(n) && n > 0) contentLength = n;
    }
  }
  const kind = classifyRequest(details.url, contentType, details.type);
  if (!kind) return;
  await addMedia(details.tabId, {
    url: details.url,
    kind,
    mime: contentType?.split(';')[0].trim().toLowerCase(),
    size: kind === 'mp4' || kind === 'webm' ? contentLength : undefined,
  });
}

// ---- offscreen document lifecycle ----

let creatingOffscreen: Promise<void> | null = null;

async function ensureOffscreen(): Promise<void> {
  try {
    if (chrome.offscreen.hasDocument && (await chrome.offscreen.hasDocument())) return;
  } catch {
    /* fall through to create */
  }
  if (creatingOffscreen) return creatingOffscreen;
  creatingOffscreen = chrome.offscreen
    .createDocument({
      url: 'offscreen.html',
      reasons: [chrome.offscreen.Reason.WORKERS],
      justification: 'Runs the bundled ffmpeg.wasm worker that merges downloaded HLS/DASH segments into a single video file.',
    })
    .catch((e) => {
      const message = String((e as Error)?.message ?? e);
      if (!message.includes('Only a single offscreen')) throw e;
    })
    .finally(() => {
      creatingOffscreen = null;
    });
  return creatingOffscreen;
}

function sendToOffscreen<T>(message: unknown): Promise<T | null> {
  return chrome.runtime.sendMessage({ target: 'offscreen', ...(message as object) } as never).catch(() => null) as Promise<T | null>;
}

// ---- direct download tracking (chrome.storage.session) ----

let directQueue: Promise<unknown> = Promise.resolve();

function serial<T>(fn: () => Promise<T>): Promise<T> {
  const result = directQueue.then(fn, fn);
  directQueue = result.then(
    () => undefined,
    () => undefined,
  );
  return result;
}

async function readDirect(): Promise<DirectEntry[]> {
  const obj = await chrome.storage.session.get(DIRECT_KEY);
  return (obj[DIRECT_KEY] as DirectEntry[] | undefined) ?? [];
}

// ---- message router ----

chrome.runtime.onMessage.addListener((message: unknown, _sender, sendResponse) => {
  const msg = message as { target?: string; type?: string } | null;
  if (!msg || typeof msg !== 'object' || msg.target === 'offscreen') return;
  dispatch(msg as BgRequest).then(
    (res) => sendResponse(res ?? {}),
    (err) => sendResponse({ ok: false, error: err instanceof Error ? err.message : String(err) }),
  );
  return true;
});

async function dispatch(msg: BgRequest): Promise<unknown> {
  switch (msg.type) {
    case 'getTabMedia': {
      const stored = await getMedia(msg.tabId);
      const candidates = mergeCandidates(stored, msg.domItems ?? [], msg.pageTitle);
      await enrichCandidates(candidates);
      return { candidates };
    }
    case 'startJob': {
      try {
        const plan = await buildPlan(msg.request);
        await ensureOffscreen();
        const resp = await chrome.runtime.sendMessage({ target: 'offscreen', type: 'startJob', plan });
        return resp ?? ({ ok: false, error: 'The background worker did not respond' } satisfies StartJobResponse);
      } catch (e) {
        return { ok: false, error: e instanceof Error ? e.message : String(e) } satisfies StartJobResponse;
      }
    }
    case 'cancelJob': {
      return (await sendToOffscreen({ type: 'cancelJob', id: msg.id })) ?? { ok: false };
    }
    case 'getJobs': {
      return (await sendToOffscreen({ type: 'getJobs' })) ?? { jobs: [] };
    }
    case 'trackDownload': {
      return serial(async () => {
        const list = await readDirect();
        if (!list.some((e) => e.id === msg.id)) list.push({ id: msg.id, name: msg.name });
        await chrome.storage.session.set({ [DIRECT_KEY]: list });
        return { ok: true };
      });
    }
    case 'untrackDownload': {
      return serial(async () => {
        const list = (await readDirect()).filter((e) => e.id !== msg.id);
        await chrome.storage.session.set({ [DIRECT_KEY]: list });
        return { ok: true };
      });
    }
    case 'getDirectDownloads': {
      return { items: await serial(readDirect) };
    }
    case 'saveBlob': {
      const downloadId = await chrome.downloads.download({ url: msg.url, filename: msg.filename, saveAs: false });
      return { downloadId };
    }
    default:
      return { error: 'Unknown message type' };
  }
}

// Keep the type import used for JobPlan checks (buildPlan return type is enforced in analyze.ts).
export type { JobPlan };
