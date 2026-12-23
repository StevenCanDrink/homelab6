import { esc, check, applyBinds, toast } from "../ui.js";

let msgHash = "";
let queueHash = "";
let tickTimer = null;

export default {
  id: "chat",
  title: "Chat",
  icon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M21 12a8 8 0 0 1-8 8H4l2.2-2.9A8 8 0 1 1 21 12z"/></svg>`,
  render(root, ctx) {
    root.innerHTML = `
    <div class="stack">
      <div class="grid cols-2">
        <div class="card">
          <div class="card-title"><h3>Cấu hình tin nhắn chat</h3>
            <button class="btn sm" id="chat-add-tpl">+ Thêm chat</button>
          </div>
          <label class="check-row" style="margin-bottom:10px">
            <input type="checkbox" data-bind="config.bot.chat.chat_enabled" data-cfg-endpoint="bot" data-cfg-group="chat" data-cfg-key="chat_enabled" data-cfg-type="bool" />
            <span><div class="check-title">Bật chat tự động</div><div class="check-hint">Khi Start bot, các tin nhắn đang bật bên dưới được gửi ngay; nếu bật "Lặp lại" sẽ gửi lại mỗi "Delay" giây</div></span>
          </label>
          <div id="chat-templates" class="stack" style="gap:10px"></div>
        </div>

        <div class="stack">
          <div class="card">
            <div class="card-title"><h3>Chat Queue</h3>
              <span class="btn-row">
                <button class="btn sm" id="chat-add-all">Add All to Queue</button>
                <button class="btn sm danger" id="chat-clear">Clear Queue</button>
              </span>
            </div>
            <div class="form-grid" style="margin-bottom:10px">
              <div class="field" style="grid-column:1/-1"><label>Tin nhắn</label><input class="input" id="cq-msg" placeholder="Nội dung chat…" /></div>
              <div class="field"><label>Trễ (giây)</label><input class="input" type="number" id="cq-delay" value="0" min="0" /></div>
              <div class="field" style="justify-content:flex-end;padding-bottom:4px">
                <label class="check-row"><input type="checkbox" id="cq-repeat" /><span class="check-title">Lặp lại</span></label>
                <label class="check-row"><input type="checkbox" id="cq-party" /><span class="check-title">Chỉ gửi khi chưa có party</span></label>
              </div>
            </div>
            <div class="row">
              <button class="btn sm primary" id="cq-add">Add to Queue</button>
              <span class="muted small">Tin nhắn sẽ được gửi qua clipboard + Ctrl+V như bản gốc</span>
            </div>
          </div>
          <div class="card">
            <div class="card-title"><h3>Hàng đợi</h3><span class="muted small" id="cq-count">0 mục</span></div>
            <div class="table-wrap" style="max-height:260px;overflow-y:auto">
              <table class="tbl"><thead><tr><th>#</th><th>Nội dung</th><th>Trạng thái</th><th></th></tr></thead>
              <tbody id="cq-body"><tr><td colspan="4" class="muted">Queue is empty</td></tr></tbody></table>
            </div>
          </div>
        </div>
      </div>
      <div class="card">
        <div class="card-title"><h3>Kiểm tra Chat Input</h3></div>
        <div class="card-sub">Trước khi gửi chat, bot kiểm tra chế độ chat có đang active không (template dialog_chat_res3). Hãy chắc chắn không có cửa sổ nào che khu vực chat.</div>
        <div class="row">
          <span class="badge" id="chat-sending-badge">Chat Sending: không</span>
          <span class="muted small">Cấu hình: enable_chat_check trong item_processor.ini</span>
        </div>
      </div>
    </div>`;

    const q = (id) => root.querySelector("#" + id);
    const getMsgs = () => (ctx.store.state.snapshot.config.bot.chat.messages || []).map((m) => ({ ...m }));

    q("chat-add-tpl").addEventListener("click", async () => {
      const msgs = getMsgs();
      msgs.push({ enabled: true, message: "", delay: 60, repeat: false, is_party_request: false });
      await ctx.apply("bot", { chat: { messages: msgs } });
    });
    q("cq-add").addEventListener("click", async () => {
      const message = q("cq-msg").value.trim();
      if (!message) {
        toast("Nhập nội dung tin nhắn", "err");
        return;
      }
      try {
        await ctx.api.post("/api/chat/add", {
          message,
          delay: parseFloat(q("cq-delay").value) || 0,
          repeat: q("cq-repeat").checked,
          is_party_request: q("cq-party").checked,
        });
        q("cq-msg").value = "";
      } catch (e) {
        toast(e.message, "err");
      }
    });
    q("chat-add-all").addEventListener("click", async () => {
      const msgs = getMsgs().filter((m) => m.enabled && m.message && m.message.trim());
      if (!msgs.length) {
        toast("Chưa có tin nhắn nào được cấu hình", "err");
        return;
      }
      for (const m of msgs) {
        try {
          await ctx.api.post("/api/chat/add", {
            message: m.message,
            delay: Number(m.delay) || 0,
            repeat: Boolean(m.repeat),
            is_party_request: Boolean(m.is_party_request),
          });
        } catch (e) {
          toast(e.message, "err");
        }
      }
      toast(`Đã thêm ${msgs.length} tin nhắn vào hàng đợi`);
    });
    q("chat-clear").addEventListener("click", async () => {
      try {
        await ctx.api.post("/api/chat/clear", {});
      } catch (e) {
        toast(e.message, "err");
      }
    });

    // template list delegated events
    root.addEventListener("click", async (e) => {
      const del = e.target.closest("[data-msg-del]");
      if (del) {
        const msgs = getMsgs();
        msgs.splice(Number(del.dataset.msgDel), 1);
        await ctx.apply("bot", { chat: { messages: msgs } });
        return;
      }
      const rm = e.target.closest("[data-cq-remove]");
      if (rm) {
        try {
          await ctx.api.post("/api/chat/remove", { index: Number(rm.dataset.cqRemove) });
        } catch (err) {
          toast(err.message, "err");
        }
      }
    });
    root.addEventListener("change", async (e) => {
      const el = e.target.closest("[data-msg-field]");
      if (!el) return;
      const msgs = getMsgs();
      const i = Number(el.dataset.index);
      let val;
      if (el.type === "checkbox") val = el.checked;
      else if (el.dataset.integer === "1") val = parseInt(el.value || "0", 10) || 0;
      else val = el.value;
      msgs[i] = { ...msgs[i], [el.dataset.msgField]: val };
      await ctx.apply("bot", { chat: { messages: msgs } });
    });
    msgHash = "";
    queueHash = "";
    this.update(root, ctx.store.state.snapshot, ctx);
    if (tickTimer) clearInterval(tickTimer);
    tickTimer = setInterval(() => {
      if (document.body.contains(root)) this.update(root, ctx.store.state.snapshot, ctx);
    }, 500);
  },

  destroy() {
    if (tickTimer) {
      clearInterval(tickTimer);
      tickTimer = null;
    }
  },

  update(root, snap) {
    if (!snap) return;
    applyBinds(root, snap);
    const msgs = (snap.config.bot && snap.config.bot.chat && snap.config.bot.chat.messages) || [];
    const h = JSON.stringify(msgs);
    const box = root.querySelector("#chat-templates");
    if (box && h !== msgHash && !box.contains(document.activeElement)) {
      msgHash = h;
      box.innerHTML =
        msgs.length === 0
          ? `<span class="muted small">Chưa cấu hình tin nhắn chat. Nhấn '+ Thêm chat' để thêm.</span>`
          : msgs
              .map(
                (m, i) => `<div style="padding:10px;border:1px solid var(--border-soft);border-radius:10px;background:rgba(255,255,255,0.015)">
              <div class="row" style="margin-bottom:6px">
                <label class="check-row" style="padding:4px 8px"><input type="checkbox" data-msg-field="enabled" data-index="${i}" ${m.enabled ? "checked" : ""} /><span class="check-title">Bật</span></label>
                <label class="check-row" style="padding:4px 8px"><input type="checkbox" data-msg-field="repeat" data-index="${i}" ${m.repeat ? "checked" : ""} /><span class="check-title">Lặp lại</span></label>
                <label class="check-row" style="padding:4px 8px"><input type="checkbox" data-msg-field="is_party_request" data-index="${i}" ${m.is_party_request ? "checked" : ""} /><span class="check-title">Chỉ khi chưa có party</span></label>
                <span class="spacer"></span>
                <button class="btn sm danger" data-msg-del="${i}">Xoá</button>
              </div>
              <div class="row">
                <input class="input" style="flex:1;min-width:180px" data-msg-field="message" data-index="${i}" value="${esc(m.message)}" placeholder="Nội dung tin nhắn" />
                <div class="field" style="width:120px"><input class="input" type="number" data-msg-field="delay" data-index="${i}" data-integer="1" value="${Number(m.delay) || 0}" title="Delay giữa các lần lặp lại (giây)" /></div>
                <span class="muted small">giây</span>
              </div>
            </div>`
              )
              .join("");
    }
    const queue = snap.chat_queue || [];
    const qh = JSON.stringify(queue.map((x) => [x.message, x.repeat, x.is_party_request, x.sending])) + "|" + Math.floor(Date.now() / 500);
    const tbody = root.querySelector("#cq-body");
    if (tbody && qh !== queueHash) {
      queueHash = qh;
      const countEl = root.querySelector("#cq-count");
      if (countEl) countEl.textContent = `${queue.length} mục`;
      tbody.innerHTML = queue.length
        ? queue
            .map(
              (it, i) => `<tr>
              <td class="muted">#${i + 1}</td>
              <td>${esc(it.message)} ${it.repeat ? '<span class="badge">repeat</span>' : ""} ${it.is_party_request ? '<span class="badge">party-only</span>' : ""}</td>
              <td class="muted">${it.sending ? "đang gửi…" : it.remaining > 0 ? `chờ ${it.remaining.toFixed(1)}s` : "sẵn sàng"}</td>
              <td><button class="btn sm danger" data-cq-remove="${i}">Xoá</button></td>
            </tr>`
            )
            .join("")
        : `<tr><td colspan="4" class="muted">Queue is empty</td></tr>`;
    }
    const badge = root.querySelector("#chat-sending-badge");
    if (badge) {
      const sending = snap.coordinator && snap.coordinator.chat_sending;
      badge.textContent = `Chat Sending: ${sending ? "đang gửi" : "không"}`;
      badge.className = "badge " + (sending ? "amber" : "");
    }
  },
};
