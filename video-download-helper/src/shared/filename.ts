const GENERIC_NAME_RE =
  /^(master|index|media|playlist|manifest|chunklist|stream|video|output|main|prog_index|source)([-_.]?[a-z0-9]*)?\.(m3u8|mpd|mp4|webm)$/i;

const INVALID_CHARS = new Set('<>:"/|?*'.split('').concat([String.fromCharCode(92)]));

export function sanitizeFilename(name: string, maxLen = 120): string {
  let cleaned = '';
  for (const ch of name) {
    cleaned += ch.charCodeAt(0) < 32 || INVALID_CHARS.has(ch) ? ' ' : ch;
  }
  let s = cleaned.replace(/\s+/g, ' ').trim().replace(/^[. ]+|[. ]+$/g, '');
  if (/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)/i.test(s)) s = `_${s}`;
  if (s.length > maxLen) s = s.slice(0, maxLen).trim().replace(/[. ]+$/g, '');
  return s || 'video';
}

export function stripExt(name: string): string {
  const i = name.lastIndexOf('.');
  return i > 0 ? name.slice(0, i) : name;
}

/** Title shown in the popup for a candidate. */
export function displayBaseName(rawName: string, pageTitle?: string): string {
  const raw = (rawName ?? '').trim();
  if (!raw || GENERIC_NAME_RE.test(raw)) return stripExt((pageTitle ?? '').trim()) || 'video';
  return stripExt(raw) || 'video';
}

/** Output filename for direct MP4/WebM downloads (keeps the original name unless generic). */
export function directDownloadName(rawName: string, kind: 'mp4' | 'webm', pageTitle?: string): string {
  const ext = kind === 'webm' ? 'webm' : 'mp4';
  let base = (rawName ?? '').trim();
  if (!base || GENERIC_NAME_RE.test(base)) base = stripExt((pageTitle ?? '').trim()) || 'video';
  else if (base.toLowerCase().endsWith(`.${ext}`)) base = base.slice(0, -(ext.length + 1));
  return `${sanitizeFilename(base)}.${ext}`;
}

/** Output filename for HLS/DASH jobs (always remuxed to .mp4). */
export function streamOutputName(rawName: string, pageTitle?: string): string {
  const raw = (rawName ?? '').trim();
  const base = !raw || GENERIC_NAME_RE.test(raw) ? stripExt((pageTitle ?? '').trim()) || 'video' : stripExt(raw);
  return `${sanitizeFilename(base)}.mp4`;
}
