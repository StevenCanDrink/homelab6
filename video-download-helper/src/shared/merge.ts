import type { DomVideo, MediaCandidate, MediaKind } from './types';
import { basenameFromUrl, classifyByUrl, isHttpUrl, isYouTubeUrl, resolutionFromText } from './classify';

export interface StoredMedia {
  url: string;
  kind: MediaKind;
  mime?: string;
  size?: number;
}

const KIND_RANK: Record<MediaKind, number> = { mp4: 0, webm: 1, hls: 2, dash: 3 };

/** Merge network-captured requests with <video>/<source> DOM findings, deduped by URL. */
export function mergeCandidates(stored: StoredMedia[], domItems: DomVideo[], _pageTitle?: string): MediaCandidate[] {
  const byUrl = new Map<string, MediaCandidate>();
  for (const s of stored) {
    if (isYouTubeUrl(s.url) || byUrl.has(s.url)) continue;
    const c: MediaCandidate = {
      url: s.url,
      kind: s.kind,
      source: 'network',
      name: basenameFromUrl(s.url) || 'video',
      mime: s.mime,
      size: s.kind === 'mp4' || s.kind === 'webm' ? s.size : undefined,
      ...resolutionFromText(s.url),
    };
    byUrl.set(s.url, c);
  }
  for (const d of domItems) {
    if (!isHttpUrl(d.url) || isYouTubeUrl(d.url)) continue;
    const existing = byUrl.get(d.url);
    if (existing) {
      if (d.width && d.height && !existing.width) {
        existing.width = d.width;
        existing.height = d.height;
      }
      if (d.durationSec && !existing.durationSec) existing.durationSec = d.durationSec;
      continue;
    }
    const kind = classifyByUrl(d.url);
    if (!kind) continue; // blob: or extension-less URLs are covered by network capture when possible
    const guess = resolutionFromText(d.url);
    const c: MediaCandidate = {
      url: d.url,
      kind,
      source: 'dom',
      name: basenameFromUrl(d.url) || 'video',
      width: d.width ?? guess.width,
      height: d.height ?? guess.height,
      durationSec: d.durationSec,
    };
    byUrl.set(d.url, c);
  }
  return [...byUrl.values()].sort((a, b) => KIND_RANK[a.kind] - KIND_RANK[b.kind] || a.name.localeCompare(b.name));
}
