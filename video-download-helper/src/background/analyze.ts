import { isYouTubeUrl } from '../shared/classify';
import { streamOutputName } from '../shared/filename';
import { parseM3u8, type HlsMedia, type HlsVariantRaw } from '../shared/m3u8';
import { parseMpd, type ParsedMpd } from '../shared/mpd';
import { UserError, buildDashPlan, buildHlsPlan, encryptionLabel, pickBestDashAudio } from '../shared/plan';
import type {
  DashAnalysis,
  DashVariantInfo,
  HlsAnalysis,
  HlsVariantInfo,
  JobPlan,
  MediaCandidate,
} from '../shared/types';
import type { StartJobRequest } from '../shared/messages';

async function fetchText(url: string, timeoutMs = 8000): Promise<{ text: string; finalUrl: string }> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(url, { signal: ctrl.signal, credentials: 'omit' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const text = await res.text();
    return { text, finalUrl: res.url || url };
  } finally {
    clearTimeout(timer);
  }
}

function errMsg(e: unknown): string {
  if (e instanceof Error) {
    if (e.name === 'AbortError') return 'request timed out';
    if (e.message === 'Failed to fetch') return 'network error or blocked request';
    return e.message;
  }
  return String(e);
}

export async function analyzeHls(url: string): Promise<HlsAnalysis> {
  const base: HlsAnalysis = { kind: 'hls', isMaster: false, variants: [] };
  if (isYouTubeUrl(url)) return { ...base, error: 'YouTube is not supported' };
  try {
    const { text, finalUrl } = await fetchText(url);
    const pl = parseM3u8(text, finalUrl);
    if (pl.type === 'master') {
      const variants: HlsVariantInfo[] = pl.variants
        .map((v) => ({ ...v }))
        .sort((a, b) => (b.height ?? 0) - (a.height ?? 0) || (b.bandwidth ?? 0) - (a.bandwidth ?? 0));
      const out: HlsAnalysis = { kind: 'hls', isMaster: true, variants };
      if (pl.encryption) out.encrypted = pl.encryption;
      if (pl.segregatedAudio) out.segregatedAudio = true;
      return out;
    }
    const out: HlsAnalysis = {
      kind: 'hls',
      isMaster: false,
      variants: [{ url: finalUrl }],
      durationSec: pl.totalDuration,
    };
    if (pl.encryption !== 'none') out.encrypted = pl.encryption;
    if (pl.live) out.live = true;
    return out;
  } catch (e) {
    return { ...base, error: `Could not read HLS playlist: ${errMsg(e)}` };
  }
}

function toDashAnalysis(mpd: ParsedMpd): DashAnalysis {
  const base: DashAnalysis = { kind: 'dash', variants: [], hasAudio: false };
  if (mpd.encrypted) return { ...base, error: 'Encrypted DASH (ContentProtection/DRM) is not supported' };
  if (mpd.dynamic) return { ...base, error: 'Live (dynamic) DASH is not supported' };
  if (mpd.periodCount > 1) return { ...base, error: 'Multi-period DASH is not supported' };
  const variants: DashVariantInfo[] = mpd.video
    .filter((r) => !r.error)
    .map((r) => ({ id: r.id, bandwidth: r.bandwidth, width: r.width, height: r.height, codecs: r.codecs }))
    .sort((a, b) => (b.height ?? 0) - (a.height ?? 0) || (b.bandwidth ?? 0) - (a.bandwidth ?? 0));
  if (!variants.length) {
    const firstErr = mpd.video.find((r) => r.error)?.error;
    return { ...base, error: firstErr ? `DASH video is not supported: ${firstErr}` : 'No video representation found in manifest' };
  }
  return { kind: 'dash', variants, hasAudio: !!pickBestDashAudio(mpd), durationSec: mpd.durationSec };
}

export async function analyzeDash(url: string): Promise<DashAnalysis> {
  const base: DashAnalysis = { kind: 'dash', variants: [], hasAudio: false };
  try {
    const { text, finalUrl } = await fetchText(url);
    return toDashAnalysis(parseMpd(text, finalUrl));
  } catch (e) {
    return { ...base, error: `Could not read DASH manifest: ${errMsg(e)}` };
  }
}

/** Fill candidate.analysis / unsupported / resolution / duration for HLS and DASH entries. */
export async function enrichCandidates(candidates: MediaCandidate[]): Promise<void> {
  await Promise.all(
    candidates.map(async (c) => {
      if (c.kind !== 'hls' && c.kind !== 'dash') return;
      const analysis = c.kind === 'hls' ? await analyzeHls(c.url) : await analyzeDash(c.url);
      c.analysis = analysis;
      if (analysis.error) {
        c.unsupported = analysis.error;
        return;
      }
      if (analysis.kind === 'hls') {
        if (analysis.encrypted) c.unsupported = encryptionLabel(analysis.encrypted);
        else if (analysis.live) c.unsupported = 'Live HLS streams are not supported';
        else if (analysis.segregatedAudio) c.unsupported = 'HLS with separate audio tracks is not supported';
      }
      const best = analysis.variants[0];
      if (best) {
        if (best.height && !c.height) {
          c.height = best.height;
          c.width = best.width;
        }
      }
      if (analysis.durationSec && !c.durationSec) c.durationSec = analysis.durationSec;
    }),
  );
}

function pickBestHlsVariant(variants: HlsVariantRaw[]): HlsVariantRaw | undefined {
  return [...variants].sort((a, b) => (b.height ?? 0) - (a.height ?? 0) || (b.bandwidth ?? 0) - (a.bandwidth ?? 0))[0];
}

export async function buildPlan(req: StartJobRequest): Promise<JobPlan> {
  if (isYouTubeUrl(req.url)) throw new UserError('YouTube is not supported');
  const outputName = streamOutputName(req.rawName, req.pageTitle);
  const id = crypto.randomUUID();

  if (req.kind === 'hls') {
    let { text, finalUrl } = await fetchText(req.url);
    let pl = parseM3u8(text, finalUrl);
    if (pl.type === 'master') {
      if (pl.encryption) throw new UserError(encryptionLabel(pl.encryption));
      if (pl.segregatedAudio) throw new UserError('HLS with separate audio tracks is not supported');
      const chosen = req.variantUrl ? pl.variants.find((v) => v.url === req.variantUrl) : pickBestHlsVariant(pl.variants);
      if (!chosen) throw new UserError('Selected quality is no longer available in the playlist');
      const mediaResp = await fetchText(chosen.url);
      const media = parseM3u8(mediaResp.text, mediaResp.finalUrl);
      if (media.type === 'master') throw new UserError('Nested master playlists are not supported');
      return buildHlsPlan(media as HlsMedia, outputName, id);
    }
    return buildHlsPlan(pl as HlsMedia, outputName, id);
  }

  const { text, finalUrl } = await fetchText(req.url);
  const mpd = parseMpd(text, finalUrl);
  return buildDashPlan(mpd, req.repId, outputName, id);
}
