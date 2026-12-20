import { describe, expect, it } from 'vitest';
import { FFMPEG_OUTPUT, ffmpegInvocation } from '../src/shared/ffmpegArgs';
import { parseM3u8, type HlsMedia } from '../src/shared/m3u8';
import { parseMpd } from '../src/shared/mpd';
import { UserError, buildDashPlan, buildHlsPlan, encryptionLabel, pickBestDashAudio } from '../src/shared/plan';

const MEDIA_URL = 'https://cdn.example.com/hls/media.m3u8';

function media(text: string): HlsMedia {
  const pl = parseM3u8(text, MEDIA_URL);
  if (pl.type !== 'media') throw new Error('expected media playlist');
  return pl;
}

const PLAIN_HLS = '#EXTM3U\n#EXTINF:2,\nseg1.ts\n#EXTINF:2,\nseg2.ts\n#EXT-X-ENDLIST\n';

describe('buildHlsPlan', () => {
  it('builds a single muxed TS track', () => {
    const plan = buildHlsPlan(media(PLAIN_HLS), 'Demo.mp4', 'id-1');
    expect(plan.kind).toBe('hls');
    expect(plan.outputName).toBe('Demo.mp4');
    expect(plan.tracks).toHaveLength(1);
    expect(plan.tracks[0]).toEqual({
      role: 'muxed',
      container: 'ts',
      init: undefined,
      segments: ['https://cdn.example.com/hls/seg1.ts', 'https://cdn.example.com/hls/seg2.ts'],
    });
    expect(plan.totalSegments).toBe(2);
    expect(plan.durationSec).toBe(4);
  });

  it('counts the init segment for fMP4 playlists', () => {
    const plan = buildHlsPlan(media('#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:2,\nseg1.m4s\n#EXT-X-ENDLIST\n'), 'Demo.mp4', 'id');
    expect(plan.tracks[0].container).toBe('mp4');
    expect(plan.tracks[0].init).toBe('https://cdn.example.com/hls/init.mp4');
    expect(plan.totalSegments).toBe(2);
  });

  it('rejects encrypted, live, byte-range and empty playlists', () => {
    const encrypted = media('#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="k.key"\n#EXTINF:2,\na.ts\n#EXT-X-ENDLIST\n');
    expect(() => buildHlsPlan(encrypted, 'x.mp4', 'id')).toThrow(UserError);
    expect(() => buildHlsPlan(encrypted, 'x.mp4', 'id')).toThrow(/AES-128/);

    const live = media('#EXTM3U\n#EXTINF:2,\na.ts\n');
    expect(() => buildHlsPlan(live, 'x.mp4', 'id')).toThrow(/Live HLS/);

    const byterange = media('#EXTM3U\n#EXT-X-BYTERANGE:100@0\n#EXTINF:2,\na.ts\n#EXT-X-ENDLIST\n');
    expect(() => buildHlsPlan(byterange, 'x.mp4', 'id')).toThrow(/BYTERANGE/);

    const empty = media('#EXTM3U\n#EXT-X-ENDLIST\n');
    expect(() => buildHlsPlan(empty, 'x.mp4', 'id')).toThrow(/no segments/);
  });
});

describe('encryptionLabel', () => {
  it('names the scheme', () => {
    expect(encryptionLabel('aes-128')).toMatch(/AES-128/);
    expect(encryptionLabel('sample-aes')).toMatch(/SAMPLE-AES/);
    expect(encryptionLabel('other')).toMatch(/unknown/i);
  });
});

const DASH_XML = `<?xml version="1.0"?>
<MPD type="static" mediaPresentationDuration="PT4S">
  <Period>
    <AdaptationSet contentType="video" mimeType="video/mp4">
      <Representation id="v720" bandwidth="900000" width="1280" height="720">
        <SegmentTemplate timescale="1000" duration="2000" initialization="v$RepresentationID$/init.mp4" media="v$RepresentationID$/$Number$.m4s" />
      </Representation>
      <Representation id="v360" bandwidth="300000" width="640" height="360">
        <SegmentTemplate timescale="1000" duration="2000" initialization="v$RepresentationID$/init.mp4" media="v$RepresentationID$/$Number$.m4s" />
      </Representation>
    </AdaptationSet>
    <AdaptationSet contentType="audio" mimeType="audio/mp4">
      <Representation id="a64" bandwidth="64000">
        <SegmentTemplate timescale="1000" duration="2000" initialization="a/init.mp4" media="a/$Number$.m4s" />
      </Representation>
      <Representation id="a128" bandwidth="128000">
        <SegmentTemplate timescale="1000" duration="2000" initialization="a/init.mp4" media="a/$Number$.m4s" />
      </Representation>
    </AdaptationSet>
  </Period>
</MPD>`;

describe('buildDashPlan', () => {
  it('builds video + best-audio tracks', () => {
    const mpd = parseMpd(DASH_XML, 'https://cdn.example.com/dash/manifest.mpd');
    expect(pickBestDashAudio(mpd)?.id).toBe('a128');
    const plan = buildDashPlan(mpd, 'v720', 'Dash Demo.mp4', 'id-2');
    expect(plan.tracks.map((t) => t.role)).toEqual(['video', 'audio']);
    expect(plan.tracks[0].init).toBe('https://cdn.example.com/dash/vv720/init.mp4');
    expect(plan.tracks[0].segments).toEqual([
      'https://cdn.example.com/dash/vv720/1.m4s',
      'https://cdn.example.com/dash/vv720/2.m4s',
    ]);
    expect(plan.tracks[1].segments).toHaveLength(2);
    // 2 video segs + 1 init + 2 audio segs + 1 init
    expect(plan.totalSegments).toBe(6);
    expect(plan.durationSec).toBe(4);
  });

  it('builds a single video track when the manifest has no audio', () => {
    const noAudio = DASH_XML.replace(/<AdaptationSet contentType="audio"[\s\S]*?<\/AdaptationSet>/, '');
    const mpd = parseMpd(noAudio, 'https://cdn.example.com/dash/manifest.mpd');
    const plan = buildDashPlan(mpd, 'v360', 'x.mp4', 'id');
    expect(plan.tracks.map((t) => t.role)).toEqual(['video']);
  });

  it('throws UserError for unknown representation or rejected manifests', () => {
    const mpd = parseMpd(DASH_XML, 'https://cdn.example.com/dash/manifest.mpd');
    expect(() => buildDashPlan(mpd, 'missing', 'x.mp4', 'id')).toThrow(/not found/);

    const encrypted = parseMpd(DASH_XML.replace('<AdaptationSet contentType="video" mimeType="video/mp4">', '<AdaptationSet contentType="video" mimeType="video/mp4"><ContentProtection schemeIdUri="x" />'), 'https://cdn.example.com/dash/manifest.mpd');
    expect(() => buildDashPlan(encrypted, 'v720', 'x.mp4', 'id')).toThrow(/Encrypted DASH/);

    const dynamic = parseMpd(DASH_XML.replace('type="static"', 'type="dynamic"'), 'https://cdn.example.com/dash/manifest.mpd');
    expect(() => buildDashPlan(dynamic, 'v720', 'x.mp4', 'id')).toThrow(/Live \(dynamic\)/);

    const multi = parseMpd(DASH_XML.replace('</MPD>', '<Period></Period></MPD>'), 'https://cdn.example.com/dash/manifest.mpd');
    expect(() => buildDashPlan(multi, 'v720', 'x.mp4', 'id')).toThrow(/Multi-period/);
  });
});

describe('ffmpegInvocation', () => {
  it('remuxes a single HLS track without re-encoding', () => {
    const hls = ffmpegInvocation(buildHlsPlan(media(PLAIN_HLS), 'Demo.mp4', 'id'));
    expect(hls.files).toEqual([{ fsName: 'in0.ts', trackIndex: 0 }]);
    expect(hls.args).toEqual(['-i', 'in0.ts', '-c', 'copy', '-movflags', '+faststart', FFMPEG_OUTPUT]);
  });

  it('remuxes fMP4 HLS with an mp4 input name', () => {
    const inv = ffmpegInvocation(buildHlsPlan(media('#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:2,\na.m4s\n#EXT-X-ENDLIST\n'), 'x.mp4', 'id'));
    expect(inv.files[0].fsName).toBe('in0.mp4');
  });

  it('maps video and audio tracks for DASH', () => {
    const mpd = parseMpd(DASH_XML, 'https://cdn.example.com/dash/manifest.mpd');
    const inv = ffmpegInvocation(buildDashPlan(mpd, 'v720', 'x.mp4', 'id'));
    expect(inv.files).toEqual([
      { fsName: 'v0.mp4', trackIndex: 0 },
      { fsName: 'a1.mp4', trackIndex: 1 },
    ]);
    expect(inv.args).toEqual(['-i', 'v0.mp4', '-i', 'a1.mp4', '-map', '0:v:0?', '-map', '1:a:0?', '-c', 'copy', '-movflags', '+faststart', FFMPEG_OUTPUT]);
  });

  it('omits maps for a single DASH video track', () => {
    const noAudio = DASH_XML.replace(/<AdaptationSet contentType="audio"[\s\S]*?<\/AdaptationSet>/, '');
    const inv = ffmpegInvocation(buildDashPlan(parseMpd(noAudio, 'https://cdn.example.com/dash/manifest.mpd'), 'v720', 'x.mp4', 'id'));
    expect(inv.args).toEqual(['-i', 'v0.mp4', '-c', 'copy', '-movflags', '+faststart', FFMPEG_OUTPUT]);
  });
});
