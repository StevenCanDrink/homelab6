import type { StoredMedia } from '../shared/merge';

const MAX_PER_TAB = 60;
const keyFor = (tabId: number) => `tab:${tabId}`;
const queues = new Map<number, Promise<unknown>>();

/** Serialize mutations per tab so concurrent webRequest events cannot clobber each other. */
function runSerial<T>(tabId: number, fn: () => Promise<T>): Promise<T> {
  const prev = queues.get(tabId) ?? Promise.resolve();
  const next = prev.then(fn, fn);
  queues.set(
    tabId,
    next.catch(() => undefined),
  );
  return next;
}

async function read(tabId: number): Promise<Record<string, StoredMedia>> {
  const obj = await chrome.storage.session.get(keyFor(tabId));
  return (obj[keyFor(tabId)] as Record<string, StoredMedia> | undefined) ?? {};
}

export function addMedia(tabId: number, item: StoredMedia): Promise<void> {
  return runSerial(tabId, async () => {
    const all = await read(tabId);
    const existing = all[item.url];
    if (existing) {
      if (item.mime) existing.mime = item.mime;
      if (item.size != null) existing.size = item.size;
      if (item.kind) existing.kind = item.kind;
    } else {
      const keys = Object.keys(all);
      if (keys.length >= MAX_PER_TAB) delete all[keys[0]];
      all[item.url] = { ...item };
    }
    await chrome.storage.session.set({ [keyFor(tabId)]: all });
  });
}

export function getMedia(tabId: number): Promise<StoredMedia[]> {
  return runSerial(tabId, async () => Object.values(await read(tabId)));
}

export function clearTab(tabId: number): Promise<void> {
  return runSerial(tabId, async () => {
    await chrome.storage.session.remove(keyFor(tabId));
  });
}
