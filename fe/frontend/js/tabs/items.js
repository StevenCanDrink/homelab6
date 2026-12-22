import { esc, check, num, text, listField, keyField, group, applyBinds, openModal, toast, chips, formatNum } from "../ui.js";

const ITEM_LISTS = [
  ["used_items", "Item sử dụng / mảnh ghép (Used items)", "spend/fragment/… hoặc ID item"],
  ["trash_items", "Item xoá (Trash items)", "Item bỏ vào thùng rác"],
  ["drop_items", "Item vứt (Drop items)", "Item kéo thả khỏi kho"],
  ["buff_items", "Buff items", "Item dùng để buff (ItemBuffFeature)"],
  ["color_verify_items", "Color verify items", "Item cần kiểm tra màu trước khi dùng"],
];

export default {
  id: "items",
  title: "Vật phẩm",
  icon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M21 8 12 3 3 8l9 5 9-5z"/><path d="M3 8v8l9 5 9-5V8"/><path d="M12 13v8"/></svg>`,
  render(root, ctx) {
    const snap = ctx.store.state.snapshot || {};
    const selectedQuest = ((snap.config.item && snap.config.item.general && snap.config.item.general.selected_quest) || "").trim();
    root.innerHTML = `
    <div class="stack">
      <div class="btn-row">
        <button class="btn sm primary" data-trigger="item_management">Chạy xử lý vật phẩm ngay (F11)</button>
        <button class="btn sm" data-trigger="quick_quest">Chạy Quick Quest ngay</button>
        <button class="btn sm" data-trigger="shopping">Chạy Shopping ngay (F9)</button>
        <span class="spacer"></span>
        <span class="badge" id="items-processor-badge">ItemManagement: —</span>
      </div>

      <div class="grid cols-2">
        ${group("Xử lý vật phẩm tự động (Item Processor)", `
          <div style="margin-bottom:10px">
            ${check("item", "general", "enable_item_management", "Bật xử lý vật phẩm tự động (Item Processor) — tắt để bot không tự mở kho khi Start")}
          </div>
          <div class="form-grid">
            ${num("item", "general", "interval_minutes", "Chu kỳ chạy (phút)", { min: 1 })}
            ${num("item", "general", "quick_quest_interval_seconds", "Chu kỳ Quick Quest (giây)", { min: 1 })}
            ${keyField("item", "general", "inventory_key_code", "Phím mở kho", "Mặc định I (73)")}
            ${keyField("item", "general", "quest_key_code", "Phím mở nhiệm vụ", "Mặc định U (85)")}
            ${keyField("item", "general", "map_key_code", "Phím mở bản đồ", "Mặc định M (77)")}
            ${keyField("item", "general", "avatar_key_code", "Phím Avatar", "Mặc định F4 (115)")}
            ${text("item", "general", "cc_path", "Đường dẫn template (cc_path)", { hint: "Mặc định data/images/" })}
          </div>
          <div class="grid cols-2" style="gap:8px;margin-top:10px">
            ${check("item", "general", "enable_trash_items", "Xoá rác (Trash items)")}
            ${check("item", "general", "enable_use_fragments", "Sử dụng mảnh ghép (Use fragment)")}
            ${check("item", "general", "enable_buff_items", "Bật xử lý Buff item")}
            ${check("item", "general", "enable_quick_quest", "Bật Quick Quest (nhiệm vụ nhanh)")}
            ${check("item", "general", "enable_chat_check", "Kiểm tra Chat Input trước khi thao tác")}
          </div>`)}

        ${group("Detection", `
          <div class="form-grid">
            ${num("item", "detection", "detection_threshold", "Ngưỡng nhận diện chung", { step: 0.05, min: 0, max: 1 })}
            ${num("item", "detection", "item_detection_threshold", "Ngưỡng nhận diện item", { step: 0.05, min: 0, max: 1 })}
            ${num("item", "detection", "max_retry_count", "Số lần thử lại tối đa", { min: 1, max: 20 })}
          </div>`, "Template matching OpenCV (TM_CCOEFF_NORMED). Màn hình thử nghiệm yêu cầu scale 100%.")}

        ${group("Quick Quest", `
          <div class="field">
            <label>Nhiệm vụ đang chọn</label>
            <div class="row">
              <span class="badge blue" id="qq-selected">${esc(selectedQuest || "Chưa chọn nhiệm vụ")}</span>
              <button class="btn sm" id="qq-pick">Chọn nhiệm vụ…</button>
              <button class="btn sm ghost" id="qq-clear">Bỏ chọn</button>
            </div>
          </div>
          <div class="hint muted small" style="margin-top:8px">Tự động nhận và trả nhiệm vụ theo template data/images/quest/0/category/…; hỗ trợ VGO radio_LetterQuest_Auto.</div>`)}

        ${group("Shopping (Cash Shop)", `
          <div class="form-grid">
            ${text("item", "shopping", "buy_hp_item_id", "Item HP cần mua", { placeholder: "spend/hp/8820131.png" })}
            ${num("item", "shopping", "buy_hp_quantity", "Số lượng HP", { min: 0 })}
            ${text("item", "shopping", "buy_mp_item_id", "Item MP cần mua", { placeholder: "spend/mana/8810111.png" })}
            ${num("item", "shopping", "buy_mp_quantity", "Số lượng MP", { min: 0 })}
            ${num("item", "shopping", "shopping_interval_minutes", "Chu kỳ shopping (phút)", { min: 1 })}
          </div>
          <div class="grid cols-2" style="gap:8px;margin-top:10px">
            ${check("item", "shopping", "enable_shopping", "Bật Shopping")}
            ${check("item", "shopping", "shopping_use_safe_place", "Di chuyển tới SafePlace trước khi mở shop")}
            ${check("item", "shopping", "shopping_debug", "Lưu ảnh debug shopping")}
            ${check("item", "shopping", "shopping_use_cancel_as_confirm", "Dùng Cancel làm xác nhận")}
          </div>
          <div class="row" style="margin-top:10px">
            <button class="btn sm" id="set-safeplace">Đặt SafePlace tại vị trí hiện tại</button>
            <span class="muted small" id="safeplace-info"></span>
          </div>`, "Item phải có trong kho trước khi chạy (Hawker/Người giữ sân: other/8950604.png). Log ghi vào log_shopping.txt")}
      </div>

      <div class="card">
        <div class="card-title"><h3>Danh sách vật phẩm</h3><span class="muted small">Nhập đường dẫn template (VD spend/hp/8820131.png) hoặc ID item, phân tách bằng dấu phẩy</span></div>
        <div class="grid cols-2">
          ${ITEM_LISTS.map(
            ([key, label, hint]) => `<div class="stack" style="gap:6px">
              <div class="row" style="align-items:flex-end">
                <div style="flex:1">${listField("item", "items", key, label, { hint })}</div>
                <button class="btn sm" data-pick-list="${key}">Chọn item…</button>
              </div>
              <div id="chips-${key}"></div>
            </div>`
          ).join("")}
        </div>
      </div>
    </div>`;

    const q = (id) => root.querySelector("#" + id);
    root.querySelectorAll("[data-trigger]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        try {
          await ctx.api.triggerFeature(btn.dataset.trigger);
          toast("Đã gửi yêu cầu: " + btn.dataset.trigger);
        } catch (e) {
          toast(e.message, "err");
        }
      })
    );
    root.querySelectorAll("[data-pick-list]").forEach((btn) =>
      btn.addEventListener("click", () =>
        openItemPicker(ctx, async (itemRel) => {
          const snap2 = ctx.store.state.snapshot;
          const list = [...((snap2.config.item && snap2.config.item.items && snap2.config.item.items[btn.dataset.pickList]) || [])];
          if (!list.includes(itemRel)) list.push(itemRel);
          await ctx.apply("item", { items: { [btn.dataset.pickList]: list } });
          toast("Đã thêm " + itemRel);
        })
      )
    );
    q("qq-pick").addEventListener("click", () =>
      openQuestPicker(ctx, async (template) => {
        await ctx.apply("item", { general: { selected_quest: template } });
        toast("Đã chọn nhiệm vụ: " + template);
      })
    );
    q("qq-clear").addEventListener("click", async () => {
      await ctx.apply("item", { general: { selected_quest: "" } });
    });
    q("set-safeplace").addEventListener("click", async () => {
      try {
        const res = await ctx.api.post("/api/safeplace", {});
        toast(`Đã đặt SafePlace (${res.x.toFixed(1)}, ${res.y.toFixed(1)}) cho map ${res.map_key}`);
      } catch (e) {
        toast(e.message, "err");
      }
    });
    root.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-chip-remove]");
      if (!btn) return;
      const wrap = btn.closest("[id^='chips-']");
      if (!wrap) return;
      const key = wrap.id.slice("chips-".length);
      const idx = Number(btn.dataset.chipRemove);
      const snap2 = ctx.store.state.snapshot;
      const list = [...((snap2.config.item && snap2.config.item.items && snap2.config.item.items[key]) || [])];
      list.splice(idx, 1);
      await ctx.apply("item", { items: { [key]: list } });
    });
    this.update(root, ctx.store.state.snapshot, ctx);
  },

  update(root, snap) {
    if (!snap) return;
    applyBinds(root, snap);
    const itemCfg = (snap.config && snap.config.item) || {};
    const items = itemCfg.items || {};
    ITEM_LISTS.forEach(([key]) => {
      const box = root.querySelector("#chips-" + key);
      if (box) box.innerHTML = chips(items[key] || [], null);
    });
    const sel = root.querySelector("#qq-selected");
    if (sel) sel.textContent = (itemCfg.general && itemCfg.general.selected_quest) || "Chưa chọn nhiệm vụ";
    const feat = (snap.features && snap.features.item_management) || {};
    const badge = root.querySelector("#items-processor-badge");
    const procEnabled = Boolean(itemCfg.general && itemCfg.general.enable_item_management);
    if (badge) {
      badge.textContent = `ItemManagement: ${procEnabled ? (feat.running ? (feat.status && feat.status.state) || "đang chạy" : "bật") : "tắt"}`;
      badge.className = "badge " + (procEnabled ? "green" : "");
    }
    const safe = root.querySelector("#safeplace-info");
    if (safe) {
      const mapKey = snap.state && snap.state.map_key;
      const sp = snap.config && snap.config.safeplaces && snap.config.safeplaces[mapKey];
      safe.textContent = sp ? `Map ${mapKey}: (${Number(sp.x).toFixed(1)}, ${Number(sp.y).toFixed(1)})` : mapKey ? `Map ${mapKey}: chưa có SafePlace` : "Chưa vào map";
    }
  },
};

// ---------------------------------------------------------------------------
// Item picker modal
// ---------------------------------------------------------------------------
async function openItemPicker(ctx, onPick) {
  let all = [];
  try {
    const res = await ctx.api.get("/api/items");
    all = res.items || [];
  } catch (e) {
    toast(e.message, "err");
    return;
  }
  const cats = [...new Set(all.map((p) => p.split("/")[0]))];
  openModal({
    title: "Item Selector",
    body: `
      <div class="picker-toolbar">
        <button class="btn sm active" data-cat="">Tất cả</button>
        ${cats.map((c) => `<button class="btn sm" data-cat="${esc(c)}">${esc(c)}</button>`).join("")}
        <input class="input" id="item-search" style="flex:1;min-width:160px" placeholder="Tìm theo tên file…" />
      </div>
      <div class="picker-grid" id="picker-grid"></div>`,
    footer: `<button class="btn" data-modal-close>Đóng</button>`,
    onOpen(modal) {
      const grid = modal.querySelector("#picker-grid");
      const search = modal.querySelector("#item-search");
      let cat = "";
      const render = () => {
        const q = search.value.trim().toLowerCase();
        const list = all.filter((p) => (!cat || p.startsWith(cat + "/")) && (!q || p.toLowerCase().includes(q)));
        grid.innerHTML = list.length
          ? list
              .slice(0, 400)
              .map(
                (p) => `<div class="picker-item" data-item="${esc(p)}" title="${esc(p)}">
                  <img src="${ctx.api.assetUrl(p)}" loading="lazy" onerror="this.style.opacity=0.2" />
                  <div class="cap">${esc(p.split("/").pop().replace(".png", ""))}</div>
                </div>`
              )
              .join("")
          : `<span class="muted small">Không có item nào.</span>`;
        grid.querySelectorAll(".picker-item").forEach((el) =>
          el.addEventListener("click", async () => {
            grid.querySelectorAll(".picker-item").forEach((x) => x.classList.remove("selected"));
            el.classList.add("selected");
            await onPick(el.dataset.item);
            toast("Đã chọn " + el.dataset.item);
          })
        );
      };
      modal.querySelectorAll("[data-cat]").forEach((btn) =>
        btn.addEventListener("click", () => {
          cat = btn.dataset.cat;
          modal.querySelectorAll("[data-cat]").forEach((x) => x.classList.remove("active"));
          btn.classList.add("active");
          render();
        })
      );
      search.addEventListener("input", render);
      render();
    },
  });
}

// ---------------------------------------------------------------------------
// Quest picker modal
// ---------------------------------------------------------------------------
async function openQuestPicker(ctx, onPick) {
  let catalog = { categories: [] };
  try {
    catalog = await ctx.api.get("/api/quests");
  } catch (e) {
    toast(e.message, "err");
    return;
  }
  openModal({
    title: "Chọn nhiệm vụ (Quick Quest)",
    body: `<div style="display:grid;grid-template-columns:230px 1fr;gap:14px;min-height:320px">
      <div class="picker-grid" style="grid-template-columns:1fr 1fr;max-height:380px" id="q-cats"></div>
      <div><div class="muted small" id="q-title" style="margin-bottom:8px">Chọn một danh mục bên trái.</div>
        <div class="picker-grid" id="q-items"></div></div>
    </div>`,
    footer: `<button class="btn" data-modal-close>Đóng</button>`,
    onOpen(modal) {
      const catsEl = modal.querySelector("#q-cats");
      const itemsEl = modal.querySelector("#q-items");
      const titleEl = modal.querySelector("#q-title");
      const cats = catalog.categories || [];
      if (!cats.length) {
        catsEl.innerHTML = `<span class="muted small">Không đọc được data/images/quest/0/category/categories.json</span>`;
        return;
      }
      catsEl.innerHTML = cats
        .map(
          (c) => `<div class="picker-item" data-cat-id="${c.id}">
            <img src="${ctx.api.assetUrl("quest/0/category/category_" + c.id + ".png")}" onerror="this.style.opacity=0.15" />
            <div class="cap">${esc(c.name)} · ${c.items.length}</div>
          </div>`
        )
        .join("");
      const showItems = (c) => {
        titleEl.textContent = `${c.name} — ${c.items.length} nhiệm vụ`;
        itemsEl.innerHTML = c.items.length
          ? c.items
              .map(
                (it) => `<div class="picker-item" data-quest-tpl="${esc(it.template)}" title="${esc(it.template)}">
                  <img src="${ctx.api.assetUrl(it.template)}" loading="lazy" onerror="this.style.opacity=0.15" />
                  <div class="cap">${esc(it.id)}</div>
                </div>`
              )
              .join("")
          : `<span class="muted small">Danh mục trống.</span>`;
        itemsEl.querySelectorAll("[data-quest-tpl]").forEach((el) =>
          el.addEventListener("click", async () => {
            itemsEl.querySelectorAll(".picker-item").forEach((x) => x.classList.remove("selected"));
            el.classList.add("selected");
            await onPick(el.dataset.questTpl);
          })
        );
      };
      catsEl.querySelectorAll("[data-cat-id]").forEach((el) =>
        el.addEventListener("click", () => {
          catsEl.querySelectorAll(".picker-item").forEach((x) => x.classList.remove("selected"));
          el.classList.add("selected");
          const c = cats.find((x) => String(x.id) === el.dataset.catId);
          if (c) showItems(c);
        })
      );
    },
  });
}
