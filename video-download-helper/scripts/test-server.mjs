// Local dev test site: serves generated sample media + simple HTML pages that exercise detection.
import http from 'node:http';
import { readFileSync, existsSync, statSync } from 'node:fs';
import { dirname, extname, join, normalize, resolve, sep } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const mediaDir = join(root, 'test-site', 'media');

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.mp4': 'video/mp4',
  '.webm': 'video/webm',
  '.m3u8': 'application/vnd.apple.mpegurl',
  '.mpd': 'application/dash+xml',
  '.ts': 'video/mp2t',
  '.m4s': 'video/iso.segment',
  '.key': 'application/octet-stream',
};

const page = (title, body) => `<!doctype html><html><head><meta charset="utf-8"><title>${title}</title></head><body>${body}</body></html>`;

const PAGES = {
  '/': page(
    'VDH Test Site',
    `<h1>VDH test pages</h1><ul>
      <li><a href="/all.html">all.html</a> — mp4 + webm + hls master + encrypted hls + live hls + dash</li>
      <li><a href="/mp4.html">mp4.html</a> — single &lt;video&gt; mp4</li>
      <li><a href="/hls.html">hls.html</a> — HLS master (TS)</li>
      <li><a href="/hls-fmp4.html">hls-fmp4.html</a> — HLS fMP4</li>
      <li><a href="/dash.html">dash.html</a> — DASH VOD</li>
      <li><a href="/noext.html">noext.html</a> — extension-less URL served as video/mp4</li>
      <li><a href="/encrypted.html">encrypted.html</a> — AES-128 HLS</li>
      <li><a href="/live.html">live.html</a> — playlist without ENDLIST</li>
      <li><a href="/slow.html">slow.html</a> — slow HLS for cancel testing</li>
    </ul>`,
  ),
  '/all.html': page(
    'VDH Test — All Media',
    `<h1>All media</h1>
    <video id="v1" src="/media/sample.mp4" controls preload="auto" width="320"></video>
    <video id="v2" controls preload="auto" width="320"><source src="/media/sample.webm" type="video/webm" /></video>
    <script>
      fetch('/media/hls/master.m3u8').then(r => r.text());
      fetch('/media/hls-enc/enc.m3u8').then(r => r.text());
      fetch('/media/hls/live.m3u8').then(r => r.text());
      fetch('/media/dash/manifest.mpd').then(r => r.text());
    </script>`,
  ),
  '/mp4.html': page('MP4 Test Page', `<video src="/media/sample.mp4" controls preload="auto" width="480"></video>`),
  '/hls.html': page(
    'HLS Test Page',
    `<video id="v" controls width="480"></video>
     <script>fetch('/media/hls/master.m3u8').then(r => r.text());</script>`,
  ),
  '/hls-fmp4.html': page('HLS fMP4 Test Page', `<script>fetch('/media/hls-fmp4/fmp4.m3u8').then(r => r.text());</script>`),
  '/dash.html': page('DASH Test Page', `<script>fetch('/media/dash/manifest.mpd').then(r => r.text());</script>`),
  '/noext.html': page(
    'No Extension Test Page',
    `<video src="/api/stream?id=1" controls preload="auto" width="480"></video>`,
  ),
  '/encrypted.html': page('Encrypted HLS Test Page', `<script>fetch('/media/hls-enc/enc.m3u8').then(r => r.text());</script>`),
  '/live.html': page('Live HLS Test Page', `<script>fetch('/media/hls/live.m3u8').then(r => r.text());</script>`),
  '/slow.html': page('Slow HLS Test Page', `<script>fetch('/slow/master.m3u8').then(r => r.text());</script>`),
};

function sendBody(req, res, body, mime, extra = {}) {
  res.writeHead(200, { 'content-type': mime, 'content-length': body.length, 'accept-ranges': 'bytes', ...extra });
  res.end(req.method === 'HEAD' ? undefined : body);
}

function sendFile(req, res, filePath, delayMs = 0) {
  const mime = MIME[extname(filePath).toLowerCase()] ?? 'application/octet-stream';
  const respond = () => {
    const stat = statSync(filePath);
    const range = req.headers.range;
    if (range) {
      const m = /^bytes=(\d*)-(\d*)$/.exec(range);
      if (m) {
        const start = m[1] ? Number(m[1]) : 0;
        const end = m[2] ? Math.min(Number(m[2]), stat.size - 1) : stat.size - 1;
        if (start <= end && end < stat.size) {
          const buf = readFileSync(filePath).subarray(start, end + 1);
          res.writeHead(206, {
            'content-type': mime,
            'content-length': buf.length,
            'content-range': `bytes ${start}-${end}/${stat.size}`,
            'accept-ranges': 'bytes',
          });
          res.end(req.method === 'HEAD' ? undefined : buf);
          return;
        }
      }
    }
    const buf = readFileSync(filePath);
    sendBody(req, res, buf, mime);
  };
  if (delayMs > 0) setTimeout(respond, delayMs);
  else respond();
}

const slowMaster = ['#EXTM3U', '#EXT-X-STREAM-INF:BANDWIDTH=420000,RESOLUTION=640x360', 'media.m3u8', ''].join('\n');
const slowMedia = [
  '#EXTM3U',
  '#EXT-X-VERSION:3',
  '#EXT-X-TARGETDURATION:2',
  '#EXT-X-MEDIA-SEQUENCE:0',
  '#EXTINF:2.0,',
  'seg0.ts?delay=700',
  '#EXTINF:2.0,',
  'seg1.ts?delay=700',
  '#EXTINF:1.0,',
  'seg2.ts?delay=700',
  '#EXT-X-ENDLIST',
  '',
].join('\n');
const SLOW_SEG = { '/slow/seg0.ts': '360p_000.ts', '/slow/seg1.ts': '360p_001.ts', '/slow/seg2.ts': '360p_002.ts' };

export function createHandler() {
  return (req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    const pathname = url.pathname;
    try {
      if (PAGES[pathname]) return sendBody(req, res, Buffer.from(PAGES[pathname]), MIME['.html']);
      if (pathname === '/api/stream') return sendFile(req, res, join(mediaDir, 'sample.mp4'));
      if (pathname === '/slow/master.m3u8') return sendBody(req, res, Buffer.from(slowMaster), MIME['.m3u8']);
      if (pathname === '/slow/media.m3u8') return sendBody(req, res, Buffer.from(slowMedia), MIME['.m3u8']);
      if (SLOW_SEG[pathname]) return sendFile(req, res, join(mediaDir, 'hls', SLOW_SEG[pathname]), Number(url.searchParams.get('delay') ?? 0));
      if (pathname.startsWith('/media/')) {
        const rel = decodeURIComponent(pathname.slice('/media/'.length));
        const filePath = normalize(join(mediaDir, rel));
        if (!filePath.startsWith(mediaDir + sep)) {
          res.writeHead(403).end();
          return;
        }
        if (!existsSync(filePath)) {
          res.writeHead(404, { 'content-type': 'text/plain' }).end('not found');
          return;
        }
        return sendFile(req, res, filePath, Number(url.searchParams.get('delay') ?? 0));
      }
      res.writeHead(404, { 'content-type': 'text/plain' }).end('not found');
    } catch (e) {
      res.writeHead(500, { 'content-type': 'text/plain' }).end(String(e?.message ?? e));
    }
  };
}

export function startServer({ port = 8787 } = {}) {
  return new Promise((resolveP, rejectP) => {
    const server = http.createServer(createHandler());
    server.on('error', rejectP);
    server.listen(port, '127.0.0.1', () => {
      resolveP({ server, port, url: `http://127.0.0.1:${port}` });
    });
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  if (!existsSync(join(mediaDir, 'sample.mp4'))) {
    console.error('Fixtures missing. Run: npm run fixtures');
    process.exit(1);
  }
  startServer().then(({ url }) => console.log(`VDH test site: ${url} (pages: /all.html, /hls.html, /dash.html, ...)`));
}
