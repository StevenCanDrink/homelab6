import { describe, expect, it } from 'vitest';
import {
  basenameFromUrl,
  classifyByContentType,
  classifyByUrl,
  classifyRequest,
  isHttpUrl,
  isYouTubeUrl,
  resolutionFromText,
} from '../src/shared/classify';

describe('classifyByUrl', () => {
  it('recognises media extensions', () => {
    expect(classifyByUrl('https://cdn.example.com/v/movie.mp4')).toBe('mp4');
    expect(classifyByUrl('https://cdn.example.com/v/movie.webm?token=1')).toBe('webm');
    expect(classifyByUrl('https://cdn.example.com/hls/master.m3u8')).toBe('hls');
    expect(classifyByUrl('https://cdn.example.com/dash/manifest.mpd#frag')).toBe('dash');
  });
  it('ignores segment and sidecar files', () => {
    expect(classifyByUrl('https://cdn.example.com/hls/seg-001.ts')).toBeNull();
    expect(classifyByUrl('https://cdn.example.com/dash/chunk-00001.m4s')).toBeNull();
    expect(classifyByUrl('https://cdn.example.com/dash/init-stream0.m4s')).toBeNull();
    expect(classifyByUrl('https://cdn.example.com/v/init.mp4')).toBeNull();
    expect(classifyByUrl('https://cdn.example.com/v/subtitles.vtt')).toBeNull();
  });
  it('returns null for unknown or malformed urls', () => {
    expect(classifyByUrl('https://example.com/watch?id=1')).toBeNull();
    expect(classifyByUrl('not a url')).toBeNull();
    expect(classifyByUrl('blob:https://example.com/abc')).toBeNull();
  });
});

describe('classifyByContentType', () => {
  it('maps playlist and video mime types', () => {
    expect(classifyByContentType('application/vnd.apple.mpegurl')).toBe('hls');
    expect(classifyByContentType('application/x-mpegURL; charset=utf-8')).toBe('hls');
    expect(classifyByContentType('audio/mpegurl')).toBe('hls');
    expect(classifyByContentType('application/dash+xml')).toBe('dash');
    expect(classifyByContentType('video/mp4')).toBe('mp4');
    expect(classifyByContentType('video/webm')).toBe('webm');
  });
  it('does not treat segments, images or audio as downloadable video', () => {
    expect(classifyByContentType('video/mp2t')).toBeNull();
    expect(classifyByContentType('image/png')).toBeNull();
    expect(classifyByContentType('audio/mp4')).toBeNull();
    expect(classifyByContentType(undefined)).toBeNull();
  });
});

describe('classifyRequest', () => {
  it('uses content type when the url has no extension', () => {
    expect(classifyRequest('https://example.com/api/stream?id=7', 'video/mp4', 'media')).toBe('mp4');
    expect(classifyRequest('https://example.com/playlist?id=7', 'application/vnd.apple.mpegurl', 'xmlhttprequest')).toBe('hls');
  });
  it('prefers the segment exclusion over the content type', () => {
    expect(classifyRequest('https://example.com/dash/chunk-1.m4s', 'video/mp4', 'xmlhttprequest')).toBeNull();
    expect(classifyRequest('https://example.com/hls/seg.ts', 'video/mp2t', 'media')).toBeNull();
  });
  it('rejects non-media resource types', () => {
    expect(classifyRequest('https://example.com/app.js', undefined, 'script')).toBeNull();
    expect(classifyRequest('https://example.com/sample.mp4', 'video/mp4', 'script')).toBeNull();
    expect(classifyRequest('https://example.com/page.mp4', 'video/mp4', 'main_frame')).toBeNull();
  });
  it('rejects non-http schemes', () => {
    expect(classifyRequest('blob:https://example.com/x', 'video/mp4', 'media')).toBeNull();
  });
});

describe('isYouTubeUrl', () => {
  it('matches YouTube hosts only', () => {
    expect(isYouTubeUrl('https://www.youtube.com/watch?v=abc')).toBe(true);
    expect(isYouTubeUrl('https://youtu.be/abc')).toBe(true);
    expect(isYouTubeUrl('https://rr3---sn.googlevideo.com/videoplayback')).toBe(true);
    expect(isYouTubeUrl('https://notyoutube.com/video.mp4')).toBe(false);
    expect(isYouTubeUrl('https://example.com/youtube.com.mp4')).toBe(false);
    expect(isYouTubeUrl(undefined)).toBe(false);
  });
});

describe('resolutionFromText', () => {
  it('parses WxH and p-style hints', () => {
    expect(resolutionFromText('https://cdn.example.com/movie_1920x1080.mp4')).toEqual({ width: 1920, height: 1080 });
    expect(resolutionFromText('https://cdn.example.com/720p/stream.mp4')).toEqual({ height: 720 });
    expect(resolutionFromText('https://cdn.example.com/clip-1080p.mp4')).toEqual({ height: 1080 });
    expect(resolutionFromText('https://cdn.example.com/video.mp4')).toEqual({});
    expect(resolutionFromText('https://cdn.example.com/2024p1/file.mp4')).toEqual({});
  });
});

describe('helpers', () => {
  it('basenameFromUrl decodes and strips query', () => {
    expect(basenameFromUrl('https://cdn.example.com/a/my%20movie.mp4?x=1')).toBe('my movie.mp4');
    expect(basenameFromUrl('https://cdn.example.com/')).toBe('');
  });
  it('isHttpUrl', () => {
    expect(isHttpUrl('http://a.b/c')).toBe(true);
    expect(isHttpUrl('blob:https://a.b/c')).toBe(false);
    expect(isHttpUrl(undefined)).toBe(false);
  });
});
