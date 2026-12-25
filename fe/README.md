# GoC Lite – Tauri Frontend (`/fe`)

Giao diện desktop Tauri v2 cho backend Python (`/app`). Frontend viết bằng HTML/CSS/ES Modules thuần
(không cần bundler), giao tiếp với backend qua HTTP + SSE ở localhost.

## Cấu trúc

```
fe/
  package.json               # script tauri dev/build (cần @tauri-apps/cli)
  frontend/                  # frontendDist của Tauri
    index.html
    styles.css
    js/api.js                # HTTP client + SSE (fetch stream, có Authorization header)
    js/store.js              # store snapshot/log/connection
    js/ui.js                 # helper form binding, key capture, modal, toast, picker
    js/app.js                # bootstrap, nav, topbar, event handlers
    js/tabs/
      overview.js            # Tổng quan: player, HP/MP/Fury, quái, party, canvas bản đồ thật (.map) + overlay, coordinator flags
      attack.js              # Tấn công: auto flags, target mode, ranges, skills, buffs
      heal.js                # Hồi máu: HP/MP/pet/revive/fill cash shop
      waypoints.js           # Tọa độ/Patrol: list CRUD, waypoints, loop/sweep/goal, working area
      party.js               # Tổ đội: profile party, auto accept, magic word, blacklist/whitelist/priority
      items.js               # Vật phẩm: Item Processor, Shopping, item lists, Item/Quest picker modal
      chat.js                # Chat: templates, Chat Queue, chat check
      autologin.js           # AutoLogin: config, trigger/cancel, packet debug 0x14/0x42
      config.js              # Cấu hình: bot profile CRUD, key binding, sample config guide
      system.js              # Hệ thống: feature status, nguồn packet (bắt gói/nạp frame GoC/raw), log viewer, event giả lập
  src-tauri/
    Cargo.toml
    build.rs
    tauri.conf.json          # Tauri v2 config (frontendDist = ../frontend)
    capabilities/default.json
    icons/                   # 32x32.png, 128x128.png, icon.ico
    src/main.rs
    src/lib.rs               # spawn `python -m app --port 0 --token ...`, đọc GOC_BACKEND_READY,
                             # inject window.__GOC_BACKEND__ trước khi load frontend, kill backend khi thoát
```

## Chạy

### Yêu cầu
- [Rust](https://rustup.rs/) + MSVC Build Tools (để build Tauri)
- [Node.js](https://nodejs.org/) 18+ (cho Tauri CLI) — hoặc dùng `cargo tauri` nếu cài `tauri-cli` toàn cục
- Python 3.10+ với `pip install -r ../app/requirements.txt`

### Dev / build Tauri
```powershell
cd D:\REA\fe
npm install
npm run tauri dev      # phát triển
npm run tauri build    # tạo installer (MSI/NSIS) trong src-tauri/target/release/bundle
```

Khi khởi chạy, `src-tauri/src/lib.rs` sẽ:
1. Tìm thư mục gốc project (có chứa `app/`): ưu tiên env `GOC_ROOT`, rồi `fe/src-tauri/../..`, rồi
   đi ngược từ thư mục executable.
2. Sinh token ngẫu nhiên, chạy `python -m app --host 127.0.0.1 --port 0 --token <token>`
   (có thể chỉ định interpreter bằng env `GOC_PYTHON`, mặc định thử `python`, `python3`, `py -3`).
3. Chờ dòng `GOC_BACKEND_READY {...}` trên stdout (timeout 30s), lấy `url` + `token`.
4. Tạo webview chính với `initialization_script`: `window.__GOC_BACKEND__ = {...};`
   (nếu lỗi: `window.__GOC_BACKEND_ERROR__ = "..."` để frontend hiện banner).
5. Khi cửa sổ đóng/app thoát, `BackendState::drop` sẽ `kill()` tiến trình Python.

### Chạy frontend không cần Tauri (dev nhanh)
```powershell
# Cửa sổ 1
cd D:\REA
python -m app --simulate --port 8765 --token dev

# Cửa sổ 2: serve thư mục frontend bằng HTTP (ES modules không chạy qua file://)
python -m http.server 8798 --directory fe/frontend

# Mở trình duyệt:
# http://127.0.0.1:8798/?api=http://127.0.0.1:8765&token=dev
# (có thể thêm #attack, #heal, #waypoints, #party, #items, #chat, #autologin, #config, #system để mở thẳng tab)
```
Token được lưu vào `localStorage` của trình duyệt sau lần đầu truyền `?token=`.

## Tính năng UI

- **Sidebar** 10 tab (Tổng quan, Tấn công, Hồi máu, Tọa độ, Tổ đội, Vật phẩm, Chat, AutoLogin,
  Cấu hình, Hệ thống) + trạng thái kết nối backend.
- **Topbar**: nút Bắt đầu/Dừng bot, nút Lưu cấu hình, nút **Bắt đầu/Dừng bắt gói tin** (Npcap) nằm
  bên trái nút Lưu cấu hình kèm status ngay bên dưới (`Capture: đang bắt · N gói` / `Capture: dừng`,
  cập nhật live từ snapshot `network`), badge SIMULATE, pill trạng thái cửa sổ game,
  điều phối viên (Critical Mode / Item Management / Quick Quest...), trạng thái bot.
- Mọi thay đổi form tự động lưu ngay qua `POST /api/config/{bot|party|item|general}` (merge từng phần).
- **Key capture**: nút phím mở modal "Bấm phím mới" (ESC huỷ, DELETE xoá phím → 0).
- **Item Selector / Quest Selector**: modal lấy catalog từ `/api/items`, `/api/quests`, hiển thị ảnh
  template thật từ `data/images/...` qua `/api/assets/image`.
- **Canvas bản đồ** ở tab Tổng quan: nền là ảnh PNG giải mã từ map binary `.map` của game (hoặc
  platform fallback), overlay nhân vật/quái/waypoint/vùng hoạt động theo toạ độ world thật
  (`ô × 32`), zoom, nút tải lại và dropdown chọn bất kỳ map nào trong `/api/maps` ("Theo dữ liệu
  game" hoặc chọn tay). Khi chưa có state, bản đồ vẫn hiển thị kèm ghi chú.
  **Kéo thả khung Vùng hoạt động** (thân khung để di chuyển, 4 góc trắng để resize) trực tiếp trên
  canvas → tự lưu `working_min_x/working_min_y/working_max_x/working_max_y` vào config bot.
- **Nguồn dữ liệu packet** ở tab Hệ thống: bật/dừng bắt gói Npcap (BPF mặc định tự dò endpoint
  server của game), nạp frame GoC (`/api/ingest/goc`) hoặc raw TCP payload (`/api/ingest/raw`), xem
  thống kê decoder/ingest/live và packet gần nhất.
- **Live mode**: bật capture trong tab Hệ thống (backend chạy Administrator + Npcap) → quái thật từ
  TCP `0x0038` (slot → spawn entry trong `.prj` của map → template 7 chữ số → tên quái tiếng Việt
  từ `tb_Worldmap.tbl`; state 2 là quái bay; HP hiện tại `u32@64` nhưng không có max HP nên hiển thị `—`),
  nhân vật từ UDP
  `0x0027`, map tự nhận diện từ toạ độ quái (terrains khớp `.map`) và hiển thị nền + chấm quái/NV
  ngay trên tab Tổng quan; chết/dịch chuyển map tự cập nhật.
- **Thông tin nhân vật live** ở tab Tổng quan: Tên/Cấp (từ `data/<slot>_<Name>.oqd` + HUD OCR),
  HP/MP hiện tại/tối đa + thanh %, Fury (Nộ) % — cập nhật từ packet `0x0051` và HUD OCR; EXP hiển thị `—`
  khi chưa có nguồn.
- **Toggle Item Processor** ở tab Vật phẩm (`enable_item_management`, mặc định tắt): bật mới tự chạy
  xử lý vật phẩm khi Start bot; badge hiển thị bật/tắt.
- **Tìm quái / tuần tra** ở tab Tọa độ: checkbox "Bật tìm quái / tuần tra theo waypoints (Patrol)";
  nút "Kích hoạt danh sách đang chọn" cũng tự bật chế độ này. Khi Start bot, backend tự bật packet
  capture và tự focus cửa sổ game.
- **Skill giữ khoảng cách** ở tab Tấn công (trong card Skills): bật/tắt, gán phím, CD, thời gian đứng yên xả skill (mặc định 6s) và hướng xài skill (hướng vào quái vật / hướng ngược lại quái vật). Skill giữ khoảng cách chỉ dùng khi nhân vật ra ngoài vùng hoạt động: bot dừng lại, quay mặt ngược hướng cần đi để vào vùng (hướng ra ngoài) rồi dùng skill ngay khi hết countdown để skill đưa nhân vật vào lại vùng; sau đó đứng yên xả skill 6s theo hướng đã chọn.
- **Chat** ở tab Chat: bật "Bật chat tự động" + thêm template đang bật (nội dung, Delay giây, Lặp lại, Chỉ khi chưa có party) — khi Start bot tin nhắn đầu được gõ trực tiếp vào game (không dùng clipboard), tin `Lặp lại` gửi lại mỗi Delay giây; Chat Queue thủ công vẫn hoạt động song song.
- **Thứ tự khi Start (F10)**: auto chat → buff → vào vùng hoạt động (hoặc dùng skill giữ khoảng cách nếu đang ngoài vùng) → xả skill/đánh quái. Trong lúc chờ auto chat/buff, Combat/Patrol/Loot tạm dừng (`Waiting For Auto Chat` / `Waiting For Buff`).
- **Đánh thường & nhảy** ở tab Tấn công: checkbox "Đánh thường" (`enable_normal_attack`, mặc định
  tắt — chỉ xả skill theo cooldown; cooldown runtime được rút gọn 3.5 lần so với cấu hình để xả skill
  nhanh hơn, vẫn giữ đúng thứ tự skill) và "Cho phép nhảy" (`enable_jump`, mặc định tắt — nhân vật chỉ đi
  trái/phải, không nhảy/nhảy đôi/nhảy xuống kể cả khi đang patrol). Khi bật nhảy, bot so sánh x/y
  và xếp thao tác vào hàng đợi FIFO như bấm tay: quái/nền **phía trên** ưu tiên nhảy đôi (`↑` hai
  lần, double jump) hoặc nhảy cao (`Ctrl + ↑`, high jump) nếu khoảng cách cao/tắt double jump —
  không lấy nhảy đơn làm chính, thất bại tự chuyển `Ctrl + ↑`; quái/nền **phía dưới** ưu tiên
  `Ctrl + ↓` (tụt nền) thay vì đi vòng bậc thang. Có thể đánh khi đang nhảy nếu bật
  `allow_attack_while_jumping`; nếu sau 10s không tới được mục tiêu sẽ tạm bỏ qua mục tiêu đó.
- **Hồi máu / Biến về (HP Heal)** ở tab Hồi máu: 3 slot HP Heal 1/2/3; **HP Heal 3 là nút Biến về**
  (`hp_heal3_*`), ưu tiên cao nhất và chỉ bấm đúng 1 lần mỗi phiên Start bot khi HP <= ngưỡng.
- **Hồi mana (MP Heal)** ở tab Hồi máu: 3 slot độc lập MP Heal 1/2/3 (bật/tắt, phím, ngưỡng %);
  slot có ngưỡng thấp hơn được ưu tiên, cùng ngưỡng thì MP Heal 3 > MP Heal 2 > MP Heal 1.
- **Khóa map (Lockmap)** ở tab Tấn công: checkbox "Khóa map hiện tại (trở về map cũ)"
  (`return_to_previous_map`). Khi Start bot sẽ lấy map hiện tại làm lockmap; nếu bị dịch chuyển sang
  map khác, bot dừng đánh, xoá state map/quái cũ, tự đi về cổng entry và bấm ↑/↓ để quay lại map khóa
  (trạng thái hiển thị cạnh thông tin map ở tab Tổng quan: `Lockmap: <key>` / `(đang quay về)`).
  Combat bị kẹp trong working area nên không đuổi quái lao ra portal.
- **Đọc map / tìm đường thông minh (port navigation GoC mới nhất)**: backend dùng heightfield thật
  từ `profile[32]` của `.map`, mô phỏng vật lý nhảy thường/nhảy đôi/`Ctrl+↑`/rơi/`Ctrl+↓` để dựng
  graph (giống `PathFinder` trong `GhostCore.dll`), xác định tầng nhân vật và tầng mục tiêu (hiển
  thị `Tầng NV: ...` / `Quái tầng: ...` cạnh thông tin map ở tab Tổng quan). Nếu khác tầng với
  quái đất, bot bắt buộc tự leo/nhảy/tụt nền để tới cùng tầng rồi mới đánh; quái hợp lệ gặp trên
  đường sẽ bị đánh trước khi đi tiếp. Bot có thể **vừa di chuyển vừa xài skill** (khi patrol đang
  giữ hướng chạy, khi lùi giữ khoảng cách hoặc khi nhảy).
- **Auto Focus game** (`auto_focus`, bật mặc định ở tab Tấn công): trong lúc bot chạy, nếu cửa sổ
  game mất focus sẽ tự focus lại sau ~1s (bỏ qua khi bạn đang bấm trong cửa sổ GoC Lite).
- **Thu nhỏ / hiện lại FE theo trạng thái auto (F10)**: khi bot bắt đầu chạy (treo auto) cửa sổ
  GoC Lite tự thu nhỏ xuống taskbar để lộ cửa sổ game; khi bot dừng (F10 hoặc API stop) cửa sổ tự
  hiện lại đầy đủ nhưng **nằm sau cửa sổ game** (`ShowWindow(SW_SHOWNOACTIVATE)` +
  `SetWindowPos` đặt ngay dưới HWND game đang foreground, fallback tìm cửa sổ `GhostOnlineVTC`)
  và **không cướp focus** khỏi game. Thực hiện bằng 2 command Tauri `minimize_main_window` /
  `restore_main_window`; frontend theo dõi `bot_running` từ snapshot SSE.
- **Sửa lỗi bản đồ/vùng hoạt động tự load lại**: tab Tổng quan chỉ gửi 1 request lấy metadata/ảnh map
  tại một thời điểm, không còn bị SSE snapshot (5 lần/s) tạo request trùng huỷ request cũ khiến map
  và khung vùng hoạt động nhấp nháy/tải lại liên tục; khi chuyển map (backend tạm xoá `map_key` để
  nhận diện map mới) giao diện giữ bản đồ cũ và chỉ tải map mới **đúng 1 lần** khi có key mới, không
  xoá/tải lại vùng hoạt động.
- **Bỏ qua quái bay** (`ignore_fly_monster`): quái live đứng cao hơn nền > 60u được đánh dấu
  `FLY` ở tab Tổng quan; khi bật sẽ bỏ qua các quái này. Quái đất không bị nhảy đánh khi đang đánh;
  bot chỉ dùng đòn nhảy khi mục tiêu là quái bay hoặc khi di chuyển lên nền cao hơn.
- **Chọn loại quái theo tên** ở tab Tấn công: dropdown lấy các loại quái đang có trên map
  (`NgạQuỷ`, `QuỷLửaVương`, `QuỷNhânNgưu`, …) kèm số lượng, lưu vào `monster_filter`; tab Tổng quan
  hiển thị tên quái thật thay vì mã template.
- **Log viewer** (tab Hệ thống) nhận log realtime qua SSE, lọc theo level + bảng trạng thái từng feature.
- **Deep link** qua hash URL (`#items`, `#party`...) để mở nhanh tab.
- Không có màn hình đăng nhập / gói cước / Telegram / EULA — đúng phạm vi "bỏ chức năng tài khoản".
