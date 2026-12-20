import type { HlsEncryption, HlsMedia } from './m3u8';
import type { ParsedMpd } from './mpd';
import type { JobPlan, JobTrack } from './types';

/** Error whose message is safe and meaningful to show directly in the popup. */
export class UserError extends Error {}

export function encryptionLabel(enc: HlsEncryption | string): string {
  if (enc === 'aes-128') return 'Encrypted HLS (AES-128) is not supported';
  if (enc === 'sample-aes') return 'Encrypted HLS (SAMPLE-AES) is not supported';
  return 'Protected or unknown-encryption HLS is not supported';
}

export function buildHlsPlan(media: HlsMedia, outputName: string, id: string): JobPlan {
  if (media.encryption !== 'none') throw new UserError(encryptionLabel(media.encryption));
  if (media.live) throw new UserError('Live HLS streams are not supported');
  if (media.hasByteRange) throw new UserError('HLS with EXT-X-BYTERANGE is not supported');
  if (!media.segments.length) throw new UserError('Playlist has no segments');
  const track: JobTrack = {
    role: 'muxed',
    container: media.initUrl ? 'mp4' : 'ts',
    init: media.initUrl,
    segments: media.segments.map((s) => s.url),
  };
  return {
    id,
    kind: 'hls',
    outputName,
    tracks: [track],
    totalSegments: track.segments.length + (track.init ? 1 : 0),
    durationSec: media.totalDuration,
  };
}

export function pickBestDashAudio(mpd: ParsedMpd) {
  return mpd.audio
    .filter((r) => !r.error && r.segments.length)
    .sort((a, b) => (b.bandwidth ?? 0) - (a.bandwidth ?? 0))[0];
}

export function buildDashPlan(mpd: ParsedMpd, videoRepId: string, outputName: string, id: string): JobPlan {
  if (mpd.encrypted) throw new UserError('Encrypted DASH (ContentProtection/DRM) is not supported');
  if (mpd.dynamic) throw new UserError('Live (dynamic) DASH is not supported');
  if (mpd.periodCount > 1) throw new UserError('Multi-period DASH is not supported');
  const video = mpd.video.find((r) => r.id === videoRepId);
  if (!video) throw new UserError('Selected video representation was not found in the manifest');
  if (video.error) throw new UserError(`DASH video representation is not supported: ${video.error}`);
  if (!video.segments.length) throw new UserError('DASH video representation has no segments');
  const tracks: JobTrack[] = [{ role: 'video', container: 'mp4', init: video.init, segments: video.segments }];
  let durationSec = video.durationSec ?? mpd.durationSec;
  const audio = pickBestDashAudio(mpd);
  if (audio) {
    tracks.push({ role: 'audio', container: 'mp4', init: audio.init, segments: audio.segments });
    durationSec = durationSec ?? audio.durationSec;
  }
  const totalSegments = tracks.reduce((n, t) => n + t.segments.length + (t.init ? 1 : 0), 0);
  return { id, kind: 'dash', outputName, tracks, totalSegments, durationSec };
}
