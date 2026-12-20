import type { DomVideo } from './types';

/**
 * Injected into the active tab with chrome.scripting.executeScript({ func }).
 * Must stay fully self-contained: Chrome serializes this function's source and runs it
 * in the page's isolated world, so it cannot reference imports or outer variables.
 */
export function scanPageVideos(): { items: DomVideo[] } {
  const items: DomVideo[] = [];
  const seen = new Set<string>();
  const add = (url: string | undefined | null, video: HTMLVideoElement | null) => {
    if (!url || !/^https?:/i.test(url) || seen.has(url)) return;
    seen.add(url);
    const item: DomVideo = { url };
    if (video && video.videoWidth > 0 && video.videoHeight > 0) {
      item.width = video.videoWidth;
      item.height = video.videoHeight;
    }
    if (video && isFinite(video.duration) && video.duration > 0) item.durationSec = video.duration;
    items.push(item);
  };
  const videos = Array.from(document.querySelectorAll('video'));
  for (const v of videos) {
    add(v.currentSrc || v.getAttribute('src') || v.src, v);
    for (const s of Array.from(v.querySelectorAll('source'))) {
      add(s.src || s.getAttribute('src'), v);
    }
  }
  // <source> tags that are not inside a <video> are not meaningful for playback; skip them.
  return { items };
}
