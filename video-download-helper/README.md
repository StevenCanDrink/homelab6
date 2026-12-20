# Video Download Helper

A Manifest V3 Chrome extension (TypeScript + Vite) that finds media on the current tab and downloads it:

- Detects **MP4 / WebM / HLS (.m3u8) / DASH (.mpd)** via `chrome.webRequest` (URL extension + response `Content-Type`) and a one-shot `<video>` / `<source>` DOM scan.
- Popup lists each item with name, format badge, resolution, size (when the server sends `Content-Length`), duration and source.
- **Direct downloads** (MP4/WebM) go through `chrome.downloads` with live progress, speed and cancel.
- **HLS** (unencrypted, VOD): parse master/media playlists, pick a quality, fetch segments with a bounded pool (4 concurrent, 3 attempts with exponential backoff, 30 s timeout per request), concatenate, remux with **ffmpeg.wasm** inside an offscreen document, then save via `chrome.downloads`. Progress and cancel are wired to the popup.
- **DASH** (static VOD): parse the MPD (`SegmentTemplate` with `$Number$` / `$Time$` / `$Number%0Nd$`, `SegmentTimeline`, `SegmentList`, `BaseURL` chains, single-file `BaseURL`), pick the video representation, fetch video + best audio, mux with ffmpeg.wasm.
- Explicitly reports **"Not supported"** (with the reason) for: encrypted HLS (`AES-128`, `SAMPLE-AES`, session keys), live HLS (no `ENDLIST`), `EXT-X-BYTERANGE`, HLS with separate audio renditions, DASH `ContentProtection` (DRM), dynamic/live MPD, multi-period MPD, and all YouTube / googlevideo URLs.

No telemetry, no remote code, no cookies. The extension never sends data anywhere; it only fetches the media URLs you ask it to download.

## Build

```powershell
npm install
npm run build        # -> dist/ (includes ffmpeg-core.js + ffmpeg-core.wasm in dist/ffmpeg/)
```

`dist/` is about 31 MB, almost all of it the bundled single-thread ffmpeg.wasm core (MV3 forbids remote code, so it ships locally).

## Load unpacked

1. Open `chrome://extensions`.
2. Enable **Developer mode** (top right).
3. Click **Load unpacked** and choose the `dist` folder in this project.
4. Pin "Video Download Helper" from the extensions menu, open a page with video, and click the toolbar icon.

## Permissions (and why)

| Permission | Reason |
|---|---|
| `webRequest` | Passively observes responses to spot media URLs, MIME types and sizes. It cannot block or modify requests. |
| `host_permissions: http://*/*, https://*/*` | Required by `webRequest` to see requests on any site, and to fetch playlists/segments from the media CDN when you ask for a download. |
| `scripting` | Injects the `<video>/<source>` scanner into the active tab when the popup opens (one shot, only on http/https pages). |
| `downloads` | Saves files through Chrome's download manager. |
| `storage` | `chrome.storage.session` only: per-tab media list and tracked direct downloads. Cleared when the browser restarts. |
| `offscreen` | Hosts the bundled ffmpeg.wasm worker that merges HLS/DASH segments (the service worker has no DOM/Worker context). |

CSP: `script-src 'self' 'wasm-unsafe-eval'; object-src 'self'` — needed to instantiate the bundled WASM.

## Architecture

```
popup.html / src/popup/popup.ts        UI: media cards, quality picker, downloads list, permissions sheet
src/background/index.ts                webRequest listeners, per-tab registry (storage.session), message router,
                                       playlist analysis, job plan builder, offscreen lifecycle
src/background/registry.ts             serialized per-tab storage of captured requests
src/background/analyze.ts              fetch + parse playlists (HLS/DASH), build job plans, validation
src/offscreen/index.ts                 hidden page that receives job starts/cancels and reports job state
src/offscreen/runJob.ts                job engine: segment pool -> concat -> ffmpeg remux -> blob -> download
src/offscreen/ffmpegClient.ts          worker bridge for ffmpeg.wasm
public/ffmpeg/worker.js                classic worker hosting @ffmpeg/core (single-thread)
src/shared/*.ts                        pure, unit-tested modules:
  classify.ts    URL/content-type classification, segment & YouTube exclusion, resolution hints
  merge.ts       merge network + DOM findings
  m3u8.ts        HLS master/media parser (variants, encryption, live, EXT-X-MAP, BYTERANGE)
  mpd.ts         DASH MPD parser (SegmentTemplate/Timeline/List/BaseURL, DRM/dynamic/multi-period flags)
  plan.ts        JobPlan builders + UserError messages for unsupported cases
  ffmpegArgs.ts  ffmpeg command builder (stream copy, no re-encode)
  pool.ts        mapPool (bounded concurrency, fail-fast, abort) + fetchBytes (retry/backoff/timeout)
  filename.ts    Windows-safe filename sanitizing, page-title fallbacks
  format.ts      bytes / speed / bitrate / duration / resolution formatting
  scan.ts        the self-contained function injected into tabs
```

Data flow:

1. `webRequest.onHeadersReceived` (types `media`, `xmlhttprequest`, `other`, `object`) classifies each response; ignored: non-media resource types, segment/sidecar files (`.ts`, `.m4s`, `init.*`, `chunk-*`, …), YouTube hosts. A main-frame request clears the tab's registry.
2. Opening the popup injects `scanPageVideos()` and asks the background for `getTabMedia`, which merges network + DOM findings and probes HLS/DASH manifests (variants, best resolution, duration, unsupported flags).
3. Direct MP4/WebM: `chrome.downloads.download` from the popup; progress/cancel via `downloads.search`/`downloads.cancel`.
4. HLS/DASH: popup sends `startJob`; background parses the manifest, validates support, builds a `JobPlan` (segments + init segments per track), creates the offscreen document and forwards the plan. The offscreen job fetches segments, concatenates tracks, runs ffmpeg (`-c copy`, no re-encoding) and saves the blob via `chrome.downloads`. Popup polls `getJobs`.

## Test and verification

```powershell
npm test                 # unit tests (Vitest, 81 tests)
npm run typecheck        # tsc --noEmit
npm run fixtures         # regenerates test-site/media with host ffmpeg (optional, already generated)
npm run serve:test       # http://127.0.0.1:8787 test pages for manual load-unpacked testing
npm run e2e              # builds nothing; requires dist/ + fixtures: real Chromium with the unpacked extension
```

Manual check after **Load unpacked**:

1. `npm run fixtures` (once) then `npm run serve:test`.
2. Open `http://127.0.0.1:8787/all.html`, click the extension icon.
   - Expect 6 cards: sample MP4 (640×360, size), sample WebM (320×240), HLS master (1280×720, "Choose quality"), DASH (1280×720), encrypted HLS and live HLS marked **Not supported** with reason.
3. Click **Download** on MP4/WebM → file appears in Downloads, progress row with speed, Cancel works.
4. **Choose quality** on the HLS card → radio list "720p · 1.1 Mbps" / "360p · 420 kbps" → **Download MP4** → row shows segment progress, then "Merging with ffmpeg…", then a saved `.mp4` (h264 + aac, ~5 s).
5. Page `/hls-fmp4.html` → single-quality HLS (fMP4 init segment) downloads the same way.
6. Page `/slow.html` → start download and hit **Cancel** mid-way → row shows Canceled, no file saved.
7. Page `/dash.html` (or the DASH card on `/all.html`) → pick 720p/360p → Download MP4 → h264 + aac, ~6 s.
8. Page `/noext.html` → `/api/stream?id=1` is detected through its `video/mp4` content type, resolution filled from the DOM.
9. Page `/encrypted.html`, `/live.html` → Not supported messages.

`npm run e2e` automates the same flow headlessly with Playwright-core against the locally installed Playwright Chromium (`%LOCALAPPDATA%\ms-playwright\chromium-*\chrome-win64\chrome.exe`, or set `CHROME_PATH`), validates downloaded files with host `ffprobe`, and writes screenshots to `test-output/`.

### Last run results

- Unit tests: **81/81 passed** (8 files: classify, merge, filename, format, m3u8, mpd, plan, pool).
- E2E in Chromium 1255 (headless, unpacked extension): **36/36 checks passed**, including:
  - detection of MP4/WebM/HLS/DASH + encrypted & live rejection + segment exclusion;
  - direct MP4 download keeps filename (`sample.mp4`, 319 758 bytes);
  - HLS master → picked **360p** → output h264+aac, 640×360, 5.03 s;
  - HLS fMP4 (EXT-X-MAP) → output h264+aac, 5.03 s;
  - HLS cancel mid-download (slow playlist) → status Canceled, no file produced;
  - DASH → top **720p** + best audio → output h264+aac, 1280×720, 6.04 s;
  - extension-less stream detected via content-type with DOM resolution.

## Known limits

- Single-thread ffmpeg.wasm (SharedArrayBuffer/multi-threaded cores need cross-origin isolation that offscreen pages don't get). The whole output is assembled in memory (segments + concatenated buffer + WASM heap), so very large HLS/DASH videos are bounded by available tab memory.
- Remux only (`-c copy`): no transcoding. Output of HLS/DASH jobs is always `.mp4`; streams that MP4 cannot hold would surface as an ffmpeg error.
- HLS: no AES-128/SAMPLE-AES decryption (reported unsupported), no live playlists, no `EXT-X-BYTERANGE`, no separate audio renditions (`EXT-X-MEDIA TYPE=AUDIO` with a `URI`), no nested masters.
- DASH: static VOD only, first period only; `SegmentBase` with indexed byte ranges is reduced to a single-file `BaseURL` download when a `BaseURL` is present; no `$SubNumber$`/low-latency features; DRM (`ContentProtection`) rejected.
- Players that hide media behind `blob:`/MSE with no `.m3u8`/`.mpd`/`.mp4` network request visible to `webRequest` are not detected (DOM scan skips `blob:` URLs).
- YouTube and googlevideo hosts are filtered out on purpose; opening the popup on a YouTube page shows a notice.
- Not tested against live third-party CDNs, only the local test site; CDNs that require a specific `Referer` may reject extension fetches.
- No code signing: loading unpacked or distributing a ZIP will trigger Chrome's "unpacked extension" / SmartScreen-style warnings; a store listing would require signing.
