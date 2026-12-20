import { describe, expect, it } from 'vitest';
import { formatBitrate, formatBytes, formatDuration, formatResolution, formatSpeed } from '../src/shared/format';

describe('formatBytes', () => {
  it('formats across units', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(512)).toBe('512 B');
    expect(formatBytes(1024)).toBe('1.00 KB');
    expect(formatBytes(1536)).toBe('1.50 KB');
    expect(formatBytes(10 * 1024 * 1024)).toBe('10.0 MB');
    expect(formatBytes(123 * 1024 * 1024)).toBe('123 MB');
    expect(formatBytes(undefined)).toBe('—');
    expect(formatBytes(NaN)).toBe('—');
  });
});

describe('formatSpeed / formatBitrate', () => {
  it('formats speed', () => {
    expect(formatSpeed(2.5 * 1024 * 1024)).toBe('2.50 MB/s');
    expect(formatSpeed(0)).toBe('');
    expect(formatSpeed(undefined)).toBe('');
  });
  it('formats bitrate', () => {
    expect(formatBitrate(4_800_000)).toBe('4.8 Mbps');
    expect(formatBitrate(800_000)).toBe('800 kbps');
    expect(formatBitrate(undefined)).toBe('');
  });
});

describe('formatDuration', () => {
  it('formats m:ss and h:mm:ss', () => {
    expect(formatDuration(65)).toBe('1:05');
    expect(formatDuration(3723)).toBe('1:02:03');
    expect(formatDuration(0)).toBe('');
    expect(formatDuration(undefined)).toBe('');
  });
});

describe('formatResolution', () => {
  it('formats WxH or height only', () => {
    expect(formatResolution(1920, 1080)).toBe('1920×1080');
    expect(formatResolution(undefined, 720)).toBe('720p');
    expect(formatResolution()).toBe('');
  });
});
