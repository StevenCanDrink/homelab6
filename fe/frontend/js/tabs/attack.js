import { esc, check, num, select, keyField, group, keyName, captureKey, applyBinds, toast } from "../ui.js";

let skillHash = "";
let buffHash = "";
let monsterHash = "";
let pendingMonsterFilter = null;

const DEFAULT_SKILL = {
  key: "C", keycode: 67, cooldown: 1, enabled: true,
  aoe_min_x: 0, aoe_max_x: 0, aoe_min_y: 0, aoe_max_y: 0, hits: 1, targets: 1,
};
const DEFAULT_BUFF = { key: " ", keycode: 49, cooldown: 180, enabled: true };

export default {
  id: "attack",
  title: "Tấn công",
  icon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M14.5 3.5 20.5 9.5M4 20l4.5-1 10-10-2.5-2.5-10 10L4 20z"/></svg>`,
  render(root, ctx) {
    root.innerHTML = `
    <div class="stack">
      <div class="grid cols-2">
        ${group("Tự động đánh", `
          <div class="grid cols-2" style="gap:8px">
            ${check("bot", "bot", "auto_attack", "Tự đánh", "Bật tự động đánh quái")}
            ${check("bot", "bot", "enable_normal_attack", "Đánh thường", "Bật để dùng đòn đánh thường khi không có skill sẵn sàng (mặc định tắt — chỉ xả skill)")}
            ${check("bot", "bot", "enable_jump", "Cho phép nhảy", "Bật nhảy/nhảy đôi/nhảy xuống khi di chuyển (mặc định tắt — chỉ đi trái/phải)")}
            ${check("bot", "bot", "auto_buff", "Tự buff", "Bật tự động sử dụng kỹ năng buff")}
            ${check("bot", "bot", "auto_loot", "Nhặt đồ", "Tự động nhặt đồ liên tục")}
            ${check("bot", "bot", "lazy_mode", "Chế độ lười", "Nhân vật đứng yên một chỗ, không chạy tới quái")}
            ${check("bot", "bot", "face_target", "Đánh đúng hướng", "Luôn quay mặt về phía mục tiêu khi đánh")}
            ${check("bot", "bot", "backing_away", "Giữ khoảng cách", "Lùi lại sau khi tấn công")}
            ${check("bot", "bot", "double_jump", "Nhảy đôi", "Bật nhảy 2 lần (cần bật 'Cho phép nhảy')")}
            ${check("bot", "bot", "allow_attack_while_jumping", "Đánh khi nhảy", "Cho phép đánh khi đang nhảy (cần bật 'Cho phép nhảy')")}
            ${check("bot", "bot", "ignore_fly_monster", "Bỏ qua quái bay", "Không đánh quái bay")}
            ${check("bot", "bot", "priority_boss", "Ưu tiên đánh Boss", "Ưu tiên quái có HP cao bất thường (Boss)")}
            ${check("bot", "bot", "sequential_skill", "Dùng skill tuần tự", "Dùng lần lượt các skill theo thứ tự")}
            ${check("bot", "bot", "enable_tile_pathfinding", "Tìm đường theo bục (Test)", "Tile-based pathfinding (chưa ổn định)")}
            ${check("bot", "bot", "reduce_monster_update", "Giảm tải cập nhật quái (Beta)", "Giảm tải khi map đông người")}
            ${check("bot", "bot", "overcome_obstacles", "Vượt chướng ngại vật (Test)", "Thử nghiệm vượt địa hình")}
            ${check("bot", "bot", "enable_fast_key", "Bấm phím nhanh", "Cho phép bấm nhiều phím cùng lúc, nhả phím trễ giống người")}
            ${check("bot", "bot", "return_to_original_location", "Trở về địa điểm cũ", "Trong LazyMode: quay về vị trí mốc khi đi quá xa")}
            ${check("bot", "bot", "return_to_previous_map", "Khóa map hiện tại (trở về map cũ)", "Khi bấm Start sẽ lấy map hiện tại làm lockmap; nếu bị dịch chuyển sang map khác bot tự đi về cổng để quay lại (kèm nhảy lên quái khi quái ở phía trên)")}
            ${check("bot", "bot", "auto_focus", "Auto Focus game", "Tự động focus lại cửa sổ game khi bị mất focus trong lúc bot chạy (không cướp focus khi đang bấm trong app GoC Lite)")}
            ${check("bot", "bot", "fix_location_after_login", "Fix tọa độ sau khi login", "Xoay hướng zig-zag cân bằng vị trí sau khi đăng nhập")}
          </div>`)}

        ${group("Chọn mục tiêu & tầm đánh", `
          <div class="form-grid">
            ${select("bot", "bot", "target_mode", "Chế độ chọn mục tiêu", [
              [3, "Thông minh (Smart) — ưu tiên bên nhiều quái"],
            ], { hint: "Chỉ còn chế độ Thông minh: trong vùng ±X quanh nhân vật, bên nào nhiều quái hơn sẽ quay mặt và ưu tiên đánh bên đó" })}
            ${num("bot", "bot", "smart_x_threshold", "Vùng X thông minh (px)", { min: 0, hint: "Bán kính ngang ±X để đếm quái mỗi bên (mặc định 100)" })}
            ${num("bot", "bot", "min_range", "Khoảng cách tối thiểu", { hint: "Min range tới mục tiêu" })}
            ${num("bot", "bot", "attack_range", "Tầm đánh tối đa", { hint: "Atk Range" })}
            <div class="hint" style="grid-column:1/-1">Lọc tên quái là tuyệt đối: chỉ đánh đúng loại quái đã chọn trong vùng hoạt động; nếu không có trong vùng thì đứng yên (không đánh loại khác).</div>
            ${num("bot", "bot", "facing_tolerance", "Hạn chế quay người", { hint: "Facing tolerance (độ lệch ngang)" })}
            ${num("bot", "bot", "highest_hit_y", "Highest Hit Y", { hint: "Vị trí cao nhất có thể đánh" })}
            ${num("bot", "bot", "lowest_hit_y", "Lowest Hit Y", { hint: "Vị trí thấp nhất có thể đánh" })}
            ${num("bot", "bot", "higher_threshold", "Higher Threshold", { hint: "Đánh quái cao hơn mà không cần nhảy" })}
            ${num("bot", "bot", "lower_threshold", "Lower Threshold", { hint: "Đánh quái thấp hơn mà không cần nhảy xuống" })}
            ${num("bot", "bot", "fury_skill_points", "Điểm Nộ để dùng Fury", { min: 1, max: 10 })}
            ${check("bot", "bot", "auto_fury", "Tự dùng Nộ (Fury)", "Dùng kỹ năng nộ khi đủ điểm")}
            <div class="field">
              <label for="monster-filter-select">Chọn loại quái (theo tên)</label>
              <select class="input" id="monster-filter-select" title="Lọc chỉ đánh một loại quái theo tên hiển thị trong game">
                <option value="0">Tất cả loại quái</option>
              </select>
              <div class="hint">0 = tất cả; danh sách lấy từ quái đang có trên map (live)</div>
            </div>
          </div>
          <div class="section-title">Trở về vị trí gốc</div>
          <div class="form-grid">
            ${num("bot", "bot", "return_delay", "Trễ trước khi về (giây)", { min: 0 })}
            ${num("bot", "bot", "return_tolerance_x", "Sai số X", { min: 0 })}
            ${num("bot", "bot", "return_tolerance_y", "Sai số Y", { min: 0 })}
          </div>`)}

        ${group("Vùng làm việc (Working area)", `
          <div class="form-grid">
            ${num("bot", "bot", "working_min_x", "Min X", { min: 0 })}
            ${num("bot", "bot", "working_max_x", "Max X", { min: 0 })}
            ${num("bot", "bot", "working_min_y", "Min Y", { min: 0 })}
            ${num("bot", "bot", "working_max_y", "Max Y", { min: 0 })}
          </div>`, "Giới hạn không gian bot được phép đánh quái")}

        ${group("Auto Avatar", `
          <div class="grid cols-2" style="gap:8px">
            ${check("bot", "bot", "enable_auto_avatar", "Bật Auto Avatar", "Tự reset avatar (Change Character) trong khung giờ")}
          </div>
          <div class="form-grid" style="margin-top:10px">
            ${num("bot", "bot", "avatar_reset_start_hour", "Giờ bắt đầu", { min: 0, max: 24 })}
            ${num("bot", "bot", "avatar_reset_end_hour", "Giờ kết thúc", { min: 0, max: 24 })}
            ${num("bot", "bot", "avatar_reset_threshold_minutes", "Ngưỡng (phút)", { min: 1, max: 30 })}
            ${num("bot", "bot", "selected_avatar", "Avatar đang chọn", { min: 0 })}
          </div>`, "Khi avatarDuration < ngưỡng trong khung giờ, bot chạy Đổi Nhân Vật để reset avatar")}
      </div>

      <div class="grid cols-2">
        <div class="card">
          <div class="card-title"><h3>Skills</h3><button class="btn sm" data-add-skill>+ Thêm Skill</button></div>
          <div class="card-sub">Key, thời gian hồi, vùng ảnh hưởng (AOE) và số hit/target. Phím phải trùng với phím trong game.</div>
          <div class="table-wrap" style="overflow-x:auto"><table class="tbl"><thead>
            <tr><th>#</th><th>Bật</th><th>Phím</th><th>KeyCode</th><th>CD(s)</th><th>AOE X/Y</th><th>Hits</th><th>Targets</th><th></th></tr>
          </thead><tbody id="skills-body"></tbody></table></div>
          <div style="margin-top:12px;padding:10px;border:1px solid var(--border-soft);border-radius:10px;background:rgba(255,255,255,0.015)">
            <div class="row" style="margin-bottom:8px;align-items:center;gap:10px;flex-wrap:wrap">
              <strong>Skill giữ khoảng cách</strong>
              ${check("bot", "bot", "keep_distance_enabled", "Bật skill giữ khoảng cách", "Tick để bật / bỏ tick để tắt")}
            </div>
            <div class="form-grid">
              ${keyField("bot", "bot", "keep_distance_keycode", "Phím skill giữ khoảng cách", "Bấm để gán phím skill giữ khoảng cách")}
              ${num("bot", "bot", "keep_distance_cooldown", "CD skill giữ khoảng cách (s)", { step: 0.5, min: 0, hint: "Thời gian hồi trước khi dùng lại skill giữ khoảng cách" })}
              ${num("bot", "bot", "keep_distance_hold", "Thời gian đứng yên xả skill (s)", { step: 0.5, min: 0, hint: "Mặc định 6 giây — không di chuyển/lùi/nhảy" })}
              ${select("bot", "bot", "keep_distance_facing", "Hướng xài skill (lúc xả skill 6s)", [
                ["toward", "Hướng vào quái vật"],
                ["away", "Hướng ngược lại quái vật"],
              ], { hint: "Hướng quay mặt của các skill tấn công trong thời gian đứng yên sau khi dùng skill giữ khoảng cách" })}
            </div>
            <div class="hint">Tất cả lệnh skill đi qua một hàng đợi FIFO duy nhất: skill tấn công lặp theo chuỗi <b>z → x → c → v → b → z…</b>; skill giữ khoảng cách (N) được chèn vào cùng hàng đợi: đứng gần quái (&lt; Min range) → <b>N hướng vào quái</b> để lùi ra xa; đứng sát mép tường trái → <b>quay trái + N</b>, mép phải → <b>quay phải + N</b>. Skill giữ khoảng cách dùng phím/cooldown riêng, độc lập hoàn toàn với skill tấn công; ưu tiên dùng khi ra ngoài vùng hoạt động, đứng góc map X ±30px sát mép trái/phải hoặc kẹt/góc chết &gt;1s — quay mặt hướng ra ngoài vùng hoạt động rồi dùng N để thoát kẹt map (tránh disconnect). Sau khi dùng vẫn đứng yên xả skill theo hàng đợi trong thời gian trên (mặc định 6s).</div>
          </div>
        </div>
        <div class="card">
          <div class="card-title"><h3>Buff Skills</h3><button class="btn sm" data-add-buff>+ Thêm Buff</button></div>
          <div class="card-sub">Tự buff theo thời gian hồi (cooldown) khi bật "Tự buff". Bấm Start (F10) sẽ cast lại toàn bộ buff ngay; các buff được bấm lần lượt cách nhau ~0.45s để game không nuốt phím.</div>
          <div class="table-wrap"><table class="tbl"><thead>
            <tr><th>#</th><th>Bật</th><th>Phím</th><th>KeyCode</th><th>CD(s)</th><th></th></tr>
          </thead><tbody id="buffs-body"></tbody></table></div>
        </div>
      </div>
    </div>`;

    root.querySelector("[data-add-skill]").addEventListener("click", async () => {
      const snap = ctx.store.state.snapshot;
      const skills = [...((snap.config.bot && snap.config.bot.skills) || []), { ...DEFAULT_SKILL }];
      await ctx.apply("bot", { skills });
    });
    root.querySelector("[data-add-buff]").addEventListener("click", async () => {
      const snap = ctx.store.state.snapshot;
      const buffs = [...((snap.config.bot && snap.config.bot.buffs) || []), { ...DEFAULT_BUFF }];
      await ctx.apply("bot", { buffs });
    });
    root.addEventListener("click", async (e) => {
      const t = e.target.closest("[data-del-skill],[data-del-buff],[data-capture-skill],[data-capture-buff]");
      if (!t) return;
      const snap = ctx.store.state.snapshot;
      if (t.dataset.delSkill !== undefined) {
        const skills = [...snap.config.bot.skills];
        skills.splice(Number(t.dataset.delSkill), 1);
        await ctx.apply("bot", { skills });
      } else if (t.dataset.delBuff !== undefined) {
        const buffs = [...snap.config.bot.buffs];
        buffs.splice(Number(t.dataset.delBuff), 1);
        await ctx.apply("bot", { buffs });
      } else if (t.dataset.captureSkill !== undefined) {
        const vk = await captureKey();
        if (vk === null) return;
        const skills = [...snap.config.bot.skills];
        const i = Number(t.dataset.captureSkill);
        skills[i] = { ...skills[i], keycode: vk, key: vk ? keyName(vk) : "" };
        await ctx.apply("bot", { skills });
      } else if (t.dataset.captureBuff !== undefined) {
        const vk = await captureKey();
        if (vk === null) return;
        const buffs = [...snap.config.bot.buffs];
        const i = Number(t.dataset.captureBuff);
        buffs[i] = { ...buffs[i], keycode: vk, key: vk ? keyName(vk) : "" };
        await ctx.apply("bot", { buffs });
      }
    });
    root.addEventListener("change", async (e) => {
      const el = e.target.closest("[data-skill-field],[data-buff-field]");
      if (!el) return;
      const snap = ctx.store.state.snapshot;
      const numType = el.dataset.type === "bool" ? "bool" : "num";
      let val;
      if (el.type === "checkbox") val = el.checked;
      else if (el.dataset.integer === "1") val = parseInt(el.value || "0", 10) || 0;
      else val = parseFloat(el.value) || 0;
      if (el.dataset.skillField) {
        const skills = [...snap.config.bot.skills];
        const i = Number(el.dataset.index);
        skills[i] = { ...skills[i], [el.dataset.skillField]: val };
        await ctx.apply("bot", { skills });
      } else if (el.dataset.buffField) {
        const buffs = [...snap.config.bot.buffs];
        const i = Number(el.dataset.index);
        buffs[i] = { ...buffs[i], [el.dataset.buffField]: val };
        await ctx.apply("bot", { buffs });
      }
    });
    const mfSelect = root.querySelector("#monster-filter-select");
    if (mfSelect) {
      mfSelect.addEventListener("change", async () => {
        const val = parseInt(mfSelect.value || "0", 10) || 0;
        pendingMonsterFilter = val;
        monsterHash = "";
        try {
          await ctx.apply("bot", { bot: { monster_filter: val } });
        } catch (e) {
          pendingMonsterFilter = null;
          monsterHash = "";
          toast(e.message, "err");
        }
      });
    }
    skillHash = "";
    buffHash = "";
    monsterHash = "";
    this.update(root, ctx.store.state.snapshot, ctx);
  },

  update(root, snap, ctx) {
    if (!snap) return;
    applyBinds(root, snap);
    const mfSelect = root.querySelector("#monster-filter-select");
    if (mfSelect) {
      const botCfg = (snap.config && snap.config.bot && snap.config.bot.bot) || {};
      const snapVal = Number(botCfg.monster_filter) || 0;
      let current = snapVal;
      if (pendingMonsterFilter !== null) {
        // Keep the user's selection while the POST /config/bot round-trip is
        // in flight; SSE snapshots may still carry the old value for a moment.
        if (mfSelect.value === String(pendingMonsterFilter)) {
          current = pendingMonsterFilter;
          if (snapVal === pendingMonsterFilter) pendingMonsterFilter = null;
        } else {
          pendingMonsterFilter = null;
        }
      }
      const counts = new Map();
      for (const m of (snap.state && snap.state.monsters) || []) {
        const id = Number(m.monster_type) || 0;
        if (!id) continue;
        const name = (m.name || `#${id}`).replace(/\s*\[\d+\]$/, "").trim();
        const prev = counts.get(id) || { name, n: 0 };
        prev.n += 1;
        if (!prev.name || prev.name.startsWith("#")) prev.name = name;
        counts.set(id, prev);
      }
      const entries = [...counts.entries()].sort((a, b) => String(a[1].name).localeCompare(String(b[1].name), "vi"));
      const sig = JSON.stringify([current, entries.map(([id, v]) => [id, v.name, v.n])]);
      if (sig !== monsterHash && !mfSelect.matches(":focus")) {
        monsterHash = sig;
        const opts = [`<option value="0">Tất cả loại quái</option>`];
        for (const [id, v] of entries) {
          opts.push(`<option value="${id}">${esc(v.name)} (${v.n})</option>`);
        }
        if (current && !counts.has(current)) {
          opts.push(`<option value="${current}">Quái #${current}</option>`);
        }
        mfSelect.innerHTML = opts.join("");
        mfSelect.value = String(current);
      }
    }
    const skills = (snap.config.bot && snap.config.bot.skills) || [];
    const sHash = JSON.stringify(skills);
    const sBody = root.querySelector("#skills-body");
    if (sBody && sHash !== skillHash && !sBody.contains(document.activeElement)) {
      skillHash = sHash;
      sBody.innerHTML = skills
        .map(
          (sk, i) => `<tr>
          <td class="muted">${i}</td>
          <td><input type="checkbox" data-skill-field="enabled" data-index="${i}" data-type="bool" ${sk.enabled ? "checked" : ""}></td>
          <td><button class="btn sm key-btn" data-capture-skill="${i}" title="Bấm để đổi phím">${esc(sk.key || "—")}</button></td>
          <td><input class="input mono" style="width:86px" type="number" data-skill-field="keycode" data-index="${i}" value="${Number(sk.keycode) || 0}"></td>
          <td><input class="input mono" style="width:78px" type="number" step="0.1" data-skill-field="cooldown" data-index="${i}" value="${Number(sk.cooldown) || 0}"></td>
          <td><div class="row" style="gap:4px">
            <input class="input mono" style="width:58px" type="number" data-skill-field="aoe_min_x" data-index="${i}" value="${Number(sk.aoe_min_x) || 0}" title="min X">
            <input class="input mono" style="width:58px" type="number" data-skill-field="aoe_max_x" data-index="${i}" value="${Number(sk.aoe_max_x) || 0}" title="max X">
            <input class="input mono" style="width:58px" type="number" data-skill-field="aoe_min_y" data-index="${i}" value="${Number(sk.aoe_min_y) || 0}" title="min Y">
            <input class="input mono" style="width:58px" type="number" data-skill-field="aoe_max_y" data-index="${i}" value="${Number(sk.aoe_max_y) || 0}" title="max Y">
          </div></td>
          <td><input class="input mono" style="width:58px" type="number" data-skill-field="hits" data-index="${i}" data-integer="1" value="${Number(sk.hits) || 1}"></td>
          <td><input class="input mono" style="width:58px" type="number" data-skill-field="targets" data-index="${i}" data-integer="1" value="${Number(sk.targets) || 1}"></td>
          <td><button class="btn sm danger" data-del-skill="${i}">Xoá</button></td>
        </tr>`
        )
        .join("") || `<tr><td colspan="9" class="muted">Chưa cấu hình skill nào.</td></tr>`;
    }
    const buffs = (snap.config.bot && snap.config.bot.buffs) || [];
    const bHash = JSON.stringify(buffs);
    const bBody = root.querySelector("#buffs-body");
    if (bBody && bHash !== buffHash && !bBody.contains(document.activeElement)) {
      buffHash = bHash;
      bBody.innerHTML = buffs
        .map(
          (bf, i) => `<tr>
          <td class="muted">${i}</td>
          <td><input type="checkbox" data-buff-field="enabled" data-index="${i}" data-type="bool" ${bf.enabled ? "checked" : ""}></td>
          <td><button class="btn sm key-btn" data-capture-buff="${i}">${esc(bf.key || "—")}</button></td>
          <td><input class="input mono" style="width:86px" type="number" data-buff-field="keycode" data-index="${i}" value="${Number(bf.keycode) || 0}"></td>
          <td><input class="input mono" style="width:90px" type="number" step="1" data-buff-field="cooldown" data-index="${i}" value="${Number(bf.cooldown) || 0}"></td>
          <td><button class="btn sm danger" data-del-buff="${i}">Xoá</button></td>
        </tr>`
        )
        .join("") || `<tr><td colspan="6" class="muted">Chưa cấu hình buff nào.</td></tr>`;
    }
  },
};
