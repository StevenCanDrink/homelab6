import type { MediaKind } from './types';

const EXT_KIND: Record<string, MediaKind> = {
  m3u8: 'hls',
  mpd: 'dash',
  mp4: 'mp4',
  m4v: 'mp4',
  webm: 'webm',
};

// Segment / sidecar files that are parts of a stream, never standalone media.
const SEGMENT_EXTS = new Set(['ts', 'm4s', 'm4f', 'm4i', 'aac', 'mp3', 'vtt', 'srt', 'key', 'cmfv', 'cmfa', 'ism']);
const SEGMENT_NAME_RE = /^(init|seg|segment|chunk|frag|part|sidx)[-_.]/i;

const NON_MEDIA_RESOURCE_TYPES = new Set(['main_frame', 'sub_frame', 'image', 'stylesheet', 'script', 'font']);

export function isYouTubeUrl(url: string | undefined): boolean {
  if (!url) return false;
  try {
    const host = new URL(url).hostname.toLowerCase();
    return /(^|\.)(youtube\.com|youtu\.be|youtube-nocookie\.com|googlevideo\.com)$/.test(host);
  } catch {
    return false;
  }
}

export function isHttpUrl(url: string | undefined): boolean {
  return !!url && /^https?:\/\//i.test(url);
}

function pathInfo(url: string): { ext: string; base: string } | null {
  try {
    const u = new URL(url);
    const seg = u.pathname.split('/').filter(Boolean).pop() ?? '';
    let base = seg;
    try { base = decodeURIComponent(seg); } catch { /* keep raw */ }
    const dot = base.lastIndexOf('.');
    const ext = dot > 0 ? base.slice(dot + 1).toLowerCase() : '';
    return { ext, base };
  } catch {
    return null;
  }
}

export function classifyByContentType(contentType: string | undefined): MediaKind | null {
  if (!contentType) return null;
  const ct = contentType.split(';')[0].trim().toLowerCase();
  if (!ct) return null;
  if (ct.includes('mpegurl')) return 'hls';
  if (ct === 'application/dash+xml') return 'dash';
  if (ct === 'video/mp4' || ct === 'video/x-m4v') return 'mp4';
  if (ct === 'video/webm') return 'webm';
  return null;
}

/** Classify by URL extension only. */
export function classifyByUrl(url: string): MediaKind | null {
  const info = pathInfo(url);
  if (!info) return null;
  if (SEGMENT_EXTS.has(info.ext) || SEGMENT_NAME_RE.test(info.base)) return null;
  return EXT_KIND[info.ext] ?? null;
}

/** Classify a network request; null means "not a downloadable media file". */
export function classifyRequest(url: string, contentType?: string, resourceType?: string): MediaKind | null {
  if (!isHttpUrl(url)) return null;
  if (resourceType && NON_MEDIA_RESOURCE_TYPES.has(resourceType)) return null;
  const byExt = classifyByUrl(url);
  if (byExt) return byExt;
  const info = pathInfo(url);
  if (info && (SEGMENT_EXTS.has(info.ext) || SEGMENT_NAME_RE.test(info.base))) return null;
  // No known extension: trust the response content type (e.g. /stream?id=1).
  return classifyByContentType(contentType);
}

export function basenameFromUrl(url: string): string {
  const info = pathInfo(url);
  return info && info.base ? info.base : '';
}

const RESOLUTIONS = [144, 240, 360, 480, 540, 576, 720, 1080, 1440, 2160, 2880, 4320];

export function resolutionFromText(text: string): { width?: number; height?: number } {
  const wxh = text.match(/(?:^|[^0-9])(\d{3,4})[xX](\d{3,4})(?:$|[^0-9])/);
  if (wxh) {
    const width = Number(wxh[1]);
    const height = Number(wxh[2]);
    if (width >= 160 && width <= 7680 && height >= 90 && height <= 4320) return { width, height };
  }
  const p =
    text.match(/(?:^|[^0-9a-zA-Z])(\d{3,4})[pP](?:[^0-9a-zA-Z]|$)/) ??
    text.match(/(\d{3,4})[pP]\.(?:mp4|webm|m3u8|mpd)/i);
  if (p) {
    const height = Number(p[1]);
    if (RESOLUTIONS.includes(height) || (height >= 144 && height <= 4320 && height % 2 === 0)) return { height };
  }
  return {};
}
