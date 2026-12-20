export interface HlsSegment {
  url: string;
  duration: number;
}

export interface HlsVariantRaw {
  url: string;
  bandwidth?: number;
  width?: number;
  height?: number;
  codecs?: string;
}

export type HlsEncryption = 'none' | 'aes-128' | 'sample-aes' | 'other';

export interface HlsMaster {
  type: 'master';
  variants: HlsVariantRaw[];
  segregatedAudio: boolean;
  encryption?: HlsEncryption;
}

export interface HlsMedia {
  type: 'media';
  segments: HlsSegment[];
  totalDuration: number;
  live: boolean;
  encryption: HlsEncryption;
  initUrl?: string;
  hasByteRange: boolean;
}

export type HlsPlaylist = HlsMaster | HlsMedia;

function parseAttrs(input: string): Record<string, string> {
  const out: Record<string, string> = {};
  const re = /([A-Z0-9-]+)=("[^"]*"|[^,]*)/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(input))) {
    const raw = m[2];
    out[m[1]] = raw.startsWith('"') && raw.endsWith('"') && raw.length >= 2 ? raw.slice(1, -1) : raw.trim();
  }
  return out;
}

function methodToEncryption(method: string): HlsEncryption {
  const up = method.toUpperCase();
  if (!up || up === 'NONE') return 'none';
  if (up === 'AES-128') return 'aes-128';
  if (up.startsWith('SAMPLE-AES')) return 'sample-aes';
  return 'other';
}

export function parseM3u8(text: string, playlistUrl: string): HlsPlaylist {
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter((l) => l.length > 0);
  if (!lines.length || !lines[0].startsWith('#EXTM3U')) throw new Error('Not an HLS playlist');
  const resolve = (u: string) => new URL(u, playlistUrl).toString();

  const isMaster = lines.some((l) => l.startsWith('#EXT-X-STREAM-INF'));
  if (isMaster) {
    const variants: HlsVariantRaw[] = [];
    let pending: Record<string, string> | null = null;
    let segregatedAudio = false;
    let encryption: HlsEncryption | undefined;
    for (const line of lines) {
      if (line.startsWith('#EXT-X-STREAM-INF:')) {
        pending = parseAttrs(line.slice('#EXT-X-STREAM-INF:'.length));
      } else if (line.startsWith('#EXT-X-SESSION-KEY:')) {
        const enc = methodToEncryption(parseAttrs(line.slice('#EXT-X-SESSION-KEY:'.length))['METHOD'] ?? '');
        if (enc !== 'none') encryption = enc;
      } else if (line.startsWith('#EXT-X-MEDIA:')) {
        const a = parseAttrs(line.slice('#EXT-X-MEDIA:'.length));
        if ((a['TYPE'] ?? '').toUpperCase() === 'AUDIO' && a['URI']) segregatedAudio = true;
      } else if (!line.startsWith('#') && pending) {
        const v: HlsVariantRaw = { url: resolve(line) };
        if (pending['BANDWIDTH']) v.bandwidth = Number(pending['BANDWIDTH']);
        if (pending['CODECS']) v.codecs = pending['CODECS'];
        const res = (pending['RESOLUTION'] ?? '').match(/^(\d+)x(\d+)$/i);
        if (res) {
          v.width = Number(res[1]);
          v.height = Number(res[2]);
        }
        variants.push(v);
        pending = null;
      }
    }
    if (!variants.length) throw new Error('Master playlist has no variants');
    const out: HlsMaster = { type: 'master', variants, segregatedAudio };
    if (encryption) out.encryption = encryption;
    return out;
  }

  const segments: HlsSegment[] = [];
  let totalDuration = 0;
  let live = true;
  let encryption: HlsEncryption = 'none';
  let currentMethod: HlsEncryption = 'none';
  let initUrl: string | undefined;
  let hasByteRange = false;
  let pendingDuration: number | null = null;
  for (const line of lines) {
    if (line.startsWith('#EXTINF:')) {
      pendingDuration = parseFloat(line.slice('#EXTINF:'.length));
      if (!isFinite(pendingDuration)) pendingDuration = 0;
    } else if (line.startsWith('#EXT-X-ENDLIST')) {
      live = false;
    } else if (line.startsWith('#EXT-X-KEY:')) {
      currentMethod = methodToEncryption(parseAttrs(line.slice('#EXT-X-KEY:'.length))['METHOD'] ?? '');
    } else if (line.startsWith('#EXT-X-MAP:')) {
      const uri = parseAttrs(line.slice('#EXT-X-MAP:'.length))['URI'];
      if (uri) initUrl = resolve(uri);
      if (line.includes('BYTERANGE')) hasByteRange = true;
    } else if (line.startsWith('#EXT-X-BYTERANGE')) {
      hasByteRange = true;
    } else if (!line.startsWith('#') && pendingDuration !== null) {
      segments.push({ url: resolve(line), duration: pendingDuration });
      totalDuration += pendingDuration;
      if (currentMethod !== 'none' && encryption === 'none') encryption = currentMethod;
      pendingDuration = null;
    }
  }
  return { type: 'media', segments, totalDuration, live, encryption, initUrl, hasByteRange };
}
