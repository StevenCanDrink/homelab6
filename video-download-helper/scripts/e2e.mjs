// End-to-end run in a real Chromium with the unpacked extension loaded.
// Requires: npm run build && npm run fixtures
import { chromium } from 'playwright-core';
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { startServer } from './test-server.mjs';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const dist = join(root, 'dist');
const outDir = join(root, 'test-output');
const runId = String(Date.now());
const runDir = join(outDir, 'runs', runId);
const downloadsDir = join(runDir, 'downloads');
const profileDir = join(runDir, 'profile');
const PORT = 8787;

const results = [];
function check(name, ok, detail = '') {
  results.push({ name, ok: !!ok, detail });
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ` — ${detail}` : ''}`);
}

function findChrome() {
  if (process.env.CHROME_PATH && existsSync(process.env.CHROME_PATH)) return process.env.CHROME_PATH;
  const pwRoot = join(process.env.LOCALAPPDATA ?? '', 'ms-playwright');
  if (existsSync(pwRoot)) {
    const dirs = readdirSync(pwRoot).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse();
    for (const d of dirs) {
      const exe = join(pwRoot, d, 'chrome-win64', 'chrome.exe');
      if (existsSync(exe)) return exe;
    }
  }
  for (const p of ['C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe']) {
    if (existsSync(p)) return p;
  }
  throw new Error('No Chromium/Chrome/Edge executable found. Set CHROME_PATH.');
}

function ffprobe(file) {
  const r = spawnSync('ffprobe', ['-v', 'error', '-show_entries', 'stream=codec_type,codec_name,width,height', '-show_entries', 'format=duration', '-of', 'json', file], { encoding: 'utf8' });
  if (r.error) return null;
  try {
    return JSON.parse(r.stdout);
  } catch {
    return null;
  }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------- prepare ----------
mkdirSync(join(profileDir, 'Default'), { recursive: true });
mkdirSync(downloadsDir, { recursive: true });
mkdirSync(outDir, { recursive: true });

if (!existsSync(join(dist, 'manifest.json'))) throw new Error('dist/ not built — run npm run build');
const server = await startServer({ port: PORT });
const site = `http://127.0.0.1:${PORT}`;
const chromePath = findChrome();
console.log('Chrome:', chromePath);

const context = await chromium.launchPersistentContext(profileDir, {
  executablePath: chromePath,
  headless: true,
  viewport: { width: 420, height: 660 },
  args: [
    `--disable-extensions-except=${dist}`,
    `--load-extension=${dist}`,
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-features=DialMediaRouteProvider',
  ],
});

let passed = false;
try {
  // Route browser downloads into the per-run folder (Playwright otherwise redirects them to temp files).
  const cdpPage = await context.newPage();
  const cdp = await context.newCDPSession(cdpPage);
  await cdp.send('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: downloadsDir, eventsEnabled: true });
  // Keep cdpPage open: closing it would end the CDP session and reset the download directory.

  // ---------- extension boot ----------
  let [sw] = context.serviceWorkers();
  if (!sw) sw = await context.waitForEvent('serviceworker', { timeout: 15000 });
  const extId = new URL(sw.url()).host;
  console.log('Extension id:', extId);
  await sleep(300);

  const listDownloads = () => sw.evaluate(() => chrome.downloads.search({}));

  async function waitForNewDownload(prevIds, predicate, timeoutMs = 30000) {
    const deadline = Date.now() + timeoutMs;
    let item = null;
    while (Date.now() < deadline) {
      const all = await listDownloads();
      item = all.find((d) => !prevIds.has(d.id) && predicate(d)) ?? null;
      if (item && (item.state === 'complete' || item.state === 'interrupted')) return item;
      await sleep(200);
    }
    return item;
  }

  async function tabIdFor(url) {
    return sw.evaluate(async (u) => {
      const tabs = await chrome.tabs.query({});
      return tabs.find((t) => t.url === u)?.id ?? null;
    }, url);
  }

  async function openPopup(tabId) {
    const popup = await context.newPage();
    await popup.setViewportSize({ width: 388, height: 640 });
    popup.on('pageerror', (e) => console.log('[popup pageerror]', e.message));
    popup.on('console', (m) => {
      if (m.type() === 'error') console.log('[popup console error]', m.text());
    });
    await popup.goto(`chrome-extension://${extId}/popup.html?tabId=${tabId}`);
    await popup.waitForSelector('#media .card', { timeout: 20000 });
    return popup;
  }

  async function readCards(popup) {
    return popup.$$eval('#media .card', (cards) =>
      cards.map((c) => ({
        kind: c.querySelector('.kind')?.textContent?.trim() ?? '',
        title: c.querySelector('.name')?.textContent?.trim() ?? '',
        meta: c.querySelector('.meta')?.textContent?.replace(/\s+/g, ' ').trim() ?? '',
        chip: c.querySelector('.chip.bad')?.textContent?.trim() ?? null,
        note: c.querySelector('.note.bad')?.textContent?.trim() ?? null,
      })),
    );
  }

  // ---------- Phase 1 + 2: detection & direct download ----------
  const page = await context.newPage();
  await page.goto(`${site}/all.html`, { waitUntil: 'load' });
  await sleep(1500);
  const tabId = await tabIdFor(`${site}/all.html`);
  check('test page has a tab id', tabId != null, String(tabId));

  let popup = await openPopup(tabId);
  const cards = await readCards(popup);
  console.log('Cards:', JSON.stringify(cards, null, 1));
  await popup.screenshot({ path: join(outDir, 'popup-1-media.png') });
  await popup.emulateMedia({ colorScheme: 'dark' });
  await popup.screenshot({ path: join(outDir, 'popup-1-media-dark.png') });
  await popup.emulateMedia({ colorScheme: 'light' });

  const byKind = (k) => cards.filter((c) => c.kind === k);
  check('MP4 detected', byKind('MP4').length >= 1, JSON.stringify(byKind('MP4')[0]));
  check('WebM detected', byKind('WebM').length >= 1, JSON.stringify(byKind('WebM')[0]));
  check('HLS detected', byKind('HLS').length >= 1);
  check('DASH detected', byKind('DASH').length >= 1);

  const mp4Card = byKind('MP4').find((c) => c.title === 'sample') ?? byKind('MP4')[0];
  check('MP4 shows resolution + size', /640×360/.test(mp4Card?.meta ?? '') && /(KB|MB)/.test(mp4Card?.meta ?? ''), mp4Card?.meta);
  const webmCard = byKind('WebM')[0];
  check('WebM shows resolution', /320×240/.test(webmCard?.meta ?? ''), webmCard?.meta);
  const hlsMaster = byKind('HLS').find((c) => !c.chip);
  check('HLS master shows chosen quality resolution', /(720p|1280×720)/.test(hlsMaster?.meta ?? ''), hlsMaster?.meta);
  check('HLS master title falls back to page title', hlsMaster?.title === 'VDH Test — All Media', hlsMaster?.title);
  const dashCard = byKind('DASH').find((c) => !c.chip);
  check('DASH shows best quality resolution', /(720p|1280×720)/.test(dashCard?.meta ?? ''), dashCard?.meta);
  const encCard = byKind('HLS').find((c) => c.chip === 'Not supported' && /AES-128/.test(c.note ?? ''));
  check('AES-128 HLS marked Not supported', !!encCard, encCard?.note);
  const liveCard = byKind('HLS').find((c) => c.chip === 'Not supported' && /Live/i.test(c.note ?? ''));
  check('Live HLS marked Not supported', !!liveCard, liveCard?.note);
  check('segments are not listed as media', !cards.some((c) => /^(seg|chunk|init)[-_.]/i.test(c.title)));

  // direct MP4 download
  const before1 = new Set((await listDownloads()).map((d) => d.id));
  const mp4Loc = popup.locator('#media .card', { has: popup.locator('.kind.mp4') }).filter({ hasText: 'sample' }).first();
  await mp4Loc.locator('[data-action="download"]').click();
  const mp4Dl = await waitForNewDownload(before1, (d) => d.url === `${site}/media/sample.mp4`);
  const mp4Ok = mp4Dl && mp4Dl.state === 'complete' && existsSync(mp4Dl.filename) && statSync(mp4Dl.filename).size > 10000;
  check('direct MP4 download completes', mp4Ok, mp4Dl ? `${mp4Dl.filename} (${mp4Dl.state}, ${mp4Dl.fileSize} bytes)` : 'no download item');
  check('direct MP4 keeps its filename', /sample\.mp4$/i.test(mp4Dl?.filename ?? ''), mp4Dl?.filename);

  // ---------- Phase 3: HLS via popup + offscreen/ffmpeg ----------
  const hlsLoc = popup.locator('#media .card', { has: popup.locator('.kind.hls') }).filter({ has: popup.locator('[data-action="toggle-quality"]') }).first();
  await hlsLoc.locator('[data-action="toggle-quality"]').click();
  await popup.waitForSelector('.panel .variant');
  const variantLabels = await popup.$$eval('.panel .variant-label', (els) => els.map((e) => e.textContent?.trim() ?? ''));
  check('HLS quality picker lists both variants', variantLabels.length === 2 && variantLabels.some((l) => l.startsWith('720p')) && variantLabels.some((l) => l.startsWith('360p')), JSON.stringify(variantLabels));
  await popup.screenshot({ path: join(outDir, 'popup-2-quality.png') });

  const before2 = new Set((await listDownloads()).map((d) => d.id));
  await hlsLoc.locator('.variant', { hasText: '360p' }).click();
  await hlsLoc.locator('[data-action="start"]').click();
  await popup.waitForSelector('#downloads .dl-row', { timeout: 10000 });
  const hlsRowText = await popup.locator('#downloads').textContent();
  check('HLS job row shows output filename', /VDH Test — All Media\.mp4/.test(hlsRowText ?? ''), (hlsRowText ?? '').replace(/\s+/g, ' ').trim().slice(0, 120));
  const hlsDl = await waitForNewDownload(before2, (d) => String(d.finalUrl ?? '').startsWith('blob:chrome-extension://') && /\.mp4$/i.test(d.filename), 60000);
  const hlsDone = hlsDl && hlsDl.state === 'complete' && existsSync(hlsDl.filename);
  check('HLS job produces a downloaded MP4', hlsDone, hlsDl ? `${hlsDl.filename} (${hlsDl.state}, ${hlsDl.fileSize} bytes)` : JSON.stringify(await listDownloads()));
  if (hlsDone) {
    const probe = ffprobe(hlsDl.filename);
    const streams = (probe?.streams ?? []).map((s) => `${s.codec_type}:${s.codec_name}`).sort();
    const dur = Number(probe?.format?.duration ?? 0);
    check('HLS output has h264 video + aac audio', streams.includes('video:h264') && streams.includes('audio:aac'), JSON.stringify(streams));
    check('HLS output duration ~5s', dur > 4.3 && dur < 5.8, `duration=${dur}`);
    const vstream = (probe?.streams ?? []).find((s) => s.codec_type === 'video');
    check('HLS output is the selected 360p rendition', vstream?.width === 640 && vstream?.height === 360, `video=${vstream?.width}x${vstream?.height}`);
  }
  const offscreenAlive = await sw.evaluate(() => chrome.offscreen.hasDocument());
  check('offscreen document is running', offscreenAlive === true);

  // ---------- HLS fMP4 (EXT-X-MAP init segment) ----------
  await page.goto(`${site}/hls-fmp4.html`, { waitUntil: 'load' });
  await sleep(900);
  await popup.close();
  popup = await openPopup(tabId);
  const fmp4Cards = await readCards(popup);
  check('fMP4 HLS playlist detected', fmp4Cards.some((c) => c.kind === 'HLS' && !c.chip), JSON.stringify(fmp4Cards));
  const fmp4Card = popup.locator('#media .card', { has: popup.locator('.kind.hls') }).filter({ has: popup.locator('[data-action="toggle-quality"]') }).first();
  await fmp4Card.locator('[data-action="toggle-quality"]').click();
  await popup.waitForSelector('.panel [data-action="start"]');
  const beforeFmp4 = new Set((await listDownloads()).map((d) => d.id));
  await popup.locator('.panel [data-action="start"]').click();
  const fmp4Dl = await waitForNewDownload(beforeFmp4, (d) => String(d.finalUrl ?? '').startsWith('blob:chrome-extension://') && /\.mp4$/i.test(d.filename), 60000);
  const fmp4Done = fmp4Dl && fmp4Dl.state === 'complete' && existsSync(fmp4Dl.filename);
  check('fMP4 HLS job produces a downloaded MP4', fmp4Done, fmp4Dl ? `${fmp4Dl.filename} (${fmp4Dl.state}, ${fmp4Dl.fileSize} bytes)` : 'no download item');
  if (fmp4Done) {
    const probe = ffprobe(fmp4Dl.filename);
    const streams = (probe?.streams ?? []).map((s) => `${s.codec_type}:${s.codec_name}`).sort();
    const dur = Number(probe?.format?.duration ?? 0);
    check('fMP4 HLS output has h264 video + aac audio', streams.includes('video:h264') && streams.includes('audio:aac'), JSON.stringify(streams));
    check('fMP4 HLS output duration ~5s', dur > 4.3 && dur < 5.8, `duration=${dur}`);
  }

  // ---------- extension-less stream detection (content-type only) ----------
  const noextPage = await context.newPage();
  await noextPage.goto(`${site}/noext.html`, { waitUntil: 'load' });
  await sleep(1200);
  const noextTab = await tabIdFor(`${site}/noext.html`);
  const popupNoext = await openPopup(noextTab);
  const noextCards = await readCards(popupNoext);
  check('extension-less stream detected via content-type', noextCards.some((c) => c.kind === 'MP4' && /640×360/.test(c.meta)), JSON.stringify(noextCards));
  await popupNoext.close();
  await noextPage.close();

  // ---------- cancel a running HLS job ----------
  await page.goto(`${site}/slow.html`, { waitUntil: 'load' });
  await sleep(900);
  await popup.close();
  popup = await openPopup(tabId);
  const slowCards = await readCards(popup);
  check('slow HLS page detected', slowCards.some((c) => c.kind === 'HLS' && !c.chip), JSON.stringify(slowCards));
  const slowCard = popup.locator('#media .card', { has: popup.locator('.kind.hls') }).filter({ has: popup.locator('[data-action="toggle-quality"]') }).first();
  await slowCard.locator('[data-action="toggle-quality"]').click();
  await popup.waitForSelector('.panel [data-action="start"]');
  const before3 = new Set((await listDownloads()).map((d) => d.id));
  await popup.locator('.panel [data-action="start"]').click();
  await popup.waitForSelector('#downloads .dl-row.fetching', { timeout: 10000 });
  await sleep(250);
  await popup.locator('#downloads [data-action="cancel-job"]').first().click();
  await popup.waitForFunction(() => document.querySelector('#downloads')?.textContent?.includes('Canceled'), null, { timeout: 15000 });
  check('canceling an HLS job shows Canceled', true);
  await sleep(1500);
  const afterCancel = await listDownloads();
  check('canceled job produced no download', !afterCancel.some((d) => !before3.has(d.id)));

  // ---------- Phase 4: DASH via popup ----------
  await page.goto(`${site}/dash.html`, { waitUntil: 'load' });
  await sleep(900);
  await popup.close();
  popup = await openPopup(tabId);
  const dashCards = await readCards(popup);
  const dashLoc = popup.locator('#media .card', { has: popup.locator('.kind.dash') }).filter({ has: popup.locator('[data-action="toggle-quality"]') }).first();
  check('DASH page detected with picker', dashCards.some((c) => c.kind === 'DASH' && !c.chip), JSON.stringify(dashCards));
  await dashLoc.locator('[data-action="toggle-quality"]').click();
  await popup.waitForSelector('.panel .variant');
  const dashLabels = await popup.$$eval('.panel .variant-label', (els) => els.map((e) => e.textContent?.trim() ?? ''));
  check('DASH picker lists both video representations', dashLabels.length === 2 && dashLabels[0].startsWith('720p') && dashLabels[1].startsWith('360p'), JSON.stringify(dashLabels));
  const before4 = new Set((await listDownloads()).map((d) => d.id));
  await dashLoc.locator('[data-action="start"]').click();
  const dashDl = await waitForNewDownload(before4, (d) => String(d.finalUrl ?? '').startsWith('blob:chrome-extension://') && /\.mp4$/i.test(d.filename), 60000);
  const dashDone = dashDl && dashDl.state === 'complete' && existsSync(dashDl.filename);
  check('DASH job produces a downloaded MP4', dashDone, dashDl ? `${dashDl.filename} (${dashDl.state}, ${dashDl.fileSize} bytes)` : 'no download item');
  if (dashDone) {
    const probe = ffprobe(dashDl.filename);
    const streams = (probe?.streams ?? []).map((s) => `${s.codec_type}:${s.codec_name}`).sort();
    const dur = Number(probe?.format?.duration ?? 0);
    check('DASH output has h264 video + aac audio', streams.includes('video:h264') && streams.includes('audio:aac'), JSON.stringify(streams));
    check('DASH output duration ~6s', dur > 5.3 && dur < 6.8, `duration=${dur}`);
    const vstream = (probe?.streams ?? []).find((s) => s.codec_type === 'video');
    check('DASH output uses the top 720p rendition', vstream?.width === 1280 && vstream?.height === 720, `video=${vstream?.width}x${vstream?.height}`);
  }
  await sleep(1000);
  await popup.screenshot({ path: join(outDir, 'popup-3-downloads.png') });

  // list what ended up in the downloads dir
  const files = readdirSync(downloadsDir);
  console.log('Downloads dir:', downloadsDir, files.map((f) => `${f} (${statSync(join(downloadsDir, f)).size} bytes)`));
  passed = results.every((r) => r.ok);
} catch (e) {
  console.error('E2E crashed:', e);
} finally {
  await context.close().catch(() => {});
  server.server.close();
}

const failed = results.filter((r) => !r.ok);
console.log(`\nE2E summary: ${results.length - failed.length}/${results.length} passed`);
if (failed.length) console.log('Failed:', failed.map((f) => f.name).join('; '));
process.exit(passed ? 0 : 1);
