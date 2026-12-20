import { describe, expect, it } from 'vitest';
import { mergeCandidates, type StoredMedia } from '../src/shared/merge';

describe('mergeCandidates', () => {
  it('merges DOM findings into network entries and fills resolution/duration', () => {
    const stored: StoredMedia[] = [{ url: 'https://cdn.example.com/vid.mp4', kind: 'mp4', size: 12345, mime: 'video/mp4' }];
    const merged = mergeCandidates(stored, [{ url: 'https://cdn.example.com/vid.mp4', width: 1280, height: 720, durationSec: 12.5 }]);
    expect(merged).toHaveLength(1);
    expect(merged[0]).toMatchObject({ source: 'network', width: 1280, height: 720, durationSec: 12.5, size: 12345 });
  });

  it('adds DOM-only http media, skips blob and unknown extensions', () => {
    const merged = mergeCandidates([], [
      { url: 'blob:https://example.com/abc', width: 1920, height: 1080 },
      { url: 'https://cdn.example.com/movie_1080p.webm', width: 1920, height: 1080 },
      { url: 'https://cdn.example.com/no-extension', width: 100, height: 100 },
    ]);
    expect(merged).toHaveLength(1);
    expect(merged[0]).toMatchObject({ kind: 'webm', source: 'dom', width: 1920, height: 1080 });
  });

  it('matches extension-less network entries with DOM metadata', () => {
    const stored: StoredMedia[] = [{ url: 'https://example.com/api/stream?id=7', kind: 'mp4' }];
    const merged = mergeCandidates(stored, [{ url: 'https://example.com/api/stream?id=7', width: 640, height: 360 }]);
    expect(merged).toHaveLength(1);
    expect(merged[0]).toMatchObject({ kind: 'mp4', width: 640, height: 360, source: 'network' });
  });

  it('drops playlist byte sizes and derives resolution from the URL', () => {
    const stored: StoredMedia[] = [
      { url: 'https://cdn.example.com/720p/master.m3u8', kind: 'hls', size: 512 },
      { url: 'https://cdn.example.com/1080p/manifest.mpd', kind: 'dash', size: 900 },
    ];
    const merged = mergeCandidates(stored, []);
    expect(merged.find((c) => c.kind === 'hls')).toMatchObject({ size: undefined, height: 720 });
    expect(merged.find((c) => c.kind === 'dash')).toMatchObject({ size: undefined, height: 1080 });
  });

  it('excludes YouTube URLs from both sources', () => {
    const stored: StoredMedia[] = [
      { url: 'https://rr1---sn.googlevideo.com/videoplayback?id=1', kind: 'mp4' },
      { url: 'https://example.com/ok.mp4', kind: 'mp4' },
    ];
    const merged = mergeCandidates(stored, [{ url: 'https://www.youtube.com/watch?v=1' }]);
    expect(merged.map((c) => c.url)).toEqual(['https://example.com/ok.mp4']);
  });

  it('sorts direct media before manifests', () => {
    const stored: StoredMedia[] = [
      { url: 'https://cdn.example.com/dash/manifest.mpd', kind: 'dash' },
      { url: 'https://cdn.example.com/hls/master.m3u8', kind: 'hls' },
      { url: 'https://cdn.example.com/b.webm', kind: 'webm' },
      { url: 'https://cdn.example.com/a.mp4', kind: 'mp4' },
    ];
    expect(mergeCandidates(stored, []).map((c) => c.kind)).toEqual(['mp4', 'webm', 'hls', 'dash']);
  });
});
