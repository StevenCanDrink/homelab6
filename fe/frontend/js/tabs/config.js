import { esc, keyField, text, select, check, group, applyBinds, toast, confirmDialog, openModal } from "../ui.js";

const GUIDE = {
  Warrior: { label: "Võ Sĩ", weapons: [["Đao (Blade)", "Near_Wide"], ["Kiếm (Sword) - lv thấp", "Near_Narrow"], ["Kiếm (Sword) - lv cao", "Far_Narrow"], ["Pháo (Cannon) - lv thấp", "Near_Narrow"], ["Pháo (Cannon) - lv cao", "Near_Wide"], ["Rìu (Axe)", "Near_Narrow"], ["Vuốt (Claw)", "Near_Narrow"]] },
  Mage: { label: "Đạo Sĩ", weapons: [["Trượng (Staff)", "Far_Wide"], ["Quạt", "Far_Wide"]] },
  Archer: { label: "Xạ Thủ", weapons: [["Cung (Bow)", "Far_Narrow"], ["Pháo (Cannon) - lv cao", "Near_Wide"], ["Pháo (Cannon) - lv thấp", "Near_Narrow"], ["Tiêu (Shuriken)", "Far_Narrow"]] },
  Assassin: { label: "Sát Thủ", weapons: [["Vuốt (Claw)", "Near_Narrow"], ["Tiêu (Shuriken)", "Far_Narrow"], ["Luân (Chakram)", "Near_Wide"]] },
  Knight: { label: "Chiến Binh", weapons: [["Kiếm (Sword)", "Near_Narrow"], ["Đao (Blade)", "Near_Wide"]] },
};

const SAMPLE_MAP = {
  minRange: "min_range", maxRange: "attack_range", highestHitY: "highest_hit_y",
  lowestHitY: "lowest_hit_y", lowerThreshold: "lower_threshold", higherThreshold: "higher_threshold",
};

function promptName(title, label, def = "") {
  return new Promise((resolve) => {
    openModal({
      title,
      body: `<div class="field"><label>${esc(label)}</label><input class="input" id="c-name" value="${esc(def)}" /></div>`,
      footer: `<button class="btn" data-cancel>Huỷ</button><button class="btn primary" data-ok>OK</button>`,
      onOpen(modal, close) {
        const inp = modal.querySelector("#c-name");
        inp.focus();
        inp.select();
        modal.querySelector("[data-ok]").addEventListener("click", () => { close(); resolve(inp.value); });
        modal.querySelector("[data-cancel]").addEventListener("click", () => { close(); resolve(null); });
        inp.addEventListener("keydown", (e) => { if (e.key === "Enter") { close(); resolve(inp.value); } });
      },
    });
  });
}

export default {
  id: "config",
  title: "Cấu hình",
  icon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>`,
  render(root, ctx) {
    const snap = ctx.store.state.snapshot || {};
    const botProfiles = (snap.config && snap.config.profiles && snap.config.profiles.bot) || [];
    root.innerHTML = `
    <div class="stack">
      <div class="card">
        <div class="card-title"><h3>Bot Config / Profile</h3></div>
        <div class="row">
          <div class="field" style="min-width:300px">
            <label>Profile hiện tại</label>
            <select class="input" id="cfg-bot-profile">
              ${botProfiles.map((p) => `<option value="${esc(p.name)}" ${p.name === snap.config.bot_name ? "selected" : ""}>${esc(p.display || p.name)}</option>`).join("")}
            </select>
          </div>
          <div class="btn-row" style="margin-top:16px">
            <button class="btn sm primary" id="cfg-load">Tải</button>
            <button class="btn sm success" id="cfg-saveas">Lưu thành…</button>
            <button class="btn sm" id="cfg-rename">Đổi tên</button>
            <button class="btn sm" id="cfg-clone">Clone Current…</button>
            <button class="btn sm danger" id="cfg-delete">Xoá</button>
          </div>
          <span class="spacer"></span>
          <span class="muted small">Lưu trong <span class="kbd">configs/bot_*.ini</span></span>
        </div>
      </div>

      <div class="grid cols-2">
        ${group("Cấu hình phím trong Game", `
          <div class="form-grid">
            ${keyField("bot", "key_config", "key_jump", "Phím Ctrl (nhảy cao / tụt nền)", "Giữ phím này + ↑ để nhảy cao, + ↓ để tụt nền; nhảy thường dùng ↑ (bấm 2 lần = nhảy đôi)")}
            ${keyField("bot", "key_config", "key_normal_attack", "Đánh thường", "Mặc định Space")}
            ${keyField("bot", "key_config", "key_fury", "Nộ (Fury)", "Mặc định ` / Numpad0")}
            ${keyField("bot", "key_config", "key_pet_action", "Pet Action", "Mặc định ]")}
            ${keyField("bot", "key_config", "key_loot", "Nhặt đồ (Loot key)", "Tùy chọn, 0 = tắt; không đặt trùng phím Nhảy/Đánh/Kỹ năng")}
          </div>`, "Nhập đúng phím đang cấu hình trong game")}

        ${group("Auto Function Hotkeys", `
          <div class="form-grid">
            ${keyField("bot", "key_config", "key_start_stop", "Start/Stop Auto", "Mặc định F10")}
            ${keyField("bot", "key_config", "key_item_manager", "Manager Item / Xử lý vật phẩm", "Mặc định F11")}
            ${keyField("bot", "key_config", "key_shopping", "Shopping Toggle", "Mặc định F9")}
            ${keyField("bot", "key_config", "key_buff", "Buff Toggle", "Mặc định F12")}
            <div class="field"><label>AutoLogin</label><button class="btn key-btn" disabled>F8</button></div>
          </div>`, "Hotkey toàn cục đăng ký qua RegisterHotKey")}
      </div>

      <div class="grid cols-2">
        ${group("Cài đặt chung", `
          <div class="form-grid">
            ${select("general", "", "language", "Ngôn ngữ", [[1, "Tiếng Việt"], [0, "English"]])}
          </div>`, "Tài khoản / đăng nhập / EULA / gói cước / Telegram đã được lược bỏ khỏi bản GoC Lite")}

        ${group("Config mẫu theo Class / Weapon", `
          <div class="form-grid">
            <div class="field"><label>Class</label><select class="input" id="guide-class"></select></div>
            <div class="field"><label>Weapon</label><select class="input" id="guide-weapon"></select></div>
          </div>
          <div class="table-wrap" style="margin-top:10px"><table class="tbl" id="guide-table"></table></div>
          <div class="btn-row" style="margin-top:10px">
            <button class="btn sm primary" id="guide-apply">Áp dụng vào cấu hình hiện tại</button>
            <span class="muted small" id="guide-section"></span>
          </div>`, "Tham chiếu sample_config.ini (Near/Far × Wide/Narrow)")}
      </div>
    </div>`;

    const q = (id) => root.querySelector("#" + id);
    const sel = q("cfg-bot-profile");
    q("cfg-load").addEventListener("click", async () => {
      try {
        await ctx.api.loadProfile("bot", sel.value);
        toast("Đã tải profile: " + sel.value);
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("cfg-saveas").addEventListener("click", async () => {
      const name = await promptName("Lưu bot config", "Tên profile mới (VD: bot_s365_ten):", "bot_s365_custom");
      if (name === null || !name.trim()) return;
      try {
        await ctx.api.saveProfile("bot", name.trim());
        toast("Đã lưu profile: " + name.trim());
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("cfg-clone").addEventListener("click", async () => {
      const cur = (ctx.store.state.snapshot.config || {}).bot_name || "";
      const name = await promptName("Clone Current", "Tên bản sao:", cur + "_copy");
      if (name === null || !name.trim()) return;
      try {
        await ctx.api.saveProfile("bot", name.trim());
        await ctx.api.loadProfile("bot", name.trim());
        toast("Đã tạo bản sao: " + name.trim());
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("cfg-rename").addEventListener("click", async () => {
      const cur = (ctx.store.state.snapshot.config || {}).bot_name;
      const name = await promptName("Đổi tên profile", "Tên mới:", cur);
      if (name === null || !name.trim() || name.trim() === cur) return;
      try {
        await ctx.api.renameProfile("bot", cur, name.trim());
        toast("Đã đổi tên");
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("cfg-delete").addEventListener("click", async () => {
      const cur = (ctx.store.state.snapshot.config || {}).bot_name;
      const ok = await confirmDialog("Xoá profile", `Xoá profile "${cur}"?`, "Xoá");
      if (!ok) return;
      try {
        await ctx.api.deleteProfile("bot", cur);
        toast("Đã xoá profile");
      } catch (e) {
        toast(e.message, "err");
      }
    });

    // Guide setup
    let sample = {};
    const classSel = q("guide-class");
    const weaponSel = q("guide-weapon");
    classSel.innerHTML = Object.entries(GUIDE).map(([k, v]) => `<option value="${k}">${esc(v.label)}</option>`).join("");
    const renderWeapons = () => {
      const cls = GUIDE[classSel.value];
      weaponSel.innerHTML = cls.weapons.map(([w]) => `<option value="${esc(w)}">${esc(w)}</option>`).join("");
      renderGuide();
    };
    const currentSection = () => {
      const cls = GUIDE[classSel.value];
      const w = weaponSel.value;
      const hit = cls.weapons.find(([name]) => name === w);
      return hit ? hit[1] : "Near_Wide";
    };
    const renderGuide = () => {
      const sec = currentSection();
      const vals = sample[sec] || {};
      q("guide-section").textContent = `Section: ${sec}`;
      q("guide-table").innerHTML = Object.entries(vals)
        .map(([k, v]) => `<tr><td class="mono">${esc(k)}</td><td class="mono">${esc(v)}</td><td class="mono muted">${esc(SAMPLE_MAP[k] || "")}</td></tr>`)
        .join("") || `<tr><td colspan="3" class="muted">Không có dữ liệu sample_config.ini</td></tr>`;
    };
    classSel.addEventListener("change", renderWeapons);
    weaponSel.addEventListener("change", renderGuide);
    q("guide-apply").addEventListener("click", async () => {
      const sec = currentSection();
      const vals = sample[sec] || {};
      const patch = {};
      for (const [k, v] of Object.entries(vals)) {
        const key = SAMPLE_MAP[k];
        if (!key) continue;
        patch[key] = ["minRange", "maxRange", "lowestHitY", "highestHitY", "lowerThreshold", "higherThreshold"].includes(k)
          ? parseFloat(v) || 0
          : parseInt(v, 10) || 0;
      }
      if (!Object.keys(patch).length) {
        toast("Không có dữ liệu để áp dụng", "err");
        return;
      }
      await ctx.apply("bot", { bot: patch });
      toast(`Đã áp dụng cấu hình mẫu ${sec}`);
    });
    ctx.api
      .get("/api/sample_config")
      .then((res) => {
        sample = res.sections || {};
        renderWeapons();
      })
      .catch(() => renderWeapons());
    renderWeapons();
    this.update(root, snap, ctx);
  },
  update(root, snap) {
    if (!snap) return;
    applyBinds(root, snap);
    const sel = root.querySelector("#cfg-bot-profile");
    if (sel) {
      const snapName = snap.config.bot_name;
      if (![...sel.options].some((o) => o.value === snapName)) {
        const profiles = (snap.config.profiles && snap.config.profiles.bot) || [];
        sel.innerHTML = profiles.map((p) => `<option value="${esc(p.name)}">${esc(p.display || p.name)}</option>`).join("");
      }
      if (document.activeElement !== sel) sel.value = snapName;
    }
  },
};
