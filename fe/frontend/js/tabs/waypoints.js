import { esc, toast, confirmDialog, openModal } from "../ui.js";

let currentMap = "";
let lists = {};
let activeList = "default";
let patrolActiveName = "";

export default {
  id: "waypoints",
  title: "Tọa độ",
  icon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 21s7-5.1 7-11a7 7 0 1 0-14 0c0 5.9 7 11 7 11z"/><circle cx="12" cy="10" r="2.5"/></svg>`,
  render(root, ctx) {
    const snap = ctx.store.state.snapshot || {};
    currentMap = (snap.state && snap.state.map_key) || "t32_s2";
    activeList = (snap.patrol && snap.patrol.list_name) || "default";
    root.innerHTML = `
    <div class="stack">
      <div class="card">
        <div class="row">
          <span class="muted">Bản đồ:</span>
          <input id="wp-map" class="input mono" style="width:180px" value="${esc(currentMap)}" />
          <button class="btn sm" id="wp-load">Tải danh sách</button>
          <button class="btn sm" id="wp-use-current">Dùng map hiện tại</button>
          <span class="spacer"></span>
          <button class="btn sm success" id="wp-activate">Kích hoạt danh sách đang chọn</button>
          <span class="badge blue" id="wp-active-badge">Đang chạy: —</span>
        </div>
      </div>

      <div class="grid cols-2">
        <div class="card">
          <div class="card-title"><h3>Danh sách tọa độ</h3>
            <span class="btn-row">
              <button class="btn sm" id="wp-new">+ Tạo mới</button>
              <button class="btn sm" id="wp-rename">Đổi tên</button>
              <button class="btn sm danger" id="wp-delete-list">Xoá danh sách</button>
            </span>
          </div>
          <select class="input" id="wp-list-select"></select>
          <div class="form-grid" style="margin-top:12px">
            <label class="check-row" style="grid-column:span 2"><input type="checkbox" id="wp-enable" /><span><div class="check-title">Bật tìm quái / tuần tra theo waypoints (Patrol)</div><div class="check-hint">Khi bật, bot tự đi theo danh sách tọa độ và đánh quái dọc đường (cần cửa sổ game đang focus)</div></span></label>
            <label class="check-row" style="grid-column:span 2"><input type="checkbox" id="wp-loop" /><span><div class="check-title">Đánh vòng tròn (Loop cycle)</div><div class="check-hint">Bật: đi vòng tròn (cuối → đầu). Tắt: đi ngược lại khi tới điểm cuối (ping-pong)</div></span></label>
            <label class="check-row" style="grid-column:span 2"><input type="checkbox" id="wp-sweep" /><span><div class="check-title">Lùa quái (Sweep mode)</div><div class="check-hint">Bật: di chuyển liên tục giữa các tọa độ, đánh quái trên đường đi. Tắt: dừng tại tọa độ, dọn sạch tới Mục tiêu % (KillAll)</div></span></label>
            <div class="field"><label>Mục tiêu dọn quái (%)</label><input class="input" type="number" id="wp-goal" min="50" max="100" /></div>
            <label class="check-row"><input type="checkbox" id="wp-use-atk-range" /><span><div class="check-title">Dùng Attack Range làm vùng tìm quái</div><div class="check-hint">Tắt: dùng Min/Max X-Y bên dưới (offset quanh tọa độ)</div></span></label>
            <label class="check-row"><input type="checkbox" id="wp-atk-on-move" /><span><div class="check-title">Đánh quái trên đường đi</div><div class="check-hint">Cho phép đánh quái khi di chuyển giữa các tọa độ</div></span></label>
            <div class="field"><label>Working Min X (offset)</label><input class="input" type="number" id="wp-minx" /></div>
            <div class="field"><label>Working Max X (offset)</label><input class="input" type="number" id="wp-maxx" /></div>
            <div class="field"><label>Working Min Y (offset)</label><input class="input" type="number" id="wp-miny" /></div>
            <div class="field"><label>Working Max Y (offset)</label><input class="input" type="number" id="wp-maxy" /></div>
          </div>
          <div class="hint muted small" style="margin-top:8px">Âm = bên trái / phía trên, dương = bên phải / phía dưới của tọa độ.</div>
        </div>

        <div class="card">
          <div class="card-title"><h3>Waypoints</h3>
            <span class="btn-row">
              <button class="btn sm primary" id="wp-add-current">+ Thêm vị trí hiện tại</button>
              <button class="btn sm" id="wp-add-empty">+ Dòng trống</button>
            </span>
          </div>
          <div class="card-sub">Tọa độ X/Y và thời gian dừng tại điểm (ms). 0 = đi tiếp ngay; &gt;0 = ở lại đánh quái.</div>
          <div class="table-wrap" style="max-height:380px;overflow-y:auto">
            <table class="tbl"><thead><tr><th>#</th><th>X</th><th>Y</th><th>Dừng (ms)</th><th></th></tr></thead>
            <tbody id="wp-body"></tbody></table>
          </div>
          <div class="btn-row" style="margin-top:10px">
            <button class="btn sm success" id="wp-save">Lưu waypoints</button>
            <span class="muted small" id="wp-status"></span>
          </div>
        </div>
      </div>
    </div>`;

    const q = (id) => root.querySelector("#" + id);
    const mapKey = () => q("wp-map").value.trim() || currentMap;
    const load = async (key) => {
      try {
        const res = await ctx.api.get(`/api/patrol/${encodeURIComponent(key)}`);
        lists = res.lists || {};
        if (!lists[activeList]) activeList = Object.keys(lists)[0] || "default";
        renderListUI(root, ctx);
      } catch (e) {
        toast(e.message, "err");
      }
    };
    const saveListSettings = async () => {
      const lst = lists[activeList] || {};
      const payload = {
        name: activeList,
        patrol_use_waypoints: q("wp-enable").checked,
        patrol_loop_cycle: q("wp-loop").checked,
        patrol_sweep_mode: q("wp-sweep").checked,
        patrol_killall_goal_pct: parseInt(q("wp-goal").value || "75", 10) || 75,
        use_attack_range: q("wp-use-atk-range").checked,
        attack_on_move: q("wp-atk-on-move").checked,
        working_min_x: parseFloat(q("wp-minx").value) || 0,
        working_max_x: parseFloat(q("wp-maxx").value) || 0,
        working_min_y: parseFloat(q("wp-miny").value) || 0,
        working_max_y: parseFloat(q("wp-maxy").value) || 0,
      };
      // patrol use/loop/sweep/goal live in bot config [Patrol]
      await ctx.apply("bot", { patrol: {
        patrol_use_waypoints: payload.patrol_use_waypoints,
        patrol_loop_cycle: payload.patrol_loop_cycle,
        patrol_sweep_mode: payload.patrol_sweep_mode,
        patrol_killall_goal_pct: payload.patrol_killall_goal_pct,
      }});
      const patch = { ...payload };
      delete patch.name;
      delete patch.patrol_use_waypoints;
      delete patch.patrol_loop_cycle;
      delete patch.patrol_sweep_mode;
      delete patch.patrol_killall_goal_pct;
      const res = await ctx.api.post(`/api/patrol/${encodeURIComponent(mapKey())}/list`, payload);
      lists = res.lists || lists;
      toast("Đã lưu tùy chọn danh sách");
      renderListUI(root, ctx);
    };

    q("wp-load").addEventListener("click", () => load(mapKey()));
    q("wp-use-current").addEventListener("click", () => {
      const st = ctx.store.state.snapshot && ctx.store.state.snapshot.state;
      if (st && st.map_key) {
        q("wp-map").value = st.map_key;
        load(st.map_key);
      } else toast("Đang ngoài map", "err");
    });
    q("wp-list-select").addEventListener("change", (e) => {
      activeList = e.target.value;
      renderListUI(root, ctx);
    });
    q("wp-new").addEventListener("click", async () => {
      const name = await promptName(ctx, "Tạo danh sách mới", "Nhập tên danh sách tọa độ mới (để trống sẽ dùng 'default'):", "");
      if (name === null) return;
      activeList = name.trim() || "default";
      const res = await ctx.api.post(`/api/patrol/${encodeURIComponent(mapKey())}/list`, { name: activeList });
      lists = res.lists || lists;
      renderListUI(root, ctx);
    });
    q("wp-rename").addEventListener("click", async () => {
      const name = await promptName(ctx, "Đổi tên danh sách", "Nhập tên mới cho danh sách đang chọn:", activeList);
      if (name === null || !name.trim() || name.trim() === activeList) return;
      const res = await ctx.api.post(`/api/patrol/${encodeURIComponent(mapKey())}/rename-list`, { old: activeList, new: name.trim() });
      lists = res.lists || lists;
      activeList = name.trim();
      toast("Đã đổi tên danh sách thành '" + activeList + "'");
      renderListUI(root, ctx);
    });
    q("wp-delete-list").addEventListener("click", async () => {
      if (Object.keys(lists).length <= 1) {
        toast("Không thể xoá danh sách cuối cùng", "err");
        return;
      }
      const ok = await confirmDialog("Xoá danh sách", `Xoá danh sách "${activeList}" cùng toàn bộ waypoints?`, "Xoá");
      if (!ok) return;
      const res = await ctx.api.post(`/api/patrol/${encodeURIComponent(mapKey())}/delete-list`, { list: activeList });
      lists = res.lists || {};
      activeList = Object.keys(lists)[0] || "default";
      renderListUI(root, ctx);
    });
    q("wp-activate").addEventListener("click", async () => {
      await ctx.api.post(`/api/patrol/${encodeURIComponent(mapKey())}/activate`, { list: activeList });
      toast(`Đã kích hoạt danh sách "${activeList}"`);
    });
    q("wp-add-current").addEventListener("click", async () => {
      try {
        const res = await ctx.api.post(`/api/patrol/${encodeURIComponent(mapKey())}/add-current`, { list: activeList, dwell: 0 });
        lists = res.lists || lists;
        toast("Đã thêm vị trí hiện tại");
        renderListUI(root, ctx);
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("wp-add-empty").addEventListener("click", () => {
      const wps = [...((lists[activeList] && lists[activeList].waypoints) || [])];
      wps.push({ x: 0, y: 0, dwell: 0 });
      lists[activeList] = { ...(lists[activeList] || {}), waypoints: wps };
      renderListUI(root, ctx);
    });
    q("wp-save").addEventListener("click", async () => {
      const wps = collectWaypoints(root, lists[activeList]);
      const res = await ctx.api.post(`/api/patrol/${encodeURIComponent(mapKey())}/waypoints`, { list: activeList, waypoints: wps });
      lists = res.lists || lists;
      toast("Đã lưu waypoints");
      renderListUI(root, ctx);
    });

    root.querySelector("#wp-list-select").addEventListener("change", () => {});
    root.addEventListener("change", async (e) => {
      const el = e.target;
      if (el.closest("#wp-body")) {
        // no auto-save per row; user presses Lưu waypoints
        return;
      }
      if (["wp-enable", "wp-loop", "wp-sweep", "wp-goal", "wp-use-atk-range", "wp-atk-on-move", "wp-minx", "wp-maxx", "wp-miny", "wp-maxy"].includes(el.id)) {
        try {
          await saveListSettings();
        } catch (err) {
          toast(err.message, "err");
        }
      }
    });
    load(currentMap);
  },

  update(root, snap) {
    if (!snap) return;
    const patrolCfg = (snap.config && snap.config.bot && snap.config.bot.patrol) || {};
    const en = root.querySelector("#wp-enable");
    if (en && document.activeElement !== en) en.checked = Boolean(patrolCfg.patrol_use_waypoints);
    const badge = root.querySelector("#wp-active-badge");
    if (badge) {
      const pat = snap.patrol || {};
      badge.textContent = `Đang chạy: ${pat.active ? `waypoint #${(pat.waypoint_index ?? 0) + 1}` : "tắt"} · ${pat.list_name || "—"}`;
    }
  },
};

function stripName(lst) {
  const out = {};
  for (const [k, v] of Object.entries(lst || {})) if (k !== "name") out[k] = v;
  return out;
}

function promptName(ctx, title, label, def) {
  return new Promise((resolve) => {
    openModal({
      title,
      body: `<div class="field"><label>${esc(label)}</label><input class="input" id="prompt-input" value="${esc(def || "")}" /></div>`,
      footer: `<button class="btn" data-cancel>Huỷ</button><button class="btn primary" data-ok>OK</button>`,
      onOpen(modal, close) {
        const input = modal.querySelector("#prompt-input");
        input.focus();
        input.select();
        const done = (v) => {
          close();
          resolve(v);
        };
        modal.querySelector("[data-ok]").addEventListener("click", () => done(input.value));
        modal.querySelector("[data-cancel]").addEventListener("click", () => done(null));
        input.addEventListener("keydown", (e) => {
          if (e.key === "Enter") done(input.value);
        });
      },
    });
  });
}

function collectWaypoints(root, lst) {
  const rows = root.querySelectorAll("#wp-body tr[data-idx]");
  const out = [];
  rows.forEach((tr) => {
    out.push({
      x: parseFloat(tr.querySelector('[data-wf="x"]').value) || 0,
      y: parseFloat(tr.querySelector('[data-wf="y"]').value) || 0,
      dwell: parseInt(tr.querySelector('[data-wf="dwell"]').value || "0", 10) || 0,
    });
  });
  return out;
}

function renderListUI(root, ctx) {
  const q = (id) => root.querySelector("#" + id);
  const snap = ctx.store.state.snapshot || {};
  const patrolCfg = (snap.config.bot && snap.config.bot.patrol) || {};
  const sel = q("wp-list-select");
  const names = Object.keys(lists);
  if (!names.includes(activeList)) activeList = names[0] || "default";
  sel.innerHTML = names.map((n) => `<option value="${esc(n)}" ${n === activeList ? "selected" : ""}>${esc(n)}</option>`).join("");
  if (!lists[activeList]) {
    lists[activeList] = { name: activeList, working_min_x: -300, working_max_x: 300, working_min_y: -100, working_max_y: 100, use_attack_range: false, attack_on_move: false, waypoints: [] };
  }
  const lst = lists[activeList];
  q("wp-enable").checked = Boolean(patrolCfg.patrol_use_waypoints);
  q("wp-loop").checked = patrolCfg.patrol_loop_cycle !== undefined ? Boolean(patrolCfg.patrol_loop_cycle) : true;
  q("wp-sweep").checked = patrolCfg.patrol_sweep_mode !== undefined ? Boolean(patrolCfg.patrol_sweep_mode) : true;
  q("wp-goal").value = patrolCfg.patrol_killall_goal_pct ?? 75;
  q("wp-use-atk-range").checked = Boolean(lst.use_attack_range);
  q("wp-atk-on-move").checked = Boolean(lst.attack_on_move);
  q("wp-minx").value = lst.working_min_x ?? -300;
  q("wp-maxx").value = lst.working_max_x ?? 300;
  q("wp-miny").value = lst.working_min_y ?? -100;
  q("wp-maxy").value = lst.working_max_y ?? 100;
  const tbody = q("wp-body");
  const wps = lst.waypoints || [];
  tbody.innerHTML = wps.length
    ? wps
        .map(
          (wp, i) => `<tr data-idx="${i}">
      <td class="muted">${i + 1}</td>
      <td><input class="input mono" style="width:100px" type="number" step="0.1" data-wf="x" value="${Number(wp.x) || 0}"></td>
      <td><input class="input mono" style="width:100px" type="number" step="0.1" data-wf="y" value="${Number(wp.y) || 0}"></td>
      <td><input class="input mono" style="width:100px" type="number" step="50" data-wf="dwell" value="${Number(wp.dwell) || 0}"></td>
      <td><button class="btn sm danger" data-del-wp="${i}">Xoá</button></td>
    </tr>`
        )
        .join("")
    : `<tr><td colspan="5" class="muted">Chưa có tọa độ. Bấm "+ Thêm vị trí hiện tại" khi đang trong game.</td></tr>`;
  tbody.querySelectorAll("[data-del-wp]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      const idx = Number(btn.dataset.delWp);
      const res = await ctx.api.post(`/api/patrol/${encodeURIComponent(q("wp-map").value.trim() || currentMap)}/delete-waypoint`, { list: activeList, index: idx });
      lists = res.lists || lists;
      renderListUI(root, ctx);
    })
  );
}
