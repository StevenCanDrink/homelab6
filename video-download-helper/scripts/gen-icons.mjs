// Draws the extension icon from scratch (no external assets) and writes PNGs.
import { deflateSync } from 'node:zlib';
import { mkdirSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const outDir = join(root, 'public/icons');
mkdirSync(outDir, { recursive: true });

// ---- minimal PNG encoder (RGBA8, filter 0) ----
const crcTable = new Uint32Array(256).map((_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});
function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) c = crcTable[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}
function chunk(type, data) {
  const out = Buffer.alloc(12 + data.length);
  out.writeUInt32BE(data.length, 0);
  out.write(type, 4, 'ascii');
  data.copy(out, 8);
  out.writeUInt32BE(crc32(out.subarray(4, 8 + data.length)), 8 + data.length);
  return out;
}
function encodePng(width, height, rgba) {
  const sig = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 6; // RGBA
  const stride = width * 4;
  const raw = Buffer.alloc((stride + 1) * height);
  for (let y = 0; y < height; y++) {
    raw[y * (stride + 1)] = 0;
    Buffer.from(rgba.buffer, rgba.byteOffset + y * stride, stride).copy(raw, y * (stride + 1) + 1);
  }
  return Buffer.concat([sig, chunk('IHDR', ihdr), chunk('IDAT', deflateSync(raw, { level: 9 })), chunk('IEND', Buffer.alloc(0))]);
}

// ---- vector glyph (normalized 0..1 coordinates) ----
function insideRoundRect(x, y, cx, cy, hx, hy, r) {
  const dx = Math.abs(x - cx) - (hx - r);
  const dy = Math.abs(y - cy) - (hy - r);
  return Math.hypot(Math.max(dx, 0), Math.max(dy, 0)) + Math.min(Math.max(dx, dy), 0) - r < 0;
}
function insideTriangle(x, y, ax, ay, bx, by, cx, cy) {
  const d1 = (x - bx) * (ay - by) - (ax - bx) * (y - by);
  const d2 = (x - cx) * (by - cy) - (bx - cx) * (y - cy);
  const d3 = (x - ax) * (cy - ay) - (cx - ax) * (y - ay);
  const neg = d1 < 0 || d2 < 0 || d3 < 0;
  const pos = d1 > 0 || d2 > 0 || d3 > 0;
  return !(neg && pos);
}
function insideGlyph(x, y) {
  return (
    insideRoundRect(x, y, 0.5, 0.39, 0.068, 0.165, 0.035) || // arrow shaft
    insideTriangle(x, y, 0.5, 0.72, 0.285, 0.47, 0.715, 0.47) || // arrow head
    insideRoundRect(x, y, 0.5, 0.85, 0.235, 0.04, 0.04) // tray line
  );
}
const lerp = (a, b, t) => a + (b - a) * t;

function renderIcon(size) {
  const SS = 8;
  const W = size * SS;
  const buf = new Float64Array(W * W * 4); // premultiplied rgb + alpha
  for (let py = 0; py < W; py++) {
    for (let px = 0; px < W; px++) {
      const x = (px + 0.5) / W;
      const y = (py + 0.5) / W;
      const i = (py * W + px) * 4;
      if (!insideRoundRect(x, y, 0.5, 0.5, 0.47, 0.47, 0.225)) continue;
      const t = Math.max(0, Math.min(1, (x * 0.55 + y * 0.45 - 0.08) / 0.84));
      let r = lerp(99, 67, t), g = lerp(102, 56, t), b = lerp(241, 202, t);
      if (insideGlyph(x, y)) { r = 255; g = 255; b = 255; }
      buf[i] = r; buf[i + 1] = g; buf[i + 2] = b; buf[i + 3] = 1;
    }
  }
  const out = new Uint8Array(size * size * 4);
  const n = SS * SS;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      let r = 0, g = 0, b = 0, a = 0;
      for (let sy = 0; sy < SS; sy++) {
        for (let sx = 0; sx < SS; sx++) {
          const i = ((y * SS + sy) * W + (x * SS + sx)) * 4;
          r += buf[i]; g += buf[i + 1]; b += buf[i + 2]; a += buf[i + 3];
        }
      }
      const o = (y * size + x) * 4;
      out[o] = a > 0 ? Math.round(r / a) : 0;
      out[o + 1] = a > 0 ? Math.round(g / a) : 0;
      out[o + 2] = a > 0 ? Math.round(b / a) : 0;
      out[o + 3] = Math.round((a / n) * 255);
    }
  }
  return out;
}

for (const size of [16, 32, 48, 128]) {
  const rgba = renderIcon(size);
  writeFileSync(join(outDir, `icon${size}.png`), encodePng(size, size, rgba));
  console.log(`wrote public/icons/icon${size}.png`);
}
