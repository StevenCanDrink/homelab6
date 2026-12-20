// Generates local sample media (MP4, WebM, HLS, fMP4 HLS, encrypted HLS, live HLS, DASH)
// into test-site/media using the host ffmpeg. Used only by the dev test server + E2E script.
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, writeFileSync, copyFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const media = join(root, 'test-site', 'media');

function ffmpeg(args, opts = {}) {
  const r = spawnSync('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y', ...args], { encoding: 'utf8', cwd: opts.cwd });
  if (r.error) throw new Error(`ffmpeg not found: ${r.error.message}`);
  if (r.status !== 0) throw new Error(`ffmpeg failed (${r.status}):\nffmpeg ${args.join(' ')}\n${r.stderr}`);
}

for (const dir of ['', 'hls', 'hls-enc', 'hls-fmp4', 'dash']) mkdirSync(join(media, dir), { recursive: true });

const lavfiVideo = (size, rate, dur) => `testsrc2=size=${size}:rate=${rate}:duration=${dur}`;
const lavfiAudio = (freq, dur, sr = 48000) => `sine=frequency=${freq}:sample_rate=${sr}:duration=${dur}`;

// ---- direct files ----
console.log('sample.mp4');
ffmpeg([
  '-f', 'lavfi', '-i', lavfiVideo('640x360', 25, 6),
  '-f', 'lavfi', '-i', lavfiAudio(440, 6),
  '-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p', '-b:v', '350k',
  '-c:a', 'aac', '-b:a', '64k',
  '-movflags', '+faststart',
  join(media, 'sample.mp4'),
]);

console.log('sample.webm');
ffmpeg([
  '-f', 'lavfi', '-i', lavfiVideo('320x240', 15, 4),
  '-f', 'lavfi', '-i', lavfiAudio(330, 4),
  '-c:v', 'libvpx', '-deadline', 'realtime', '-cpu-used', '8', '-b:v', '180k',
  '-c:a', 'libopus', '-b:a', '48k',
  join(media, 'sample.webm'),
]);

// ---- HLS TS, two qualities ----
console.log('hls 720p');
ffmpeg([
  '-f', 'lavfi', '-i', lavfiVideo('1280x720', 25, 5),
  '-f', 'lavfi', '-i', lavfiAudio(440, 5),
  '-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p', '-b:v', '900k', '-g', '50',
  '-c:a', 'aac', '-b:a', '96k',
  '-f', 'hls', '-hls_time', '2', '-hls_playlist_type', 'vod',
  '-hls_segment_filename', join(media, 'hls', '720p_%03d.ts'),
  join(media, 'hls', '720p.m3u8'),
]);

console.log('hls 360p');
ffmpeg([
  '-f', 'lavfi', '-i', lavfiVideo('640x360', 25, 5),
  '-f', 'lavfi', '-i', lavfiAudio(440, 5),
  '-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p', '-b:v', '300k', '-g', '50',
  '-c:a', 'aac', '-b:a', '64k',
  '-f', 'hls', '-hls_time', '2', '-hls_playlist_type', 'vod',
  '-hls_segment_filename', join(media, 'hls', '360p_%03d.ts'),
  join(media, 'hls', '360p.m3u8'),
]);

writeFileSync(
  join(media, 'hls', 'master.m3u8'),
  [
    '#EXTM3U',
    '#EXT-X-VERSION:3',
    '#EXT-X-STREAM-INF:BANDWIDTH=1100000,RESOLUTION=1280x720,CODECS="avc1.64001f,mp4a.40.2"',
    '720p.m3u8',
    '#EXT-X-STREAM-INF:BANDWIDTH=420000,RESOLUTION=640x360,CODECS="avc1.4d401e,mp4a.40.2"',
    '360p.m3u8',
    '',
  ].join('\n'),
);

// live playlist: same segments without ENDLIST
const vod360 = readFileSync(join(media, 'hls', '360p.m3u8'), 'utf8');
writeFileSync(join(media, 'hls', 'live.m3u8'), vod360.replace(/#EXT-X-ENDLIST\s*/g, ''));

// ---- encrypted HLS (AES-128) ----
console.log('hls encrypted');
const key = Buffer.from('0123456789abcdef0123456789abcdef', 'utf8');
mkdirSync(join(media, 'hls-enc'), { recursive: true });
writeFileSync(join(media, 'hls-enc', 'enc.key'), key);
const keyinfo = join(media, 'hls-enc', 'keyinfo.txt');
writeFileSync(
  keyinfo,
  ['http://127.0.0.1:8787/media/hls-enc/enc.key', join(media, 'hls-enc', 'enc.key'), ''].join('\n'),
);
ffmpeg([
  '-f', 'lavfi', '-i', lavfiVideo('320x240', 15, 4),
  '-f', 'lavfi', '-i', lavfiAudio(440, 4),
  '-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p', '-b:v', '200k', '-g', '30',
  '-c:a', 'aac', '-b:a', '48k',
  '-f', 'hls', '-hls_time', '2', '-hls_playlist_type', 'vod',
  '-hls_key_info_file', keyinfo,
  '-hls_segment_filename', join(media, 'hls-enc', 'enc_%03d.ts'),
  join(media, 'hls-enc', 'enc.m3u8'),
]);

// ---- fMP4 HLS ----
console.log('hls fmp4');
ffmpeg([
  '-f', 'lavfi', '-i', lavfiVideo('640x360', 25, 5),
  '-f', 'lavfi', '-i', lavfiAudio(440, 5),
  '-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p', '-b:v', '300k', '-g', '50',
  '-c:a', 'aac', '-b:a', '64k',
  '-f', 'hls', '-hls_time', '2', '-hls_playlist_type', 'vod',
  '-hls_segment_type', 'fmp4', '-hls_fmp4_init_filename', 'init.mp4',
  '-hls_segment_filename', 'seg_%03d.m4s',
  'fmp4.m3u8',
], { cwd: join(media, 'hls-fmp4') });

// ---- DASH (two video qualities + one audio adaptation set) ----
console.log('dash');
ffmpeg([
  '-f', 'lavfi', '-i', lavfiVideo('1280x720', 25, 6),
  '-f', 'lavfi', '-i', lavfiVideo('640x360', 25, 6),
  '-f', 'lavfi', '-i', lavfiAudio(440, 6),
  '-map', '0:v', '-map', '1:v', '-map', '2:a',
  '-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p',
  '-b:v:0', '800k', '-b:v:1', '300k', '-g', '50',
  '-c:a', 'aac', '-b:a', '64k',
  '-f', 'dash', '-seg_duration', '2', '-use_template', '1', '-use_timeline', '1',
  '-adaptation_sets', 'id=0,streams=v id=1,streams=a',
  'manifest.mpd',
], { cwd: join(media, 'dash') });

// copy the DASH init segment into a harmless place? Not needed.
copyFileSync(join(media, 'dash', 'manifest.mpd'), join(media, 'dash', 'manifest.mpd')); // no-op keeps file present
if (!existsSync(join(media, 'hls', 'master.m3u8'))) throw new Error('HLS master missing after generation');
console.log('Fixtures ready in test-site/media');
