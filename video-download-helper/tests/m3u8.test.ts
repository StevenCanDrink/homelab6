import { describe, expect, it } from 'vitest';
import { parseM3u8 } from '../src/shared/m3u8';

const BASE = 'https://cdn.example.com/hls/master.m3u8';
const MEDIA_BASE = 'https://cdn.example.com/hls/sub/media.m3u8';

describe('parseM3u8 — master playlists', () => {
  it('parses variants with relative URI resolution and quoted attributes', () => {
    const text = [
      '#EXTM3U',
      '#EXT-X-VERSION:3',
      '#EXT-X-STREAM-INF:BANDWIDTH=5000000,AVERAGE-BANDWIDTH=4500000,RESOLUTION=1920x1080,CODECS="avc1.640028,mp4a.40.2"',
      '1080p/index.m3u8',
      '#EXT-X-STREAM-INF:BANDWIDTH=1200000,RESOLUTION=1280x720,CODECS="avc1.4d401f,mp4a.40.2"',
      '/hls/720p.m3u8',
    ].join('\r\n');
    const pl = parseM3u8(text, BASE);
    expect(pl.type).toBe('master');
    if (pl.type !== 'master') return;
    expect(pl.variants).toHaveLength(2);
    expect(pl.variants[0]).toEqual({
      url: 'https://cdn.example.com/hls/1080p/index.m3u8',
      bandwidth: 5000000,
      width: 1920,
      height: 1080,
      codecs: 'avc1.640028,mp4a.40.2',
    });
    expect(pl.variants[1].url).toBe('https://cdn.example.com/hls/720p.m3u8');
    expect(pl.variants[1].height).toBe(720);
    expect(pl.segregatedAudio).toBe(false);
  });

  it('flags separate audio renditions with a URI', () => {
    const text = [
      '#EXTM3U',
      '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",URI="audio/en.m3u8"',
      '#EXT-X-STREAM-INF:BANDWIDTH=2000000,AUDIO="aud"',
      'v.m3u8',
    ].join('\n');
    const pl = parseM3u8(text, BASE);
    expect(pl.type).toBe('master');
    if (pl.type === 'master') expect(pl.segregatedAudio).toBe(true);
  });

  it('does not flag inline audio renditions without a URI', () => {
    const text = ['#EXTM3U', '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English"', '#EXT-X-STREAM-INF:BANDWIDTH=2000000,AUDIO="aud"', 'v.m3u8'].join('\n');
    const pl = parseM3u8(text, BASE);
    expect(pl.type === 'master' && pl.segregatedAudio).toBe(false);
  });

  it('detects session keys in a master playlist', () => {
    const text = [
      '#EXTM3U',
      '#EXT-X-SESSION-KEY:METHOD=AES-128,URI="https://cdn.example.com/k.key"',
      '#EXT-X-STREAM-INF:BANDWIDTH=1000',
      'v.m3u8',
    ].join('\n');
    const pl = parseM3u8(text, BASE);
    expect(pl.type === 'master' && pl.encryption).toBe('aes-128');
  });

  it('rejects a master without variants', () => {
    expect(() => parseM3u8('#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\n', BASE)).toThrow(/no variants/);
  });
});

describe('parseM3u8 — media playlists', () => {
  it('parses segments, durations, relative URLs and ENDLIST', () => {
    const text = [
      '#EXTM3U',
      '#EXT-X-VERSION:3',
      '#EXT-X-TARGETDURATION:4',
      '#EXT-X-MEDIA-SEQUENCE:10',
      '#EXTINF:4.000,',
      'seg-10.ts',
      '#EXTINF:3.5,',
      '/abs/seg-11.ts',
      '#EXTINF:2.0,',
      'https://other.example.com/seg-12.ts?x=1',
      '#EXT-X-ENDLIST',
    ].join('\n');
    const pl = parseM3u8(text, MEDIA_BASE);
    expect(pl.type).toBe('media');
    if (pl.type !== 'media') return;
    expect(pl.segments.map((s) => s.url)).toEqual([
      'https://cdn.example.com/hls/sub/seg-10.ts',
      'https://cdn.example.com/abs/seg-11.ts',
      'https://other.example.com/seg-12.ts?x=1',
    ]);
    expect(pl.totalDuration).toBeCloseTo(9.5);
    expect(pl.live).toBe(false);
    expect(pl.encryption).toBe('none');
    expect(pl.hasByteRange).toBe(false);
    expect(pl.initUrl).toBeUndefined();
  });

  it('treats a playlist without ENDLIST as live', () => {
    const pl = parseM3u8('#EXTM3U\n#EXTINF:2,\na.ts\n', MEDIA_BASE);
    expect(pl.type === 'media' && pl.live).toBe(true);
  });

  it('detects AES-128, SAMPLE-AES and ignores METHOD=NONE', () => {
    const aes = parseM3u8(
      '#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="k.key",IV=0x00000000000000000000000000000001\n#EXTINF:2,\na.ts\n#EXT-X-ENDLIST\n',
      MEDIA_BASE,
    );
    expect(aes.type === 'media' && aes.encryption).toBe('aes-128');

    const sample = parseM3u8('#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://key"\n#EXTINF:2,\na.ts\n#EXT-X-ENDLIST\n', MEDIA_BASE);
    expect(sample.type === 'media' && sample.encryption).toBe('sample-aes');

    const none = parseM3u8('#EXTM3U\n#EXT-X-KEY:METHOD=NONE\n#EXTINF:2,\na.ts\n#EXT-X-ENDLIST\n', MEDIA_BASE);
    expect(none.type === 'media' && none.encryption).toBe('none');
  });

  it('flags encryption that only starts on later segments', () => {
    const pl = parseM3u8('#EXTM3U\n#EXTINF:2,\na.ts\n#EXT-X-KEY:METHOD=AES-128,URI="k.key"\n#EXTINF:2,\nb.ts\n#EXT-X-ENDLIST\n', MEDIA_BASE);
    expect(pl.type === 'media' && pl.encryption).toBe('aes-128');
  });

  it('parses EXT-X-MAP init segment for fMP4', () => {
    const pl = parseM3u8('#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXT-X-KEY:METHOD=NONE\n#EXTINF:2,\nseg1.m4s\n#EXT-X-ENDLIST\n', MEDIA_BASE);
    expect(pl.type).toBe('media');
    if (pl.type !== 'media') return;
    expect(pl.initUrl).toBe('https://cdn.example.com/hls/sub/init.mp4');
    expect(pl.encryption).toBe('none');
    expect(pl.segments[0].url).toBe('https://cdn.example.com/hls/sub/seg1.m4s');
  });

  it('flags EXT-X-BYTERANGE as unsupported', () => {
    const pl = parseM3u8('#EXTM3U\n#EXT-X-BYTERANGE:1000@0\n#EXTINF:2,\nvideo.ts\n#EXT-X-ENDLIST\n', MEDIA_BASE);
    expect(pl.type === 'media' && pl.hasByteRange).toBe(true);
  });

  it('rejects non-playlist text', () => {
    expect(() => parseM3u8('<html>nope</html>', MEDIA_BASE)).toThrow(/Not an HLS playlist/);
    expect(() => parseM3u8('', MEDIA_BASE)).toThrow();
  });
});
