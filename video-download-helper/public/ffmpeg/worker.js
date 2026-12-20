// Classic worker that hosts the single-thread ffmpeg.wasm core bundled with the extension.
// Message protocol: { id, type, payload } -> { id, type: 'result' | 'error', result | message }
// plus unsolicited { type: 'log' | 'progress' } events during exec().
let core = null;
let logs = [];
const CORE_BASE = new URL('./', self.location.href).href;

async function loadCore() {
  if (core) return true;
  importScripts(CORE_BASE + 'ffmpeg-core.js');
  const wasmURL = CORE_BASE + 'ffmpeg-core.wasm';
  const encoded = self.btoa(JSON.stringify({ wasmURL, workerURL: CORE_BASE + 'ffmpeg-core.worker.js' }));
  core = await self.createFFmpegCore({ mainScriptUrlOrBlob: CORE_BASE + 'ffmpeg-core.js#' + encoded });
  core.setLogger((data) => {
    const line = data && data.message != null ? String(data.message) : String(data);
    logs.push(line);
    if (logs.length > 80) logs.shift();
    self.postMessage({ type: 'log', text: line });
  });
  core.setProgress((data) => {
    self.postMessage({ type: 'progress', ratio: data && typeof data.progress === 'number' ? data.progress : undefined });
  });
  return true;
}

self.onmessage = async (ev) => {
  const { id, type, payload } = ev.data || {};
  try {
    let result;
    if (type === 'load') {
      result = await loadCore();
    } else if (!core) {
      throw new Error('ffmpeg core is not loaded');
    } else if (type === 'writeFile') {
      core.FS.writeFile(payload.path, payload.data);
      result = true;
    } else if (type === 'readFile') {
      const data = core.FS.readFile(payload.path);
      self.postMessage({ id, type: 'result', result: data }, [data.buffer]);
      return;
    } else if (type === 'unlink') {
      try { core.FS.unlink(payload.path); } catch { /* ignore */ }
      result = true;
    } else if (type === 'exec') {
      logs = [];
      core.setTimeout(-1);
      core.exec(...payload.args);
      result = { code: core.ret, logs: logs.slice(-12) };
    } else {
      throw new Error('Unknown worker message: ' + type);
    }
    self.postMessage({ id, type: 'result', result });
  } catch (e) {
    self.postMessage({ id, type: 'error', message: e && e.message ? e.message : String(e) });
  }
};
