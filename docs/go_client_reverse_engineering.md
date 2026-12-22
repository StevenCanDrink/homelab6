# Phân tích ngược go_client.exe (GoC – Ghost Online Client)

Tài liệu này là kết quả phân tích tĩnh `D:\REA\go_client.exe` và phần lõi `D:\REA\GhostCore.dll` (cùng thư mục, do `go_client.exe` import trực tiếp), nhằm liệt kê **toàn bộ chức năng** của client.

- Phương pháp: đọc PE header/section/data directory, parse import/export, bảng `.pdata` (RUNTIME_FUNCTION) để lấy ranh giới từng hàm, trích chuỗi ASCII/UTF‑8/UTF‑16 theo section, đọc RTTI trong `.data`, quét toàn bộ `.text` tìm tham chiếu RIP‑relative (LEA/MOV) tới chuỗi/IAT và CALL trực tiếp để dựng bản đồ `hàm → chuỗi/API/hàm gọi`. Không chạy `go_client.exe`, không đụng vào game đang mở.
- Lưu ý về địa chỉ: các RVA trong tài liệu tính theo ImageBase (`go_client.exe` = `0x140000000`, `GhostCore.dll` = `0x180000000`). File offset của `.text` = `RVA - 0x1000 + 0x400` (tức `RVA - 0xC00`).
- Người đọc cần biết mức độ chắc chắn: tên lớp/hàm lấy từ RTTI/mangled name là chắc chắn; các nhãn ghi "suy ra từ chuỗi log/UI" là suy luận từ xref chuỗi; những phần chưa giải mã hết được liệt kê ở mục 9.

---

## 1. Thông tin binary

| | go_client.exe | GhostCore.dll |
|---|---|---|
| Kích thước | 1,816,064 bytes | 1,191,936 bytes |
| MD5 | `7c367b565a1dac1a1603823286e3f01e` | `bc08ccf8f3b244e10ae06b64d75dda66` |
| Định dạng | PE32+ (x86‑64), GUI subsystem | PE32+ (x86‑64), DLL |
| Timestamp build | 0x6A34C61D = 2026‑06‑19 04:31:25Z | 0x6A34C5C7 = 2026‑06‑19 04:29:59Z |
| ImageBase / EntryPoint | `0x140000000` / RVA `0x13F96C` | `0x180000000` / RVA `0xC2CD0` |
| Sections | `.text` 0x14FBF3, `.rdata` 0x59418, `.data` 0x40D8, `.pdata` 0xC714, `.rsrc` 0x13B8, `.reloc` 0xA68 | `.text` 0xD42A3, `.rdata` 0x3C372, `.data` 0xAB18, `.pdata` 0x8B68, `.rsrc` 0x1E0, `.reloc` 0x10E4 |
| Số hàm (.pdata) | 4247 | 2974 |
| Import chính | **GhostCore.dll (188 hàm C++ export)**, d3d9, opencv_world4 (33 hàm), WinSparkle, zlib1, CRYPT32 (DPAPI), USER32/GDI32/IMM32/ADVAPI32/SHELL32, MSVC runtime | WS2_32, WINHTTP, Npcap (`wpcap.dll`, `packet.dll`), **PcapPlusPlus** (nhúng tĩnh trong DLL), opencv_world4, IPHLPAPI, ADVAPI32 (SCM), gdiplus, urlmon, MSVC runtime |
| Manifest | `requireAdministrator` (bắt buộc chạy quyền admin) | `asInvoker` |
| Export | không (chỉ import) | 543 export thuộc namespace `GhostClient` |

Compiler: MSVC C++ (mangled name kiểu `?Func@Class@GhostClient@@QEAA...`, dùng `__CxxFrameHandler4`, STL `std::`, `Concurrency`). Chuỗi `GhostClient/1.0` là User-Agent HTTP; `0.5.8.0` là `client_version` gửi lên server khi đăng ký (trong GhostCore).

---

## 2. Kiến trúc tổng thể

GoC gồm 2 tầng:

### 2.1 `go_client.exe` – GUI + điều phối tính năng (Application)
- Vẽ toàn bộ giao diện bằng **Dear ImGui** + backend Win32/D3D9 (`Direct3DCreate9`), font `C:\Windows\Fonts\segoeui.ttf` / `Roboto-Medium.ttf`, đọc/ghi `imgui.ini`, tự nhận dark/light theme qua registry `AppsUseLightTheme`.
- Chứa lớp `GhostClient::Application` (khởi tạo, vòng lặp chính, đăng nhập, reconnect, hotkey, chuyển màn hình), `LoginScreen`, `MainScreen`, `ItemProcessor`, và các "feature" độc lập:
  - `CaptchaFeature`, `ItemManagementFeature`, `ItemBuffFeature`, `QuestFeature`, `ShoppingFeature`, `PartyFeature`, `FillCashShopHpFeature`, `RevivePetFeature`, `RecoveryFeature`, `AutoLogin` (state machine), `CloseDialog` helper.
- Dùng **OpenCV** để template matching/OCR: nhận dạng item trong kho, dialog, nút OK/Close, captcha, chữ tên nhân vật/party, map/quest UI…
- Quản lý credentials bằng **DPAPI** (`CryptProtectData`/`CryptUnprotectData`, file `credentials.dat`).
- Tự cập nhật bằng **WinSparkle** (`https://go.chamthoi.com/appcast.xml`).

### 2.2 `GhostCore.dll` – engine dùng chung (export cho go_client.exe)
13 lớp export + hàm tự do (mangled `GhostClient::...`):

| Lớp / nhóm | Vai trò (từ export + chuỗi) |
|---|---|
| `Config` | Đọc/ghi `config.ini`, profile bot/party, patrol map, item_processor; migrate config cũ; giữ `BotConfig`, `ItemProcessorConfig`, `AutoLoginConfig`; danh sách opcode filter. |
| `ProtocolHandler` | Kết nối TCP tới game server, handshake ECDH + xác thực chữ ký server, mã hoá phiên, encode/decode toàn bộ message C↔S, heartbeat, login, logout, gửi config/patrol/focus/bot state. |
| `PacketCapture` | Bắt gói tin game server qua **Npcap/PcapPlusPlus** (BPF filter theo IP/port), trích xuất `GamePacket`, batch gửi lên server GoC, callback login/captcha/channel/char/map/disconnect. |
| `CryptoHandler` | Sinh keypair, tính shared secret (ECDH), derive session key, Encrypt/Decrypt, nonce (`expand 32-byte k` = hằng số ChaCha20). |
| `TCPClient` | Winsock: connect/send/recv, non‑blocking, keepalive, no‑delay, timeout, thống kê lỗi. |
| `HTTPClient` | WinHTTP REST tới server GoC: login, register, select_sub, plans, payment, coupon, subscriptions, telegram link/unlink/notify, password reset, tải QR. |
| `InputManager` | Tìm cửa sổ game, capture màn hình game (trả `cv::Mat`), gửi phím chuột bằng `SendInput` (quét scan code), `KeyPress/KeyDown/KeyUp`, nhảy/nhảy đôi/jump down/move/facing, `UseSkill`, chat, fast‑key release loop, block attack/movement. |
| `CommandExecutor` | Hàng đợi lệnh bot (`BotCommand`), các luồng Attack/Buff/Heal/Chat/Loot/Pathfinding/ReturnToOrigin/ReturnToOldMap, nhận callback xác nhận skill/attack, quản lý state machine (`BotState`), focus state. |
| `PathFinder` | Dựng đồ thị platform từ map data server gửi, tìm đường (A* + heuristic), mô phỏng move/jump/double‑jump, chống kẹt. |
| `ExecutionCoordinator` | Phân quyền ưu tiên giữa các feature (Critical/Captcha > ItemManagement > QuickQuest > …), cờ critical mode, cửa sổ thời gian tránh captcha. |
| `WindowFocusMonitor` | Thread theo dõi cửa sổ game có foreground hay không (poll + debounce), callback listener, `FocusGameWindow`. |
| `AutoLoginConfig`, `ItemProcessorConfig` | Struct/load/save cấu hình AutoLogin và Item Processor. |
| Free functions | `GenerateHWID`, `IPv4ToUint32`/`Uint32ToIPv4`, `GetConnectionStateName`, `GetStateName`, constants (`MAX_SKILL_RETRIES`, `STUCK_THRESHOLD_MS`, …). |

**Nhận xét quan trọng:** GoC không inject/đọc bộ nhớ game. Nó hoạt động hoàn toàn bên ngoài bằng 3 kênh: (1) nghe lén gói tin mạng của client game qua Npcap, (2) chụp màn hình + OpenCV để “nhìn” UI/game, (3) điều khiển chuột/phím bằng `SendInput`. Điều này khớp với mô tả trong EULA nhúng trong binary.

---

## 3. Luồng hoạt động chính

1. **Khởi động**: kiểm tra manifest admin → `Application::Initialize` (RVA `0xAFCB0`, suy ra từ log config/hotkey): DPI aware, khởi tạo ImGui/D3D9/WinSparkle, nạp `config.ini` + `item_processor.ini`, nạp template ảnh (`data/images/...`), đăng ký global hotkey, khởi động `WindowFocusMonitor`, nạp credential đã lưu (DPAPI).
2. **EULA**: nếu chưa `eula_accepted`, hiển thị văn bản Điều khoản sử dụng (tiếng Việt) → Accept/Decline; lưu vào `config.ini`.
3. **Đăng nhập**: `HTTPClient::Login` (`POST /api/login` với username/password, host/port lấy từ `[Server] server_host=login.chamthoi.com`, `server_port=443`). Thành công trả `login_token`, `account_id`, `is_telegram_linked`, `server_config` (bank, qr_template, discount_2_sub, discount_6_sub, vgo_concurrent, discord_group, subscription_enabled…). Có "Remember me" (lưu DPAPI) / "Forget".
4. **Chọn gói**: `GetSubscriptions` + `SelectSubscription` (`POST /api/select_sub` với `login_token`, `sub_id`) → nhận `auth_token`, `target_ip`, `target_server`, `target_port`. Xử lý conflict (gói đang dùng máy khác → hộp thoại kick máy kia), gói hết hạn, trial.
5. **Vào game server**: `ProtocolHandler::Connect(host, port)` → handshake ECDH + verify chữ ký server → `Login(auth_token)` → `DecodeLoginResponse`: status, session token, expiresAt, maxSessions, currentSessions, danh sách opcode cần bắt, dải IP, dải port, tên cửa sổ game.
6. **Background transition** (`0xB5200`): khởi động `PacketCapture` trên adapter phù hợp (tự tìm theo IP server), gửi bot config hiện tại lên server GoC, yêu cầu map data, bật batch gửi packet; nếu bot đang chạy trước đó thì tự start lại.
7. **Main screen**: hiển thị thông tin nhân vật/quái/bản đồ/party; tick loop (`0xB3E30`) gọi `ProcessIncoming`, gửi heartbeat định kỳ (`heartbeat_interval`, mặc định 10s), kiểm tra timeout đăng nhập, phát hiện rớt TCP/không có packet → reconnect.
8. **Start/Stop bot**: hotkey hoặc nút Start → `ProtocolHandler::SendStartAuto(status)` → chờ server `StartAutoAck` (0xB8CD0) rồi bật `CommandExecutor` + các feature con. Stop gửi `SendStartAuto(0)` + dừng luồng.
9. **Reconnect**: mất kết nối khi đã authenticated → hiện overlay `##ReconnectOverlay`, dùng `authToken` để HTTP login lại → select sub → connect game server → login, tối đa N lần, giãn cách `reconnect_delay`; nếu bot đang chạy thì auto restart; lỗi fatal (sai tài khoản, hết hạn, disable, max sessions) thì dừng.

---

## 4. Danh mục toàn bộ chức năng

### A. Tài khoản, đăng nhập, bảo mật thông tin
- **Đăng nhập** (username/password, Enter để gửi), **Ghi nhớ đăng nhập** (lưu `credentials.dat`), **Xóa thông tin đã lưu** (`Forget`, `Clear saved credentials`).
- **Đăng ký tài khoản**: Username 6–32 ký tự `a-z0-9`, Password 6–32, Confirm Password (báo "Passwords do not match"), Email; validate email; `POST /api/register` kèm `client_version=0.5.8.0`, `server_type`.
- **Quên mật khẩu / lấy lại mật khẩu**: nhập username (ID) + email → `Send OTP` (`POST /api/account/request_password_reset`); nhập OTP 6 số + mật khẩu mới + xác nhận → `POST /api/account/reset_password`.
- **Hiện/Ẩn mật khẩu** (Show/Hide).
- **Credential store**: `credentials.dat` mã hoá bằng Windows DPAPI (`CryptProtectData`) — có magic `DRCG`, kiểm tra version/kích thước khi đọc (các chuỗi lỗi tương ứng trong nhóm hàm `0x87760` lưu, `0x87B10` đọc, `0x88080` xoá).
- **EULA**: văn bản "ĐIỀU KHOẢN SỬ DỤNG ỨNG DỤNG GoC (Auto Ghost Online)" phiên bản 03/2026, nút "Tôi đồng ý (Accept)" / "Từ chối (Decline)".
- **Song ngữ Anh / Việt**: hầu hết label có cặp chuỗi EN/VI, chọn "Language: English / Tiếng Việt" (lưu `language` trong config.ini).
- **Kiểm tra Update**: WinSparkle kiểm tra `https://go.chamthoi.com/appcast.xml`, nút "Check Update / Kiểm tra Update" (RVA `0xCEAB0`).

### B. Gói cước (Subscription), gia hạn, thanh toán QR, coupon
- Danh sách gói (`GET /api/subscriptions` sau khi có `login_token`), phân loại **Tất cả / Sẵn dùng / Đang dùng / Hết hạn**, đánh dấu `[T]` cho trial, hiển thị `Plan:`, `Usage:`, `Exp: %s`, `Online at %s`, "In Use / Đang được sử dụng", "Sub đã chọn lần trước", "Click để gia hạn".
- Chọn gói: `POST /api/select_sub` (`login_token`, `sub_id`) → nếu conflict: hỏi "Gói này đang được sử dụng ở máy khác. Bạn có muốn đăng xuất thiết bị kia không?" (Confirm).
- Nút **Extend / Thêm** mở cửa sổ "Thêm ngày sử dụng" (Top-Up / Coupon):
  - **Tạo sub mới (chạy nhiều máy)**: nhập số lượng mua mới, chọn ngày (1–12 giờ? thực chất danh sách mốc 1–12 Giờ/Phút? — UI liệt kê các mốc 30 Phút, 1–12 Giờ), call `GetPlans` + `CreatePayment` (`login_token`, `package_id`, `sub_ids[]`, `new_sub_qty`).
  - **Gia hạn sub cũ**: chọn các sub muốn gia hạn (trừ trial), `Tạo QR` → nhận `qr_url` + `transaction_id`.
  - **Hiển thị QR**: tải ảnh QR từ `qr_url` bằng `DownloadQRImage` (GDI+ → D3D9 texture) hoặc link QR, có `Copy##qrurl`, hiển thị countdown `(%02d:%02d)` và tự **poll** `GET /api/payment/status?id=<transaction_id>` vài giây/lần, hết hạn sau 10 phút ("Giao dịch đã hết hạn (10 phút). Vui lòng tạo lại."), thành công → "Giao dịch đã được xác nhận. Gói cước của bạn đã được cập nhật."
  - **Coupon**: nhập coupon + chọn sub để extend → `POST /api/coupons/redeem` (`login_token`, `coupon_code`, `sub_ids[]`).
  - Server có thể đẩy thông báo gia hạn/hết hạn (`SubscriptionUpdate`/notify): hiện "Your subscription has been extended!" kèm `New expiry date`, hoặc "Hết hạn sử dụng. Vui lòng gia hạn thêm." và tự ngắt kết nối.
- Liên hệ hỗ trợ: Discord `https://discord.gg/jxJURMKa`, Telegram `https://t.me/huyjav`; `server_config.discount_2_sub`, `discount_6_sub` hiển thị ưu đãi.

### C. Telegram Bot
- Liên kết tài khoản với Telegram Bot: hiển thị **mã QR** (tải từ `https://api.qrserver.com/v1/create-qr-code/?size=160x160&data=<url>`, url = `https://.../api/telegram/link?login_token=...&redirect=1`) hoặc nút "Kết nối Telegram (Trình duyệt)" mở browser; hiển thị trạng thái "Đã liên kết / Chưa liên kết"; `CheckTelegramLinkStatus`; **Hủy liên kết** có popup xác nhận (`/api/telegram/unlink`).
- Cờ thông báo (lưu trong bot config): `notify_telegram_on_death`, `notify_telegram_chat`, `notify_telegram_chat_channel`, `notify_telegram_disconnect`, `notify_telegram_party_update`; gọi HTTP `NotifyDisconnect` (`/api/telegram/notify_disconnect`) và `NotifyLoginSuccess` (`/api/telegram/notify_login_success`).
- Mô tả UI: "nhận thông báo nhân vật chết và điều khiển từ xa" — phía protocol có `DecodeCommandChatRemote`, `DecodeCommandPartyRemote`, `DecodeCommandBatch` (server chuyển lệnh remote từ Telegram xuống client).

### D. Giao diện chính (MainScreen / "GOnlineClient")
- **Player Info / Thông tin nhân vật**: tên, Session ID, Level, EXP, Position (x,y), Direction (Phải/Trái), HP/MP/Fury (hiện tại/tối đa + %), Avatar: state + duration, State (Idle / Moving to Area / Selecting Target / Approaching / Positioning / Attacking / Backing Away / Returning To Origin), Target ID & Target HP (%), Commands executed, **License remaining** (tính từ expiry), Sessions (`used/max`), Latency (ms), Packets sent/recv, Nearby Monsters count.
- **Nearby Monsters / Quái vật xung quanh**: bảng quái trong vùng: Name, DeltaX, DeltaY, Distance, nút chọn (`CHỌN MỤC`) → `SetPathTargetMonster`.
- **Map / Bản đồ**: nhận map binary từ server (nén zlib → giải nén → tạo texture D3D managed + path/segment data), hiển thị map với zoom/height/reset, vùng làm việc (white handles on blue), player pos/monster count/scale; warp gate overlay; hướng dẫn "Hãy di chuyển vào Cửa hàng và ra lại để load bản đồ"; tab Area/Khu vực, Monsters/Quái vật (filter loại mob), Menu `Map Load Guide`.
- **Party / Tổ đội** (panel chính & tab): danh sách 6 slot, ảnh đại diện (cache `data/players/*.png`), tên, HP/MP, Level, `LEAD`, `[%d]`, `Lv.%d`, `PARTY`, `Slot`; nút quét lại (`ScanPartyMembers`), chọn nhân vật để mời.
- **Thanh trạng thái / trạng thái chạy**: Coordinator status ("Critical Mode (Captcha)", "Item Management Active", "Quick Quest Active", "Captcha Pending", "Captcha Inputting", "Chat Sending", "Game Window Not Focused", "Coordinator Denied (Another action running)").
- **EXP Meter / Đo EXP**: Session EXP, EXP/h, thời gian phiên `hh:mm:ss`, Gain.
- **Help / Support / Config**: Save Config, Auto Saving…, Lưu cấu hình; các nút tham khảo Discord/Telegram; guide "Map Load Guide", "Config Selection Guide" (phân loại class/vũ khí theo Near/Far × Wide/Narrow).
- **Thông báo**: popup Success, Xác nhận, Thông báo, dialog "Thêm ngày sử dụng", overlay reconnect.

### E. Auto Combat (đánh tự động)
Cấu hình `[Bot]` trong `configs/bot_*.ini`; xử lý bởi `CommandExecutor` + `InputManager` (GhostCore) và các tab UI trong go_client.

- **Auto Attack**: bật/tắt; **Target mode** (Follow / Best / Closest / Smart / Segment — chuỗi UI cho thấy các mode này, dù chú thích ghi "hiện tại chỉ có một chế độ gần nhất"; default `target_mode=2`); `min_range=120`, `attack_range=200`; `highest_hit_y`/`lowest_hit_y`; `higher_threshold`/`lower_threshold` (tấn công quái cao/thấp hơn mà không cần nhảy); `facing_tolerance=12`; `face_target` (quay mặt mục tiêu, nếu tắt thì quay lại hướng gốc); `lazy_mode` (đứng yên đánh, không chạy tới quái); `backing_away` (lùi giữ khoảng cách sau khi đánh); `double_jump` (nhảy đôi); `allow_attack_while_jumping`; `ignore_fly_monster`; `priority_boss` (ưu tiên quái HP cao bất thường, UI "Ưu tiên đánh Boss"); `reduce_monster_update` (giảm tải cập nhật quái — Beta); `overcome_obstacles` (vượt chướng ngại vật — Test); `fast_key` (bấm nhiều phím cùng lúc + release delay giống người); `sequential_skill` (dùng skill tuần tự); `monsterfilter` (ID loại mob — lọc monster theo loại).
- **Skill**: `skill_N_key/keycode/cooldown/enabled/aoe_min_x/max_x/min_y/max_y/hits/targets`; UI "Add Skill", hiển thị cooldown %. Xử lý `UseSkill` có kiểm tra mana ("Mana too low (%), skipping attack keys"), jump/double jump attack, `m_pendingSkill`, chờ `OnSpellJobConfirmed` / `OnSpellBaseConfirmed` / `OnAttackConfirmed` để retry/cooldown.
- **Buff**: `buff_N_key/keycode/cooldown/enabled`; tự buff, `ResetBuffState` (ép cast lại ngay), thread buff queue, retry tới `MAX_BUFF_RETRIES`, log `Buff failed ... will retry`, `Buff confirmed successfully!`.
- **Fury**: `auto_fury`, `fury_skill_points=5` (dùng nộ khi đủ điểm/khi có thể), key `key_fury` mặc định `` ` `` (VK 96).
- **Loot**: `auto_loot` — thread nhặt đồ (giữ/nhấn phím loot `Loot Key` mặc định '`' … thực tế `lootingKey`).
- **Heal**: 
  - HP Heal 1 & 2 (2 mức ưu tiên): `hp_heal1_enabled/keycode/trigger`, `hp_heal2_enabled/keycode/trigger` (mặc định 50%, PageUp / Home).
  - MP Heal 1 & 2: `mp_heal1_enabled/keycode/trigger` (56.6%), `mp_heal2_*`.
  - Pet Heal: `pet_heal_enabled`, `pet_heal_keycode`, `pet_heal_trigger_hp` (ngưỡng HP tuyệt đối).
  - `HealThread` + `PerformHealCheck` trong GhostCore; go_client cung cấp callback.
- **Return to origin / trở về vị trí gốc** (LazyMode): `return_to_original_location`, `return_delay`, `return_tolerance_x=48`, `return_tolerance_y=49`; khi di chuyển quá xa mốc thì kéo về vị trí cũ ("Ngay lập tức"/"10s"/"15s"); log `ReturnToOrigin: dist=(...)`, `Triggered return to origin after ...`, `Arrived at origin tile`.
- **Return to previous map (Beta)**: `return_to_previous_map` — khi bị dịch chuyển map khác thì tự tìm đường quay lại map cũ (`ReturnOldMapThread`).
- **Pathfinding (Unstable/Test)**: `enable_tile_pathfinding`; `PathFinder` dựng graph platform, A*, mô phỏng nhảy/nhảy đôi, `PathfindingThread` chạy 40 FPS, `Stuck detected! Recalculating...`, tránh JumpDown trên Warp Gate (`IsStandingOnWarpGate`, `Skipping Jump Down on Warp Gate`, tránh kẹt ở gate bằng cách di chuyển X). `overcome_obstacles`.
- **Warp gate & safe place**: `[WarpGate] Areas for <map>` từ server, `DecodeWarpGateAreas`, hiển thị "Warp Gate"; `safeplace.ini` (`[Maps]`) lưu vị trí an toàn từng map (`[SafePlace] Set at (x, y) for map ...`).
- **Auto Avatar**: `enable_auto_avatar`, `avatar_reset_start_hour`/`avatar_reset_end_hour`/`avatar_reset_threshold_minutes` (1–30, default 2): khi `avatarDuration < threshold` trong khung giờ → chạy **Change Character** để reset avatar; state 0 → `ActionSortSpendTab` rồi kích hoạt avatar; `fix_location_after_login` (xoay zig–zag cân bằng vị trí sau khi login); `selected_avatar`.

### F. Waypoints / Patrol (Tọa độ, lùa quái)
- Tab **Waypoints/Tọa độ**: chọn danh sách theo map, `+ New`, đổi tên, xoá, `+ Add player position` (thêm vị trí hiện tại, lỗi "Not in a map / Đang ngoài map" nếu chưa vào map), bảng waypoint: X, Y, Dwell(ms), delete.
- Tùy chọn: `patrol_use_waypoints`, `patrol_loop_cycle` (bật: vòng tròn cuối→đầu; tắt: ping‑pong đảo chiều), `patrol_sweep_mode` (bật: liên tục di chuyển & đánh quái trên đường — Sweep; tắt: dừng tại tọa độ dọn sạch tới Goal — KillAll), `patrol_killall_goal_pct` (50–100%), `use_attack_range` (dùng Attack Range làm vùng tìm quái thay vì Min/Max X/Y), `attack_on_move` (đánh quái khi di chuyển), vùng tìm quái quanh waypoint: `working_min_x/max_x/min_y/max_y` offset.
- Gửi server GoC: `SendPatrolStart(waypoints, minX, maxX, minY, maxY, useAttackRange, attackOnMove, sweep, goalPct)` / `SendPatrolStop`; log `[Patrol] Sent patrol start: map=... list=... waypoints=... loop=... area=...`.
- Lưu/tải: `Config::SavePatrolMap` / `LoadPatrolMap`, file `patrol/<map>.ini` dạng `[List:<tên>]` + `working_*`, `use_attack_range`, `attack_on_move`, `<i>_x`, `<i>_y`, `<i>_dwell` (định dạng xác nhận từ bản cài GoC cũ trong `C:\Program Files\ZTeam\GoC\patrol\`; build D:\REA dùng cùng cơ chế qua GhostCore).

### G. Party tự động (Tổ đội)
- Bật/tắt: `party_auto_accept` (Tự động nhận Party), `party_accept_all` (chấp nhận tất cả, bỏ qua whitelist), `party_auto_party` (Tự động Party — mời người chat magic word), `party_always_leader` (chỉ tự mời khi mình là leader), `use_blacklist`, `party_by_magic_word` + `party_magic_word` (mặc định "pt"), `party_by_list` + `party_whitelist` (mỗi dòng 1 tên), `party_blacklist`, `party_accept_only`, `party_exp_share_type`, `party_drop_share_type` (MORE/SHARE/FREE/BASIC), `party_priority_list` + `party_use_priority_list` (Reserved Slots — luôn giữ slot cho người ưu tiên).
- Nhận diện lời mời party từ **dialog** trên màn hình (spam phím nhận/Enter, trừ khi đang chat/captcha/bot tắt, kiểm tra blacklist/whitelist/accept-only/priority), log `[DEBUG DIALOG] ...`.
- **Magic word**: đọc packet `PlayerChat` (`DecodePlayerChat`) → nếu nội dung chat khớp magic word và đủ điều kiện (không phải leader? đủ slot 6/6? blacklist/whitelist/priority) → thêm vào hàng đợi mời party (`[CHAT DEBUG] Magic word HỢP LỆ từ ...`).
- **OCR party**: chụp màn hình cửa sổ game, tìm `tab_area`/`dialog_partymenu`/`btn_groupadd`…, OCR tên nhân vật trong bảng bằng font `data/font/WOD.ttf` (Arial fallback), lưu ảnh nhân vật vào `data/players/`, `ScanPartyMembers`, `IdentifyPartyMembers`, `ScanAreaPlayersRobust`, `PartyPlayerByName`; xử lý scroll danh sách, fallback.
- Tự động cập nhật share khi party đủ 5 người (`Party of 5: Toggling Loot Share`), khôi phục share gốc khi giải tán; `WATCHDOG` khi Party HP của bản thân không cập nhật; xử lý `PartyInviteReq`, `PartyLeave`, `PartyUpdate`, `PartyHPUpdate`, `MsgPartyHPUpdate`; `Party disbanded`.
- **Chat tự động**: `chat_N_enabled/message/delay/repeat/is_party_request` (UI Chat / Chat Queue: Add Chat, Add All to Queue, Clear Queue, Add to Queue, hiển thị `#n: msg (sending...)/(in Xs)`); `chat_enabled`, check chat input (`Kiểm tra Chat Input` — template chatDialogTmpl + ROI), tự chat khi chưa vào party (is_party_request), spam nhận party bằng Enter nếu không chat.

### H. Item Processor / Quản lý vật phẩm (kho)
- Cấu hình `item_processor.ini`: `interval_minutes=10`, `enable_trash_items`, `enable_use_fragments`, `enable_buff_items` (tùy chọn trong [General] cũ), `inventory_key_code=73` (I), `quest_key_code=85` (U), `map_key_code=77` (M), `avatar_key_code=115` (F4), `quick_quest_interval_seconds=10`, `enable_quick_quest`, `selected_quest`, `enable_chat_check`, `cc_path=data/images/`; `[Detection] detection_threshold=0.7`, `item_detection_threshold=0.4`, `max_retry_count=3`; `[Items] used_items/trash_items/drop_items/buff_items/color_verify_items` (danh sách item ID/template).
- **ItemManagementFeature** (worker định kỳ): bỏ qua nếu "Captcha expected soon"; đóng mọi dialog; mở kho (hotkey), nếu không thấy kho thì nhấn lại để đóng cửa sổ glitch; scan slot bằng template matching với template động nạp từ `data/images/` (`inven/`, `spend/` v.v.); scroll; nhặt/tiêu thụ:
  - **Used items / dùng mảnh ghép**: dùng item trong `used_items` (spend/fragment…) → click, xử lý dialog xác nhận OK/Cancel, nhập số lượng (ước lượng số chữ số từ độ rộng ô input), click OK.
  - **Trash items**: kéo/bấm `trash_can`/`dialog_trash` để xoá rác; **Drop items**: kéo thả ra ngoài; **Color verify**: kiểm tra màu icon (`VerifyItemColor`) nếu item nằm trong `color_verify_items`.
  - **Confirm dialog helper**: tìm OK/Cancel template, `FindInputDialog`, `FindInputNumber`, `Click OK`; debug ảnh `debug_not_found_*` lưu lại khi không tìm thấy.
- **ItemBuffFeature**: quét icon buff `icon/dobufficon.spr/0.png` (chưa ACTIVE mới buff); mở kho → tab Spend → tìm `buff_items` → dùng từng item (chuỗi dialog S1/S2/S3, retry), item hết thì tự disable; chu kỳ 1 giờ; chỉ chạy khi game window focused; có Manual Debug.
- **FillCashShopHpFeature**: tự fill bình HP/MP cash shop khi thanh HP/MP cashshop < trigger %; tìm bình trong tab `spend` (template `spend/hp/8820131.png`, `spend/mana/8810111.png`, các item 8843017/8843018), interval, dùng lần lượt, đóng dialog/kho sau khi xong; tôn trọng coordinator (không chạy nếu feature khác đang chiếm).
- **RevivePetFeature**: nhận `PetDie` packet (`DecodePetDie`) → nếu bật `pet_revive_enabled` và có `pet_revive_item_icon`: đóng dialog → mở kho → tab Pet → tìm item thú theo template → double‑click equip (tối đa 3 lần, xác minh item biến khỏi kho) → kiểm tra stance `Guard (TANK)` bằng template `btn_pet_action_guard.spr/1.png` trong ROI 350×150; nếu không có thì nhấn pet action hotkey (key code cấu hình, mặc định `]`) để đổi stance → heal pet 1 lần nếu `pet_heal_enabled`.
- **Quick Quest / Làm nhiệm vụ nhanh** (QuestFeature):
  - `enable_quick_quest`, `quick_quest_interval_seconds`, `selected_quest`; UI chọn quest (QuestSelectorPopup, category/quest icons `data/images/quest/0/...`, search, Prev/Next).
  - Worker định kỳ: mở bảng quest (hotkey quest U), đọc category (`category_*_title.png`), đọc danh sách quest item, tìm quest đã chọn theo template, accept/complete (`btn_LQuest_Accept/Cancel/Complete`), scroll tới cuối danh sách; gửi kết quả qua `SetQuickQuestActive` / callback; hỗ trợ chế độ **VGO** (`radio_LetterQuest_Auto`, `btn_QuestNeo_Radio.spr/0.png`); thông báo cho MainScreen `QQ questId=... step=... status=...`; tôn trọng coordinator/captcha.
- **CloseDialog helper**: nhận diện dialog loại 1/2, `btn_CloseBox`, `btn_CloseDialog`, "Monster Dictionary" → nhấn ESC để đóng.
- **RecoveryFeature**: feature nội bộ chỉ có log Started/Stopped, khởi động cùng ItemProcessor (vai trò chưa xác định rõ từ chuỗi; nhiều khả năng là worker phục hồi trạng thái sau khi chết/lỗi — cần xem động nếu cần xác nhận).

### I. Shopping / Mua sắm tự động
- Cấu hình `[Shopping]` trong item_processor.ini: `enable_shopping`, `buy_hp_item_id=spend/hp/8820131.png`, `buy_hp_quantity`, `buy_mp_item_id=spend/mana/8810111.png`, `buy_mp_quantity`, `shopping_use_safe_place`, `shopping_interval_minutes=60`, `shopping_debug`, `shopping_use_cancel_as_confirm`.
- Worker: kiểm tra ItemManagement không chạy và cách lần finish cuối ≥ 2 phút; chờ game window focused; nếu `shopping_use_safe_place` → tìm SafePlace của map trong `safeplace.ini`, dùng `CommandExecutor`/pathfinding tới đó (timeout, log); đóng dialog; pipeline `ActionOpenShop` (mở kho → tab `other` → tìm item mở shop (Hawker/Người giữ sân, template `other/8950604.png`/`8950604`) → click → chờ dialog shop tối đa 2.4s → chọn tab Consumable) → `BuyAnItem`: tìm item theo template trong ROI shop, kiểm tra số lượng, nhập đúng số lượng (bấm Backspace nếu dư chữ số, thêm '0' nếu thiếu), click Buy, tìm ô nhập trong dialog xác nhận; nếu **không có ô nhập → kho đầy** → dừng shopping; hỗ trợ chế độ 2, "Mua đúng số lượng", "Mua đúng số lượng + cancel as confirm", debug overlay; ghi log `log_shopping.txt`; nếu không đủ điều kiện thì thông báo "Vui lòng đặt vị trí an toàn trên bản đồ trước"/"Item phải có trong kho trước khi chạy"/"Required: Người giữ sân / Hawker".

### J. Captcha tự động
- `PacketCapture` bắt packet opcode **0x73D** → callback `CaptchaFeature`.
- Trình tự: `EngageCriticalMode` (khóa ưu tiên cao nhất) → `SetCaptchaPending(true)` → log "Packet Detected! Engaging Critical Mode..." → đợi dialog captcha (tối đa 5 lần kiểm tra, timeout) → đóng Monster Dictionary nếu có → chụp màn hình, tìm dialog captcha trong vùng ROI → OCR bằng bộ template `data/images/captcha/number/` + `bitmap_font` (0‑9, A‑Z; charset `0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ`) → nếu fail/timeout: "Solve timeout (>10s). Requesting new captcha..." (tối đa 6 lần) → `SetCaptchaInputting(true)` → gõ từng ký tự bằng `KeyDown/KeyUp` (InputManager) → xác nhận → lưu ảnh debug `captcha/YYYYMMDD_HHMMSS...` → `SetLastCaptchaSuccessTime` → `DisengageCriticalMode`. Abort nếu player chết hoặc map warp.
- Cơ chế phối hợp: `ExecutionCoordinator::IsCaptchaExpectedSoon` để ItemManagement/QuickQuest/Shopping tạm dừng; các feature khác bị chặn khi Critical mode/Captcha pending.

### K. AutoLogin, Auto Reconnect, Auto Avatar (đăng nhập tự động)
- Cấu hình `[AutoLogin]` trong `item_processor.ini`: `al_enabled`, `al_channel_index` (1–8, trong file lưu 0‑based), `al_character_index` (1–3, 0‑based), `al_launcher1_process=VTCZone.exe`, `al_launcher2_process=GhostOnlineVTC.exe`, `al_game_process=` (trống = tự nhận diện), `al_game_window=GhostOnlineVTC`.
- Worker thread `RunLoginSequence` (RVA `0x135B00`) — state machine:
  `CHECK_DISCONNECT` → `CHECK_LAUNCHER1_OPEN` → `CLICK_LAUNCHER1_START` (tìm ảnh vgo/start trong cửa sổ VTCZone) → `CHECK_LAUNCHER2_OPEN` → `CLICK_LAUNCHER2_START` (tìm `ClientStart` trong GhostOnlineVTC) → `CHECK_GAME_CLIENT_OPEN` (chờ cửa sổ game `GhostOnlineVTC`, minimize VTCZone, foreground game) → `SELECT_CHANNEL` (double click server + chọn channel theo index) → `SELECT_CHARACTER` (chọn char index, xác nhận packet 0x14) → `WAIT_GAME_ENTERED` (chờ packet 0x42) → `VERIFY_IN_GAME` → `POST_PROCESS` (fix vị trí cửa sổ về (0,0), kéo title bar nếu render lỗi) → kết thúc. Có dynamic detection nhảy bước, retry 3 lần/stage (3s), huỷ khi game window mất/logout, `KillGameProcess` (`taskkill /F /PID %lu`) khi phát hiện "Connect Error" dialog hoặc disconnect.
- Template ảnh cho AutoLogin lấy từ `data/images/login/1/...` (server.png, channel.png, select_character.png, vgo.png, start_game.png, start_game_vgo.png, btn_GoSelectChar.spr/0.png, btn_GoSelectChar…). Chế độ debug lưu ảnh so khớp (`_screen.png`, `_template.png`, `_match.png`) khi template fail.
- Trigger bằng hotkey **F8** (AutoLogin) hoặc khi bị ngắt kết nối (`al_enabled` + "Khi bật, bot sẽ tự động đăng nhập lại khi bị ngắt kết nối").
- **Change Character / Auto Avatar** (`0x136510`): ESC mở main menu → tìm & click `btn_GoSelectChar` (retry 3 lần, xác minh nút biến mất) → chọn nhân vật → chờ 0x42 → cooldown 11s trước khi lặp; dùng để reset avatar khi hết thời gian trong khung giờ cấu hình.
- **Fix location after login**: `fix_location_after_login` — xoay hướng zig‑zag sau khi đăng nhập (theo UI "Thực hiện xoay hướng zig-zag để cân bằng vị trí nhân vật ngay sau khi đăng nhập thành công").
- **Auto reconnect** (xem mục 3 & 4): dùng authToken lưu trong bộ nhớ; max attempts, `reconnect_delay`; overlay đếm ngược "Next attempt in X seconds..."; "Reconnecting... Attempt X/Y"; thông báo `NotifyDisconnect`/`NotifyLoginSuccess`; xử lý `Subscription expired`, `Subscription conflict`.

### L. Hotkey & điều khiển cửa sổ
- Global hotkey (RegisterHotKey, lưu trong `[KeyConfig]` của bot config hoặc config.ini):
  - `key_start_stop=121` → F10 (Start/Stop Auto)
  - `key_item_manager=122` → F11 (Toggle Manager Item / xử lý vật phẩm)
  - `key_shopping=120` → F9 (Toggle Shopping)
  - `key_buff=119` → F12 (Toggle Buff)
  - `key_pet_action=221` → `]` (Pet Action)
  - AutoLogin: F8 (mặc định UI hiển thị Default: F8; chuỗi log `[HOTKEY] Trigger AutoLogin pressed (F8)`).
  - In‑game: `key_jump=17` (Ctrl), `key_normal_attack=32` (Space), `key_fury=96` (Num0/`), inventory I=73, quest U=85, map M=77, avatar F4=115 (defaults hiển thị `(Default: Ctrl/Space/`/I/Q/M/F4/F10/F11/F9/F12/F8)`).
- Hotkey handler (`HandleHotKey` RVA `0xB39A0`): phân biệt F11 (toggle Manager Item, chỉ khi đã authenticated/server connected, kiểm tra game window focused), F9 (Shopping), F8 (AutoLogin), F10 (start/stop), F12 (buff toggle); cập nhật hotkey động (`UpdateHotKey` RVA `0xB3790`, lưu config) — khi đổi phím sẽ Unregister/Register lại và log lỗi.
- UI key rebinding popup: bấm "Click and press any key", ESC huỷ, DEL xoá, hiển thị tên phím (`HOME/PGUP/CTRL/LCTRL/...`).
- **WindowFocusMonitor**: `WindowFocusState`, `IsFocused`, `FocusGameWindow`, listener; UI tùy chọn "Focus Window / Tự động focus cửa sổ game khi bot đang chạy mà window mất focus"; gửi focus state lên server GoC (`SendFocusStatusChange`); các feature dừng/chờ khi game unfocused (ItemBuff, Shopping, Party OCR, UIAutoLogin).

### M. Cấu hình, profile và các file dữ liệu
- `config.ini` (App settings): `[General] language, eula_accepted, last_bot_config, last_party_config, last_selected_sub, sub_type_365`; `[Server] server_host=login.chamthoi.com, server_port=443`; `[Network] heartbeat_interval=10000, reconnect_delay=5000, packet_batch_interval=50`.
- `config.ini.bak`: bản config cũ dạng gộp (`[Bot] [Heal] [KeyConfig] [Chat] [Party]`), được `Config::MigrateOldConfig` chuyển sang format mới. Trong build mới, profile bot lưu ở `configs/bot_s<sub_id>_<tên>.ini`, party ở `configs/party_s<sub_id>_<tên>.ini`.
- Tab Config: combo chọn bot config / party config, `Save`, `Edit`, `New`, `Rename`, `Delete`, `Clone Current...`, `Show all`; thông báo `Profile Created/Renamed`, `Saved`, `Loaded`, `Migrated & Saved`, nạp `sample_config.ini` (nếu thiếu báo "sample_config.ini not found!").
- `sample_config.ini`: bảng tham số mẫu cho 4 nhóm vũ khí: `[Near_Wide]`, `[Near_Narrow]`, `[Far_Wide]`, `[Far_Narrow]` (minRange, maxRange, highestHitY, lowestHitY, lowerThreshold, higherThreshold) dùng cho guide chọn config (`Class/Weapon`: Warrior/Blade/Sword/Staff/Cung/Cannon/Shuriken/Claw/Chakram/Axe; Mage/Archer/Assassin/Knight).
- `item_processor.ini`: như mục H/I/K.
- `safeplace.ini`: `[Maps]` → toạ độ an toàn từng map (cho Shopping).
- `patrol/<map>.ini`: waypoint/patrol từng map (mục F).
- `credentials.dat`: tài khoản đã lưu (DPAPI, magic `DRCG`).
- `imgui.ini`: layout/state các cửa sổ ImGui (`Go Client`, `Thêm ngày sử dụng`, `GOnlineClient`, `##ReconnectOverlay`, `Help`, `Success`, `Xác nhận`).
- `log_shopping.txt`: log hoạt động Shopping.
- Thư mục `data/images/` (template OpenCV):
  - `captcha/` + `captcha/number/` (OCR captcha), `bitmap_font/` & `data/bitmap_font/` (lower/upper, có tiếng Việt) + `bitmap_font_en/`.
  - `inven/0`, `inven/1` (khung kho, tab, nút), `spend/{buff,craft,fragment,hp,mana}`, `quest/0` (category), `quest/1`, `login/1` (AutoLogin), `icon/dobufficon.spr` (buff), `pet/pet`, `seal`, `other` (hawker/8950604), `dialog*`, `trash_can.png`, `ok*.png`, `btn_CloseBox`, `btn_CloseDialog`, `monsterf.png`, `spend.png`, `inventory.png`, `dialog.png`.
- `data/players/*.png`: cache ảnh đại diện nhân vật trong party (`GoCOfficial.png`, `KẹoDâu.png`, `LắcLư.png`, `MộcTrà.png`).
- `data/font/WOD.ttf`: font dùng cho OCR tên nhân vật/party.
- `data/guide/*.png`: ảnh hướng dẫn UI.

### N. Logging / thông báo
- Log ra console (std::cout/cout thread-safe, tiền tố `[INFO]/[WARNING]/[ERROR]/[DEBUG]/[HOTKEY]/[Login]/[Reconnect]/...`) và một số file (`log_shopping.txt`, debug ảnh captcha/item/autologin). Giao diện có cửa sổ Help/Status/Success/Xác nhận, overlay reconnect.
- Các trạng thái lỗi server → UI: "Invalid username or password", "Account has expired", "Account is disabled", "Maximum sessions reached", "Server error", "Login failed (Connection error)".

---

## 5. Giao thức & mạng

### 5.1 HTTP API (GhostCore::HTTPClient, WinHTTP, `Content-Type: application/json`, User-Agent `GhostClient/1.0`)
Host/port lấy từ config `[Server]` (mặc định `login.chamthoi.com:443`), các path (RVA chuỗi trong `.rdata` GhostCore `0xECAE0..0xED0E8`):

| Endpoint | Kiểu | Dữ liệu chính (từ format string/parser) |
|---|---|---|
| `/api/login` | POST | `{"username":"...","password":"..."}` → `success, message, account_id, login_token, error, is_telegram_linked, server_config{...}, subscriptions[...]` |
| `/api/register` | POST | `{"username","password","email","server_type","client_version":"0.5.8.0"}` → `success, message, error` |
| `/api/select_sub` | POST | `{"login_token","sub_id"}` → `auth_token, target_ip, target_server, target_port` |
| `/api/plans` | GET/POST | trả `package_id, plan_name, price, duration_days` |
| `/api/payment/create` | POST | `login_token, package_id, sub_ids[], new_sub_qty` → `qr_url, transaction_id` |
| `/api/payment/status?id=<id>` | GET | → `status` (`completed`/`expired`...) |
| `/api/coupons/redeem` | POST | `login_token, coupon_code, sub_ids[]` |
| `/api/subscriptions` | GET | `login_token` → mảng `subscriptions[]` (plan_name, is_active, expires_at, subscription_type, current_server...) |
| `/api/get_available_server` | GET/POST | `login_token, subscription_id` → `server_id, target_host, ...` |
| `/api/account/status` | GET | trạng thái tài khoản/gói |
| `/api/account/request_password_reset` | POST | `{"email":"..."}` (username kèm trong request) → gửi OTP |
| `/api/account/reset_password` | POST | `{"username","otp","new_password"}` |
| `/api/telegram/link?login_token=...&redirect=1` | mở link/QR | liên kết Telegram (UI tạo QR qua api.qrserver.com) |
| `/api/telegram/unlink` | POST | `login_token` |
| `/api/telegram/notify_disconnect` | POST | `login_token, account_id, sub_id` |
| `/api/telegram/notify_login_success` | POST | `login_token, account_id, sub_id` |

`server_config` parser đọc thêm: `bank_name, qr_template, bank_account, vgo_concurrent, subscription_enabled, discord_group, discount_6_sub, discount_2_sub`.

### 5.2 Kết nối game server (ProtocolHandler + TCPClient + CryptoHandler)
- Kết nối TCP tới `target_server:target_port` (từ `/api/select_sub`).
- **Handshake ECDH** (`0x57B80`, log `[Handshake] ...`):
  1. Client sinh key pair (`GenerateKeyPair`), gửi public key.
  2. Đọc packet server public key (length/opcode/body), **verify chữ ký server** ("CRITICAL: Server Signature Verification FAILED! Possible Fake Server/MITM!" / "Server Identity Verified.").
  3. `ComputeSharedSecret` → `DeriveSessionKey` (có `Initialize(CryptoHandler)` nhận key/vector), khởi tạo crypto.
- **Mã hoá phiên**: `Encrypt`/`Decrypt` với nonce (`GenerateNonce`), hằng số `expand 32-byte k` trong `.rdata` → họ **ChaCha20** (mức chắc chắn: cipher dùng hằng số ChaCha20; chi tiết AEAD/MAC hay chữ ký dùng thuật toán gì chưa giải mã hết trong đợt này — cần disassembly `CryptoHandler`).
- **Message** có khung length + opcode + body (`ReadMessage`/`SendMessageInternal`/`SendMessageW`; có log "Sending RAW message (no encryption)" cho packet đặc biệt).
- **Login**: `Login(auth_token)` → `EncodeLoginRequest` → server trả `DecodeLoginResponse`:
  status (LoginStatus), session token, expiresAt, maxSessions, currentSessions, danh sách opcode `captureConfig`, dải `ipStart..ipEnd`, `portRange`, tên `gameWindow`.
- **Gửi định kỳ/khác**: `SendHeartbeat` (mỗi `heartbeat_interval`, mặc định 10s; `DecodeHeartbeatAck` trả latency), `SendStartAuto(status)` (server trả `StartAutoAck`), `SendLogout`, `SendBotConfig(BotConfigData)`, `SendFocusStatusChange(state)`, `SendMonsterFilter(filter)`, `SendPatrolStart(...)`/`SendPatrolStop`, `SendRequestMapData(mapKey)`, `SendPacketBatch(vector<GamePacket>)`.
- **Server → client messages** (từ danh sách `Decode*`): LoginResponse, HeartbeatAck, GameStateInfo (sessionID, hp/maxHP, mp/maxMP, fury/maxFury, x, y, isMoving, direction, avatarState, avatarDuration), HPMPUpdate, MonsterUpdate/MonsterRemove, SelectMonsterInfo, PlayerMove/PlayerJump, UpdatePositionInfo, PlayerAttackCInfo, PlayerUseSpellBaseInfo/PlayerUseSpellJobInfo, PlayerChatInfo, PlayerExpInfo, PlayerDeadAckInfo, PetDie/PetHPUpdate, PartyUpdate/PartyLeave/PartyInviteReq/PartyHPUpdate, MapBinaryData (nén zlib), MapPathData, MapSegmentData, MapWarpInfo, WarpGateAreasInfo, QuickQuestInfo, ResponseDialogInfo, SubscriptionUpdate, AvatarDuration, AvatarToggle, CommandBatch (BotCommand từ server), CommandChatRemote, CommandPartyRemote, ConfigUpdate, Error.
- **BotCommand** (CommandExecutor): StartAttack, StopAttack, TargetMonster, UseSkill, UseBuff, MoveLeft/Right, StopMove, Jump/HighJump/DoubleJump/JumpDown/DoubleDown, FacingLeft/Right, KeyDown/Up/Press, PathFinding/StopPathFinding, Start/StopReturnToOrigin/ReturnToOldMap, Chat, … (xem export GhostCore).

### 5.3 PacketCapture (Npcap / PcapPlusPlus)
- Kiểm tra service `npcap` qua SCM (`OpenSCManagerW`, `OpenServiceA`, `QueryServiceStatus`); log trạng thái.
- Liệt kê adapter (`GetInterfacesWithNames`), tự chọn adapter theo IP của server (`FindInterfaceByIP`), BPF filter dựng từ ip range/port range: `(tcp or udp) and port ...`, `(src net ... or dst net ...) and (src host ...) ...`; tự switch adapter khi cần (`SwitchAdapter`).
- `ProcessPacketStream`/`ProcessPacket`/`ExtractGamePacket` trích `GamePacket` (TCP stream reassembly đơn giản, bỏ qua packet không thuộc opcode filter `ShouldForwardOpcode`), `BatchThread` gom packet theo `packet_batch_interval` (50ms) gửi `SendPacketBatch`; thống kê total/filtered/dropped; `GetConnectionId` phân biệt kết nối.
- Callback đặc biệt: login success sub‑packet, char selected (0x14), channel switch (0x14), captcha (0x73D), map load success, "login success", disconnect detection (`ResetDisconnectDetection`, `SetDisconnectCheckEnabled`) khi không có packet trong thời gian; callback cho AutoLogin (`SetAutoLoginRunning`).
- Các opcode cụ thể đã thấy trong log/strings: `0x14` (character selected / channel switch), `0x42` (vào game/map load — AutoLogin `NotifyGameEntered: packet 0x42 received`), `0x73D` (captcha). Danh sách opcode đầy đủ do server cấp trong `LoginResponse` (trường `opcodes[]`), không hard-code trong binary.

---

## 6. Cơ chế an toàn / chống can thiệp (trong binary)
- Manifest `requireAdministrator` cho `go_client.exe` (cần quyền tạo tiến trình/cửa sổ + thao tác với game đang chạy quyền cao + nạp Npcap).
- `IsDebuggerPresent` được import (có thể chỉ là CRT mặc định của MSVC, không thấy logic chống debug đáng kể từ chuỗi).
- Credentials: DPAPI + header riêng (`DRCG`), kiểm tra version/size.
- Giao thức game server: ECDH + xác minh chữ ký server + mã hoá phiên; packet TCP thực tế giữa client game và game server bị bắt qua Npcap chứ GoC không sửa packet (EULA khẳng định không can thiệp/inject/chỉnh sửa bộ nhớ, packet hay file game).
- Phía server GoC: quản lý session (maxSessions, currentSessions, conflict kick), expiry, HWID (`GenerateHWID`), license/subscription enforcement.

---

## 7. Bản đồ hàm go_client.exe (các RVA chính, suy luận từ xref chuỗi/import)

| RVA | Kích thước | Chức năng (suy luận từ chuỗi/API/log) |
|---|---:|---|
| `0x85280` | 0xBBB | Khởi tạo ImGui/Win32/D3D9, DPI awareness, WinSparkle (`appcast.xml`), nạp font segoeui/Roboto |
| `0x87760` / `0x87B10` | 0x34D / 0x509 | Lưu / tải `credentials.dat` bằng DPAPI |
| `0x8B000` | 0xFCC4 | Hàm render ImGui lớn nhất (Login, register, forgot, panel chính, nhiều tab/overlay; 73 chuỗi UI) |
| `0xAFCB0` | 0x22F7 | `Application::Initialize` (nạp config.ini/item_processor.ini, hotkey, thread, subsystem) |
| `0xB35B7`/`0xB3790` | 0x192/0x20B | Register / Update global hotkeys |
| `0xB39A0` | 0x48F | `Application::HandleHotKey` (F8/F9/F10/F11/F12) |
| `0xB3E30` | 0xC12 | Vòng tick Application (ProcessIncoming, heartbeat, login timeout, phát hiện disconnect) |
| `0xB5200` | 0x4FD | Background transition sau khi authenticated (start capture, gửi config, request map, queue auto-restart) |
| `0xB5BF0` | 0x581 | Luồng HTTP Login |
| `0xB6420` | 0xAEB | SelectSubscription → Connect game server → Login packet |
| `0xB7120` | 0x201 | HTTP Register |
| `0xB97D0`/`0xB9500`/`0xB9E30`/`0xB7E30` | — | Luồng reconnect (thử lại, max attempt, huỷ, xử lý kết quả) |
| `0xBD2E0`/`0xBD4B0` | — | RequestPasswordReset / ResetPassword (HTTP) |
| `0xBE410`/`0xBE580`/`0xBE6F0` | — | Cập nhật hotkey buff/shopping/item |
| `0xBE000`/`0xBF9B0` | — | NotifyDisconnect / NotifyLoginSuccess lên server GoC |
| `0xBE960` | 0x18D | Lưu `[AutoLogin]` vào item_processor.ini |
| `0xBEC10`/`0xBED40` | — | Switch packet capture adapter / stop capture + logout + disconnect |
| `0xC2710` | 0x3BAF | Khối UI EULA, danh sách Subscription, chọn gói, Register/Forgot/Reset Password |
| `0xCD6A0` | 0x411 | Format text trạng thái nhân vật/HP/MP (GetStateName) |
| `0xCE440` | 0x4A9 | Render bảng party members chính |
| `0xCEAB0` | 0x89A | Check Update (WinSparkle UI) |
| `0xCF7A0` | 0x388 | Xử lý map changed → request map data |
| `0xD0710`/`0xD09C0` | — | SetMapBinaryData / apply map (PathFinder::Init, SetMapData) |
| `0xD1380` | 0xAC6 | Bảng tên phím (HOME/PGUP/CTRL/…) cho key binding UI |
| `0xD1E60` | 0x7B8 | Popup bắt phím (Click and press any key) |
| `0xD3070` | 0x19AE | Tab Telegram (QR link, unlink, thông báo) |
| `0xD53A0` | 0x232B | Tab cài đặt Bot (attack/target/return/lazy/…) |
| `0xD76D0`/`0xD7FC0` | — | Tab Skills / Buff Skills |
| `0xD8620` | 0x1B20 | Tab Heal (HP/MP/pet/fill cashshop) |
| `0xDA140` | 0x11CD | Tab cấu hình phím in‑game / hotkey / network adapter |
| `0xDB360` | 0xA69 | Tab MapDisplay (zoom/height/guide/focus window) |
| `0xDEA00` | 0x1061 | Tab Chat (chat message templates, chat queue, kiểm tra chat input) |
| `0xDFD60` | 0x3B3 | Vẽ đường pathfinding hiện tại (`GetCurrentPath`) |
| `0xE1CE0` | 0xCFD | Quản lý profile bot (New/Edit/Save/Rename) |
| `0xE29E0` | 0x178D | Nạp/guide `sample_config.ini`, migrate config, so sánh class/weapon |
| `0xE85F0`/`0xE8750` | — | Telegram unlink / check link status |
| `0xE9370`/`0xE94C0`/`0xE9610` | — | Toggle notify Telegram (death/chat/party/channel/disconnect) |
| `0xECA00` | 0x3407 | Tab Item Processor + Shopping settings UI |
| `0xEFE10`/`0xEFFC0`/`0xF0170`/`0xF0320` | — | Cập nhật danh sách item used/trash/drop/buff + lưu config |
| `0xF2850` | 0x2300 | Tab Waypoints/Patrol (danh sách, waypoint, lưu) |
| `0xF6910`/`0xF7850` | — | Tab Party + profile Party |
| `0xF8860` | 0x6B6 | Tab AutoLogin |
| `0xFC210` | 0x159C | Popup Item Selector (Equip/Seal/Spend/Other/Pet/Color, search, paging) |
| `0xFF540`/`0xFFC80` | — | FeatureUtils: template matching / ROI / detect header |
| `0xFFFD0` | 0x9D6 | Chat mode detection (chatDialogTmpl, patch 1/2, ROI) |
| `0x101260` | 0xAE1 | CloseDialog (Type1/Type2, CloseBox, CloseDialog, Monster Dictionary → ESC) |
| `0x101FA0`–`0x1023EC` | — | CaptchaFeature lifecycle (start/stop) |
| `0x1023F0` | 0x2BC | Captcha packet handler (engage critical mode, pending, timestamps) |
| `0x1026B0` | 0xE0B | Captcha solving + input (OCR bitmap font, KeyDown/Up) |
| `0x106730` | 0x14A | ItemManagement emergency stop khi captcha |
| `0x105B20` | 0xC0C | ItemManagementFeature worker |
| `0x106A30`/`0x107490`/`0x108070` | — | Xử lý UsedItems / TrashItems / DropItems |
| `0x108B50`/`0x108E60` | — | Mở inventory / kiểm tra inventory header |
| `0x109680`/`0x10B8F0` | — | ActionFindSpecificItem / ActionFindAnyOfSpecificItemsWithScroll |
| `0x10C780`/`0x10D600` | — | ScanInventorySlots + ColorVerify / VerifyItemColor |
| `0x10EB20`–`0x10F9A0` | — | Tìm OK/Cancel button, FindInputDialog, FindInputNumber, click OK |
| `0x111E80`/`0x112630`/`0x112CE0`/`0x114AD0` | — | QuestFeature worker / ProcessQuickQuest / AcceptQuest / VGO flow |
| `0x115D20`/`0x116030` | — | RecoveryFeature stop/start |
| `0x117620`–`0x11AF90` | — | ShoppingFeature worker, pathfind SafePlace, ActionCloseAllDialogs, ActionOpenShop, BuyAnItem, StartShopping |
| `0x11D020`–`0x12A010` | — | PartyFeature: font/player image cache, ScanPartyMembers, IdentifyPartyMembers, ScanAreaPlayersRobust, dialogs OK, PartyPlayerByName, update share, disband reset |
| `0x12CFA0`/`0x12D6C0`/`0x12D9F0` | — | ItemBuffFeature worker / check buff icon / PerformBuff |
| `0x12F420`/`0x1306D0` | — | FillCashShopHpFeature worker / fill sequence |
| `0x1315B0`/`0x1319A0` | — | RevivePetFeature worker / revive sequence (equip, TANK stance, heal) |
| `0x1329D0`–`0x134FF0` | — | AutoLogin config/worker, FindTemplate, Avatar poll/press key |
| `0x135B00` | 0xA10 | RunLoginSequence (state machine đăng nhập tự động) |
| `0x136510` | 0xACC | RunChangeCharacterSequence |
| `0x136FE0` | 0x786 | OpenMainMenu (ESC → btn_GoSelectChar) |
| `0x137770`/`0x137B70` | — | CheckDisconnect / KillGameProcess (`taskkill`) |
| `0x138350`/`0x138500`/`0x138C10`/`0x138DA0` | — | Check/Click Launcher1 (VTCZone) & Launcher2 (GhostOnlineVTC) |
| `0x139440`/`0x139810`/`0x139F50`/`0x13A740`/`0x13AA10`/`0x13AC90` | — | CheckGameClientOpen, SelectChannel, SelectCharacter, PostProcess, WaitForWindow, FixWindowPosition |
| `0x13B7AC`/`0x13B820`/`0x13BB50`/`0x13C320`/`0x13C990`/`0x13EE90` | — | GetPlans wrapper, QR download/texture, CreatePayment UI, RedeemCoupon, cửa sổ Top‑Up (map sub/coupon/QR), polling CheckPaymentStatus |

Bản CSV đầy đủ 385 hàm được lọc theo chuỗi ứng dụng / import: `docs/go_client_app_functions.csv` (cột RVA, Size, số chuỗi app khớp, GhostCore APIs, API khác, chuỗi). Lưu ý CSV là kết quả quét tự động nên còn lẫn ít dòng nhiễu do chuỗi trùng với ImGui/STL (`##List`, `exists`, `Right`…).

### 7.1 GhostCore.dll – nhóm export chính (543 export)
- `Config` (~51 export): `Instance, Load, Save, MigrateOldConfig, LoadBotConfig/SaveBotConfig/RenameBotConfig/GetAvailableBotConfigs, LoadPartyConfig/SavePartyConfig/RenamePartyConfig/GetAvailablePartyConfigs, LoadPatrolMap/SavePatrolMap, AddSkill/AddBuffSkill, GetBotConfig(Mutable), GetItemProcessorConfig(Mutable), GetFilterOpcodes/ShouldForwardOpcode, Get/Set* (server host/port, sub id, language, EULA, heartbeat, reconnect, batch interval, game window...)`.
- `ProtocolHandler` (~82 export): `Connect, Disconnect, Login, ProcessIncoming, Send*` (StartAuto, Heartbeat, Logout, PacketBatch, BotConfig, FocusStatusChange, MonsterFilter, PatrolStart/Stop, RequestMapData), `GetStats/GetLocalIP/IsConnected/SetCallbacks/SetMapUpdateQueue`, toàn bộ `Decode*`/`Encode*` message, `Read/Write*`.
- `CommandExecutor` (~106 export): như mục 4.E–F (start/stop threads, queue commands, handlers, callbacks, state getters).
- `InputManager` (~54 export): tìm/capture cửa sổ game, KeyPress/Down/Up, UseSkill, Jump/DoubleJump/HighJump/Down/JumpDown/DoubleDown, MoveLeft/Right/StopMove, FacingLeft/Right, SendChat, PathFinding/StopPathFinding, block attack/movement, fast key, scan code, random delay, Chat mode check, game version.
- `PacketCapture` (~30 export): Initialize/StartCapture/StopCapture/SwitchAdapter, callbacks (packet/captcha/login success/char selected/channel switch/disconnect), stats, filter opcode, interfaces list.
- `HTTPClient` (~18), `TCPClient` (~17), `PathFinder` (~16), `ExecutionCoordinator` (~16), `WindowFocusMonitor` (~14), `CryptoHandler` (~9), `AutoLoginConfig` (~3), `ItemProcessorConfig` (~2), free functions (`GenerateHWID`, `GetConnectionStateName`, `GetStateName`, `IPv4ToUint32`, `Uint32ToIPv4`, constants).

---

## 8. Các chuỗi đáng chú ý (bằng chứng tiêu biểu)
- Giao diện/log đặc trưng: `"Go Client"`, `"GOnlineClient"`, `"##ReconnectOverlay"`, `"Thêm ngày sử dụng"`, `"Bản quyền: còn %d ngày %d giờ"`, `"License: EXPIRED"`, `"[HOTKEY] Toggle Manager Item pressed (F11)"`, `"[CaptchaFeature] Packet Detected! Engaging Critical Mode..."`, `"[AutoLogin] === Login Sequence START ==="`, `"[Shopping] [Stage 1/6]..."`.
- URL/host: `login.chamthoi.com`, `https://go.chamthoi.com/appcast.xml`, `https://discord.gg/jxJURMKa`, `https://t.me/huyjav`, `https://api.qrserver.com/v1/create-qr-code/?size=160x160&data=`, `https://api.qrserver.com/v1/create-qr-code/?size=150x150&data=`, `/api/telegram/link?login_token=`.
- Tên process/cửa sổ game: `VTCZone.exe`, `GhostOnlineVTC.exe`, `GhostOnlineVTC`, `VTCZone`.
- Danh sách opcode/sub‑packet nhắc trong log: `0x73D` (captcha), `0x14` (char selected / channel switch), `0x42` (game entered / map load).

---

## 9. Phần chưa xác định / cần kiểm chứng động
1. **Thuật toán crypto chi tiết**: đã thấy hằng số ChaCha20 (`expand 32-byte k`), ECDH + verify chữ ký server; chưa disassembly `CryptoHandler`/handshake để xác nhận chính xác đường cong (X25519/Ed25519?), chế độ mã hoá (ChaCha20‑Poly1305? nonce/counter), định dạng khóa/chữ ký. Cách nhanh nhất: xref/đọc `CryptoHandler::GenerateKeyPair`, `ComputeSharedSecret`, `DeriveSessionKey`, `Encrypt/Decrypt` (GhostCore RVA trong export; export table có tên đầy đủ) hoặc breakpoint trong lúc handshake.
2. **Định dạng byte của các message game** (`Decode*`): biết tên trường/ý nghĩa từ tên hàm + log, chưa dump layout từng byte. Cách nhanh: disassemble các hàm `Decode*` (export GhostCore, tên đầy đủ) hoặc sniff handshake/login với server test.
3. **Toàn bộ opcode GamePacket**: danh sách opcode capture do `LoginResponse` cấp động từ server; chỉ một số opcode xuất hiện literal trong log (0x73D, 0x14, 0x42). Muốn đủ thì bắt lúc login để lấy `opcodes[]` trong response hoặc hook `DecodeLoginResponse`.
4. **RecoveryFeature**: chỉ thấy log Started/Stopped và 2 callback — vai trò chính xác chưa rõ; cần xem luồng trong `ItemProcessor::Start` (0x9F270) hoặc chạy thử.
5. **Chế độ/giá trị số của một số enum UI** (target_mode 1..5, party_exp/drop_share_type mapping 0..3, FeaturePriority thứ tự ưu tiên): suy từ chuỗi/UI, chưa đọc bảng jump/enum.
6. **Base URL HTTP**: code dựng chuỗi `http`/`https` + `server_host` + `server_port` + path (WinHTTP `WinHttpConnect`); chưa xác nhận server có bật TLS hay không (port 443 gợi ý HTTPS).
7. **Hành vi runtime thực tế** (UI, ảnh template, trạng thái coordinator, kết quả trong game): tài liệu này không chạy thử `go_client.exe`; có thể đối chiếu nhanh bằng cách chạy GoC với game đang mở (cẩn thận quyền admin + XIGNCODE của game) để xác nhận các nhãn UI/log.

---

## 10. Ghi chú phụ
- Tài liệu chỉ đọc phân tích 2 binary và các config mẫu trong `D:\REA`; không sửa file nào của project (chỉ thêm thư mục `docs/`).
- File `docs/go_client_app_functions.csv` kèm theo là bảng hàm go_client.exe sinh tự động từ bước quét xref; nên dùng làm chỉ mục tra cứu RVA khi mở binary trong IDA/Ghidra/r2.
