import { esc, check, text, textarea, select, group, applyBinds, toast, confirmDialog, openModal } from "../ui.js";

function promptName(title, label, def = "") {
  return new Promise((resolve) => {
    openModal({
      title,
      body: `<div class="field"><label>${esc(label)}</label><input class="input" id="p-name" value="${esc(def)}" /></div>`,
      footer: `<button class="btn" data-cancel>Huỷ</button><button class="btn primary" data-ok>OK</button>`,
      onOpen(modal, close) {
        const inp = modal.querySelector("#p-name");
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
  id: "party",
  title: "Tổ đội",
  icon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="9" cy="8" r="3"/><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6"/><circle cx="17" cy="9" r="2.5"/><path d="M16 14.2c2.8.4 5 2.7 5 5.8"/></svg>`,
  render(root, ctx) {
    const snap = ctx.store.state.snapshot || {};
    const partyCfg = (snap.config && snap.config.party) || {};
    const profiles = (snap.config && snap.config.profiles && snap.config.profiles.party) || [];
    root.innerHTML = `
    <div class="stack">
      <div class="card">
        <div class="row">
          <div class="field" style="min-width:280px">
            <label>Party config hiện tại</label>
            <select class="input" id="party-profile"></select>
          </div>
          <div class="btn-row" style="margin-top:16px">
            <button class="btn sm primary" id="party-load">Tải</button>
            <button class="btn sm success" id="party-saveas">Lưu thành…</button>
            <button class="btn sm" id="party-rename">Đổi tên</button>
            <button class="btn sm danger" id="party-delete">Xoá</button>
          </div>
          <span class="spacer"></span>
          <button class="btn sm" id="party-scan">Quét thành viên</button>
        </div>
      </div>

      <div class="grid cols-2">
        ${group("Tự động nhận / mời Party", `
          <div class="grid cols-2" style="gap:8px">
            ${check("party", "", "party_auto_accept", "Tự động nhận Party", "Tự nhấn Enter/OK khi có lời mời party")}
            ${check("party", "", "party_accept_all", "Chấp nhận tất cả", "Bỏ qua whitelist khi nhận party")}
            ${check("party", "", "party_auto_party", "Tự động Party", "Tự mời người chat magic word")}
            ${check("party", "", "party_always_leader", "Luôn làm chủ party", "Chỉ tự mời khi bản thân là leader")}
            ${check("party", "", "use_blacklist", "Sử dụng Blacklist", "Không nhận/mời player trong danh sách đen")}
            ${check("party", "", "party_by_magic_word", "Chỉ party theo magic word", "Chỉ mời người chat đúng từ khoá")}
          </div>`)}

        ${group("Bộ lọc & ưu tiên", `
          <div class="form-grid">
            ${text("party", "", "party_magic_word", "Magic word", { hint: "VD: pt — ai chat đúng từ này sẽ được mời" })}
            ${text("party", "", "party_accept_only", "Chỉ chấp nhận từ", { hint: "Tên player được phép gửi lời mời" })}
            ${select("party", "", "party_exp_share_type", "Party EXP Share", [[0, "Basic (0)"], [1, "More (1)"], [2, "Share (2)"]])}
            ${select("party", "", "party_drop_share_type", "Party Looting Share", [[0, "Basic (0)"], [1, "Free (1)"], [2, "Share (2)"]])}
          </div>
          <div class="grid cols-2" style="gap:10px;margin-top:10px">
            <div class="field"><label>Player Blacklist (mỗi dòng 1 tên)</label><textarea class="input mono" rows="4" data-bind="config.party.party_blacklist" data-cfg-endpoint="party" data-cfg-group="" data-cfg-key="party_blacklist" data-cfg-type="str"></textarea></div>
            <div class="field"><label>Player Whitelist (mỗi dòng 1 tên)</label><textarea class="input mono" rows="4" data-bind="config.party.party_whitelist" data-cfg-endpoint="party" data-cfg-group="" data-cfg-key="party_whitelist" data-cfg-type="str"></textarea></div>
            <div class="field"><label>Priority List — Reserved Slots</label><textarea class="input mono" rows="3" data-bind="config.party.party_priority_list" data-cfg-endpoint="party" data-cfg-group="" data-cfg-key="party_priority_list" data-cfg-type="str"></textarea></div>
            <div class="stack" style="gap:8px">
              ${check("party", "", "party_by_list", "Party theo danh sách (chỉ mời whitelist)", "Chỉ mời người có tên trong Whitelist")}
              ${check("party", "", "party_use_priority_list", "Sử dụng danh sách ưu tiên", "Luôn giữ slot cho player trong danh sách ưu tiên")}
            </div>
          </div>`, "Các luật được kiểm tra trong on_player_chat / auto accept")}

        ${group("Danh sách thành viên hiện tại", `
          <div id="party-members" class="stack" style="gap:6px"></div>
          <div class="muted small" id="party-size">0/6</div>`)}
      </div>

      <div class="card">
        <div class="card-title"><h3>Thử magic word</h3></div>
        <div class="card-sub">Mô phỏng một chat đến từ người chơi (như packet PlayerChat) để kiểm tra luật mời party.</div>
        <div class="row">
          <input class="input" style="width:180px" id="pc-sender" placeholder="Tên người chat" value="Alice" />
          <input class="input" style="width:200px" id="pc-msg" placeholder="Nội dung chat" value="pt" />
          <button class="btn sm primary" id="pc-send">Gửi chat</button>
        </div>
      </div>
    </div>`;

    const q = (id) => root.querySelector("#" + id);
    const profileSel = q("party-profile");
    profileSel.innerHTML = profiles
      .map((p) => `<option value="${esc(p.name)}" ${p.name === snap.config.party_name ? "selected" : ""}>${esc(p.display || p.name)}</option>`)
      .join("");
    q("party-load").addEventListener("click", async () => {
      try {
        await ctx.api.loadProfile("party", profileSel.value);
        toast("Đã tải party config: " + profileSel.value);
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("party-saveas").addEventListener("click", async () => {
      const name = await promptName("Lưu party config", "Tên profile mới (VD: party_s0_ten):", "party_s0_default");
      if (name === null || !name.trim()) return;
      try {
        await ctx.api.saveProfile("party", name.trim());
        toast("Đã lưu profile: " + name.trim());
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("party-rename").addEventListener("click", async () => {
      const cur = (ctx.store.state.snapshot.config || {}).party_name;
      const name = await promptName("Đổi tên party config", "Tên mới:", cur);
      if (name === null || !name.trim() || name.trim() === cur) return;
      try {
        await ctx.api.renameProfile("party", cur, name.trim());
        toast("Đã đổi tên");
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("party-delete").addEventListener("click", async () => {
      const cur = (ctx.store.state.snapshot.config || {}).party_name;
      const ok = await confirmDialog("Xoá party config", `Xoá profile "${cur}"?`, "Xoá");
      if (!ok) return;
      try {
        await ctx.api.deleteProfile("party", cur);
        toast("Đã xoá");
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("party-scan").addEventListener("click", async () => {
      try {
        await ctx.api.post("/api/party/scan", {});
        toast("Đã quét thành viên party");
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("pc-send").addEventListener("click", async () => {
      try {
        await ctx.api.post("/api/party/chat", { sender: q("pc-sender").value, message: q("pc-msg").value });
        toast("Đã gửi chat thử");
      } catch (e) {
        toast(e.message, "err");
      }
    });
    this.update(root, ctx.store.state.snapshot, ctx);
  },

  update(root, snap) {
    if (!snap) return;
    applyBinds(root, snap);
    const party = (snap.state && snap.state.party) || [];
    const box = root.querySelector("#party-members");
    if (box) {
      box.innerHTML = party.length
        ? party
            .map(
              (m) => `<div class="row" style="justify-content:space-between;padding:6px 9px;background:var(--panel-2);border:1px solid var(--border-soft);border-radius:8px">
              <span>Slot ${m.slot} · <b>${esc(m.name)}</b> ${m.is_leader ? '<span class="badge amber">LEAD</span>' : ""}</span>
              <span class="muted small mono">Lv.${m.level || "?"} · HP ${m.hp || 0}/${m.max_hp || 0}</span>
            </div>`
            )
            .join("")
        : `<span class="muted small">Chưa có thành viên party.</span>`;
    }
    const sizeEl = root.querySelector("#party-size");
    if (sizeEl) sizeEl.textContent = `${party.length}/6 thành viên`;
  },
};
