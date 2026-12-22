import { esc, formatNum, applyBinds } from "../ui.js";

let view = { zoom: 1 };
let lastMonstersHash = "";
let lastPartyHash = "";
let lastPatrolHash = "";
const mapState = {
  overrideKey: "",
  desiredKey: "",
  meta: null,
  metaKey: "",
  img: null,
  imgKey: "",
  imgFailedKey: "",
  error: "",
  maps: [],
  mapsLoaded: false,
  requestSeq: 0,
  loadingKey: "",
  lastKnownMapKey: "",
  lastStateMap: null,
};
const EMPTY_MAP_NOTE = `Chưa có dữ liệu nhân vật / quái từ game<br />
  <span class="small muted">Đang hiển thị hệ tọa độ và Vùng hoạt động (Working area) theo cấu hình</span>`;

// Working-area drag state on the overview map canvas.
let dragState = null;      // { mode, start, orig, rect, canvas }
let pendingArea = null;    // { x1, y1, x2, y2 } while config save is in flight
let mapView = null;        // last draw transform { canvas, W, H, scale, cx, cy }

function normalizeArea(a) {
  return {
    x1: Math.min(a.x1, a.x2), y1: Math.min(a.y1, a.y2),
    x2: Math.max(a.x1, a.x2), y2: Math.max(a.y1, a.y2),
  };
}

function areaHasSize(a) {
  return Math.abs((Number(a.x2) || 0) - (Number(a.x1) || 0)) > 0.5 ||
         Math.abs((Number(a.y2) || 0) - (Number(a.y1) || 0)) > 0.5;
}

function resolveWorkingArea(snap) {
  if (dragState && dragState.rect) return dragState.rect;
  if (pendingArea) return pendingArea;
  const b = (snap && snap.config && snap.config.bot && snap.config.bot.bot) || {};
  return {
    x1: Number(b.working_min_x) || 0, y1: Number(b.working_min_y) || 0,
    x2: Number(b.working_max_x) || 0, y2: Number(b.working_max_y) || 0,
  };
}

function canvasPoint(canvas, e) {
  const r = canvas.getBoundingClientRect();
  return {
    sx: (e.clientX - r.left) * (canvas.width / Math.max(1, r.width)),
    sy: (e.clientY - r.top) * (canvas.height / Math.max(1, r.height)),
  };
}

function screenToWorld(sx, sy) {
  if (!mapView) return { x: 0, y: 0 };
  return {
    x: mapView.cx + (sx - mapView.W / 2) / mapView.scale,
    y: mapView.cy + (sy - mapView.H / 2) / mapView.scale,
  };
}

function hitWorkingArea(canvas, snap, sx, sy) {
  if (!mapView || mapView.canvas !== canvas || !mapView.scale) return null;
  const raw = resolveWorkingArea(snap);
  if (!areaHasSize(raw)) return { mode: "new" };
  const a = normalizeArea(raw);
  const toS = (x, y) => [
    mapView.W / 2 + (x - mapView.cx) * mapView.scale,
    mapView.H / 2 + (y - mapView.cy) * mapView.scale,
  ];
  const [x1, y1] = toS(a.x1, a.y1);
  const [x2, y2] = toS(a.x2, a.y2);
  const r = 11;
  const near = (hx, hy) => Math.hypot(sx - hx, sy - hy) <= r;
  if (near(x1, y1)) return { mode: "nw" };
  if (near(x2, y1)) return { mode: "ne" };
  if (near(x1, y2)) return { mode: "sw" };
  if (near(x2, y2)) return { mode: "se" };
  if (sx >= x1 && sx <= x2 && sy >= y1 && sy <= y2) return { mode: "move" };
  return null;
}

const AREA_CURSORS = { move: "move", nw: "nwse-resize", se: "nwse-resize", ne: "nesw-resize", sw: "nesw-resize", new: "crosshair" };

function bindMapDrag(canvas, root, ctx) {
  if (!canvas) return;
  canvas.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    const snap = ctx.store.state.snapshot || {};
    const { sx, sy } = canvasPoint(canvas, e);
    const hit = hitWorkingArea(canvas, snap, sx, sy);
    if (!hit) return;
    const w = screenToWorld(sx, sy);
    const base = normalizeArea(resolveWorkingArea(snap));
    const orig = hit.mode === "new"
      ? { x1: w.x, y1: w.y, x2: w.x, y2: w.y }
      : base;
    dragState = { mode: hit.mode, start: w, orig, rect: orig, canvas };
    canvas.style.cursor = AREA_CURSORS[hit.mode] || "grabbing";
    try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
    e.preventDefault();
  });

  canvas.addEventListener("pointermove", (e) => {
    const snap = ctx.store.state.snapshot || {};
    const { sx, sy } = canvasPoint(canvas, e);
    if (!dragState) {
      const hit = hitWorkingArea(canvas, snap, sx, sy);
      canvas.style.cursor = hit ? (AREA_CURSORS[hit.mode] || "move") : "default";
      return;
    }
    const w = screenToWorld(sx, sy);
    const d = dragState;
    const o = d.orig;
    let r;
    if (d.mode === "move") {
      const dx = w.x - d.start.x;
      const dy = w.y - d.start.y;
      r = { x1: o.x1 + dx, y1: o.y1 + dy, x2: o.x2 + dx, y2: o.y2 + dy };
    } else if (d.mode === "nw") {
      r = { x1: w.x, y1: w.y, x2: o.x2, y2: o.y2 };
    } else if (d.mode === "ne") {
      r = { x1: o.x1, y1: w.y, x2: w.x, y2: o.y2 };
    } else if (d.mode === "sw") {
      r = { x1: w.x, y1: o.y1, x2: o.x2, y2: w.y };
    } else if (d.mode === "se") {
      r = { x1: o.x1, y1: o.y1, x2: w.x, y2: w.y };
    } else { // "new"
      r = { x1: o.x1, y1: o.y1, x2: w.x, y2: w.y };
    }
    d.rect = r;
    drawMap(root, ctx);
    e.preventDefault();
  });

  const finish = (e, cancelled) => {
    if (!dragState) return;
    const d = dragState;
    dragState = null;
    if (d.canvas) {
      d.canvas.style.cursor = "default";
      try { d.canvas.releasePointerCapture(e.pointerId); } catch (_) {}
    }
    if (cancelled) { drawMap(root, ctx); return; }
    const a = normalizeArea(d.rect || d.orig);
    const nx1 = Math.round(a.x1), ny1 = Math.round(a.y1);
    const nx2 = Math.round(a.x2), ny2 = Math.round(a.y2);
    if (nx2 - nx1 < 1 || ny2 - ny1 < 1) { drawMap(root, ctx); return; }
    pendingArea = { x1: nx1, y1: ny1, x2: nx2, y2: ny2 };
    // optimistic local update so the rectangle doesn't flicker on re-render
    const snap = ctx.store.state.snapshot;
    const b = snap && snap.config && snap.config.bot && snap.config.bot.bot;
    if (b) {
      b.working_min_x = nx1; b.working_min_y = ny1;
      b.working_max_x = nx2; b.working_max_y = ny2;
    }
    drawMap(root, ctx);
    const area = pendingArea;
    ctx.apply("bot", { bot: { working_min_x: nx1, working_min_y: ny1, working_max_x: nx2, working_max_y: ny2 } })
      .then(() => {
        if (ctx.store.state.snapshot) updateMapInfo(root, ctx);
      })
      .catch(() => {
        if (pendingArea === area) pendingArea = null;
        drawMap(root, ctx);
      });
  };
  canvas.addEventListener("pointerup", (e) => finish(e, false));
  canvas.addEventListener("pointercancel", (e) => finish(e, true));
  canvas.addEventListener("pointerleave", () => {
    if (!dragState) canvas.style.cursor = "default";
  });
}

export default {
  id: "overview",
  title: "Tổng quan",
  icon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 12h4l3-7 4 14 3-7h4"/></svg>`,
  render(root, ctx) {
    const snap = ctx.store.state.snapshot || {};
    root.innerHTML = `
    <div class="stack">
      <div class="hero-banner">
        <div>
          <h2 id="ov-hero-title">Chưa có dữ liệu nhân vật</h2>
          <p id="ov-hero-sub">Bật bot (F10 hoặc nút Bắt đầu) để bắt đầu tự động hoá.</p>
        </div>
        <div class="btn-row">
          <span class="badge blue" data-bind="state.player.state_name" data-bind-text></span>
          <span class="badge" id="ov-window-badge">Cửa sổ: —</span>
          <span class="badge" id="ov-mode-badge"></span>
        </div>
      </div>

      <div class="grid cols-4">
        <div class="stat"><div class="label">Máu (HP)</div><div class="value num" data-bind="state.player.hp" data-bind-text></div>
          <div class="progress-row" style="margin-top:6px"><div class="bar hp"><span id="ov-hp-bar"></span></div><div class="small muted" id="ov-hp-txt">—</div></div></div>
        <div class="stat"><div class="label">Mana (MP)</div><div class="value num" data-bind="state.player.mp" data-bind-text></div>
          <div class="progress-row" style="margin-top:6px"><div class="bar mp"><span id="ov-mp-bar"></span></div><div class="small muted" id="ov-mp-txt">—</div></div></div>
        <div class="stat"><div class="label">Nộ (Fury)</div><div class="value num" data-bind="state.player.fury" data-bind-text></div>
          <div class="progress-row" style="margin-top:6px"><div class="bar fury"><span id="ov-fury-bar"></span></div><div class="small muted" id="ov-fury-txt">—</div></div></div>
        <div class="stat"><div class="label">Lệnh đã thực thi</div><div class="value num" id="ov-exec">0</div>
          <div class="small muted" style="margin-top:6px" id="ov-session">Latency: — · Packets: —</div></div>
      </div>

      <div class="grid cols-2">
        <div class="card">
          <div class="card-title"><h3>Thông tin nhân vật</h3><span class="badge" id="ov-avatar-badge">Avatar: —</span></div>
          <div class="form-grid" style="grid-template-columns: repeat(2, minmax(0,1fr))">
            <div><div class="muted small">Tên / Cấp</div><div id="ov-name">—</div></div>
            <div><div class="muted small">Kinh nghiệm</div><div id="ov-exp" class="mono">—</div></div>
            <div><div class="muted small">Vị trí</div><div id="ov-pos" class="mono">—</div></div>
            <div><div class="muted small">Hướng</div><div id="ov-dir">—</div></div>
            <div><div class="muted small">Mục tiêu</div><div id="ov-target">—</div></div>
            <div><div class="muted small">Bản đồ</div><div id="ov-map" class="mono">—</div></div>
          </div>
          <div class="card-sub" style="margin-top:10px">Trạng thái điều phối</div>
          <div id="ov-flags" class="chips"></div>
        </div>

        <div class="card">
          <div class="card-title"><h3>Tổ đội</h3><span class="muted small" id="ov-party-count">0/6</span></div>
          <div id="ov-party" class="stack" style="gap:6px"></div>
          <div class="btn-row" style="margin-top:10px">
            <button class="btn sm" data-action="party-scan">Quét lại thành viên</button>
            <span class="muted small">OCR bằng ảnh cache data/players + font WOD.ttf</span>
          </div>
        </div>
      </div>

      <div class="grid cols-2">
        <div class="card">
          <div class="card-title"><h3>Quái vật xung quanh</h3><span class="muted small" id="ov-monster-count">0</span></div>
          <div class="table-wrap" style="max-height:260px;overflow-y:auto">
            <table class="tbl">
              <thead><tr><th>Tên</th><th>DeltaX</th><th>DeltaY</th><th>Khoảng cách</th><th>HP</th></tr></thead>
              <tbody id="ov-monsters"><tr><td colspan="5" class="muted">Chưa có dữ liệu quái.</td></tr></tbody>
            </table>
          </div>
        </div>
        <div class="card">
          <div class="card-title"><h3>Bản đồ / Vùng hoạt động</h3>
            <span class="btn-row">
              <select id="ov-map-select" title="Chọn bản đồ giải mã từ file .map hoặc nguồn packet" style="max-width:170px">
                <option value="">Theo dữ liệu game</option>
              </select>
              <button class="btn sm" data-map-reload title="Tải lại bản đồ">↻</button>
              <button class="btn sm" data-map-zoom="-">−</button>
              <button class="btn sm" data-map-zoom="+">+</button>
              <button class="btn sm" data-map-zoom="0">Đặt lại</button>
            </span>
          </div>
          <div class="map-wrap">
            <canvas id="ov-map-canvas" width="900" height="340"></canvas>
            <div class="map-empty-note hidden" id="ov-map-empty">
              Chưa có dữ liệu nhân vật / quái từ game<br />
              <span class="small muted">Đang hiển thị hệ tọa độ và Vùng hoạt động (Working area) theo cấu hình</span>
            </div>
            <div class="map-info" id="ov-map-info">Nhân vật: — · Quái: 0</div>
          </div>
          <div class="map-legend">
            <span><i style="background:#22c55e"></i>Người chơi</span>
            <span><i style="background:#f59e0b"></i>Quái</span>
            <span><i style="background:#ef4444"></i>Boss</span>
            <span><i style="background:#38bdf8"></i>Quái bay</span>
            <span><i style="background:#a78bfa"></i>Waypoint</span>
            <span><i style="background:rgba(96,165,250,.8);border-radius:2px"></i>Vùng hoạt động</span>
            <span><i style="background:linear-gradient(90deg,#00a56e,#cd8746)"></i>Địa hình .map</span>
          </div>
          <div class="small muted" style="margin-top:6px">Kéo khung xanh (hoặc 4 góc trắng) trên bản đồ để đổi Vùng hoạt động — tự lưu vào cấu hình bot.</div>
        </div>
      </div>
    </div>`;

    mapState.desiredKey = "";
    mapState.loadingKey = "";
    mapState.lastKnownMapKey = "";
    mapState.meta = null;
    mapState.metaKey = "";
    mapState.img = null;
    mapState.imgKey = "";
    mapState.imgFailedKey = "";
    mapState.error = "";
    mapState.lastStateMap = null;
    dragState = null;
    pendingArea = null;
    mapView = null;
    view.zoom = 1;
    root.querySelectorAll("[data-map-zoom]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const z = btn.dataset.mapZoom;
        if (z === "+") view.zoom = Math.min(3, view.zoom * 1.2);
        else if (z === "-") view.zoom = Math.max(0.3, view.zoom / 1.2);
        else view.zoom = 1;
        drawMap(root, ctx);
      })
    );
    const reloadBtn = root.querySelector("[data-map-reload]");
    if (reloadBtn) {
      reloadBtn.addEventListener("click", () => {
        mapState.desiredKey = "";
        mapState.loadingKey = "";
        mapState.metaKey = "";
        mapState.imgKey = "";
        mapState.imgFailedKey = "";
        mapState.error = "";
        mapState.requestSeq += 1;
        ensureMap(root, ctx);
      });
    }
    const mapSelect = root.querySelector("#ov-map-select");
    if (mapSelect) {
      mapSelect.addEventListener("change", () => {
        mapState.overrideKey = mapSelect.value || "";
        mapState.desiredKey = "";
        mapState.loadingKey = "";
        mapState.metaKey = "";
        mapState.imgKey = "";
        mapState.imgFailedKey = "";
        mapState.error = "";
        mapState.requestSeq += 1;
        ensureMap(root, ctx);
      });
    }
    loadMapList(root, ctx);
    bindMapDrag(root.querySelector("#ov-map-canvas"), root, ctx);
    const scanBtn = root.querySelector('[data-action="party-scan"]');
    if (scanBtn) {
      scanBtn.addEventListener("click", async () => {
        try {
          await ctx.api.post("/api/party/scan", {});
          ctx.toast("Đã yêu cầu quét thành viên party");
        } catch (e) {
          ctx.toast(e.message, "err");
        }
      });
    }
    lastMonstersHash = "";
    lastPartyHash = "";
    lastPatrolHash = "";
    this.update(root, ctx.store.state.snapshot, ctx, true);
  },

  update(root, snap, ctx, force = false) {
    if (!snap) return;
    if (pendingArea) {
      const b = (snap.config && snap.config.bot && snap.config.bot.bot) || {};
      if (Math.round(Number(b.working_min_x) || 0) === pendingArea.x1 &&
          Math.round(Number(b.working_min_y) || 0) === pendingArea.y1 &&
          Math.round(Number(b.working_max_x) || 0) === pendingArea.x2 &&
          Math.round(Number(b.working_max_y) || 0) === pendingArea.y2) {
        pendingArea = null;
      }
    }
    applyBinds(root, snap);
    const st = snap.state || {};
    const p = st.player || {};
    const app = snap.app || {};
    const setText = (id, text) => {
      const el = root.querySelector("#" + id);
      if (el) el.textContent = text;
    };
    const livePlayer = Boolean(st.connected && ((p.x || 0) !== 0 || (p.y || 0) !== 0));
    setText("ov-hero-title", p.name ? `${p.name} · Cấp ${p.level}` : livePlayer ? "Nhân vật (live)" : "Chưa có dữ liệu nhân vật");
    setText("ov-hero-sub", `${app.name || "GoC Lite"} v${app.version || ""} · Bot ${snap.bot_running ? "đang chạy" : "đang dừng"}${app.simulate ? " · chế độ mô phỏng" : ""}`);
    setText("ov-exec", String(snap.executed_count ?? 0));
    const pctOf = (v, max) => (Number(max) > 0 ? (100 * Number(v || 0)) / Number(max) : 0);
    const hpPct = typeof p.hp_pct === "number" ? p.hp_pct : pctOf(p.hp, p.max_hp);
    const mpPct = typeof p.mp_pct === "number" ? p.mp_pct : pctOf(p.mp, p.max_mp);
    const furyPct = typeof p.fury_pct === "number" ? p.fury_pct : pctOf(p.fury, p.max_fury);
    const targetPct = typeof p.target_hp_pct === "number" ? p.target_hp_pct : pctOf(p.target_hp, p.target_max_hp);
    setText("ov-hp-txt", `${formatNum(p.hp)} / ${formatNum(p.max_hp)} (${hpPct.toFixed(1)}%)`);
    setText("ov-mp-txt", `${formatNum(p.mp)} / ${formatNum(p.max_mp)} (${mpPct.toFixed(1)}%)`);
    setText("ov-fury-txt", `${formatNum(p.fury)} / ${formatNum(p.max_fury)} (${furyPct.toFixed(0)}%)`);
    const hpBar = root.querySelector("#ov-hp-bar");
    if (hpBar) hpBar.style.width = `${Math.max(0, Math.min(100, hpPct))}%`;
    const mpBar = root.querySelector("#ov-mp-bar");
    if (mpBar) mpBar.style.width = `${Math.max(0, Math.min(100, mpPct))}%`;
    const furyBar = root.querySelector("#ov-fury-bar");
    if (furyBar) furyBar.style.width = `${Math.max(0, Math.min(100, furyPct))}%`;
    setText("ov-session", `Latency: ${(st.latency_ms ?? 0).toFixed(1)}ms · Packets: ${st.packets_sent ?? 0}/${st.packets_recv ?? 0}`);
    setText("ov-name", p.name ? `${p.name}${p.level ? " · Cấp " + p.level : ""}` : "—");
    setText("ov-exp", p.exp ? Number(p.exp).toLocaleString("vi-VN") : (app.simulate ? "0" : "—"));
    setText("ov-pos", `(${(p.x ?? 0).toFixed(1)}, ${(p.y ?? 0).toFixed(1)})`);
    setText("ov-dir", p.direction > 0 ? "Phải →" : p.direction < 0 ? "← Trái" : "—");
    setText("ov-target", p.target_id ? `ID ${p.target_id} · HP ${p.target_hp}/${p.target_max_hp} (${targetPct.toFixed(0)}%)` : "Không có mục tiêu");
    setText("ov-map", st.map_key ? `${st.map_key}${st.map_name && st.map_name !== st.map_key ? " · " + st.map_name : ""}` : "Đang ngoài map");
    const avatar = root.querySelector("#ov-avatar-badge");
    if (avatar) {
      const names = ["Bình thường", "Biến hình", "Avatar"];
      avatar.textContent = `Avatar: ${names[p.avatar_state] || "?"}${p.avatar_duration ? ` (${p.avatar_duration}s)` : ""}`;
    }
    const winBadge = root.querySelector("#ov-window-badge");
    if (winBadge) {
      const ws = snap.window || {};
      winBadge.textContent = `Cửa sổ: ${ws.focused ? "đang focus" : ws.state === "not_found" ? "không thấy game" : "mất focus"}`;
      winBadge.className = "badge " + (ws.focused ? "green" : ws.state === "not_found" ? "red" : "amber");
    }
    const modeBadge = root.querySelector("#ov-mode-badge");
    if (modeBadge) {
      modeBadge.textContent = app.simulate ? "MÔ PHỎNG" : app.dry_run ? "DRY RUN" : app.vision_ok ? "LIVE" : "THIẾU OPENCV";
      modeBadge.className = "badge " + (app.simulate ? "purple" : app.vision_ok ? "blue" : "amber");
    }

    // coordinator flags
    const flags = root.querySelector("#ov-flags");
    const c = snap.coordinator || {};
    const flagList = [
      c.critical_mode && ["Critical Mode (Captcha)", "red"],
      c.captcha_pending && ["Captcha Pending", "amber"],
      c.captcha_inputting && ["Captcha Inputting", "amber"],
      c.item_management_active && ["Item Management Active", "blue"],
      c.quick_quest_active && ["Quick Quest Active", "blue"],
      c.chat_sending && ["Chat Sending", "blue"],
      ["Điều phối: " + (c.current_priority_name || "Idle"), c.current_priority ? "green" : ""],
    ].filter(Boolean);
    flags.innerHTML = flagList.map(([label, kind]) => `<span class="badge ${kind}">${esc(label)}</span>`).join("");

    // party
    const party = st.party || [];
    const partyHash = JSON.stringify(party);
    if (force || partyHash !== lastPartyHash) {
      lastPartyHash = partyHash;
      setText("ov-party-count", `${party.length}/6`);
      const box = root.querySelector("#ov-party");
      if (box) {
        if (!party.length) {
          box.innerHTML = `<span class="muted small">Chưa có thành viên party.</span>`;
        } else {
          box.innerHTML = party
            .map(
              (m) => `<div class="row" style="justify-content:space-between;padding:6px 8px;background:var(--panel-2);border:1px solid var(--border-soft);border-radius:8px">
                <span>${esc(m.name)} ${m.is_leader ? '<span class="badge amber" style="margin-left:4px">LEAD</span>' : ""}</span>
                <span class="muted small mono">Lv.${m.level || "?"} · HP ${m.hp || 0}/${m.max_hp || 0}</span>
              </div>`
            )
            .join("");
        }
      }
    }

    // monsters
    const monsters = (st.monsters || []).filter((m) => m.alive && (m.hp > 0 || !m.max_hp));
    const mHash = JSON.stringify(monsters);
    if (force || mHash !== lastMonstersHash) {
      lastMonstersHash = mHash;
      setText("ov-monster-count", String(monsters.length));
      const tbody = root.querySelector("#ov-monsters");
      if (tbody) {
        if (!monsters.length) {
          tbody.innerHTML = `<tr><td colspan="5" class="muted">Không có quái trong vùng.</td></tr>`;
        } else {
          const sorted = [...monsters].sort((a, b) => Math.hypot(a.x - p.x, a.y - p.y) - Math.hypot(b.x - p.x, b.y - p.y));
          tbody.innerHTML = sorted
            .slice(0, 30)
            .map(
              (m) => `<tr>
              <td>${esc(m.name || "?")}${m.slot >= 0 ? ` <span class="muted small">#${m.slot}</span>` : ""} ${m.is_boss ? '<span class="badge red">BOSS</span>' : ""} ${m.is_fly ? '<span class="badge">FLY</span>' : ""}</td>
              <td class="mono">${(m.x - (p.x || 0)).toFixed(1)}</td>
              <td class="mono">${(m.y - (p.y || 0)).toFixed(1)}</td>
              <td class="mono">${Math.hypot(m.x - (p.x || 0), m.y - (p.y || 0)).toFixed(1)}</td>
              <td class="mono">${m.max_hp ? `${m.hp}/${m.max_hp}` : "—"}</td>
            </tr>`
            )
            .join("");
        }
      }
    }
    if (mapState.lastStateMap !== (st.map_key || "")) {
      mapState.lastStateMap = st.map_key || "";
      if (mapState.mapsLoaded) populateMapSelect(root, ctx);
    }
    ensureMap(root, ctx);
    updateMapInfo(root, ctx);
    const patrolHash = JSON.stringify(snap.patrol || {});
    if (force || patrolHash !== lastPatrolHash) {
      lastPatrolHash = patrolHash;
    }
    drawMap(root, ctx);
  },
};

function desiredMapKey(snap) {
  const st = snap.state || {};
  if (mapState.overrideKey) return String(mapState.overrideKey).trim();
  const key = String(st.map_key || "").trim();
  if (key) {
    mapState.lastKnownMapKey = key;
    return key;
  }
  // During a map transition the backend clears map_key briefly; keep showing
  // the previous map instead of unloading/reloading it (map is loaded only
  // once when the new map key arrives).
  return mapState.lastKnownMapKey || "";
}

async function loadMapList(root, ctx) {
  try {
    const res = await ctx.api.get("/api/maps");
    mapState.maps = Array.isArray(res.maps) ? res.maps : [];
  } catch (_) {
    mapState.maps = [];
  }
  mapState.mapsLoaded = true;
  populateMapSelect(root, ctx);
}

function populateMapSelect(root, ctx) {
  const sel = root.querySelector("#ov-map-select");
  if (!sel) return;
  const snap = ctx.store.state.snapshot || {};
  const st = snap.state || {};
  const opts = [`<option value="">Theo dữ liệu game${st.map_key ? ` (${esc(st.map_key)})` : ""}</option>`];
  const maps = mapState.maps || [];
  for (const m of maps) opts.push(`<option value="${esc(m)}">${esc(m)}</option>`);
  if (mapState.overrideKey && !maps.includes(mapState.overrideKey)) {
    opts.push(`<option value="${esc(mapState.overrideKey)}">${esc(mapState.overrideKey)}</option>`);
  }
  sel.innerHTML = opts.join("");
  sel.value = mapState.overrideKey || "";
}

async function ensureMap(root, ctx) {
  const snap = ctx.store.state.snapshot || {};
  const key = desiredMapKey(snap);
  if (!key) {
    mapState.desiredKey = "";
    mapState.loadingKey = "";
    mapState.meta = null;
    mapState.metaKey = "";
    mapState.img = null;
    mapState.imgKey = "";
    mapState.imgFailedKey = "";
    mapState.error = "";
    return;
  }
  const snapMap = snap.map || {};
  if (key === mapState.desiredKey) {
    if (mapState.metaKey === key) return;
    // one request at a time: a second snapshot must not start a duplicate
    // request that invalidates the first (which caused endless map reloads)
    if (mapState.loadingKey === key) return;
    // retry a failed lookup only when the backend now reports the map available
    if (mapState.error && !(snapMap.key === key && snapMap.available)) return;
  }
  mapState.desiredKey = key;
  const seq = ++mapState.requestSeq;
  mapState.loadingKey = key;
  mapState.error = "";
  try {
    const meta = await ctx.api.get(`/api/map/${encodeURIComponent(key)}`);
    if (seq !== mapState.requestSeq) return;
    mapState.meta = meta;
    mapState.metaKey = key;
    mapState.img = null;
    mapState.imgKey = "";
    mapState.imgFailedKey = "";
    const img = new Image();
    img.onload = () => {
      if (seq !== mapState.requestSeq) return;
      mapState.img = img;
      mapState.imgKey = key;
      drawMap(root, ctx);
      updateMapInfo(root, ctx);
    };
    img.onerror = () => {
      if (seq !== mapState.requestSeq) return;
      mapState.imgFailedKey = key;
      drawMap(root, ctx);
      updateMapInfo(root, ctx);
    };
    img.src = ctx.api.mapImageUrl(key);
  } catch (e) {
    if (seq !== mapState.requestSeq) return;
    mapState.meta = null;
    mapState.metaKey = "";
    mapState.img = null;
    mapState.imgKey = "";
    mapState.imgFailedKey = "";
    mapState.error = e.status === 404 ? `Không tìm thấy file .map cho "${key}"` : (e.message || "Lỗi tải bản đồ");
  } finally {
    if (seq === mapState.requestSeq) mapState.loadingKey = "";
  }
  drawMap(root, ctx);
  updateMapInfo(root, ctx);
}

function updateMapInfo(root, ctx) {
  const el = root.querySelector("#ov-map-info");
  if (!el) return;
  const snap = ctx.store.state.snapshot || {};
  const st = snap.state || {};
  const p = st.player || {};
  const key = desiredMapKey(snap);
  const meta = mapState.metaKey === key ? mapState.meta : null;
  const monsters = (st.monsters || []).filter((m) => m.alive && (m.hp > 0 || !m.max_hp));
  let mapPart;
  if (meta) {
    const imgPart = mapState.imgKey === key ? "ảnh .map" : mapState.imgFailedKey === key ? "chưa render được ảnh" : "đang tải ảnh…";
    const switching = st.map_key ? "" : " · đang chuyển map…";
    mapPart = `Map: ${key} (${meta.width}×${meta.height} ô · ${Math.round(meta.world_width)}×${Math.round(meta.world_height)}u · ${(meta.platforms || []).length} nền · ${imgPart}${switching})`;
  } else if (key && mapState.error) {
    mapPart = `Map: ${key} — ${mapState.error}`;
  } else if (key) {
    mapPart = `Map: ${key} — đang tải…`;
  } else {
    mapPart = "Chưa có map (chọn bản đồ trong danh sách)";
  }
  const lk = snap.lock_map || {};
  let lockPart = "";
  if (lk.enabled) {
    if (lk.lock_map) {
      lockPart = ` · Lockmap: ${lk.lock_map}${lk.returning ? " (đang quay về)" : ""}`;
    } else {
      lockPart = " · Lockmap: chưa xác định";
    }
  }
  const nav = snap.navigation || {};
  let floorPart = "";
  if (nav.available && nav.player_floor) {
    floorPart = ` · Tầng NV: ${nav.player_floor}`;
    if (nav.target_id) {
      floorPart += nav.same_floor
        ? " · Quái cùng tầng"
        : ` · Quái tầng: ${nav.target_floor}${nav.target_is_fly ? " (bay)" : ""}`;
    }
  }
  el.textContent = `${mapPart} · NV: (${(p.x || 0).toFixed(0)}, ${(p.y || 0).toFixed(0)}) · Quái: ${monsters.length}${lockPart}${floorPart} · ${view.zoom.toFixed(2)}x`;
}

function niceStep(range) {
  if (!Number.isFinite(range) || range <= 0) return 100;
  const raw = range / 8;
  const pow = Math.pow(10, Math.floor(Math.log10(raw)));
  const mult = raw / pow;
  const nice = mult <= 1 ? 1 : mult <= 2 ? 2 : mult <= 5 ? 5 : 10;
  return nice * pow;
}

function drawMap(root, ctx) {
  const canvas = root.querySelector("#ov-map-canvas");
  if (!canvas) return;
  const snap = ctx.store.state.snapshot || {};
  const st = snap.state || {};
  const p = st.player || { x: 0, y: 0 };
  const cfg = snap.config || {};
  const botCfg = (cfg.bot && cfg.bot.bot) || {};
  const monsters = (st.monsters || []).filter((m) => m.alive && (m.hp > 0 || !m.max_hp));
  const waypoints = (snap.patrol && snap.patrol.waypoints) || [];
  const mapKey = desiredMapKey(snap);
  const meta = mapState.metaKey === mapKey && mapState.meta ? mapState.meta : null;
  const mapImg = meta && mapState.imgKey === mapKey && mapState.img ? mapState.img : null;
  const g = canvas.getContext("2d");
  const W = canvas.width;
  const H = canvas.height;
  const pad = 42;
  const emptyNote = root.querySelector("#ov-map-empty");
  const hasGameData = Boolean(
    (st.player && (st.player.name || st.player.session_id)) ||
    monsters.length ||
    (st.connected && ((Number(p.x) || 0) !== 0 || (Number(p.y) || 0) !== 0))
  );
  if (emptyNote) {
    emptyNote.classList.toggle("hidden", hasGameData);
    if (!hasGameData) {
      if (meta) {
        emptyNote.innerHTML = `Đã giải mã bản đồ <b>${esc(meta.key)}</b> (${meta.width}×${meta.height} ô) · chưa có nhân vật/quái từ packet decoder<br />
          <span class="small muted">Nạp frame GoC (GameState / MonsterUpdate) hoặc bật bắt gói tin để hiển thị thực thể trên bản đồ</span>`;
      } else if (mapKey) {
        emptyNote.innerHTML = `Chưa có dữ liệu bản đồ cho <b>${esc(mapKey)}</b><br />
          <span class="small muted">Chọn bản đồ khác hoặc nạp map binary qua API /api/map/&lt;key&gt;/ingest</span>`;
      } else {
        emptyNote.innerHTML = EMPTY_MAP_NOTE;
      }
    }
  }

  // background
  const bg = g.createLinearGradient(0, 0, W, H);
  bg.addColorStop(0, "#0c1220");
  bg.addColorStop(1, "#0a0e17");
  g.fillStyle = bg;
  g.fillRect(0, 0, W, H);

  const wa = resolveWorkingArea(snap);
  const hasArea = areaHasSize(wa);
  const px = Number(p.x) || 0;
  const py = Number(p.y) || 0;
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  const extend = (x, y) => {
    if (!Number.isFinite(x) || !Number.isFinite(y)) return;
    minX = Math.min(minX, x); maxX = Math.max(maxX, x);
    minY = Math.min(minY, y); maxY = Math.max(maxY, y);
  };
  if (meta) {
    // real decoded map bounds in world units (world = cells * 32)
    extend(0, 0);
    extend(Number(meta.world_width) || (Number(meta.width) || 0) * 32,
           Number(meta.world_height) || (Number(meta.height) || 0) * 32);
    if (!Number.isFinite(minX) || maxX <= minX || maxY <= minY) {
      extend(0, 0); extend(2560, 1600);
    }
  } else {
    if (hasArea) {
      // During drag keep the view bounds stable (use the pre-drag rectangle)
      const baseArea = normalizeArea(dragState ? dragState.orig : wa);
      extend(baseArea.x1, baseArea.y1);
      extend(baseArea.x2, baseArea.y2);
    }
    if (hasGameData) extend(px, py);
    for (const m of monsters) extend(Number(m.x) || 0, Number(m.y) || 0);
    for (const wp of waypoints) extend(Number(wp.x) || 0, Number(wp.y) || 0);
    if (!Number.isFinite(minX)) {
      extend(px - 400, py - 200);
      extend(px + 400, py + 200);
    }
  }
  if (maxX - minX < 1) { minX -= 50; maxX += 50; }
  if (maxY - minY < 1) { minY -= 50; maxY += 50; }
  // small padding around bounds (5%)
  const padX = (maxX - minX) * 0.05;
  const padY = (maxY - minY) * 0.05;
  minX -= padX; maxX += padX; minY -= padY; maxY += padY;

  // NOTE: map y grows downward in game coordinates, same as canvas y (no flip)
  const scaleBase = Math.min((W - pad * 2) / (maxX - minX), (H - pad * 2) / (maxY - minY));
  const scale = scaleBase * view.zoom;
  const cx = (minX + maxX) / 2;
  const cy = (minY + maxY) / 2;
  mapView = { canvas, W, H, scale, cx, cy };
  const toScreen = (x, y) => [W / 2 + (x - cx) * scale, H / 2 + (y - cy) * scale];
  const toWorldX = (sx) => cx + (sx - W / 2) / scale;
  const toWorldY = (sy) => cy + (sy - H / 2) / scale;

  // grid + axis labels
  const step = niceStep(Math.max(maxX - minX, maxY - minY));
  g.lineWidth = 1;
  g.font = "10px Segoe UI, sans-serif";
  g.textBaseline = "top";
  const gx0 = Math.floor((toWorldX(0) - cx) / step) * step + cx;
  const gy0 = Math.floor((toWorldY(0) - cy) / step) * step + cy;
  for (let x = gx0; ; x += step) {
    const [sx] = toScreen(x, cy);
    if (sx < -2) continue;
    if (sx > W + 2) break;
    g.strokeStyle = "rgba(96,165,250,0.10)";
    g.beginPath(); g.moveTo(sx, 0); g.lineTo(sx, H); g.stroke();
    g.fillStyle = "rgba(148,163,184,0.75)";
    g.fillText(String(Math.round(x)), sx + 3, H - 15);
  }
  for (let y = gy0; ; y += step) {
    const [, sy] = toScreen(cx, y);
    if (sy < -2) continue;
    if (sy > H + 2) break;
    g.strokeStyle = "rgba(96,165,250,0.10)";
    g.beginPath(); g.moveTo(0, sy); g.lineTo(W, sy); g.stroke();
    g.fillStyle = "rgba(148,163,184,0.75)";
    g.fillText(String(Math.round(y)), 4, sy + 2);
  }
  // frame border
  g.strokeStyle = "rgba(44,55,77,0.9)";
  g.lineWidth = 1;
  g.strokeRect(0.5, 0.5, W - 1, H - 1);

  // real decoded map (.map binary) rendered as background image or platforms
  if (mapImg) {
    const [ix0, iy0] = toScreen(0, 0);
    const [ix1, iy1] = toScreen(Number(meta.world_width) || 0, Number(meta.world_height) || 0);
    g.save();
    g.imageSmoothingEnabled = true;
    g.globalAlpha = 0.96;
    g.drawImage(mapImg, ix0, iy0, ix1 - ix0, iy1 - iy0);
    g.restore();
    // subtle world-coordinate grid back on top of the terrain image
    g.strokeStyle = "rgba(226,232,240,0.08)";
    g.lineWidth = 1;
    for (let x = gx0; ; x += step) {
      const [sx] = toScreen(x, cy);
      if (sx < -2) continue;
      if (sx > W + 2) break;
      g.beginPath(); g.moveTo(sx, 0); g.lineTo(sx, H); g.stroke();
    }
    for (let y = gy0; ; y += step) {
      const [, sy] = toScreen(cx, y);
      if (sy < -2) continue;
      if (sy > H + 2) break;
      g.beginPath(); g.moveTo(0, sy); g.lineTo(W, sy); g.stroke();
    }
  } else if (meta) {
    // platform fallback from decoded .map data (image still loading / unavailable)
    g.lineWidth = Math.max(1.5, scale * 5);
    g.lineCap = "round";
    for (const pl of meta.platforms || []) {
      const [ax, ay] = toScreen(Number(pl.x1) || 0, Number(pl.y) || 0);
      const [bx] = toScreen(Number(pl.x2) || 0, Number(pl.y) || 0);
      g.strokeStyle = Number(pl.layer) === 1 ? "rgba(0,200,135,0.85)" : "rgba(0,165,110,0.75)";
      g.beginPath(); g.moveTo(ax, ay); g.lineTo(bx, ay); g.stroke();
    }
    g.lineCap = "butt";
  }

  // working area (draggable rectangle / corner handles)
  if (hasArea || dragState) {
    const a = normalizeArea(wa);
    const [x1, y1] = toScreen(a.x1, a.y1);
    const [x2, y2] = toScreen(a.x2, a.y2);
    const dragging = Boolean(dragState);
    g.fillStyle = dragging ? "rgba(59,130,246,0.16)" : "rgba(59,130,246,0.10)";
    g.strokeStyle = dragging ? "rgba(147,197,253,0.95)" : "rgba(96,165,250,0.7)";
    g.lineWidth = dragging ? 2 : 1.5;
    g.fillRect(x1, y1, x2 - x1, y2 - y1);
    g.strokeRect(x1, y1, x2 - x1, y2 - y1);
    // corner handles (like GoC's white squares on blue background)
    const hr = dragging ? 4 : 3;
    g.fillStyle = "#e2e8f0";
    for (const [hx, hy] of [[x1, y1], [x2, y1], [x1, y2], [x2, y2]]) {
      g.fillRect(hx - hr, hy - hr, hr * 2, hr * 2);
    }
    g.fillStyle = "rgba(191,219,254,0.9)";
    g.font = "11px Segoe UI, sans-serif";
    g.textBaseline = "alphabetic";
    g.fillText(`Vùng hoạt động  X:[${Math.round(a.x1)}, ${Math.round(a.x2)}]  Y:[${Math.round(a.y1)}, ${Math.round(a.y2)}]`,
      Math.min(Math.max(x1 + 6, 4), W - 300), Math.max(15, y1 - 6));
    g.textBaseline = "top";
  }
  // patrol polyline
  if (waypoints.length) {
    g.strokeStyle = "rgba(167,139,250,0.85)";
    g.lineWidth = 1.5;
    g.setLineDash([6, 4]);
    g.beginPath();
    waypoints.forEach((wp, i) => {
      const [x, y] = toScreen(Number(wp.x) || 0, Number(wp.y) || 0);
      if (i === 0) g.moveTo(x, y);
      else g.lineTo(x, y);
    });
    g.stroke();
    g.setLineDash([]);
    waypoints.forEach((wp, i) => {
      const [x, y] = toScreen(Number(wp.x) || 0, Number(wp.y) || 0);
      g.fillStyle = "#a78bfa";
      g.beginPath();
      g.arc(x, y, 4.5, 0, Math.PI * 2);
      g.fill();
      g.fillStyle = "#ddd6fe";
      g.font = "10px Segoe UI, sans-serif";
      g.fillText(String(i + 1), x + 6, y - 14);
    });
  }
  // target line
  const target = monsters.find((m) => m.id === p.target_id);
  if (target) {
    const [tx, ty] = toScreen(target.x, target.y);
    const [sx, sy] = toScreen(px, py);
    g.strokeStyle = "rgba(252,165,165,0.55)";
    g.setLineDash([3, 3]);
    g.beginPath(); g.moveTo(sx, sy); g.lineTo(tx, ty); g.stroke();
    g.setLineDash([]);
  }
  // monsters
  for (const m of monsters) {
    const [x, y] = toScreen(Number(m.x) || 0, Number(m.y) || 0);
    if (x < -20 || x > W + 20 || y < -20 || y > H + 20) continue;
    g.fillStyle = m.is_boss ? "#ef4444" : m.is_fly ? "#38bdf8" : "#f59e0b";
    g.beginPath();
    g.arc(x, y, m.is_boss ? 6.5 : 4.5, 0, Math.PI * 2);
    g.fill();
    g.strokeStyle = "rgba(0,0,0,0.5)";
    g.lineWidth = 1;
    g.stroke();
    if (m.id === p.target_id) {
      g.strokeStyle = "#fca5a5";
      g.lineWidth = 1.5;
      g.beginPath();
      g.arc(x, y, 10, 0, Math.PI * 2);
      g.stroke();
    }
  }
  // player
  const [sx, sy] = toScreen(px, py);
  if (hasGameData && sx > -30 && sx < W + 30 && sy > -30 && sy < H + 30) {
    const dir = Number(p.direction) >= 0 ? 1 : -1;
    g.fillStyle = "#22c55e";
    g.beginPath();
    g.arc(sx, sy, 6, 0, Math.PI * 2);
    g.fill();
    g.strokeStyle = "rgba(34,197,94,0.35)";
    g.lineWidth = 6;
    g.beginPath();
    g.arc(sx, sy, 11, 0, Math.PI * 2);
    g.stroke();
    // direction arrow
    g.fillStyle = "#bbf7d0";
    g.beginPath();
    g.moveTo(sx + dir * 17, sy);
    g.lineTo(sx + dir * 8, sy - 5);
    g.lineTo(sx + dir * 8, sy + 5);
    g.closePath();
    g.fill();
    g.fillStyle = "#e7eef9";
    g.font = "11px Segoe UI, sans-serif";
    g.fillText(p.name || "Player", sx + 14, sy - 10);
  }
}
