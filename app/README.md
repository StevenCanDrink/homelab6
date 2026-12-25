# GoC Lite – Python Backend (`/app`)

Bản viết lại (reimplementation) của **GoC – Ghost Online Client** (go_client.exe / GhostCore.dll)
trên nền Python + giao diện Tauri. **Toàn bộ chức năng tài khoản đã được bỏ**:

| Đã bỏ | Ghi chú |
|---|---|
| Đăng nhập / Đăng ký / Quên – đổi mật khẩu / OTP | không còn HTTP /api/login, /api/register, /api/account/* |
| EULA, license / thời hạn gói | không còn màn hình EULA, "Bản quyền: còn ..." |
| Gói cước, thanh toán QR, coupon, gia hạn | không còn /api/plans, /api/payment/*, /api/coupons/* |
| Telegram (liên kết QR, thông báo, remote command) | không còn /api/telegram/*, các cờ notify_telegram_* |
| Kết nối server GoC (ProtocolHandler/TCP tới login.chamthoi.com), WinSparkle update | thay bằng trạng thái local + simulator khi cần test |

Tất cả phần còn lại của GoC được giữ nguyên chức năng: auto combat, skill/buff, heal HP/MP/pet,
loot, waypoints/patrol, party automation, item processor, quick quest, shopping, fill cash shop,
revive pet, captcha solver, auto login / auto avatar, hotkeys, focus monitor, chat queue,
cấu hình bot/party/patrol/item_processor/safeplace + profile management, thư viện template OpenCV.

## Cấu trúc

```
app/
  __main__.py            # python -m app  → HTTP/SSE API server (in GOC_BACKEND_READY ...)
  config.py              # ConfigStore + đọc/ghi đúng định dạng INI của GoC
  events.py              # EventBus (SSE) + ring log handler
  paths.py               # resolve data/images/..., template .spr/0.png
  core/
    threads.py           # StoppableThread
    coordinator.py       # ExecutionCoordinator (FeaturePriority, critical mode, captcha timing)
    context.py           # AppContext dùng chung
  winapi/
    user32.py            # ctypes bindings Win32
    input.py             # InputManager (SendInput, dry-run, fast key release loop, chuột, clipboard chat)
    capture.py           # ScreenCapture (GDI BitBlt/PrintWindow → ảnh BGR)
    window.py            # WindowFocusMonitor (poll + debounce + listeners + focus)
    hotkeys.py           # RegisterHotKey toàn cục trong message loop riêng
    process.py           # Toolhelp32 process list, tìm HWND theo process, taskkill
  vision/
    template.py          # OpenCV template matching, RGB/color verify, OCR bitmap-font, FontAtlasOCR (Pillow), debug ảnh
  game/
    state.py             # GameStateStore: PlayerState, MonsterInfo, PartyMember, event hooks (chat/pet die/map...)
    controllers.py       # CombatController, HealController, BuffController, LootController
    pathfinder.py        # PathFinder: platform graph A*, tile A*, simulate jump, stuck detection
    navigator.py         # PlatformNavigator: đọc map → graph nền + dây leo (marker type 4), đường đi jump/double_jump/fall/rope
    map_decoder.py       # giải mã map binary .map của Ghost Online (36-byte cell, 2 layer) → platforms/markers + render PNG
    map_service.py       # MapService: tìm file .map trong thư mục game / GOC_MAP_DIR / maps/, cache, ingest map từ packet, identify_map
    hud_ocr.py           # OCR HUD pixel-font: HP/MP/max, Level, Fury% (1024x768)
    live_hud.py          # LiveHudReader thread + discover_character_name từ data/<slot>_<Name>.oqd
    simulator.py         # SimulationSource (--simulate): dữ liệu demo + input dry-run
  features/
    base.py              # Feature / VisionFeature
    inventory.py         # InventoryHelper dùng chung (mở kho, chọn tab, tìm item, dialog OK, nhập số lượng)
    layout.py            # ROI/điểm cấu hình qua layout.json
    item_processor.py    # ItemManagementFeature (used/trash/drop/color verify, scroll, debug)
    item_buff.py         # ItemBuffFeature (buff icon check, cycle 1 giờ)
    fill_cashshop.py     # FillCashShopHpFeature (HP/MP cash shop)
    revive_pet.py        # RevivePetFeature (equip pet, stance TANK, heal pet)
    quest.py             # QuestFeature (Quick Quest, VGO radio, catalog UI)
    shopping.py          # ShoppingFeature (SafePlace, mở shop, mua đúng số lượng, kho đầy, log_shopping.txt)
    party.py             # PartyFeature (auto accept, magic word, whitelist/blacklist/priority, OCR, share)
    captcha.py           # CaptchaFeature (critical mode, OCR captcha, gõ phím, retries/timeout)
    auto_login.py        # AutoLoginFeature (state machine 10+ stage + Change Character/avatar)
    patrol.py            # PatrolController (waypoints, loop/ping-pong, Sweep/KillAll)
    chat.py              # ChatManager (queue, delay/repeat/party-request, chat input check)
    recovery.py          # RecoveryFeature (giữ chỗ cho parity)
  net/
    packet_capture.py    # Npcap (wpcap.dll): tự chọn adapter theo default route IP, Ethernet/IPv4/TCP/UDP, reassembly TCP
    game_packet_decoder.py  # framing TCP game (header 6 byte, batch 0x81, sự kiện 0x14/0x38/0x42/0x51/0x73D/0x5B)
    live_protocol.py     # decoder protocol live VTC: TCP 0x0038 entity 96B, 0x0051 HP/MP, UDP 0x0027/0x002a vị trí NV
    goc_protocol.py      # decoder message GoC logic: 0x11 GameState, 0x16 MonsterUpdate, 0x61 MapBinaryData, 0x40 MapSegment...
  api/
    server.py            # REST + SSE + asset/map image server (127.0.0.1, Bearer token, CORS cho Tauri)
  services/
    application.py       # ApplicationService: wiring, start/stop bot, hotkeys, snapshot, ingest state/map, live capture
  tests/
    test_backend.py      # 25 unit + integration tests
    test_map_net.py      # 49 tests: map decoder, packet framing, GoC/live protocol (entity, HPMP, UDP), HUD OCR, identify map, capture ưu tiên BitBlt, loot key an toàn, party scan 1 capture, lockmap/warp detection + quay về (bỏ qua dao động nhảy thường, xác nhận warp deferred, teleport trong cùng map không reload), kẹp vùng hoạt động, nhảy lên quái phía trên, PlatformNavigator (nền/dây leo/jump/fall/drop_down, lộ trình t14_s8 từ ảnh), combat tự tìm đường + đánh quái gặp trên đường, phát hiện quái bay live + ignore_fly, không nhảy đánh quái đất, xác định tầng NV/mục tiêu + chỉ đánh khi cùng tầng (kể cả tầng dưới → Ctrl+Down rơi xuống) + fallback di chuyển trực tiếp, auto focus controller, ingest + API
  requirements.txt
```

## Chạy backend

Yêu cầu: **Python 3.10+ trên Windows** (các hàm Win32 dùng `ctypes`; trên hệ điều hành khác chạy được
ở chế độ `--simulate`/`--dry-run`).

```powershell
cd D:\REA
pip install -r app/requirements.txt      # opencv-python, numpy, Pillow (tùy chọn nhưng cần cho vision)
python -m app --simulate                  # chế độ demo: state mô phỏng + input dry-run, port 8765
```

Các tùy chọn CLI:

| Flag | Ý nghĩa |
|---|---|
| `--host` (default `127.0.0.1`) / `--port` (default `8765`, `0` = random) | địa chỉ API nội bộ |
| `--token TOKEN` | Bearer token cho API (mặc định tự sinh random) |
| `--no-auth` | tắt token (chỉ localhost) |
| `--simulate` | dùng `SimulationSource` + `InputManager` dry-run |
| `--dry-run` | không gửi phím/chuột thật ra OS (vẫn mô phỏng logic) |
| `--root DIR` | thư mục gốc chứa `data/`, `configs/`, `patrol/` (mặc định là repo root) |
| `--no-console-log` / `--log-level DEBUG` | điều khiển log |

Khi sẵn sàng, backend in ra stdout một dòng:
`GOC_BACKEND_READY {"url": "http://127.0.0.1:<port>", "token": "...", ...}`.
Tauri shell đọc dòng này để nạp `window.__GOC_BACKEND__` cho frontend.

### Chế độ thật (live)

```powershell
python -m app                 # cần chạy quyền Administrator để SendInput/RegisterHotKey vào game elevated
```

Những gì cần cho live mode:
- Game GhostOnlineVTC đang mở; tên cửa sổ lấy từ `item_processor.ini [AutoLogin] al_game_window`.
- OpenCV + numpy (bắt buộc cho các feature dùng nhận diện ảnh) và Pillow (OCR tên party bằng `WOD.ttf`).
- `layout.json` (tùy chọn) chứa ROI cho từng độ phân giải — xem bên dưới.
- Bản đồ: `MapService` tự tìm và giải mã file `.map` của game (cùng định dạng map binary GoC nhận qua
  packet type `0x61`) trong `GOC_MAP_DIR`, `<root>/maps`, `<root>/data/Map`,
  `C:\VTCZone\Games\Ghost_Online_PC_VTC\data\Map`, `C:\Mgame\Common\Map`; hoặc nhận map binary
  (raw/gzip) qua `POST /api/map/<key>/ingest`; hoặc tự nhận diện từ toạ độ quái live
  (`MapService.identify_map`). Khi map thay đổi, các platform giải mã được tự nạp vào `PathFinder`
  (`ctx.extra["maps"]`, `ctx.extra["pathfinder"]`).
- State (nhân vật/quái): `ApplicationService.ingest_goc_frame()` giải mã frame GoC logic
  (`0x11` GameState, `0x16` MonsterUpdate, `0x61` MapBinaryData, `0x40` MapSegment) và cập nhật
  `GameStateStore`; đẩy vào qua `POST /api/ingest/goc` (hex/base64, FE tab Hệ thống cũng có ô nạp).
- **Live capture (Npcap)** — đã giải mã được protocol thật của Ghost Online VTC (bắt bằng Npcap,
  chạy backend bằng quyền Administrator):
  - `start_packet_capture()` tự lấy PID của cửa sổ game (`al_game_window`), đọc `netstat` để lấy
    endpoint server (`103.82.30.61:15101`, `103.82.30.35:15112`...), tự chọn adapter theo IP của
    default route (ví dụ Wi-Fi `10.10.28.116`) và đặt BPF `(host ...) and (tcp or udp)` — tránh nhiễu
    từ ứng dụng khác dùng cùng dải port.
  - **Entity/quái** (TCP server→client, frame trực tiếp `magic 0x0105`):
    `opcode 0x0038`, length 96 byte, gửi vòng quanh các slot (~8 gói/s):
    `state@12` (0 idle, 1 moving, 2 bay/đi tới điểm đến, 3/6/7 chiến đấu, 9 xoá slot),
    `slot@16`, `u16 x@32`, `u16 y@34` (riêng state 2: vị trí hiện tại `x@20, y@22`,
    vị trí trước `x@32, y@34`), `u32 hp@64` (HP hiện tại của quái), `uid@88`, `kind@92`.
    State 9 → xoá quái khỏi slot; các state còn lại → upsert (state 2 đánh dấu quái bay).
    Frame **không chứa template id**: slot N tương ứng spawn entry N trong
    `data/Project/<map>.prj` của map hiện tại → template 7 chữ số (ví dụ `1014603`, digit 1..4
    là level) → tên tiếng Việt đối chiếu từ `zVietnam/Chart/tb_Worldmap.tbl`
    (`game/monster_data.py`, fallback `game/monster_names.json`; ví dụ `1014603 = YabiTrắng`,
    `1014703 = QuỷHắcÁc`, `1014704 = QuỷXửTrảmĐỏ`, `1005601 = NgạQuỷ`,
    `1005701 = QuỷLửaVương`, `1005901 = QuỷNhânNgưu`).
  - **Người chơi** (UDP client→server tới port 15199): `opcode 0x0027` (48 byte): float `x@16`,
    `y@20`, `moving@24`, facing byte `@28` (0x01 phải, 0xff trái); `opcode 0x002a` (40 byte):
    float `x@20`, `y@24` (nhảy/action). Cập nhật thẳng vào `GameStateStore.player`.
  - **HP/MP** (TCP server→client, batch `0x81` chứa nested frame `mat 0x0105, opcode 0x0051`, 24 byte):
    u32 `hp@12`, u32 `mp@16` (subtype byte `@11`: `0x0b` = HP+MP hợp lệ, `0x04` = chỉ HP).
  - **HUD OCR** (`game/hud_ocr.py`, `game/live_hud.py`): đọc HUD pixel-font 1024×768 để lấy HP/MP
    hiện tại + tối đa, Level và thanh Fury (đo % vạch đỏ dưới thanh MP → `fury/100`); tên nhân vật
    lấy từ file game `data/<slot>_<Tên>.oqd` (fallback `UserData/<Tên> - *.gso`), có thể override
    thư mục game bằng `GOC_GAME_DIR`. Thread `live-hud` chạy ở live mode, cập nhật Overview đầy đủ
    (Tên, Cấp, HP/MP/Fury + thanh %, vị trí, map, quái).
  - **Tự nhận diện map**: khi có ≥8 slot quái, `MapService.identify_map()` dò toàn bộ file `.map` xem
    điểm (x,y) có nằm trên bề mặt địa hình không (sai số ±6, cần ≥60% điểm khớp và map tốt nhất
    cách map nhì ≥25%). Map duy nhất khớp sẽ được set làm `state.map_key`, tự nạp ảnh nền + sync
    PathFinder (ví dụ thực tế: 32/32 điểm khớp `t14_s8` – LongLâmCốc, runner-up chỉ 8 điểm).
  - **Tên quái**: slot live → spawn entry trong `data/Project/<map>.prj` (tên Hàn + template
    7 chữ số) → tên tiếng Việt từ `tb_Worldmap.tbl` (`game/monster_data.py`, bảng fallback
    `game/monster_names.json`). Quái bay (state 2) được đánh dấu `is_fly` và không dùng để
    nhận diện map. Tab Tấn công có dropdown "Chọn loại quái (theo tên)" lấy từ quái đang có
    trên map, lưu template id vào `monster_filter` (đã thêm vào `DEFAULT_BOT` để
    `POST /api/config/bot` lưu được, không bị reset về 0) để lọc đánh. Vùng hoạt động
    (`working_min_x/y`, `working_max_x/y`) kéo thả trực tiếp trên bản đồ Tổng quan.
  - **Giới hạn còn lại**: protocol chỉ gửi HP hiện tại của quái (không có max HP/EXP nên UI vẫn
    hiện `—`); các gói XIGNCODE/không rõ (0x0342/0x03a0/0x004a/0x003f...)
    được bỏ qua; `Game.exe` bị pack + XIGNCODE bảo vệ nên không đọc memory. HUD OCR giả định client
    1024×768 như game gốc; Fury là % đo từ thanh HUD (max 100). Nếu game kết nối lại tới IP mới, bật
    lại capture để dò endpoint mới.
  - Ở `--simulate`, `SimulationSource` cung cấp dữ liệu mẫu để thử UI/luồng điều khiển.
  - Vẫn hỗ trợ nạp thủ công frame GoC logic qua `/api/ingest/goc` và raw packet qua `/api/ingest/raw`.

### Định dạng map binary & frame GoC (đã reverse-engineer)

Map binary (sau khi giải nén gzip nếu có):

```
u32 width, u32 height
layer0[width*height] + layer1[width*height]   # mỗi cell 36 byte, column-major idx = x*height + y
cell: u16 tile_id | u8 type | u8 profile[32] | u8 reserved
      type: 0/255 = trống, 1/2 = địa hình, 4/5/6/7 = marker/object
      profile[p] = độ cao bề mặt (<=32 hợp lệ, 255 = khoảng trống)
```

Cell rộng `32.0` đơn vị world (trùng toạ độ waypoint/người chơi trong game). Platform = một đoạn
ngang các cell địa hình liên tiếp trên cùng hàng; `y = row*32 + median(profile hợp lệ)`.

Frame GoC logic (`ProcessIncoming` dispatch theo `frame[0]`, little-endian):

| Type | Tên | Layout chính |
|---|---|---|
| `0x11` (17) | GameState | `[1..4]` sessionId, `[5..8]` hp, `[9..c]` maxHp, `[d..10]` mp, `[11..14]` maxMp, `[15..18]` fury, `[19..1c]` maxFury, `[1d..20]` float x, `[21..24]` float y, `[25]` isMoving, `[26]` int8 dir, `[27]` int8 avatarState, `[28..29]` u16 avatarDuration, `[2a..2b]` u16 monsterCount + count×29 byte |
| `0x16` (22) | MonsterUpdate | các int32/u16 theo offset đã giải mã; tên dài `nameLen` tại `[32..33]`, tên từ `[34]`; field `+0x67` trong struct là cờ boss (suy từ tên) |
| `0x61` (97) | MapBinaryData | `[1..2]` u16 keyLen, key, u32 dataLen, data (gzip/raw `.map`) |
| `0x40` (64) | MapSegmentData | key + segments (header 27 byte, points 25 byte) |
| — (raw TCP) | Raw game frame | header `<u16 header, u16 opcode, u16 length>`; opcode `0x81` batch dài `length+12`, nested từ offset 13 |

Ví dụ nạp frame GoC (PowerShell, token `dev`):

```powershell
$frame = "11..."   # hex hoặc base64 của frame logic
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8765/api/ingest/goc `
  -Headers @{ Authorization = "Bearer dev" } -ContentType "application/json" `
  -Body (@{ frame = $frame } | ConvertTo-Json)
```

## Cấu hình & định dạng file (tương thích GoC)

Các file được đọc/ghi ngay tại thư mục gốc project (giữ nguyên tên/key gốc):

- `config.ini` – `[General] language, last_bot_config, last_party_config`
- `configs/bot_*.ini` – `[Bot]`, `[Heal]`, `[Patrol]`, `[KeyConfig]`, `[Chat]` (kèm `skill_N_*`, `buff_N_*`, `chat_N_*`)

> Tốc độ xả skill: `CombatController._choose_skill` nhân cooldown runtime với `SKILL_COOLDOWN_SCALE = 1 / 3.5`
> (`SKILL_CAST_SPEEDUP = 3.5`, tối thiểu `0.08s`) nên nhịp xả skill nhanh hơn khoảng **3.4 lần** so với
> giá trị `skill_N_cooldown` trong config (ví dụ C=1, X=2, Z=2, N=1 → thực tế 0.286 / 0.571 / 0.571 / 0.286s,
> ~10 skill/giây, tick combat 40 FPS để không bị nghẽn). Thứ tự tuần tự C→X→Z→N vẫn giữ nguyên, chỉ chờ
> cooldown đã rút gọn; chế độ không tuần tự cũng nhanh tương ứng.
- `configs/party_*.ini` – `[Party]`
- `item_processor.ini` – `[General]` (có công tắc tổng `enable_item_management=false` mặc định tắt —
  bật trong tab Vật phẩm để bot tự chạy Item Processor khi Start; tắt để không tự mở kho), `[Shopping]`, `[Detection]`, `[Items]`, `[AutoLogin]`
- `safeplace.ini` – `[Maps] <map_key>=x, y`
- `patrol/<map_key>.ini` – `[List:<tên>]` + `working_min_x/max_x/min_y/max_y`, `use_attack_range`, `attack_on_move`, `<i>_x`, `<i>_y`, `<i>_dwell`
- `layout.json` (mới, tùy chọn) – ROI/điểm cho vision, ví dụ:

```json
{
  "inventory_grid": [420, 180, 420, 430],
  "shop_items": [160, 200, 520, 360],
  "captcha_dialog": [340, 180, 600, 260],
  "captcha_text": [430, 250, 220, 48],
  "captcha_refresh_button": [880, 390],
  "channel_points": [[320, 260], [320, 288], [320, 316]],
  "channel_row_height": 24,
  "character_row_height": 86,
  "shop_buy_button": [560, 560],
  "drop_point": [1240, 360],
  "pet_stance": [900, 40, 350, 150],
  "buff_icon": [820, 40, 60, 60],
  "cash_shop_hp_bar": [120, 140, 160, 22],
  "cash_shop_mp_bar": [120, 176, 160, 22]
}
```

Giá trị `null`/không khai báo = tìm trên toàn bộ ảnh capture (hoặc feature chờ cấu hình ROI đó).

## API chính (localhost, cần `Authorization: Bearer <token>`)

| Method & path | Chức năng |
|---|---|
| `GET /api/health` | health check không cần auth |
| `GET /api/state` | snapshot đầy đủ: config, state, coordinator, features, patrol, chat_queue, window, hotkeys, input_actions, logs |
| `GET /api/events` | SSE: `event: state` (snapshot), `event: log` |
| `POST /api/bot/start|stop|toggle` | bật/tắt bot |
| `POST /api/config/bot|party|item|general` | cập nhật cấu hình (merge theo section) |
| `POST /api/profiles/{bot|party}/{save|load|rename|delete}` | quản lý profile |
| `GET /api/patrol/<map>` · `POST /api/patrol/<map>/{list|add-current|waypoints|delete-waypoint|activate|delete-list|rename-list}` | waypoints/patrol |
| `POST /api/safeplace` | đặt SafePlace tại vị trí hiện tại (hoặc x,y truyền vào) |
| `POST /api/features/<name>/trigger` | `item_management`, `shopping`, `quick_quest`, `item_buff`, `fill_cashshop`, `revive_pet`, `auto_login`, `captcha`; `auto_login/cancel` để huỷ |
| `POST /api/party/scan|invite|chat` | quét OCR, thêm hàng đợi mời, mô phỏng chat đến (magic word) |
| `GET /api/chat/queue` · `POST /api/chat/add|remove|clear` | chat queue |
| `GET /api/quests` · `GET /api/items?category=` · `GET /api/sample_config` | dữ liệu cho Item/Quest picker + guide |
| `GET /api/assets/image?path=...&token=...` | serve ảnh template trong `data/images`, `data/players`, `data/guide`, `data/font` |
| `GET /api/maps` | danh sách map tìm thấy/đã ingest + map hiện tại của state |
| `GET /api/map/<key>` | metadata map đã giải mã (kích thước, world size, platforms, markers, image_url); đồng bộ PathFinder |
| `GET /api/map/<key>/image?token=...` | ảnh PNG địa hình render từ map binary (nhận `?token=` như asset) |
| `POST /api/map/<key>/ingest` · `POST /api/maps/ingest` | nạp map binary raw/gzip/envelope (hex hoặc base64 trong JSON `data`/`data_hex`) |
| `POST /api/ingest/goc` | nạp 1 hoặc nhiều frame GoC logic (`frame`/`frames`: hex hoặc base64) → cập nhật state/map |
| `POST /api/ingest/raw` | nạp payload TCP thô của khung game (`data` hex/base64, `direction` server/client) |
| `POST /api/capture/start` · `POST /api/capture/stop` · `GET /api/network` | bật/tắt bắt gói Npcap: tự dò PID/endpoint của game, chọn adapter theo default route, BPF `(host ...) and (tcp or udp)`; trả về endpoint, decoder/ingest/live stats |
| `POST /api/window/focus` | focus cửa sổ game |
| `POST /api/event/{captcha|char_selected|game_entered|disconnect|pet_die|player_dead}` | bơm sự kiện packet giả lập/gỡ lỗi |
| `POST /api/shutdown` | tắt backend |

## Feature parity (GoC → GoC Lite)

| Chức năng GoC | File | Trạng thái |
|---|---|---|
| Auto attack, target mode, skills, buff skills, fury, loot, face/jump/backing/lazy | `game/controllers.py` | ✅ **Thứ tự khi Start (F10)**: 1) **auto chat** — gửi xong các template đang bật (mỗi template 1 lần) → 2) **buff** — cast lần lượt tất cả buff enabled → 3) **vào vùng hoạt động** — quay về vùng (hoặc dùng keep-distance skill nếu bật) → 4) **hoạt động xả skill/đánh**; Combat/Patrol/Loot tạm đứng chờ (`Waiting For Auto Chat` / `Waiting For Buff`) trong lúc chat/buff; chạy live với quái từ packet (HP chưa biết vẫn được chọn làm mục tiêu); Start bot tự bật capture + tự focus cửa sổ game; xả skill C/X/Z/N theo cooldown; `enable_normal_attack=false` mặc định (không đánh thường khi hết skill), `enable_jump=false` mặc định (chỉ đi trái/phải, không nhảy kể cả patrol); khi bật `enable_jump`, quái phía trên sẽ được nhảy lên theo 3 mức: bước nhỏ → bấm ↑ một lần, cao hơn chút (≤135u) → bấm ↑ hai lần (`double_jump`, nếu tắt thì dùng Ctrl+↑), cao (≤300u) → giữ Ctrl + ↑ (`high_jump`); throttle 0.55s, đánh khi nhảy nếu bật `allow_attack_while_jumping`; di chuyển combat bị kẹp trong working area để không đi lạc vào portal; Loot key trùng phím Nhảy/Đánh/Kỹ năng/Buff/Heal bị bỏ qua kèm cảnh báo log (tránh bấm Ctrl nhảy liên tục); **Buff**: ép cast lại toàn bộ buff ngay khi bấm Start (F10) và không mang cooldown cũ sang phiên mới; cast lần lượt từng buff cách nhau 0.45s (không bấm dồn cùng tick), Combat nhường slot cast ~0.15s sau đòn đánh để game không nuốt phím buff rồi chờ 0.25s sau buff mới xả skill; sửa bảng buff trong UI khi đang chạy sẽ làm mới timer để buff mới/enabled cast ngay |
| Heal HP/MP nhiều mức (HP1-3, MP1-3), pet heal | `game/controllers.py` | ✅ hỗ trợ slot đánh số động (`hp/mp_heal1..N`, `mp/mp_heal1..N`); **HP Heal 3 là nút Biến về** (`hp_heal3_enabled/key/keycode/trigger`): ưu tiên cao nhất, chỉ bấm đúng **1 lần** mỗi phiên Start bot khi HP <= ngưỡng (reset khi Start), sau đó HP1/HP2 tự bấm bình thường; **MP Heal 3** (`mp_heal3_enabled/key/keycode/trigger`) chọn theo ngưỡng thấp nhất thỏa mãn, cùng ngưỡng ưu tiên slot số cao hơn (heal3 > heal2 > heal1), bỏ qua slot có keycode=0, log `[Heal]`/`[Heal] Return` khi bấm |
| Bỏ qua quái bay (`ignore_fly_monster`) | `services/application.py`, `game/controllers.py` | ✅ live: quái không đứng trên mặt nền thật (`platform_at` exact heightfield, tolerance 8u, margin 24u) được đánh dấu `is_fly` (tính lại khi map nhận diện xong và mỗi lần entity update) — bắt cả quái bay lơ lửng thấp ~30u trên nền như map `t49_s2` (heuristic cũ >60u bỏ sót); `ignore_fly_monster` bỏ qua khi chọn mục tiêu + patrol; quái đất không còn nhảy đánh, chỉ nhảy đánh khi mục tiêu thực sự là quái bay; quái ở nền cao hơn được leo/nhảy lên nền trước khi đánh |
| Return to origin / lock map (previous map) | `game/controllers.py` | ✅ LazyMode: quay về vị trí mốc. `return_to_previous_map`: khi bấm Start lấy map hiện tại làm **lockmap**; phát hiện dịch chuyển map qua bước nhảy toạ độ UDP (hoặc map identification), xoá quái/map cũ ngay, tạm dừng combat/patrol rồi tự đi về cổng entry (quét ±140 quanh điểm spawn, bấm lên/xuống) để quay lại map khóa; trở về đúng map khóa (qua map identification hoặc vị trí cổng cũ) thì tự resume |
| Pathfinding platform/tile A*, stuck | `game/pathfinder.py` | ✅ engine + unit tests; platform lấy tự động từ map binary giải mã |
| Đọc map thông minh / tự tìm đường (nhiều tầng) | `game/navigator.py`, `game/controllers.py` | ✅ **Ported PathFinder từ bản GoC mới nhất** (`C:\Program Files\ZTeam\GoC\GhostCore.dll`): đọc heightfield thật từ `profile[32]` của từng ô map (32×32, cột `x*height+y`), `GetRawAttr`/`GetHeightAt` ưu tiên layer/type giống bản gốc; dựng cạnh bằng **mô phỏng vật lý** (`SimulateMove`/`SimulateDoubleJump`): dt 0.05s, gravity +120/tick (2400u/s²), đi bộ 360u/s, rơi 288u/s, nhảy thường vy=-800, nhảy cao Ctrl+↑ vy=-1440, double jump reset vy tại đỉnh; trạng thái đầu nhảy = cao độ nền −33 như bản gốc, rơi từ nền, `drop_down` (Ctrl+↓) bắt đầu dưới mặt nền +2 và bỏ qua nền nguồn; marker type 4/5/6 chặn quỹ đạo, terrain type 2 chặn khi bay lên, type 1 là nền một chiều; cạnh gồm `jump`, `double_jump`, `high_jump`, `fall_left/right`, `drop_down`, `rope_up/down` (dây marker type4, chi phí cao hơn nhảy để ưu tiên nhảy khi tới được), kèm `land_y` chính xác và waypoint quỹ đạo; `platform_at`/`floor_at` khớp mặt nền theo profile thật; **platform được gom theo contour heightfield liên tục từng pixel** (dốc đổi row trong cùng ô map vẫn là một tầng, không bị tách thành nhiều platform như gom theo row ô); `CombatController` chạy 40 FPS, xác định tầng nhân vật + mục tiêu (log `[Nav] Tầng: ...`, snapshot `navigation`), bắt buộc tới cùng tầng (quái đất) trước khi đánh, tự tính lại khi đáp nhầm nền, bỏ qua bước lỗi 20s, fallback trực tiếp khi graph không có đường; map `t14_s8` (4300,972) → (3061,938) đi double jump qua contour thật; **vừa di chuyển vừa xài skill** (Patrol không còn `stop_move` khi đánh, backing-away/jump-attack giữ phím di chuyển) |
| Auto Focus game (`auto_focus`, mặc định bật) | `game/controllers.py` (`AutoFocusController`) | ✅ khi bot chạy mà cửa sổ game mất focus sẽ tự focus lại (throttle 1s, bỏ qua khi foreground là cửa sổ GoC Lite để không cướp focus lúc đang thao tác UI); tắt được bằng checkbox tab Tấn công |
| Waypoints / Patrol (loop, ping-pong, Sweep/KillAll, goal %, working area) | `features/patrol.py` | ✅ lưu/đọc file GoC; nút "Kích hoạt danh sách" tự bật `patrol_use_waypoints`; có checkbox bật/tắt tìm quái theo waypoints; quái live HP chưa biết vẫn tính là còn sống |
| Party: auto accept, magic word, blacklist/whitelist/priority/leader, OCR scan, share 5 người | `features/party.py` | ✅ (OCR cần Pillow + WOD.ttf + layout ROI) |
| Item processor: trash/drop/use fragment/color verify, scroll, dialog OK, input số lượng | `features/item_processor.py` | ✅ (có toggle tổng `enable_item_management`, mặc định tắt; ROI qua layout.json) |
| Item buff | `features/item_buff.py` | ✅ |
| Fill cash shop HP/MP | `features/fill_cashshop.py` | ✅ (cần ROI đọc thanh %) |
| Revive pet | `features/revive_pet.py` | ✅ |
| Quick Quest (+ VGO radio) | `features/quest.py` | ✅ (catalog đọc từ `data/images/quest/0`) |
| Shopping (SafePlace, Hawker, tab Consumable, mua exact, kho đầy, log_shopping.txt) | `features/shopping.py` | ✅ |
| Captcha solver (0x73D → critical mode → OCR → gõ phím) | `features/captcha.py` | ✅ pipeline; trigger qua `/api/features/captcha/trigger` hoặc hook packet |
| AutoLogin state machine + Change Character/avatar reset + fix location | `features/auto_login.py` | ✅ state machine + template match; template login có sẵn trong data/images/login/1 |
| Chat queue / templates / chat input check | `features/chat.py`, `winapi/input.py` | ✅ Chat queue thủ công + **auto chat từ template**: khi bật `chat_enabled`, các message `chat_N_*` có `enabled=true` và nội dung không rỗng được gửi **ngay khi Start bot**; `repeat=true` gửi lặp mỗi `delay` giây (tối thiểu 1s); `is_party_request=true` chỉ gửi khi chưa vào party (kiểm tra lại mỗi 1s); reset lịch khi Stop/Start hoặc sửa template. Trước mỗi lần gửi (kể cả lặp lại): `prepare_chat_input()` gọi Combat `pause_for_chat()` để **dừng xả skill/clear hàng đợi skill + nhả phím di chuyển**, InputManager bật **chat-exclusive** chặn mọi skill/attack/move key từ thread khác trong lúc gõ; `send_chat` kiểm tra chế độ chat bằng template `dialog_chat_res3` (frame 0 = đang mở, frame 1 = đóng): chỉ bấm Enter để mở khi chat đang đóng, không bấm Enter thừa khi chat đã mở, sau khi gửi Enter thì kiểm tra chat đã đóng (retry Enter tối đa 5 lần, fallback VK_RIGHT); nếu không mở được chat thì hủy gửi thay vì để phím rơi vào hotkey skill. Gõ trực tiếp từng ký tự (`VkKeyScanW` + Shift cho chữ hoa, fallback Unicode, 5 Backspace xoá input cũ; **không dùng clipboard/Ctrl+V vì game bỏ qua paste**); Combat/Patrol/Loot/Buff/Heal tạm dừng khi `chat_sending` |
| Skill giữ khoảng cách (Keep-distance skill) | `game/controllers.py` | ✅ **Hàng đợi skill FIFO duy nhất** (`CombatController._skill_queue`): skill tấn công lặp đúng chuỗi **z → x → c → v → b → z…** (sắp theo key Z,X,C,V,B bất kể thứ tự bảng config, mỗi skill vẫn theo cooldown riêng, chờ front nếu đang hồi); lệnh giữ khoảng cách được chèn vào cùng hàng đợi: gần quái (`dist < min_range`) → **N hướng vào quái** (lùi ra xa); sát mép tường trái → **face trái + N**, mép phải → **face phải + N** (queue face action trước rồi mới tới N); hành động face/keep được ưu tiên đưa lên đầu queue để không loạn xạ; **idempotent**: kiểm tra `_queue_has_keep()` — nếu đã có N trong queue thì không nạp lặp lại; **vừa đi vừa đánh**: queue/keep/hold không gọi `_stop()`/`_clear_nav()` nên phím di chuyển đang giữ (patrol/backing/approach) vẫn được giữ nguyên khi cast skill; sau khi cast vẫn xả skill theo queue trong 6s. **Kẹt map / góc map**: phát hiện đứng trong **X ±30px sát mép trái/phải map** (`_map_corner_outward_dir`, dùng `nav.width*32`) hoặc **ngoài vùng hoạt động** → quay mặt **hướng ra ngoài vùng hoạt động** (theo tâm vùng) rồi nạp `face + N` / dùng skill giữ khoảng cách để thoát khỏi điểm kẹt (tránh bị disconnect do đứng kẹt map); watchdog di chuyển không tiến triển ≥1s cũng ưu tiên N. Cấu hình riêng (`keep_distance_enabled/keycode/cooldown/hold/facing`); **hoàn toàn độc lập với skill tấn công**: phím riêng, cooldown/trạng thái riêng, bấm phím trực tiếp (`key_press`) không qua `use_skill`/`_choose_skill`, không đụng `_skill_ready_at`/`_skill_index`; **ưu tiên thoát góc chết**: khi đang đi/tìm đường/nhảy mà không di chuyển ≥4px trong 1s (hoặc watchdog kẹt khi quay về vùng) sẽ quay mặt ra ngoài tường/hướng bị chặn rồi dùng skill giữ khoảng cách ngay khi hết cooldown. Skill giữ khoảng cách **chỉ dùng khi nhân vật ra ngoài vùng hoạt động** (không tự dùng trong vùng): bot dừng lại, **quay mặt ngược hướng cần đi để vào vùng** (hướng ra ngoài vùng) rồi dùng skill giữ khoảng cách khi countdown/cooldown về 0 — **chờ 0.25s sau lần buff cuối (settle) trước khi bấm skill để game không nuốt phím khi skill trùng thời điểm với buff cuối lúc startup**; sau khi cast chờ 0.8s xem skill có di chuyển nhân vật không — nếu **có di chuyển (≥6px)** thì tiếp tục dùng skill mỗi lần hết cooldown và đi bộ/tìm đường về vùng trong lúc chờ; nếu **không di chuyển** thì đánh dấu skill không hiệu quả, tạm ngưng 5s và **fallback đi bộ/tìm đường bình thường về vùng hoạt động** (không bao giờ đứng kẹt ngoài vùng / không kẹt spam skill). Sau khi dùng, **đứng yên xả attack skill liên tục** trong `keep_distance_hold` giây (mặc định 6s, không đi/lùi/nhảy, kể cả khi quái ra khỏi tầm) theo hướng `keep_distance_facing` (`toward`/`away`); vào được vùng thì combat/xả skill bình thường trở lại; **kiểm tra lại vị trí ngay sau khi skill giữ khoảng cách đưa nhân vật vào lại vùng hoạt động** → huỷ trạng thái `Returning To Area` và bắt đầu xả attack skill ngay tại vị trí hiện tại thay vì đi vòng về điểm Start; **thoát góc kẹt (map corner X±30 / wall edge / dead corner) bằng skill giữ khoảng cách**: sau khi cast, bot chạy về **vị trí ban đầu đã lưu khi bấm F10** (`_start_pos`) **vừa đi vừa xả attack skill liên tục** — góc phải thì đi trái, góc trái thì đi phải (hướng luôn về điểm Start), lặp lại mỗi tick cho tới khi vào vùng hoạt động đúng vị trí ban đầu rồi trở lại combat bình thường |
| Hotkeys F8–F12 + phím in-game, key capture UI | `winapi/hotkeys.py`, tab Cấu hình | ✅ RegisterHotKey toàn cục; nếu mã phím đã bị tiến trình khác giữ (lỗi 1409, thường do backend GoC Lite cũ còn sót) thì tự fallback polling `GetAsyncKeyState` theo cạnh nhấn để F10/F8… vẫn hoạt động và đồng bộ UI; Tauri truyền `--parent-pid` để backend tự thoát khi app đóng (không để lại backend mồ côi giữ hotkey) |
| Focus monitor + auto focus game window | `winapi/window.py` | ✅ |
| Config/Profile/Patrol/Safeplace/ItemProcessor, sample config guide | `config.py`, tab Cấu hình | ✅ tương thích định dạng INI gốc |
| Map binary decoder (`.map` 2 layer 36-byte cell → platforms/markers/PNG) | `game/map_decoder.py`, `game/map_service.py` | ✅ 781 map game thật đọc được; tự đồng bộ PathFinder + hiển thị nền bản đồ trong FE |
| GoC ProtocolHandler decoder (GameState 0x11, MonsterUpdate 0x16, MapBinaryData 0x61, MapSegment 0x40) | `net/goc_protocol.py` | ✅ giải mã + áp vào state; nhận frame qua `/api/ingest/goc` (field MonsterInfo suy theo thứ tự offset struct, cần đối chiếu live) |
| Npcap packet sniffer + TCP reassembly + framing | `net/packet_capture.py`, `net/game_packet_decoder.py` | ✅ tự chọn adapter theo default route IP, dò endpoint game qua netstat, BPF host, reassembly TCP; batch 0x81 + sự kiện 0x14/0x38/0x42/0x51/0x73D/0x5B cho framing cũ |
| Live protocol decoder (quái + người chơi + auto map) | `net/live_protocol.py`, `services/application.py`, `game/map_service.py` | ✅ TCP 0x0038 entity 32 slot (vị trí/template/uid/clear), TCP 0x0051 HP/MP, UDP 0x0027/0x002a vị trí người chơi, tự nhận diện map từ toạ độ quái (thực tế `t14_s8` 32/32 điểm), FE hiển thị bản đồ + quái + nhân vật thật |
| Thông tin nhân vật live (tên/cấp/HP/MP/Fury) | `game/hud_ocr.py`, `game/live_hud.py` | ✅ HUD OCR 1024×768 (HP/MP/max, Level, Fury %), tên từ `data/<slot>_<Name>.oqd`; cập nhật Overview đầy đủ; ⚠️ EXP không có nguồn |
| State từ game (vị trí/quái) | `game/state.py`, `services/application.py` | ✅ live qua Npcap (`/api/capture/start`), hoặc frame GoC logic (`/api/ingest/goc`), hoặc `--simulate` |
| OpenCV template matching / OCR / debug ảnh | `vision/template.py` | ✅ (cần cài opencv-python, numpy; tùy chọn Pillow) |
| Login/Register/EULA/Subscription/Payment/Telegram/License/Update | — | ❌ đã lược bỏ theo yêu cầu |

> Ghi chú trung thực: các bước "nhìn màn hình rồi bấm" phụ thuộc tọa độ UI game. Repo gốc của GoC
> hard-code tọa độ cho scale 100%; bản Python này để mọi ROI trong `layout.json` để bạn chỉnh theo
> độ phân giải/UI của mình. Những pipeline đã hoàn chỉnh logic (tìm template, click, dialog, nhập số,
> scroll, OCR) sẽ hoạt động khi ROI khớp; nếu thiếu ROI, feature sẽ log/treo an toàn chứ không bấm bừa.

## Test

```powershell
python -m unittest discover -s app/tests -v
# hoặc
python -m pytest app/tests -q
```

128 test bao gồm: đọc/ghi config GoC thật, apply patch + roundtrip, profile CRUD, patrol/safeplace,
coordinator priority/critical/captcha timing, chọn mục tiêu (chỉ còn Smart: bên nào nhiều quái hơn trong vùng ±X mặc định 100px thì quay mặt/ưu tiên bên đó, boss/fly/working area, ignore_fly_monster với quái live phát hiện theo độ cao so với nền),
pathfinder (tile A*, platform graph A*, stuck detection), integration test API server với backend
chạy `--simulate` (health/auth, state, config, bot start/stop, thứ tự startup auto chat → buff → vào vùng hoạt động → xả skill, chat queue, patrol endpoints, event
endpoints, catalog), map decoder (map tổng hợp + map game thật `t32_s2.map`, gzip/envelope, PNG),
packet framing (batch 0x81, header 0x20, buffer 2 chiều), GoC protocol (GameState/MonsterUpdate/
MapBinaryData/HPMP), live protocol (entity 0x0038 update/clear, state bay 2, HP@64, 0x0051 HP/MP,
UDP 0x0027), danh mục quái (`parse_prj_monsters`, `MonsterCatalog` slot→template→tên tiếng Việt,
fallback bảng tên nhúng), classify_direction, TcpReassembler, HUD OCR synthetic +
discover_character_name, `identify_map`
(map tổng hợp + dữ liệu thật `t14_s8`), ingest state/map vào ApplicationService (kể cả pipeline live:
10 frame entity ghép trong 1 TCP payload → state → tự nhận diện map → UDP vị trí người chơi, HP/MP
0x0051, toggle Item Processor, HealController chọn ngưỡng MP 10%/50%, tên quái, chat mode detection
(template 0/1), chat-exclusive chặn skill/move, pause_for_chat xoá hàng đợi skill khi auto chat lặp lại,
send_chat không Enter thừa khi chat đã mở và abort nếu không mở được chat, combat chọn/skill
quái live hp=0 và patrol tính quái live), skill xả nhanh gấp 3.5 lần cooldown cấu hình
(sequential vẫn đúng thứ tự C/X/Z/N), buff cast lần lượt cách nhau 0.45s + chờ sau đòn đánh +
không bấm dồn/không mất cooldown khi input bị chặn + reset timer khi sửa config/stop-start,
capture ưu tiên BitBlt (không gọi PrintWindow khi đang
chạy auto để game không bị chớp), Loot key trùng phím Nhảy/Đánh/Kỹ năng bị bỏ qua, Party scan chỉ
chụp 1 lần, combat bị kẹp trong working area (không đuổi quái ra portal), nhảy lên quái phía trên
(đơn/nhảy đôi, throttle), lockmap: warp detection bằng bước nhảy toạ độ UDP + xoá state cũ + đi về
cổng entry (quét ±140, bấm ↑/↓) + nhận diện lại map theo epoch, `PlatformNavigator` (graph nền +
dây leo, đường jump/double_jump/fall/rope, lộ trình thật `t14_s8` từ toạ độ trong ảnh người dùng,
combat đánh quái gặp trên đường, tự tính lại khi đáp nhầm nền), phát hiện quái bay live theo
độ cao + `ignore_fly_monster`, quái đất không nhảy đánh + API `/api/maps`,
`/api/map/...`, `/api/ingest/*`, `/api/network`.

Sửa lỗi bản đồ/vùng hoạt động bị load lại liên tục: `prepare_map()` (API xem map của tab Tổng quan)
chỉ trả metadata, không còn gọi `_load_map()`/khởi tạo lại PathFinder/Navigator hay refresh quái mỗi
lần xem; FE `ensureMap()` chỉ cho 1 request map đang chạy (trước đây snapshot SSE 5 lần/s có thể tạo
request trùng làm request cũ bị huỷ → map load lặp vô hạn); ngưỡng phát hiện warp của lockmap tăng
lên `dx>1200` / `dy>1200` để dao động nhảy/double jump thường (~380u giữa 2 packet UDP) không bị
nhầm là đổi map; **xác nhận warp deferred**: một cú nhảy toạ độ lớn chỉ là *ứng viên* chuyển map —
service tạm dừng combat/patrol nhưng giữ nguyên `map_key`/bản đồ hiển thị, thu slot entity mới và chỉ
chuyển map khi `identify_map` trả về map khác (hoặc timeout khi map không có entity như town); teleport/
dash trong cùng map (identify ra đúng map cũ) bị bỏ qua, không xoá map/quái, không reload; FE giữ ảnh
map cũ trong lúc chờ và chỉ tải map mới đúng 1 lần khi `state.map_key` đổi sang map mới.

Sửa lỗi dùng skill theo thứ tự bị loạn xạ: `CombatController._choose_skill` ở chế độ
`sequential_skill` giờ xoay vòng đúng thứ tự các skill đang bật (bỏ qua skill tắt/keycode=0); nếu
skill kế tiếp còn cooldown thì chờ skill đó sẵn sàng thay vì nhảy sang skill khác đang hồi xong
(trước đây skip cooldown làm thứ tự C/X/Z/N bị đảo lộn). Chế độ không tuần tự vẫn chọn skill có
`ready_at` sớm nhất. Hotkey: khi `RegisterHotKey` lỗi (kể cả 1409 do instance GoC Lite/backend cũ
đang giữ phím) `HotkeyManager` ghi cảnh báo và chuyển slot đó sang polling `GetAsyncKeyState` (bắt
cạnh xuống để không lặp khi giữ phím) nên F10 vẫn dừng/khởi động bot đúng instance hiện tại và UI
nhận `bot_state` cập nhật ngay; backend spawned bởi Tauri nhận `--parent-pid` và tự shutdown khi
tiến trình cha chết, tránh sinh backend mồ côi chiếm hotkey toàn cục.

Dừng bot (F10 hoặc nút Dừng) giờ dừng **toàn bộ**: `ApplicationService.stop_bot()` huỷ mọi
workflow đang chạy (Item Management, Shopping, Quick Quest, Captcha/Critical Mode, AutoLogin,
Item Buff, Fill CashShop, Revive Pet), xoá hàng đợi Party/Fill/Revive và cờ trigger, tắt Patrol,
dừng Combat/Navigator, nhả toàn bộ phím + pending fast-key, reset ExecutionCoordinator về Idle
(kể cả critical/captcha/chat), đưa trạng thái nhân vật về `Idle`/không di chuyển/không mục tiêu.
Các vòng lặp xử lý (item/inventory scroll, shopping, quest, captcha, auto login, shop fill…)
kiểm tra cờ huỷ/bot_running giữa các bước để không bấm tiếp sau khi dừng. Khi backend khởi động
(`app/winapi/instances.py`), nó tự dò các backend GoC Lite cũ đang listen localhost (qua
`/api/health` trả `"name": "GoC Lite"`) và tắt chúng trước khi đăng ký hotkey — tránh nhiều
instance cùng nhận F10 hoặc cùng điều khiển game.

Vùng hoạt động + lọc tên quái (`monster_filter`): target chỉ được chọn khi nằm trong
`working_min_x..working_max_x` / `working_min_y..working_max_y` và đúng loại quái đã chọn (kể cả
`ignore_fly_monster`). Khi đã có vùng hoạt động hợp lệ và đang lọc tên quái mà **không có quái
đó trong vùng**, Combat đặt trạng thái `Idle`, xoá target cũ, không di chuyển và Patrol cũng
**đứng yên** (không đi waypoint) cho tới khi có lại mục tiêu đúng tên trong vùng — có log
`Không có mục tiêu đã chọn trong vùng hoạt động — đứng yên` (throttle 10s). `Patrol._goal_reached`
cũng chỉ đếm quái đúng bộ lọc và trong vùng hoạt động; sửa xung đột key `patrol_active` (bool trạng
thái đang đi vs dict tên list đã chọn → tách thành `patrol_lists`).

Thao tác như tay theo hàng đợi (`CombatController._manual_queue` — FIFO các thao tác
move/stop/jump/jump_down chạy liền nhau, throttle nhảy giảm còn 0.40s):

- So sánh `x`/`y` với mục tiêu: di chuyển trái/phải về phía `target.x`; khi Patrol đang giữ phím
  di chuyển, Combat vẫn xả skill/buff/đánh thường mà không gọi `stop_move` nên vừa chạy vừa đánh
  liên tục (như AttackThread + PathfindingThread chạy song song của GoC gốc).
- **Quái/nền phía trên** (`dy < 0`): ưu tiên **double jump (`↑` hai lần)** nếu bật `double_jump`
  cho khoảng cách thấp/trung bình, hoặc **high jump (`Ctrl + ↑`)** cho khoảng cách cao
  (`gap > 135`) / khi tắt double jump — không còn lấy nhảy đơn làm chính. Nhảy thất bại (rơi lại
  nền cũ nhờ `_nav_air_seen` hoặc hết thời gian bay) tự nâng lên `Ctrl + ↑`; áp dụng cho cả
  `_follow_path`, fallback `_jump_up_to` và nhảy khi kẹt.
- **Quái/nền phía dưới** (`dy > 0`, khác tầng thấp hơn): ưu tiên **`Ctrl + Down`** — chi phí cạnh
  `drop_down` trong navigator giảm còn 5 (thấp hơn `fall_left/right` = 20) nên đường đi chọn tụt
  nền ngay khi có thể; nhánh fallback ngoài graph cũng bấm `Ctrl + Down` ngay khi mục tiêu ở dưới
  (thay vì đợi `dy` rất lớn), kể cả khi `nav_nopath`.
- Ngưỡng `TARGET_REACH_TIMEOUT = 10s`: nếu sau 10s vẫn chưa tới đúng mục tiêu (cùng tầng + trong
  tầm đánh) thì mục tiêu bị bỏ qua tạm thời (`TARGET_UNREACHABLE_SKIP = 30s`, hoặc tới khi quái di
  chuyển > 48u), xoá target cũ, đứng yên hoặc chọn mục tiêu hợp lệ khác (log
  `[Nav] Không tới được mục tiêu #... sau 10s — bỏ qua tạm thời`).

Lỗi "gặp quái trước mặt không đánh mà lướt qua": do platform cũ bị tách theo từng hàng ô
(map dốc đi qua nhiều row trong cùng một ô), nên quái đứng ngay trước mặt trên cùng mặt đất bị
`floor_at` coi là khác tầng → bot bỏ qua để đi đường vòng. Đã gom platform theo contour heightfield
từng pixel (khe hở/cao độ nối tiếp ≤8u) nên cả đoạn dốc là cùng một tầng; ngoài ra khi mục tiêu
đang khóa không còn trong tầm đánh mà có quái hợp lệ ngay trước mặt trong tầm thì Combat chuyển
sang đánh quái gặp trên đường (khóa quái đó tới khi chết) thay vì chạy lướt qua.

Quay mặt về phía mục tiêu trước khi đánh: `CombatController._face()` được gọi ngay trước khi xả
skill/đánh thường ở mọi nhánh (đứng yên, lùi giữ khoảng cách, đang patrol di chuyển, đánh khi đang
nhảy), bỏ qua ngưỡng `facing_tolerance` khi dx > 1u; nếu đang giữ phím di chuyển ngược hướng mục
tiêu thì gửi tap đổi hướng trước skill trong cùng tick. `InputManager.facing_left/right` không
tap/release phím nếu phím đó đang được giữ để di chuyển (tránh vô tình nhả phím move), và `_move`
cập nhật hướng nhân vật ngay khi đổi hướng.

Quay mặt vào trong khi sát vách: `_boundary_face_dir()` dùng biên trái/phải của vùng hoạt động
(giới hạn theo map) hoặc biên map nếu chưa có vùng hoạt động; trong phạm vi ~12u sát vách trái
thì tự quay mặt sang phải, sát vách phải thì quay mặt sang trái (áp dụng khi đứng yên/không có mục
tiêu, khi `auto_attack` tắt, và khi mục tiêu trùng trục ngang `|dx| ≤ 1`).

Thứ tự ưu tiên mục tiêu: (1) **vào vùng hoạt động trước** — khi bấm Start (F10), vị trí nhân vật
được lưu lại (`CombatController.set_start_position`, log `Đã lưu vị trí bắt đầu`). Nếu lúc Start
nhân vật đang **ngoài vùng hoạt động**, điểm bắt đầu được lấy là **tâm vùng hoạt động chiếu lên mặt
nền đi đứng được** (`_working_area_center_goal`: ưu tiên đúng X tâm, snap xuống surface heightfield
trong bounds, fallback platform walkable gần tâm nhất) thay vì vị trí ngoài vùng / mép vùng (trước
đây chọn điểm gần biên nên bot hay chạy sát mép trái/phải map). Nếu nhân vật ra khỏi
`working_min_x..max_x` / `working_min_y..max_y` (kể cả lazy_mode), Combat chuyển trạng thái
`Returning To Area`, xoá target đang khóa, quay về **đúng vị trí đã lưu khi Start** (nếu vị trí đó
còn trong vùng hoạt động cùng map; nếu không thì về tâm vùng hoạt động walkable) qua
`PlatformNavigator` khi đang đứng trên mặt nền, hoặc đi bộ/jump trực tiếp khi ở ngoài mặt nền
(giữa không trung/dây leo/toạ độ lệch). Watchdog 1.2s không tiến triển sẽ bỏ bước nav kẹt (vd.
`drop_down` chỉ bấm Ctrl+Down tại chỗ), đánh dấu bước lỗi 20s và nudge sang trái/phải + nhảy để
không bao giờ kẹt cứng ngoài vùng;
(1b) **vào tới đúng điểm ban đầu**: khi đã vào trong biên vùng hoạt động nhưng chưa tới điểm bắt
đầu (vị trí lưu lúc Start, hoặc **tâm vùng hoạt động walkable** nếu lúc Start đang ở ngoài vùng),
Combat vẫn giữ trạng thái `Returning To Area` và tiếp tục đi/tìm đường tới điểm đó (dung sai ~12px
ngang / 28px dọc) rồi mới bắt đầu chọn mục tiêu; **khi đang quay về (kể cả còn ngoài vùng hoạt
động) bot vừa giữ hướng đi/tìm đường vừa xả attack skill liên tục (move + attack)** thay vì chỉ đi
bộ rồi mới đánh, target chọn quái vẫn chỉ thực hiện khi đã vào vùng; chỉ dùng keep-distance skill khi còn
ở ngoài vùng, vào trong biên rồi thì đi bộ/tìm đường tới tâm;
(2) **ưu tiên quái cùng tầng** với nhân vật — trong cùng tầng ưu tiên quái có **|Y − Y nhân vật| ≤ 25**
(`SAME_FLOOR_Y_BAND`); chỉ khi không còn quái cùng tầng/near-band mới chọn tầng khác để navigate tới;
**lọc tên quái `monster_filter` là tuyệt đối**: chỉ đánh đúng loại quái đã chọn; ngoài tên/loại đó
không đánh; nếu không có quái đúng loại trong vùng hoạt động thì **đứng yên** (Idle, xoá target,
không di chuyển, Patrol cũng đứng yên); (3) **Smart —
bên nhiều quái đi bộ hơn**: trong phạm vi ngang
`±smart_x_threshold` quanh nhân vật (mặc định **100px**), **chỉ đếm quái đi bộ (`is_fly=False`)**;
quái bay KHÔNG được tính khi chọn hướng nhưng vẫn có thể chọn làm mục tiêu nếu không bật
`ignore_fly_monster`; bên nào nhiều quái đi bộ hơn thì chọn mục tiêu (gần nhất, ưu tiên trong tầm
đánh) bên đó và quay mặt về bên đó; hòa/không có quái đi bộ trong vùng thì chọn gần nhất; (4) khóa
mục tiêu cùng phía bền vững — nếu bên kia trở thành bên nhiều quái đi bộ hơn trong vùng ±X thì
nhả khóa và quay sang bên mới (log `Khóa mục tiêu`).
Chỉ còn **một chế độ chọn mục tiêu duy nhất là Thông minh (Smart)**; các giá trị `target_mode`
cũ trong config được chuẩn hóa về 3 khi load/apply.

Chọn mục tiêu kiểu "gần nhất xong tới gần nhất tiếp theo", không random:
- Khoảng cách tính theo 2D thật `hypot(dx, dy)`; mọi cách sort có tie-break theo `id` (và khoảng
  cách) nên thứ tự luôn xác định dù danh sách quái cập nhật đảo thứ tự.
- Combat **khóa mục tiêu** (`_locked_target_id` + `uid` live + map): giữ nguyên mục tiêu đang đánh
  khi nó còn cùng phía với bên nhiều quái hơn; nhả khóa khi mục tiêu chết/biến mất/ra khỏi vùng
  lọc/timeout 10s hoặc khi bên kia có nhiều quái hơn trong phạm vi ±`smart_x_threshold`; sau đó
  chọn mục tiêu Smart kế tiếp. Khi mục tiêu khóa ngoài tầm đánh mà có quái gặp trên đường cùng
  phía trong tầm thì đánh quái đó; bỏ random trong nhảy khi kẹt (giờ nhảy xác định mỗi 0.6s).

Ghi chú chống chớp game khi bật auto: `ScreenCapture.capture_window()` dùng GDI BitBlt trước,
`PrintWindow` chỉ là fallback khi BitBlt rỗng (PrintWindow định kỳ làm cửa sổ game repaint/chớp);
`PartyFeature.scan_party_members()` dùng lại ảnh chụp đầu tiên; `LootController` / `InputManager.loot()`
bỏ qua `key_loot` nếu trùng phím hành động khác (mặc định `key_jump=17` = Ctrl nên `key_loot=17`
trước đây bấm Ctrl liên tục mỗi 0.3s làm nhân vật nhảy liên tục).

## Ghi chú kỹ thuật

- `Cfg` là dict có truy cập thuộc tính; vì `keys`/`items` trùng tên phương thức của `dict`, backend
  lưu nội bộ là `key_config` / `items_cfg`. JSON snapshot trả về `config.bot.key_config` cho nhóm
  phím ([KeyConfig]) và `config.item.items` cho danh sách item ([Items]) — frontend bind theo đúng
  hai đường dẫn này, còn payload gửi lên vẫn dùng tên gốc `keys` / `items`
  (`fe/frontend/js/ui.js::cfgPath`, `::buildConfigPayload`).
- Input dry-run ghi lại danh sách thao tác (`snapshot.input_actions`) và không gọi `SendInput`.
- Fast-key: khi bật `enable_fast_key`, phím được nhả trong thread `fast-key-release` với delay ngẫu
  nhiên 25–65ms giống GoC.
- Chat gửi qua clipboard (`SetClipboardData`) + Ctrl+V + Enter, giống bản gốc (không gõ từng ký tự).
- Mọi lỗi thread đều được bắt và ghi log, không làm chết backend.
