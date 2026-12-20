import { build } from 'vite';
import { cpSync, mkdirSync, existsSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');

await build({ root, configFile: join(root, 'vite.config.ts'), logLevel: 'info' });

// Ship the ffmpeg.wasm single-thread core inside the extension (no remote code, MV3-safe).
const coreSrc = join(root, 'node_modules/@ffmpeg/core/dist/umd');
const ffmpegDest = join(root, 'dist/ffmpeg');
mkdirSync(ffmpegDest, { recursive: true });
for (const file of ['ffmpeg-core.js', 'ffmpeg-core.wasm']) {
  const src = join(coreSrc, file);
  if (!existsSync(src)) throw new Error(`Missing ${src} — run npm install first`);
  cpSync(src, join(ffmpegDest, file));
}
console.log('Copied ffmpeg core files into dist/ffmpeg/');
