import { api, apiError, backend, connectEvents } from "./api.js";
import { createStore } from "./store.js";
import { applyBinds, buildConfigPayload, toast, captureKey, keyName, formatNum } from "./ui.js";
import overview from "./tabs/overview.js";
import attack from "./tabs/attack.js";
import heal from "./tabs/heal.js";
import waypoints from "./tabs/waypoints.js";
import party from "./tabs/party.js";
import items from "./tabs/items.js";
import chat from "./tabs/chat.js";
import autologin from "./tabs/autologin.js";
import configTab from "./tabs/config.js";
import system from "./tabs/system.js";

const TABS = [overview, attack, heal, waypoints, party, items, chat, autologin, configTab, system];

const store = createStore();
const navEl = document.getElementById("nav");
const contentEl = document.getElementById("content");
const tabTitleEl = document.getElementById("tab-title");
const botBtn = document.getElementById("btn-bot");
const statusPills = document.getElementById("status-pills");
const captureBtn = document.getElementById("btn-capture");
const captureStatus = document.getElementById("capture-status");
let activeTab = overview;
let activeRoot = null;
let switching = false;

const ctx = {
  api,
  store,
  toast,
  apply: async (endpoint, payload) => {
    try {
      await api.applyConfig(endpoint, payload);
    } catch (err) {
      toast(err.message || "Lỗi lưu cấu hình", "err");
      throw err;
    }
  },
  switchTab: (id) => switchTab(id),
};

// --- navigation -------------------------------------------------------------
function renderNav() {
  navEl.innerHTML = TABS.map(
    (t) => `<button class="nav-item ${t.id === activeTab.id ? "active" : ""}" data-tab="${t.id}">
      ${t.icon || ""}<span>${t.title}</span>
    </button>`
  ).join("");
  navEl.querySelectorAll("[data-tab]").forEach((btn) =>
    btn.addEventListener("click", () => switchTab(btn.dataset.tab))
  );
}

function switchTab(id) {
  const next = TABS.find((t) => t.id === id);
  if (!next || next === activeTab || switching) return;
  switching = true;
  try {
    if (activeTab && activeTab.destroy) {
      try {
        activeTab.destroy(activeRoot);
      } catch (_) {}
    }
    activeTab = next;
    tabTitleEl.textContent = next.title;
    try {
      history.replaceState(null, "", "#" + next.id);
    } catch (_) {}
    navEl.querySelectorAll("[data-tab]").forEach((b) => b.classList.toggle("active", b.dataset.tab === id));
    const container = document.createElement("div");
    contentEl.replaceChildren(container);
    activeRoot = container;
    next.render(container, ctx);
    if (store.state.snapshot) next.update(container, store.state.snapshot, ctx);
    contentEl.scrollTop = 0;
  } finally {
    switching = false;
  }
}

// --- window visibility when auto starts/stops (F10) ---------------------------
function tauriInvoke(command, args = {}) {
  try {
    const internals = window.__TAURI_INTERNALS__;
    if (internals && typeof internals.invoke === "function") {
      const res = internals.invoke(command, args);
      if (res && typeof res.catch === "function") res.catch(() => {});
      return res;
    }
  } catch (_) {}
  return Promise.resolve();
}

let lastBotRunning = null;
function syncWindowWithBot(running) {
  const wasRunning = lastBotRunning;
  lastBotRunning = running;
  if (wasRunning === running) return;
  if (running) {
    // Đang treo auto: thu nhỏ FE xuống taskbar để lộ cửa sổ game.
    tauriInvoke("minimize_main_window");
  } else if (wasRunning === true) {
    // Dừng auto (F10): hiện lại FE đầy đủ nhưng nằm sau cửa sổ game, không cướp focus.
    tauriInvoke("restore_main_window");
  }
}

// --- top bar / global UI ------------------------------------------------------
function renderChrome(snap) {
  const running = Boolean(snap.bot_running);
  syncWindowWithBot(running);
  botBtn.textContent = running ? "Dừng bot" : "Bắt đầu";
  botBtn.classList.toggle("primary", !running);
  botBtn.classList.toggle("danger", running);
  const app = snap.app || {};
  const simBadge = document.getElementById("sim-badge");
  simBadge.classList.toggle("hidden", !app.simulate);
  const errBadge = document.getElementById("app-error");
  if (apiError) {
    errBadge.textContent = "Lỗi backend: " + apiError;
    errBadge.classList.remove("hidden");
  } else {
    errBadge.classList.add("hidden");
  }
  const ws = snap.window || {};
  const c = snap.coordinator || {};
  const pills = [];
  if (c.critical_mode) pills.push(`<span class="pill red">Critical Mode (Captcha)</span>`);
  else if (c.current_priority) pills.push(`<span class="pill blue">${escapeHtml(c.current_priority_name || "Đang chạy")}</span>`);
  pills.push(
    `<span class="pill ${ws.focused ? "green" : ws.state === "not_found" ? "red" : "amber"}">Cửa sổ game: ${
      ws.focused ? "focus" : ws.state === "not_found" ? "không thấy" : "mất focus"
    }</span>`
  );
  pills.push(`<span class="pill ${running ? "green" : ""}">Bot: ${running ? "đang chạy" : "dừng"}</span>`);
  statusPills.innerHTML = pills.join("");
  renderCaptureStatus(snap.network || {});
}

function renderCaptureStatus(net) {
  const on = Boolean(net.capture_running);
  captureBtn.textContent = on ? "Dừng bắt gói tin" : "Bắt đầu bắt gói tin";
  captureBtn.title = on ? "Dừng bắt gói tin game hiện tại" : "Bắt đầu bắt gói tin game (Npcap)";
  captureBtn.classList.toggle("success", on);
  const packets = Number(net.capture_packets) || 0;
  const payloads = Number(net.capture_payloads) || 0;
  if (on) {
    captureStatus.textContent = `Capture: đang bắt · ${formatNum(packets, 0)} gói`;
    captureStatus.title =
      `Đang bắt gói tin (${net.capture_device || "Npcap"}) · ${packets} gói / ${payloads} payload` +
      (net.capture_bpf ? ` · BPF: ${net.capture_bpf}` : "");
    captureStatus.className = "capture-status on";
  } else {
    captureStatus.textContent = "Capture: dừng";
    captureStatus.title = "Chưa bắt gói tin — bấm nút bên trên để bắt đầu";
    captureStatus.className = "capture-status";
  }
}

function escapeHtml(v) {
  return String(v ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
}

function updateConnection(conn) {
  const dot = document.getElementById("conn-dot");
  const text = document.getElementById("conn-text");
  if (conn === "online") {
    dot.className = "dot on";
    text.textContent = "Đã kết nối backend";
  } else if (conn === "connecting") {
    dot.className = "dot warn";
    text.textContent = "Đang kết nối…";
  } else {
    dot.className = "dot off";
    text.textContent = "Mất kết nối backend";
  }
}

// --- store event handling -----------------------------------------------------
let updateQueued = false;
function scheduleTabUpdate() {
  if (updateQueued) return;
  updateQueued = true;
  requestAnimationFrame(() => {
    updateQueued = false;
    if (activeRoot && store.state.snapshot) {
      try {
        activeTab.update(activeRoot, store.state.snapshot, ctx);
      } catch (err) {
        console.error("tab update error", err);
      }
    }
  });
}

store.subscribe((kind) => {
  const snap = store.state.snapshot;
  if (kind === "connection") {
    updateConnection(store.state.connection);
    return;
  }
  if (!snap) return;
  renderChrome(snap);
  if (kind === "log") {
    if (activeTab.id === "system") scheduleTabUpdate();
    return;
  }
  scheduleTabUpdate();
});

// --- config input handling ----------------------------------------------------
function parseInputValue(el) {
  const type = el.dataset.cfgType || "str";
  if (type === "bool") return Boolean(el.checked);
  if (type === "int") return parseInt(el.value || "0", 10) || 0;
  if (type === "float") {
    const n = parseFloat(el.value);
    return Number.isFinite(n) ? n : 0;
  }
  if (type === "list") {
    return (el.value || "")
      .split(/[,;\n]+/)
      .map((s) => s.trim())
      .filter(Boolean);
  }
  return el.value;
}

document.addEventListener("change", async (e) => {
  const el = e.target.closest("[data-cfg-key]");
  if (!el || el.dataset.keycap !== undefined) return;
  // list inputs (skills/buffs/chat templates) are handled by their own tabs
  if (el.dataset.skillField !== undefined || el.dataset.buffField !== undefined || el.dataset.msgField !== undefined) return;
  const endpoint = el.dataset.cfgEndpoint;
  const group = el.dataset.cfgGroup || "";
  const key = el.dataset.cfgKey;
  if (!endpoint || !key) return;
  const value = parseInputValue(el);
  const payload = buildConfigPayload(endpoint, group, key, value);
  try {
    await ctx.apply(endpoint, payload);
  } catch (_) {}
});

document.addEventListener("click", async (e) => {
  const keyBtn = e.target.closest("[data-keycap]");
  if (!keyBtn) return;
  const vk = await captureKey();
  if (vk === null) return;
  const endpoint = keyBtn.dataset.cfgEndpoint;
  const group = keyBtn.dataset.cfgGroup || "";
  const key = keyBtn.dataset.cfgKey;
  if (!endpoint || !key) return;
  const payload = buildConfigPayload(endpoint, group, key, vk);
  keyBtn.textContent = keyName(vk);
  try {
    await ctx.apply(endpoint, payload);
    toast(`Đã đặt ${key} = ${keyName(vk)}`);
  } catch (_) {}
});

// --- topbar buttons -------------------------------------------------------------
botBtn.addEventListener("click", async () => {
  try {
    const res = await api.post("/api/bot/toggle", {});
    toast(res.bot_running ? "Bot đã bắt đầu" : "Bot đã dừng", "ok");
  } catch (err) {
    toast(err.message, "err");
  }
});

captureBtn.addEventListener("click", async () => {
  const snap = store.state.snapshot;
  const running = Boolean(snap && snap.network && snap.network.capture_running);
  captureBtn.disabled = true;
  try {
    const res = running
      ? await api.post("/api/capture/stop", {})
      : await api.post("/api/capture/start", {});
    if (!res || res.ok === false) {
      throw new Error((res && res.error) || "Không bắt đầu được bắt gói tin");
    }
    toast(
      res.running
        ? `Đã bắt đầu bắt gói tin${res.capture_device ? " (" + res.capture_device + ")" : ""}`
        : "Đã dừng bắt gói tin",
      "ok"
    );
    try {
      const fresh = await api.getState();
      store.setState(fresh);
    } catch (_) {}
  } catch (err) {
    toast(err.message || "Lỗi bắt gói tin", "err");
  } finally {
    captureBtn.disabled = false;
  }
});

document.getElementById("btn-save").addEventListener("click", async () => {
  try {
    const snap = store.state.snapshot;
    if (!snap) return;
    await api.saveProfile("bot", snap.config.bot_name);
    toast("Đã lưu cấu hình vào " + snap.config.bot_name);
  } catch (err) {
    toast(err.message, "err");
  }
});

// --- bootstrap -----------------------------------------------------------------
async function bootstrap() {
  document.getElementById("side-version").textContent = "v1.0.0 · " + (backend.url || "");
  renderNav();
  updateConnection("connecting");
  const sse = connectEvents({
    onState: (snap) => store.setState(snap),
    onLog: (entry) => store.addLog(entry),
    onStatus: (status) => {
      if (status === "online") {
        if (store.state.connection !== "online") store.setConnection("online");
      } else {
        store.setConnection("offline");
      }
    },
  });
  try {
    const snap = await api.getState();
    store.setState(snap);
  } catch (err) {
    store.setConnection("offline");
    toast("Không kết nối được backend: " + (err.message || err), "err");
  }
  // first tab (allow deep link via #tab-id)
  const container = document.createElement("div");
  contentEl.replaceChildren(container);
  activeRoot = container;
  const hashTab = (location.hash || "").replace(/^#/, "");
  activeTab = TABS.find((t) => t.id === hashTab) || overview;
  tabTitleEl.textContent = activeTab.title;
  navEl.querySelectorAll("[data-tab]").forEach((b) => b.classList.toggle("active", b.dataset.tab === activeTab.id));
  activeTab.render(container, ctx);
  if (store.state.snapshot) activeTab.update(container, store.state.snapshot, ctx);
  sse.start();
}

bootstrap();
