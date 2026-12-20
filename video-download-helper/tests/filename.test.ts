import { describe, expect, it } from 'vitest';
import { directDownloadName, displayBaseName, sanitizeFilename, streamOutputName, stripExt } from '../src/shared/filename';

describe('sanitizeFilename', () => {
  it('replaces characters Windows forbids', () => {
    expect(sanitizeFilename('a<b>c:d"e/f\\g|h?i*j')).toBe('a b c d e f g h i j');
  });
  it('strips control characters and trims dots/spaces', () => {
    expect(sanitizeFilename('  .hidden' + String.fromCharCode(7) + 'name.  ')).toBe('hidden name');
    expect(sanitizeFilename('...')).toBe('video');
    expect(sanitizeFilename('')).toBe('video');
  });
  it('escapes reserved device names', () => {
    expect(sanitizeFilename('CON')).toBe('_CON');
    expect(sanitizeFilename('nul.txt')).toBe('_nul.txt');
    expect(sanitizeFilename('console')).toBe('console');
  });
  it('caps length', () => {
    const out = sanitizeFilename('x'.repeat(300));
    expect(out.length).toBeLessThanOrEqual(120);
  });
});

describe('stripExt / displayBaseName', () => {
  it('strips the extension', () => {
    expect(stripExt('movie.mp4')).toBe('movie');
    expect(stripExt('noext')).toBe('noext');
  });
  it('replaces generic manifest names with the page title', () => {
    expect(displayBaseName('master.m3u8', 'Big Buck Bunny — Demo')).toBe('Big Buck Bunny — Demo');
    expect(displayBaseName('index.mp4', 'Page Title')).toBe('Page Title');
    expect(displayBaseName('interview.mp4', 'Page Title')).toBe('interview');
    expect(displayBaseName('master.m3u8', '')).toBe('video');
    expect(displayBaseName('', '')).toBe('video');
  });
});

describe('download names', () => {
  it('keeps a real filename for direct downloads', () => {
    expect(directDownloadName('holiday clip.mp4', 'mp4', 'Title')).toBe('holiday clip.mp4');
    expect(directDownloadName('clip.mov', 'mp4', 'Title')).toBe('clip.mov.mp4');
    expect(directDownloadName('clip', 'webm', 'Title')).toBe('clip.webm');
  });
  it('uses the page title for generic names', () => {
    expect(directDownloadName('video.mp4', 'mp4', 'My Page: Part 1')).toBe('My Page Part 1.mp4');
    expect(directDownloadName('playlist.m3u8', 'mp4', 'Demo')).toBe('Demo.mp4');
  });
  it('streams always output mp4', () => {
    expect(streamOutputName('master.m3u8', 'Demo Video')).toBe('Demo Video.mp4');
    expect(streamOutputName('manifest.mpd', 'Demo')).toBe('Demo.mp4');
    expect(streamOutputName('episode2.m3u8', '')).toBe('episode2.mp4');
    expect(streamOutputName('', '')).toBe('video.mp4');
  });
});
