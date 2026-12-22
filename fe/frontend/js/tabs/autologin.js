import { esc, check, num, text, group, applyBinds, toast } from "../ui.js";

export default {
  id: "autologin",
  title: "AutoLogin",
  icon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4"/><path d="M10 17l5-5-5-5"/><path d="M15 12H3"/></svg>`,
  render(root, ctx) {
    root.innerHTML = `
    <div class="stack">
      <div class="card">
        <div class="row">
          <div>
            <div style="font-weight:650">Đăng nhập tự động (AutoLogin)</div>
            <div class="muted small">State machine: Check Disconnect → Launcher1 (VTCZone) → Launcher2 (GhostOnlineVTC) → Game Client → Select Channel → Select Character → Wait 0x42 → Verify In-Game → Post Process</div>
          </div>
          <span class="spacer"></span>
          <span class="badge" id="al-status">idle</span>
        </div>
        <div class="btn-row" style="margin-top:12px">
          <button class="btn sm primary" data-trigger="auto_login">Chạy AutoLogin (F8)</button>
          <button class="btn sm" data-trigger="auto_login_cancel">Huỷ AutoLogin</button>
          <button class="btn sm" data-event="char_selected">Gửi packet 0x14 (char selected)</button>
          <button class="btn sm" data-event="game_entered">Gửi packet 0x42 (game entered)</button>
        </div>
      </div>

      <div class="grid cols-2">
        ${group("Cấu hình AutoLogin", `
          <div style="margin-bottom:10px">
            ${check("item", "autologin", "al_enabled", "Bật AutoLogin", "Tự động đăng nhập lại khi bị ngắt kết nối")}
          </div>
          <div class="form-grid">
            ${num("item", "autologin", "al_channel_index", "Kênh (0→7 = kênh 1→8)", { min: 0, max: 7 })}
            ${num("item", "autologin", "al_character_index", "Nhân vật (0→2 = char 1→3)", { min: 0, max: 2 })}
            ${text("item", "autologin", "al_launcher1_process", "Process launcher 1", { hint: "Mặc định VTCZone.exe" })}
            ${text("item", "autologin", "al_launcher2_process", "Process launcher 2", { hint: "Mặc định GhostOnlineVTC.exe" })}
            ${text("item", "autologin", "al_game_process", "Process game (tùy chọn)", { placeholder: "để trống = tự nhận diện" })}
            ${text("item", "autologin", "al_game_window", "Tên cửa sổ game", { hint: "Mặc định GhostOnlineVTC" })}
          </div>`, "Chỉ số kênh/nhân vật lưu 0-based như file cấu hình gốc")}

        ${group("Template & tài nguyên", `
          <div class="stack" style="gap:6px">
            <div><span class="kbd">data/images/login/1/</span> server.png, channel.png, select_character.png, start_game.png, start_game_vgo.png</div>
            <div><span class="kbd">data/images/inven/1/</span> btn_GoSelectChar.spr/0.png (Change Character)</div>
            <div><span class="kbd">layout.json</span> channel_points, channel_row_height, character_row_height</div>
          </div>
          <div class="card-sub" style="margin-top:10px">Auto Avatar (Change Character) được cấu hình ở tab Tấn công: bật enable_auto_avatar, khung giờ và ngưỡng phút.</div>`)}
      </div>
    </div>`;
    root.querySelectorAll("[data-trigger]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await ctx.api.triggerFeature(btn.dataset.trigger);
          ctx.toast("Đã gửi yêu cầu: " + btn.dataset.trigger);
        } catch (e) {
          ctx.toast(e.message, "err");
        }
      });
    });
    root.querySelectorAll("[data-event]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await ctx.api.post(`/api/event/${btn.dataset.event}`, {});
          ctx.toast("Đã gửi event: " + btn.dataset.event);
        } catch (e) {
          ctx.toast(e.message, "err");
        }
      });
    });
    this.update(root, ctx.store.state.snapshot, ctx);
  },

  update(root, snap) {
    if (!snap) return;
    applyBinds(root, snap);
    const feat = (snap.features && snap.features.auto_login) || {};
    const badge = root.querySelector("#al-status");
    if (badge) {
      const st = (feat.status && feat.status.state) || (feat.running ? "idle" : "stopped");
      badge.textContent = st;
      badge.className = "badge " + (st === "running" ? "blue" : st === "success" ? "green" : st === "failed" ? "red" : "");
    }
  },
};
