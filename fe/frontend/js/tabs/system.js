import { esc, toast } from "../ui.js";

let logFilter = "ALL";
let lastLogCount = -1;
let lastNetHash = "";
const netLines = [];

export default {
  id: "system",
  title: "Hệ thống",
  icon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/></svg>`,
  render(root, ctx) {
    root.innerHTML = `
    <div class="stack">
      <div class="grid cols-4">
        <div class="stat"><div class="label">Backend</div><div class="value" style="font-size:13px" id="sys-url">—</div><div class="small muted" id="sys-conn">—</div></div>
        <div class="stat"><div class="label">Phiên bản</div><div class="value" style="font-size:13px" id="sys-version">—</div><div class="small muted" id="sys-uptime">—</div></div>
        <div class="stat"><div class="label">Chế độ</div><div class="value" style="font-size:13px" id="sys-mode">—</div><div class="small muted" id="sys-vision">—</div></div>
        <div class="stat"><div class="label">Thao tác nhập liệu gần nhất</div><div class="value" style="font-size:13px" id="sys-last-action">—</div><div class="small muted" id="sys-action-count">—</div></div>
      </div>

      <div class="grid cols-2">
        <div class="card">
          <div class="card-title"><h3>Trạng thái tính năng</h3></div>
          <div class="table-wrap"><table class="tbl"><thead><tr><th>Tính năng</th><th>Luồng</th><th>Trạng thái</th><th>Chi tiết</th></tr></thead>
            <tbody id="sys-features"></tbody></table></div>
        </div>
        <div class="card">
          <div class="card-title"><h3>Giả lập sự kiện / gỡ lỗi</h3></div>
          <div class="card-sub">Các sự kiện thường đến từ packet capture (0x14, 0x42, 0x73D, PetDie, disconnect...). Dùng để kiểm thử luồng khi chưa có Npcap.</div>
          <div class="btn-row">
            <button class="btn sm" data-event="captcha">Packet Captcha 0x73D</button>
            <button class="btn sm" data-event="char_selected">Packet 0x14 char selected</button>
            <button class="btn sm" data-event="game_entered">Packet 0x42 game entered</button>
            <button class="btn sm" data-event="disconnect">Disconnect</button>
            <button class="btn sm" data-event="pet_die">Pet Die</button>
            <button class="btn sm danger" data-event="player_dead">Player Dead</button>
          </div>
          <div class="btn-row" style="margin-top:10px">
            <button class="btn sm" id="sys-focus">Focus cửa sổ game</button>
            <button class="btn sm" data-trigger="item_management">Trigger Item Management</button>
            <button class="btn sm" data-trigger="item_buff">Reset/Toggle Buff</button>
            <button class="btn sm" data-trigger="captcha">Trigger Captcha solver</button>
          </div>
          <div class="card-sub" style="margin-top:12px">Input ghi nhận (dry-run / thao tác thật):</div>
          <div class="log-box" style="height:130px" id="sys-input-log"></div>
        </div>
      </div>

      <div class="card">
        <div class="card-title"><h3>Nguồn dữ liệu packet (map / state)</h3>
          <span class="pill" id="sys-net-pill">Capture: dừng</span>
        </div>
        <div class="card-sub">Bắt gói Npcap cho protocol live (quái TCP 0x0038, vị trí NV UDP 0x0027, tự nhận diện map từ toạ độ) hoặc framing GoC cũ (batch 0x81, 0x14/0x42/0x73D…) / nạp frame GoC logic (0x11 GameState, 0x16 MonsterUpdate, 0x61 MapBinaryData…).</div>
        <div class="row">
          <input class="input" id="sys-bpf" style="flex:1;min-width:220px" placeholder="BPF filter (để trống = tự dò endpoint server của Game.exe)" />
          <button class="btn sm" id="sys-cap-start">Bắt đầu bắt gói</button>
          <button class="btn sm danger" id="sys-cap-stop">Dừng</button>
        </div>
        <div class="small muted" id="sys-net-stats" style="margin-top:8px">—</div>
        <div class="form-grid" style="margin-top:10px;grid-template-columns:minmax(0,1fr) auto">
          <textarea class="input" id="sys-goc-hex" rows="2" placeholder="Frame GoC hex hoặc base64 (vd: 11… GameState, 16… MonsterUpdate, 61… MapBinaryData)"></textarea>
          <button class="btn sm" id="sys-goc-send" style="align-self:end">Nạp frame GoC</button>
        </div>
        <div class="row" style="margin-top:8px">
          <input class="input" id="sys-raw-hex" style="flex:1;min-width:220px" placeholder="Raw TCP payload hex (khung game: header 6 byte, batch 0x81…)" />
          <select class="input" id="sys-raw-dir" style="width:140px">
            <option value="server">server→client</option>
            <option value="client">client→server</option>
          </select>
          <button class="btn sm" id="sys-raw-send">Nạp raw</button>
        </div>
        <div class="log-box" style="height:120px;margin-top:10px" id="sys-net-log"></div>
      </div>

      <div class="card">
        <div class="card-title"><h3>Log ứng dụng</h3>
          <span class="btn-row">
            <select class="input" id="log-filter" style="width:150px">
              <option value="ALL">Tất cả</option>
              <option value="INFO">INFO</option>
              <option value="WARNING">WARNING</option>
              <option value="ERROR">ERROR</option>
              <option value="DEBUG">DEBUG</option>
            </select>
            <button class="btn sm" id="log-clear">Xoá màn hình</button>
          </span>
        </div>
        <div class="log-box" id="sys-logs"></div>
      </div>
    </div>`;

    const q = (id) => root.querySelector("#" + id);
    q("log-filter").value = logFilter;
    q("log-filter").addEventListener("change", (e) => {
      logFilter = e.target.value;
      lastLogCount = -1;
      renderLogs(root, ctx);
    });
    q("log-clear").addEventListener("click", () => {
      // only clears the view by hiding rendered lines (server ring stays)
      q("sys-logs").innerHTML = "";
      lastLogCount = ctx.store.state.logs.length;
    });
    root.querySelectorAll("[data-event]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        try {
          await ctx.api.post(`/api/event/${btn.dataset.event}`, {});
          toast("Đã gửi event: " + btn.dataset.event);
        } catch (e) {
          toast(e.message, "err");
        }
      })
    );
    root.querySelectorAll("[data-trigger]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        try {
          await ctx.api.triggerFeature(btn.dataset.trigger);
          toast("Đã trigger: " + btn.dataset.trigger);
        } catch (e) {
          toast(e.message, "err");
        }
      })
    );
    q("sys-focus").addEventListener("click", async () => {
      try {
        await ctx.api.post("/api/window/focus", {});
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("sys-cap-start").addEventListener("click", async () => {
      try {
        const res = await ctx.api.post("/api/capture/start", { bpf: q("sys-bpf").value.trim() });
        if (res.ok) toast(`Đang bắt gói: ${res.capture_device || ""} (${res.capture_bpf || ""})`, "ok");
        else toast(res.error || "Không bắt đầu được capture", "err");
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("sys-cap-stop").addEventListener("click", async () => {
      try {
        await ctx.api.post("/api/capture/stop", {});
        toast("Đã dừng bắt gói");
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("sys-goc-send").addEventListener("click", async () => {
      const raw = q("sys-goc-hex").value.trim();
      if (!raw) return toast("Nhập frame GoC (hex/base64)", "err");
      try {
        const res = await ctx.api.post("/api/ingest/goc", { frame: raw });
        const r = (res.results || [])[0] || {};
        appendNetLog(root, res.ok && r.ok ? `GoC type=${r.type} applied=${r.applied}${r.error ? " error=" + r.error : ""}` : `Lỗi: ${r.error || "frame không hợp lệ"}`, res.ok && r.ok);
        toast(res.ok ? `Đã nạp frame GoC (type ${r.type ?? "?"})` : `Lỗi: ${r.error || "không giải mã được"}`, res.ok ? "ok" : "err");
        if (res.ok) q("sys-goc-hex").value = "";
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("sys-raw-send").addEventListener("click", async () => {
      const raw = q("sys-raw-hex").value.trim();
      if (!raw) return toast("Nhập raw payload hex", "err");
      try {
        const res = await ctx.api.post("/api/ingest/raw", { data: raw, direction: q("sys-raw-dir").value });
        appendNetLog(root, `raw: ${res.count || 0} packet(s)` + ((res.packets || []).map((p) => ` op=0x${Number(p.opcode).toString(16)}${p.event ? "(" + p.event + ")" : ""}`).join("")), res.count > 0);
        toast(`Đã nạp raw: ${res.count || 0} packet`);
        if (res.count) q("sys-raw-hex").value = "";
      } catch (e) {
        toast(e.message, "err");
      }
    });
    lastLogCount = -1;
    lastNetHash = "";
    this.update(root, ctx.store.state.snapshot, ctx);
  },

  update(root, snap, ctx) {
    if (!snap) return;
    const app = snap.app || {};
    const set = (id, text) => {
      const el = root.querySelector("#" + id);
      if (el) el.textContent = text;
    };
    set("sys-url", ctx.api.backendUrl);
    set("sys-conn", ctx.store.state.connection === "online" ? "● SSE đã kết nối" : "○ " + ctx.store.state.connection);
    set("sys-version", `${app.name || "GoC Lite"} v${app.version || ""}`);
    set("sys-uptime", `Uptime: ${Math.floor(app.uptime || 0)}s`);
    set("sys-mode", app.simulate ? "Mô phỏng (simulate)" : app.dry_run ? "Dry-run" : "Live");
    set("sys-vision", app.vision_ok ? "OpenCV: sẵn sàng" : "OpenCV: chưa cài (pip install -r app/requirements.txt)");
    const last = (snap.input_actions || [])[snap.input_actions.length - 1];
    set("sys-last-action", last ? `${last.action}${last.vk ? " VK " + last.vk : last.x !== undefined ? ` (${last.x},${last.y})` : ""}` : "—");
    set("sys-action-count", `${(snap.input_actions || []).length} thao tác gần nhất`);
    const inp = root.querySelector("#sys-input-log");
    if (inp) {
      const lines = (snap.input_actions || []).slice(-30).map((a) => {
        const details = Object.entries(a)
          .filter(([k]) => !["ts", "action"].includes(k))
          .map(([k, v]) => `${k}=${v}`)
          .join(" ");
        const t = new Date((a.ts || 0) * 1000).toLocaleTimeString("vi-VN");
        return `<div class="log-line INFO"><span class="ts">${t}</span><span class="msg">${esc(a.action)} ${esc(details)}</span></div>`;
      });
      inp.innerHTML = lines.join("") || `<span class="muted">Chưa có thao tác.</span>`;
      inp.scrollTop = inp.scrollHeight;
    }
    const features = snap.features || {};
    const tbody = root.querySelector("#sys-features");
    if (tbody) {
      tbody.innerHTML = Object.entries(features)
        .map(([name, f]) => {
          const st = (f.status && f.status.state) || "idle";
          const stateCls = st === "running" ? "blue" : st === "exhausted" ? "amber" : f.last_error ? "red" : "";
          const detail = Object.entries(f.status || {})
            .filter(([k]) => k !== "state")
            .map(([k, v]) => `${k}=${v}`)
            .join(" · ");
          return `<tr><td>${esc(name)}</td><td>${f.running ? '<span class="badge green">chạy</span>' : '<span class="badge">dừng</span>'}</td>
            <td><span class="badge ${stateCls}">${esc(st)}</span></td><td class="muted small">${esc(detail || f.last_error || "")}</td></tr>`;
        })
        .join("");
    }
    const net = snap.network || {};
    const pill = root.querySelector("#sys-net-pill");
    if (pill) {
      pill.textContent = `Capture: ${net.capture_running ? "đang chạy" : "dừng"}`;
      pill.className = "pill " + (net.capture_running ? "green" : "");
    }
    const netStats = root.querySelector("#sys-net-stats");
    if (netStats) {
      const dec = net.decoder || {};
      const ing = net.ingest || {};
      const byType = Object.entries(ing.by_type || {}).map(([k, v]) => `${k}×${v}`).join(", ");
      const eps = (net.capture_endpoints || []).map((e) => `${e.ip}:${e.port}`).join(", ");
      netStats.textContent =
        `Gói bắt: ${net.capture_packets || 0} (payload ${net.capture_payloads || 0}) · ` +
        `Decoder: frames ${dec.frames || 0}, batch ${dec.batches || 0}, nested ${dec.nested || 0} · ` +
        `Live: ${net.live_slots || 0} slot, ${ing.live_entity_updates || 0} update, UDP ${ing.live_udp || 0} · ` +
        `Ingest: GoC ${ing.goc_frames || 0}${byType ? " [" + byType + "]" : ""}, raw ${ing.raw_packets || 0}` +
        `${eps ? " · Server: " + eps : ""}${net.capture_bpf ? " · BPF: " + net.capture_bpf : ""}`;
    }
    renderNetLog(root, net);
    renderLogs(root, ctx);
  },

  destroy() {},
};

function renderNetLog(root, net) {
  const box = root.querySelector("#sys-net-log");
  if (!box) return;
  const recent = (net.recent_packets || []).slice(-20);
  const hash = JSON.stringify(recent) + "|" + netLines.length;
  if (hash === lastNetHash) return;
  lastNetHash = hash;
  const lines = recent.map((p) => {
    const t = new Date((p.timestamp || 0) * 1000).toLocaleTimeString("vi-VN");
    const ev = p.event ? ` event=${p.event}` : "";
    return `<div class="log-line INFO"><span class="ts">${t}</span><span class="msg">${esc(p.direction)} op=0x${Number(p.opcode || 0).toString(16).toUpperCase()} len=${p.length || 0}${esc(ev)} ${esc(p.data_hex || "").slice(0, 48)}</span></div>`;
  });
  for (const l of netLines.slice(-20)) {
    lines.push(`<div class="log-line ${l.ok ? "INFO" : "ERROR"}"><span class="ts">${esc(l.t)}</span><span class="msg">${esc(l.text)}</span></div>`);
  }
  box.innerHTML = lines.join("") || `<span class="muted">Chưa có packet / frame nào được nạp.</span>`;
  box.scrollTop = box.scrollHeight;
}

function appendNetLog(root, text, ok = true) {
  netLines.push({ t: new Date().toLocaleTimeString("vi-VN"), text, ok });
  if (netLines.length > 60) netLines.splice(0, netLines.length - 60);
}


function renderLogs(root, ctx) {
  const box = root.querySelector("#sys-logs");
  if (!box) return;
  const logs = ctx.store.state.logs;
  if (logs.length === lastLogCount) return;
  lastLogCount = logs.length;
  const filtered = logFilter === "ALL" ? logs : logs.filter((l) => l.level === logFilter);
  box.innerHTML = filtered
    .slice(-400)
    .map((l) => {
      const t = new Date((l.ts || 0) * 1000).toLocaleTimeString("vi-VN");
      return `<div class="log-line ${esc(l.level)}"><span class="ts">${t}</span><span class="src">[${esc(l.level)}]</span><span class="msg">${esc(l.msg)}</span></div>`;
    })
    .join("");
  box.scrollTop = box.scrollHeight;
}
