// HTTP + SSE client for the Python backend.
function resolveBackend() {
  if (typeof window !== "undefined" && window.__GOC_BACKEND__) {
    return window.__GOC_BACKEND__;
  }
  const q = new URLSearchParams(location.search);
  let stored = "";
  try {
    stored = localStorage.getItem("goc_token") || "";
  } catch (_) {
    stored = "";
  }
  const token = q.get("token") || stored || "";
  if (q.get("token")) {
    try {
      localStorage.setItem("goc_token", q.get("token"));
    } catch (_) {}
  }
  return { url: q.get("api") || "http://127.0.0.1:8765", token };
}

export const backend = resolveBackend();
export const apiError = typeof window !== "undefined" ? window.__GOC_BACKEND_ERROR__ || "" : "";

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

function authHeaders(extra = {}) {
  const h = { ...extra };
  if (backend.token) h["Authorization"] = `Bearer ${backend.token}`;
  return h;
}

async function request(method, path, body, signal) {
  const opts = { method, headers: authHeaders({ "Content-Type": "application/json" }), signal };
  if (body !== undefined) opts.body = JSON.stringify(body);
  let res;
  try {
    res = await fetch(backend.url + path, opts);
  } catch (err) {
    throw new ApiError("Không kết nối được backend (" + err.message + ")", 0);
  }
  let data = null;
  try {
    data = await res.json();
  } catch (_) {
    data = null;
  }
  if (!res.ok) {
    throw new ApiError((data && data.error) || `HTTP ${res.status}`, res.status);
  }
  return data;
}

export const api = {
  backendUrl: backend.url,
  getState() {
    return request("GET", "/api/state");
  },
  get(path) {
    return request("GET", path);
  },
  post(path, body = {}) {
    return request("POST", path, body);
  },
  applyConfig(endpoint, payload) {
    const map = { bot: "/api/config/bot", party: "/api/config/party", item: "/api/config/item", general: "/api/config/general" };
    return request("POST", map[endpoint] || `/api/config/${endpoint}`, payload);
  },
  saveProfile(kind, name) {
    return request("POST", `/api/profiles/${kind}/save`, { name });
  },
  loadProfile(kind, name) {
    return request("POST", `/api/profiles/${kind}/load`, { name });
  },
  renameProfile(kind, oldName, newName) {
    return request("POST", `/api/profiles/${kind}/rename`, { old: oldName, new: newName });
  },
  deleteProfile(kind, name) {
    return request("POST", `/api/profiles/${kind}/delete`, { name });
  },
  triggerFeature(name) {
    return request("POST", `/api/features/${name}/trigger`, {});
  },
  assetUrl(rel) {
    const token = backend.token ? `&token=${encodeURIComponent(backend.token)}` : "";
    return `${backend.url}/api/assets/image?path=${encodeURIComponent(rel)}${token}`;
  },
  mapImageUrl(key) {
    const token = backend.token ? `?token=${encodeURIComponent(backend.token)}` : "";
    return `${backend.url}/api/map/${encodeURIComponent(key)}/image${token}`;
  },
};

// --- SSE over fetch (so the Authorization header can be sent) ---------------
export function connectEvents({ onState, onLog, onStatus }) {
  let stopped = false;
  let controller = null;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  async function loop() {
    let delay = 800;
    while (!stopped) {
      controller = new AbortController();
      try {
        const res = await fetch(backend.url + "/api/events", {
          headers: authHeaders(),
          signal: controller.signal,
        });
        if (!res.ok || !res.body) throw new Error("HTTP " + res.status);
        onStatus("online");
        delay = 800;
        const reader = res.body.getReader();
        const dec = new TextDecoder();
        let buf = "";
        while (!stopped) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          let idx;
          while ((idx = buf.indexOf("\n\n")) >= 0) {
            const chunk = buf.slice(0, idx);
            buf = buf.slice(idx + 2);
            let event = "message";
            let data = "";
            for (const line of chunk.split("\n")) {
              if (line.startsWith("event:")) event = line.slice(6).trim();
              else if (line.startsWith("data:")) data += line.slice(5).trim();
            }
            if (!data) continue;
            try {
              const obj = JSON.parse(data);
              if (event === "state") onState(obj);
              else if (event === "log") onLog(obj);
            } catch (_) {}
          }
        }
      } catch (err) {
        if (stopped || (err && err.name === "AbortError")) return;
        onStatus("offline");
        await sleep(delay);
        delay = Math.min(delay * 2, 5000);
      }
    }
  }

  return {
    start() {
      loop();
    },
    stop() {
      stopped = true;
      if (controller) controller.abort();
    },
  };
}
