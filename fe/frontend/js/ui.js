// Small DOM / template helpers shared by all tabs.
export function esc(v) {
  return String(v ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function getPath(obj, path) {
  if (!obj) return undefined;
  return path.split(".").reduce((acc, key) => (acc == null ? undefined : acc[key]), obj);
}

export const KEY_NAMES = {
  8: "Backspace", 9: "Tab", 13: "Enter", 16: "Shift", 17: "Ctrl", 18: "Alt", 19: "Pause", 20: "CapsLock",
  27: "Esc", 32: "Space", 33: "PageUp", 34: "PageDown", 35: "End", 36: "Home", 37: "Left", 38: "Up",
  39: "Right", 40: "Down", 45: "Insert", 46: "Delete",
  96: "Numpad0", 97: "Numpad1", 98: "Numpad2", 99: "Numpad3", 100: "Numpad4", 101: "Numpad5", 102: "Numpad6",
  103: "Numpad7", 104: "Numpad8", 105: "Numpad9", 106: "Numpad*", 107: "Numpad+", 109: "Numpad-",
  110: "Numpad.", 111: "Numpad/", 186: ";", 187: "=", 188: ",", 189: "-", 190: ".", 191: "/", 192: "`",
  219: "[", 220: "\\", 221: "]", 222: "'",
};
for (let i = 1; i <= 12; i++) KEY_NAMES[111 + i] = `F${i}`;
for (let i = 48; i <= 57; i++) KEY_NAMES[i] = String.fromCharCode(i);
for (let i = 65; i <= 90; i++) KEY_NAMES[i] = String.fromCharCode(i);

export function keyName(vk) {
  const code = Number(vk) || 0;
  if (!code) return "—";
  return KEY_NAMES[code] || `VK ${code}`;
}

export function cfgPath(endpoint, group, key) {
  if (endpoint === "bot") return `config.bot.${group}.${key}`;
  if (endpoint === "party") return `config.party.${key}`;
  if (endpoint === "item") return `config.item.${group}.${key}`;
  if (endpoint === "general") return `config.general.${key}`;
  return "";
}

export function buildConfigPayload(endpoint, group, key, value) {
  if (endpoint === "bot") {
    const g = group === "key_config" ? "keys" : group;
    return { [g]: { [key]: value } };
  }
  if (endpoint === "party") return { [key]: value };
  if (endpoint === "item") return { [group]: { [key]: value } };
  if (endpoint === "general") return { [key]: value };
  return {};
}

function attrs(endpoint, group, key, type) {
  return `data-bind="${cfgPath(endpoint, group, key)}" data-cfg-endpoint="${endpoint}" data-cfg-group="${group}" data-cfg-key="${key}" data-cfg-type="${type}"`;
}

export function check(endpoint, group, key, label, hint = "") {
  return `<label class="check-row">
    <input type="checkbox" ${attrs(endpoint, group, key, "bool")} />
    <span><div class="check-title">${esc(label)}</div>${hint ? `<div class="check-hint">${esc(hint)}</div>` : ""}</span>
  </label>`;
}

export function num(endpoint, group, key, label, opts = {}) {
  const { step = 1, min, max, hint = "", suffix = "" } = opts;
  const extra = `${min !== undefined ? `min="${min}"` : ""} ${max !== undefined ? `max="${max}"` : ""}`;
  return `<div class="field">
    <label>${esc(label)}${suffix ? ` <span class="muted">(${esc(suffix)})</span>` : ""}</label>
    <input class="input" type="number" step="${step}" ${extra} ${attrs(endpoint, group, key, "float")} />
    ${hint ? `<div class="hint">${esc(hint)}</div>` : ""}
  </div>`;
}

export function text(endpoint, group, key, label, opts = {}) {
  const { hint = "", placeholder = "", mono = false } = opts;
  return `<div class="field">
    <label>${esc(label)}</label>
    <input class="input ${mono ? "mono" : ""}" type="text" placeholder="${esc(placeholder)}" ${attrs(endpoint, group, key, "str")} />
    ${hint ? `<div class="hint">${esc(hint)}</div>` : ""}
  </div>`;
}

export function textarea(endpoint, group, key, label, opts = {}) {
  const { hint = "", rows = 3, type = "str", placeholder = "" } = opts;
  return `<div class="field">
    <label>${esc(label)}</label>
    <textarea class="input" rows="${rows}" placeholder="${esc(placeholder)}" ${attrs(endpoint, group, key, type)}></textarea>
    ${hint ? `<div class="hint">${esc(hint)}</div>` : ""}
  </div>`;
}

export function listField(endpoint, group, key, label, opts = {}) {
  const { hint = "", placeholder = "id1, id2, ..." } = opts;
  return `<div class="field">
    <label>${esc(label)}</label>
    <input class="input mono" type="text" placeholder="${esc(placeholder)}" ${attrs(endpoint, group, key, "list")} />
    ${hint ? `<div class="hint">${esc(hint)}</div>` : ""}
  </div>`;
}

export function select(endpoint, group, key, label, options, opts = {}) {
  const { hint = "" } = opts;
  const optsHtml = options.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
  return `<div class="field">
    <label>${esc(label)}</label>
    <select class="input" ${attrs(endpoint, group, key, "int")}>${optsHtml}</select>
    ${hint ? `<div class="hint">${esc(hint)}</div>` : ""}
  </div>`;
}

export function keyField(endpoint, group, key, label, hint = "") {
  return `<div class="field">
    <label>${esc(label)}</label>
    <button type="button" class="btn key-btn" data-keycap ${attrs(endpoint, group, key, "int")}></button>
    ${hint ? `<div class="hint">${esc(hint)}</div>` : ""}
  </div>`;
}

export function group(title, body, sub = "") {
  return `<div class="card">
    ${title ? `<div class="card-title"><h3>${esc(title)}</h3></div>` : ""}
    ${sub ? `<div class="card-sub">${esc(sub)}</div>` : ""}
    ${body}
  </div>`;
}

export function badge(label, kind = "") {
  return `<span class="badge ${kind}">${esc(label)}</span>`;
}

// --- generic binding update ------------------------------------------------
export function applyBinds(root, state) {
  if (!root) return;
  root.querySelectorAll("[data-bind]").forEach((el) => {
    const val = getPath(state, el.dataset.bind);
    const type = el.dataset.cfgType;
    if (el.dataset.keycap !== undefined) {
      el.textContent = keyName(val);
      return;
    }
    if (el === document.activeElement && el.tagName !== "BUTTON") return;
    if (el.tagName === "INPUT") {
      if (el.type === "checkbox") {
        el.checked = Boolean(val);
      } else if (type === "list") {
        el.value = Array.isArray(val) ? val.join(", ") : val ?? "";
      } else {
        el.value = val ?? "";
      }
    } else if (el.tagName === "SELECT") {
      el.value = String(val ?? "");
    } else if (el.tagName === "TEXTAREA") {
      el.value = val ?? "";
    } else if (el.dataset.bindText !== undefined) {
      const fmt = el.dataset.bindFormat;
      if (fmt === "num") el.textContent = formatNum(val);
      else if (fmt === "pct") el.textContent = (Number(val) || 0).toFixed(0) + "%";
      else if (fmt === "int") el.textContent = String(Math.round(Number(val) || 0));
      else el.textContent = val ?? "—";
    }
  });
}

export function formatNum(v, digits = 1) {
  const n = Number(v);
  if (!Number.isFinite(n)) return "0";
  return n.toLocaleString("vi-VN", { maximumFractionDigits: digits });
}

// --- toast -------------------------------------------------------------------
export function toast(message, kind = "ok") {
  const root = document.getElementById("toast-root");
  if (!root) return;
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  root.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.25s";
    setTimeout(() => el.remove(), 260);
  }, 2600);
}

// --- modal -------------------------------------------------------------------
export function openModal({ title, body, footer = "", onOpen }) {
  const root = document.getElementById("modal-root");
  root.innerHTML = `<div class="modal" role="dialog" aria-modal="true">
    <div class="modal-head"><h3>${esc(title)}</h3><button class="btn sm ghost" data-modal-close>✕</button></div>
    <div class="modal-body">${body}</div>
    ${footer ? `<div class="modal-foot">${footer}</div>` : ""}
  </div>`;
  root.classList.remove("hidden");
  const close = () => {
    root.classList.add("hidden");
    root.innerHTML = "";
    document.removeEventListener("keydown", onKey);
  };
  const onKey = (e) => {
    if (e.key === "Escape") close();
  };
  document.addEventListener("keydown", onKey);
  root.querySelectorAll("[data-modal-close]").forEach((b) => b.addEventListener("click", close));
  root.addEventListener("click", (e) => {
    if (e.target === root) close();
  });
  if (onOpen) onOpen(root.querySelector(".modal"), close);
  return { close, root: root.querySelector(".modal") };
}

export async function confirmDialog(title, message, okLabel = "Xác nhận") {
  return new Promise((resolve) => {
    openModal({
      title,
      body: `<p style="margin:0;color:var(--text-dim)">${esc(message)}</p>`,
      footer: `<button class="btn" data-cancel>Hủy</button><button class="btn primary" data-ok>${esc(okLabel)}</button>`,
      onOpen(modal, close) {
        modal.querySelector("[data-ok]").addEventListener("click", () => {
          close();
          resolve(true);
        });
        modal.querySelector("[data-cancel]").addEventListener("click", () => {
          close();
          resolve(false);
        });
      },
    });
  });
}

// --- key capture -------------------------------------------------------------
export function captureKey() {
  return new Promise((resolve) => {
    openModal({
      title: "Bấm phím mới",
      body: `<div style="text-align:center;padding:18px 0">
        <div style="font-size:28px;font-weight:700;letter-spacing:1px;color:var(--accent)">Nhấn phím...</div>
        <div class="muted" style="margin-top:8px">ESC để huỷ · DELETE để xoá phím</div>
      </div>`,
      onOpen(modal, close) {
        const handler = (e) => {
          e.preventDefault();
          e.stopPropagation();
          if (e.key === "Escape") {
            window.removeEventListener("keydown", handler, true);
            close();
            resolve(null);
            return;
          }
          const code = e.keyCode || e.which || 0;
          window.removeEventListener("keydown", handler, true);
          close();
          if (e.key === "Delete") resolve(0);
          else resolve(code);
        };
        window.addEventListener("keydown", handler, true);
      },
    });
  });
}

export function chips(items, onRemove, emptyText = "Chưa có mục nào") {
  if (!items || items.length === 0) return `<span class="muted small">${esc(emptyText)}</span>`;
  return `<div class="chips">${items
    .map(
      (it, i) =>
        `<span class="chip">${esc(it)}<button type="button" data-chip-remove="${i}" title="Xoá">✕</button></span>`
    )
    .join("")}</div>`;
}
