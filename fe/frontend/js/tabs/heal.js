import { esc, check, num, keyField, listField, text, group, applyBinds } from "../ui.js";

export default {
  id: "heal",
  title: "Hồi máu",
  icon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 21s-7-4.35-9.33-8.5C.9 8.9 3.2 5 6.7 5c2 0 3.6 1.1 4.5 2.6C12 6.1 13.6 5 15.6 5c3.5 0 5.8 3.9 4.03 7.5C19 16.65 12 21 12 21z"/></svg>`,
  render(root, ctx) {
    root.innerHTML = `
    <div class="stack">
      <div class="grid cols-2">
        ${group("Hồi máu (HP Heal)", `
          <div class="grid cols-3" style="gap:8px">
            ${check("bot", "heal", "hp_heal1_enabled", "Bật HP Heal 1")}
            ${check("bot", "heal", "hp_heal2_enabled", "Bật HP Heal 2")}
            ${check("bot", "heal", "hp_heal3_enabled", "Bật Biến về (ưu tiên nhất, chỉ bấm 1 lần)")}
          </div>
          <div class="form-grid" style="margin-top:10px">
            ${keyField("bot", "heal", "hp_heal1_keycode", "Phím HP 1", "Mặc định PageUp (33)")}
            ${num("bot", "heal", "hp_heal1_trigger", "Ngưỡng HP 1 (%)", { step: 0.5, min: 0, max: 100 })}
            ${keyField("bot", "heal", "hp_heal2_keycode", "Phím HP 2", "Mặc định Home (36)")}
            ${num("bot", "heal", "hp_heal2_trigger", "Ngưỡng HP 2 (%)", { step: 0.5, min: 0, max: 100 })}
            ${keyField("bot", "heal", "hp_heal3_keycode", "Phím Biến về", "Bấm để gán phím biến về (chỉ bấm 1 lần khi HP thấp)")}
            ${num("bot", "heal", "hp_heal3_trigger", "Ngưỡng HP Biến về (%)", { step: 0.5, min: 0, max: 100 })}
          </div>`, "Biến về (HP Heal 3) được ưu tiên cao nhất và chỉ bấm đúng 1 lần mỗi lần Start bot khi HP <= ngưỡng; HP 1/2 tự bấm khi HP <= ngưỡng, ngưỡng thấp hơn được ưu tiên")}

        ${group("Hồi Mana (MP Heal)", `
          <div class="grid cols-3" style="gap:8px">
            ${check("bot", "heal", "mp_heal1_enabled", "Bật MP Heal 1")}
            ${check("bot", "heal", "mp_heal2_enabled", "Bật MP Heal 2")}
            ${check("bot", "heal", "mp_heal3_enabled", "Bật MP Heal 3 (ưu tiên khi cùng ngưỡng)")}
          </div>
          <div class="form-grid" style="margin-top:10px">
            ${keyField("bot", "heal", "mp_heal1_keycode", "Phím MP 1", "Mặc định PageDown (34)")}
            ${num("bot", "heal", "mp_heal1_trigger", "Ngưỡng MP 1 (%)", { step: 0.5, min: 0, max: 100 })}
            ${keyField("bot", "heal", "mp_heal2_keycode", "Phím MP 2")}
            ${num("bot", "heal", "mp_heal2_trigger", "Ngưỡng MP 2 (%)", { step: 0.5, min: 0, max: 100 })}
            ${keyField("bot", "heal", "mp_heal3_keycode", "Phím MP 3", "Bấm để gán phím uống mana thứ 3")}
            ${num("bot", "heal", "mp_heal3_trigger", "Ngưỡng MP 3 (%)", { step: 0.5, min: 0, max: 100 })}
          </div>`, "Tự bấm phím hồi mana khi MP <= ngưỡng; cùng ngưỡng thì ưu tiên slot số cao hơn (MP Heal 3)")}

        ${group("Pet", `
          <div class="grid cols-2" style="gap:8px">
            ${check("bot", "heal", "pet_heal_enabled", "Bật hồi máu Pet")}
            ${check("bot", "heal", "pet_revive_enabled", "Bật hồi sinh Pet")}
          </div>
          <div class="form-grid" style="margin-top:10px">
            ${keyField("bot", "heal", "pet_heal_keycode", "Phím hồi máu Pet")}
            ${num("bot", "heal", "pet_heal_trigger_hp", "Ngưỡng HP Pet (tuyệt đối)", { min: 0 })}
            ${text("bot", "heal", "pet_revive_item_icon", "Template item hồi sinh Pet", { hint: "VD: pet/pet/9210011.png", placeholder: "pet/pet/9210011.png" })}
          </div>`, "Hồi sinh Pet: mở kho tab Pet, trang bị pet, kiểm tra stance TANK (Guard), heal 1 lần")}

        ${group("Fill Cash Shop HP/MP", `
          <div class="grid cols-2" style="gap:8px">
            ${check("bot", "heal", "fill_cash_shop_hp_enabled", "Bật fill bình máu Cash Shop")}
            ${check("bot", "heal", "fill_cash_shop_mp_enabled", "Bật fill bình mana Cash Shop")}
          </div>
          <div class="form-grid" style="margin-top:10px">
            ${num("bot", "heal", "fill_cash_shop_hp_trigger", "Ngưỡng HP (%)", { step: 0.5, min: 0, max: 100 })}
            ${num("bot", "heal", "fill_cash_shop_hp_interval", "Chu kỳ kiểm tra HP (phút)", { min: 1 })}
            ${listField("bot", "heal", "fill_cash_shop_hp_items", "Item fill HP", { placeholder: "spend/hp/8820131.png" })}
            ${num("bot", "heal", "fill_cash_shop_mp_trigger", "Ngưỡng MP (%)", { step: 0.5, min: 0, max: 100 })}
            ${num("bot", "heal", "fill_cash_shop_mp_interval", "Chu kỳ kiểm tra MP (phút)", { min: 1 })}
            ${listField("bot", "heal", "fill_cash_shop_mp_items", "Item fill MP", { placeholder: "spend/mana/8810111.png" })}
          </div>`, "Cần cấu hình ROI cash_shop_hp_bar / cash_shop_mp_bar trong layout.json để đọc % thanh cash shop")}
      </div>

      <div class="card">
        <div class="card-title"><h3>Thử thao tác nhanh</h3></div>
        <div class="btn-row">
          <button class="btn sm" data-trigger="fill_cashshop">Chạy fill HP ngay</button>
          <button class="btn sm" data-trigger="revive_pet">Chạy hồi sinh Pet ngay</button>
          <span class="muted small">Các nút này gọi API /api/features/&lt;name&gt;/trigger</span>
        </div>
      </div>
    </div>`;
    root.querySelectorAll("[data-trigger]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        try {
          await ctx.api.triggerFeature(btn.dataset.trigger);
          ctx.toast("Đã gửi yêu cầu " + btn.dataset.trigger);
        } catch (e) {
          ctx.toast(e.message, "err");
        }
      })
    );
    this.update(root, ctx.store.state.snapshot, ctx);
  },
  update(root, snap) {
    if (!snap) return;
    applyBinds(root, snap);
  },
};
