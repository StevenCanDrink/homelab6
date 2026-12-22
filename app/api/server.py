"""Local HTTP + SSE API used by the Tauri frontend (and for debugging)."""
from __future__ import annotations

import base64
import binascii
import json
import logging
import mimetypes
import queue
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .. import APP_NAME, __version__
from ..paths import DATA_DIR, IMAGES_DIR
from ..vision.template import list_item_templates

log = logging.getLogger("goc.api")

ALLOWED_ORIGIN_PREFIXES = (
    "tauri://", "http://tauri.localhost", "https://tauri.localhost",
    "http://localhost", "http://127.0.0.1",
)
ASSET_ROOTS = [IMAGES_DIR, DATA_DIR / "players", DATA_DIR / "guide", DATA_DIR / "font"]
MAX_JSON_BODY = 16 * 1024 * 1024


def _decode_blob(value: Any, encoding: str = "auto") -> bytes:
    """Decode a JSON binary field: hex/base64 string or {"hex"|"base64"|"data": ...}."""
    if isinstance(value, dict):
        if value.get("hex") is not None:
            return bytes.fromhex("".join(str(value["hex"]).split()))
        if value.get("base64") is not None:
            return base64.b64decode(str(value["base64"]))
        if value.get("data") is not None:
            return _decode_blob(value["data"], str(value.get("encoding") or encoding))
        raise ValueError("binary field is missing")
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("binary field is required (hex or base64 string)")
    enc = (encoding or "auto").lower()
    s = "".join(value.split())
    if enc == "base64":
        try:
            return base64.b64decode(s, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"invalid base64 data: {exc}") from exc
    if enc == "hex":
        try:
            return bytes.fromhex(s)
        except ValueError as exc:
            raise ValueError(f"invalid hex data: {exc}") from exc
    if len(s) >= 2 and len(s) % 2 == 0 and all(c in "0123456789abcdefABCDEF" for c in s):
        return bytes.fromhex(s)
    try:
        return base64.b64decode(s, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"invalid hex/base64 data: {exc}") from exc


class ApiHandler(BaseHTTPRequestHandler):
    server_version = "GoCLiteAPI/1.0"
    protocol_version = "HTTP/1.1"

    # -- helpers ----------------------------------------------------------
    @property
    def svc(self):
        return self.server.service  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:  # silence default stderr access log
        log.debug("%s - %s", self.address_string(), fmt % args)

    def _origin_allowed(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin or origin == "null":
            return True
        return any(origin.startswith(p) for p in ALLOWED_ORIGIN_PREFIXES)

    def _send_cors(self) -> None:
        origin = self.headers.get("Origin")
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        else:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Auth-Token")

    def _authorized(self) -> bool:
        token = getattr(self.server, "token", "") or ""
        if not token:
            return True
        auth = self.headers.get("Authorization", "")
        if auth == f"Bearer {token}":
            return True
        if self.headers.get("X-Auth-Token", "") == token:
            return True
        return False

    def _send_json(self, status: int, obj: Any) -> None:
        data = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self._send_cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > MAX_JSON_BODY:
            raise ValueError("Request body too large")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"Invalid JSON: {exc}") from exc
        return data if isinstance(data, dict) else {"value": data}

    # -- HTTP verbs -------------------------------------------------------
    def do_OPTIONS(self) -> None:  # noqa: N802
        if not self._origin_allowed():
            self._send_json(403, {"error": "origin not allowed"})
            return
        self.send_response(204)
        self._send_cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if not self._origin_allowed():
            self._send_json(403, {"error": "origin not allowed"})
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            self._send_json(200, {"ok": True, "name": APP_NAME, "version": __version__,
                                  "simulate": self.svc.simulate, "dry_run": self.svc.dry_run,
                                  "vision_ok": self.svc.vision_ok()})
            return
        auth_ok = self._authorized()
        if not auth_ok and (path == "/api/assets/image" or
                            (path.startswith("/api/map/") and path.endswith("/image"))):
            # <img> tags cannot send Authorization headers: allow ?token= for static assets
            token = getattr(self.server, "token", "") or ""
            if token and (query.get("token") or [""])[0] == token:
                auth_ok = True
        if not auth_ok:
            self._send_json(401, {"error": "unauthorized"})
            return
        try:
            if path == "/api/state":
                self._send_json(200, self.svc.snapshot())
            elif path == "/api/events":
                self._handle_sse()
            elif path == "/api/profiles":
                snap = self.svc.config.snapshot()
                self._send_json(200, {"bot": snap["profiles"]["bot"], "party": snap["profiles"]["party"],
                                      "bot_name": snap["bot_name"], "party_name": snap["party_name"]})
            elif path == "/api/chat/queue":
                self._send_json(200, {"queue": self.svc.chat.get_queue()})
            elif path == "/api/quests":
                from ..features.quest import list_quest_catalog
                self._send_json(200, list_quest_catalog())
            elif path == "/api/items":
                category = (query.get("category") or [None])[0]
                self._send_json(200, {"items": list_item_templates(category)})
            elif path == "/api/sample_config":
                import configparser
                cp = configparser.ConfigParser(interpolation=None)
                sample = self.svc.root / "sample_config.ini"
                sections: dict[str, dict[str, Any]] = {}
                if sample.is_file():
                    try:
                        cp.read_string(sample.read_text(encoding="utf-8-sig", errors="replace"))
                        for sec in cp.sections():
                            sections[sec] = {k: cp.get(sec, k) for k in cp.options(sec)}
                    except Exception:
                        sections = {}
                self._send_json(200, {"sections": sections})
            elif path == "/api/assets/image":
                rel = (query.get("path") or [""])[0]
                self._serve_asset(rel)
            elif path == "/api/maps":
                info = self.svc.maps.info()
                info["current"] = self.svc.state.get().map_key
                self._send_json(200, info)
            elif path == "/api/network":
                self._send_json(200, self.svc.network_status())
            elif path.startswith("/api/map/"):
                rest = path[len("/api/map/"):]
                if rest.endswith("/image"):
                    key = urllib.parse.unquote(rest[:-len("/image")])
                    self._serve_map_image(key)
                else:
                    key = urllib.parse.unquote(rest)
                    meta = self.svc.prepare_map(key)
                    if meta is None:
                        self._send_json(404, {"error": f"map not found: {key}"})
                    else:
                        meta["state_map_key"] = self.svc.state.get().map_key
                        self._send_json(200, meta)
            elif path.startswith("/api/patrol/"):
                map_key = urllib.parse.unquote(path[len("/api/patrol/"):])
                self._send_json(200, {"map_key": map_key, "lists": self.svc.patrol_snapshot(map_key)})
            else:
                self._send_json(404, {"error": "not found"})
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            log.exception("GET %s failed: %s", path, exc)
            self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._origin_allowed():
            self._send_json(403, {"error": "origin not allowed"})
            return
        if not self._authorized():
            self._send_json(401, {"error": "unauthorized"})
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            body = self._read_json()
            result = self._route_post(path, body)
            if result is not None:
                self._send_json(200, result)
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            log.exception("POST %s failed: %s", path, exc)
            self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})

    # -- routing ----------------------------------------------------------
    def _route_post(self, path: str, body: dict) -> Any:
        svc = self.svc
        if path == "/api/bot/start":
            started = svc.start_bot()
            return {"ok": True, "started": started, "bot_running": svc.bot_running}
        if path == "/api/bot/stop":
            stopped = svc.stop_bot()
            return {"ok": True, "stopped": stopped, "bot_running": svc.bot_running}
        if path == "/api/bot/toggle":
            running = svc.toggle_bot()
            return {"ok": True, "bot_running": running}
        if path == "/api/config/bot":
            svc.apply_config("bot", body)
            return {"ok": True}
        if path == "/api/config/party":
            svc.apply_config("party", body)
            return {"ok": True}
        if path == "/api/config/item":
            svc.apply_config("item", body)
            return {"ok": True}
        if path == "/api/config/general":
            svc.apply_config("general", body)
            return {"ok": True}
        if path.startswith("/api/profiles/"):
            parts = path[len("/api/profiles/"):].split("/")
            if len(parts) == 2 and parts[0] in ("bot", "party"):
                kind, action = parts
                if action == "save":
                    name = str(body.get("name", "") or "")
                    if not name:
                        raise ValueError("name is required")
                    return {"ok": True, "name": svc.save_profile(kind, name)}
                if action == "load":
                    name = str(body.get("name", "") or "")
                    if not svc.load_profile(kind, name):
                        raise ValueError(f"Profile not found: {name}")
                    return {"ok": True}
                if action == "rename":
                    old = str(body.get("old") or body.get("name") or "")
                    new = str(body.get("new") or "")
                    if not old or not new:
                        raise ValueError("old and new names are required")
                    res = svc.rename_profile(kind, old, new)
                    if res is None:
                        raise ValueError("Profile not found")
                    return {"ok": True, "name": res}
                if action == "delete":
                    name = str(body.get("name", "") or "")
                    if not svc.delete_profile(kind, name):
                        raise ValueError("Profile not found")
                    return {"ok": True}
            raise ValueError("Unknown profile endpoint")
        if path.startswith("/api/patrol/"):
            rest = path[len("/api/patrol/"):].split("/")
            if len(rest) == 2:
                map_key = urllib.parse.unquote(rest[0])
                action = rest[1]
                if action == "list":
                    name = str(body.get("name") or "default")
                    patch = {k: v for k, v in body.items() if k != "name"}
                    return {"ok": True, "lists": svc.patrol_update_list(map_key, name, patch)}
                if action == "add-current":
                    name = str(body.get("list") or "default")
                    dwell = int(body.get("dwell", 0) or 0)
                    return {"ok": True, "lists": svc.patrol_add_current(map_key, name, dwell)}
                if action == "waypoints":
                    name = str(body.get("list") or "default")
                    wps = body.get("waypoints") or []
                    return {"ok": True, "lists": svc.patrol_update_list(map_key, name, {"waypoints": wps})}
                if action == "delete-waypoint":
                    name = str(body.get("list") or "default")
                    idx = int(body.get("index", -1))
                    return {"ok": True, "lists": svc.patrol_delete_waypoint(map_key, name, idx)}
                if action == "activate":
                    name = str(body.get("list") or "default")
                    svc.patrol_activate(map_key, name)
                    return {"ok": True}
                if action == "delete-list":
                    name = str(body.get("list") or "")
                    if not name:
                        raise ValueError("list is required")
                    return {"ok": True, "lists": svc.patrol_delete_list(map_key, name)}
                if action == "rename-list":
                    old = str(body.get("old") or "")
                    new = str(body.get("new") or "")
                    if not old or not new:
                        raise ValueError("old and new are required")
                    return {"ok": True, "lists": svc.patrol_rename_list(map_key, old, new)}
            raise ValueError("Unknown patrol endpoint")
        if path == "/api/safeplace":
            map_key = str(body.get("map_key") or "")
            x = body.get("x")
            y = body.get("y")
            res = svc.set_safeplace(map_key, None if x is None else float(x), None if y is None else float(y))
            return {"ok": True, **res}
        if path.startswith("/api/features/") and path.endswith("/trigger"):
            name = path[len("/api/features/"):-len("/trigger")]
            return self._trigger_feature(name, body)
        if path == "/api/features/auto_login/cancel":
            svc.auto_login.cancel_login()
            return {"ok": True, "feature": "auto_login_cancel"}
        if path == "/api/party/scan":
            members = svc.party.scan_party_members()
            return {"ok": True, "members": members}
        if path == "/api/party/invite":
            name = str(body.get("name", "") or "")
            if not name:
                raise ValueError("name is required")
            svc.party.enqueue_invite(name)
            return {"ok": True}
        if path == "/api/party/chat":
            svc.notify_chat(str(body.get("sender", "")), str(body.get("message", "")))
            return {"ok": True}
        if path == "/api/chat/add":
            msg = str(body.get("message", "") or "")
            if not msg:
                raise ValueError("message is required")
            idx = svc.chat_add(msg, float(body.get("delay", 0) or 0), bool(body.get("repeat", False)),
                               bool(body.get("is_party_request", False)))
            return {"ok": True, "id": idx}
        if path == "/api/chat/remove":
            return {"ok": svc.chat_remove(int(body.get("index", -1)))}
        if path == "/api/chat/clear":
            svc.chat_clear()
            return {"ok": True}
        if path == "/api/window/focus":
            ok = svc.window.focus_game_window()
            return {"ok": ok}
        if path == "/api/event/captcha":
            svc.notify_captcha_packet()
            return {"ok": True}
        if path == "/api/event/char_selected":
            svc.notify_char_selected()
            return {"ok": True}
        if path == "/api/event/game_entered":
            svc.notify_game_entered()
            return {"ok": True}
        if path == "/api/event/disconnect":
            svc.notify_disconnect()
            return {"ok": True}
        if path == "/api/event/pet_die":
            svc.notify_pet_die(int(body.get("session_id", 0) or 0))
            return {"ok": True}
        if path == "/api/event/player_dead":
            svc.notify_player_dead()
            return {"ok": True}
        if path == "/api/maps/ingest":
            key = str(body.get("key") or "").strip()
            if not key:
                raise ValueError("key is required")
            raw = _decode_blob(body if body.get("data") is not None or body.get("data_hex") is not None
                               else body.get("hex"), str(body.get("encoding") or "auto"))
            snap = svc.ingest_map_binary(key, raw, select=bool(body.get("select", True)))
            return {"ok": True, "map": snap}
        if path.startswith("/api/map/") and path.endswith("/ingest"):
            key = urllib.parse.unquote(path[len("/api/map/"):-len("/ingest")])
            if "data_hex" in body:
                raw = _decode_blob({"hex": body["data_hex"]})
            else:
                raw = _decode_blob(body.get("data") if body.get("data") is not None else body.get("base64"),
                                   str(body.get("encoding") or "auto"))
            snap = svc.ingest_map_binary(key, raw, select=bool(body.get("select", True)))
            return {"ok": True, "map": snap}
        if path == "/api/ingest/goc":
            frames = body.get("frames")
            if frames is None:
                one = body.get("frame")
                if one is None:
                    one = body.get("data")
                if one is None and body.get("data_hex") is not None:
                    one = {"hex": body["data_hex"]}
                frames = [one] if one is not None else []
            if not isinstance(frames, list):
                raise ValueError("frames must be a list")
            enc = str(body.get("encoding") or "auto")
            results = []
            for i, item in enumerate(frames):
                try:
                    raw = _decode_blob(item, enc)
                except ValueError as exc:
                    results.append({"ok": False, "index": i, "error": str(exc)})
                    continue
                results.append(svc.ingest_goc_frame(raw))
            return {"ok": all(r.get("ok") for r in results) if results else False,
                    "count": len(results), "results": results}
        if path == "/api/ingest/raw":
            if "data_hex" in body:
                raw = _decode_blob({"hex": body["data_hex"]})
            else:
                raw = _decode_blob(body.get("data") if body.get("data") is not None else body.get("base64"),
                                   str(body.get("encoding") or "auto"))
            direction = str(body.get("direction") or "server")
            if direction not in ("server", "client"):
                raise ValueError("direction must be 'server' or 'client'")
            packets = svc.ingest_raw_packets(raw, direction)
            return {"ok": True, "count": len(packets), "packets": packets}
        if path == "/api/capture/start":
            return svc.start_packet_capture(str(body.get("bpf") or ""), str(body.get("device") or ""))
        if path == "/api/capture/stop":
            return svc.stop_packet_capture()
        if path == "/api/shutdown":
            threading.Thread(target=self._shutdown_async, daemon=True).start()
            return {"ok": True, "shutting_down": True}
        raise ValueError("Unknown endpoint")

    def _trigger_feature(self, name: str, body: dict) -> dict:
        svc = self.svc
        if name == "item_management":
            svc.item_management.trigger_now()
        elif name == "shopping":
            svc.shopping.trigger_now()
        elif name in ("quick_quest", "quest"):
            svc.quest.trigger_now()
        elif name == "item_buff":
            svc.item_buff.reset_exhausted()
            svc.buff.force_start_buff_thread()
        elif name == "fill_cashshop":
            kind = str(body.get("kind", "hp") or "hp").lower()
            svc.fill_cashshop.trigger_fill(kind if kind in ("hp", "mp") else "hp")
        elif name == "revive_pet":
            svc.revive_pet.trigger_now()
        elif name == "auto_login":
            svc.auto_login.trigger_login()
        elif name == "auto_login_cancel":
            svc.auto_login.cancel_login()
        elif name == "captcha":
            svc.captcha.trigger_manual()
        elif name == "recovery":
            pass
        else:
            raise ValueError(f"Unknown feature: {name}")
        return {"ok": True, "feature": name}

    def _shutdown_async(self) -> None:
        time.sleep(0.2)
        try:
            self.svc.shutdown()
        finally:
            try:
                self.server.shutdown()  # type: ignore[attr-defined]
            except Exception:
                pass

    # -- SSE --------------------------------------------------------------
    def _handle_sse(self) -> None:
        svc = self.svc
        try:
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
        except Exception:
            return
        q = svc.bus.subscribe()
        last_state = 0.0

        def write_event(event: str, data: Any) -> bool:
            try:
                payload = json.dumps(data, ensure_ascii=False, default=str)
                self.wfile.write(f"event: {event}\ndata: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
                return True
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return False

        try:
            if not write_event("state", svc.snapshot()):
                return
            last_state = time.monotonic()
            last_beat = last_state
            while not getattr(self.server, "shutdown_requested", False):
                try:
                    ev = q.get(timeout=1.0)
                except queue.Empty:
                    now = time.monotonic()
                    if now - last_beat >= 10.0:
                        try:
                            self.wfile.write(b": keep-alive\n\n")
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                            break
                        last_beat = now
                    continue
                topic = ev.get("topic")
                if topic == "log":
                    if not write_event("log", ev.get("data")):
                        break
                    continue
                now = time.monotonic()
                # throttle state pushes to ~5/sec
                if now - last_state >= 0.2 or topic in ("bot_state", "config_updated", "profile_loaded", "app_shutdown"):
                    if not write_event("state", svc.snapshot()):
                        break
                    last_state = now
                    last_beat = now
        finally:
            svc.bus.unsubscribe(q)

    # -- static assets -----------------------------------------------------
    def _serve_map_image(self, key: str) -> None:
        png = self.svc.maps.image_png(key) if key else None
        if not png:
            self._send_json(404, {"error": f"map image not available: {key}"})
            return
        self.send_response(200)
        self._send_cors()
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(png)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            self.wfile.write(png)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _serve_asset(self, rel: str) -> None:
        rel = urllib.parse.unquote(rel)
        if not rel:
            self._send_json(404, {"error": "missing path"})
            return
        candidates = []
        for root in ASSET_ROOTS:
            try:
                p = (root / rel).resolve()
                if str(p).lower().startswith(str(root.resolve()).lower()) and p.is_file():
                    candidates.append(p)
                    break
            except Exception:
                continue
        if not candidates:
            self._send_json(404, {"error": "asset not found"})
            return
        path = candidates[0]
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        try:
            data = path.read_bytes()
        except Exception as exc:  # noqa: BLE001
            self._send_json(500, {"error": str(exc)})
            return
        self.send_response(200)
        self._send_cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass


class ThreadingApiServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    shutdown_requested = False  # type: ignore[assignment]

    def __init__(self, addr: tuple[str, int], service, token: str = "") -> None:
        super().__init__(addr, ApiHandler)
        self.service = service
        self.token = token
        self.shutdown_requested = False


class ApiServer:
    """Wrapper managing the HTTP server lifecycle."""

    def __init__(self, service, host: str = "127.0.0.1", port: int = 8765, token: str = "") -> None:
        self.service = service
        self.host = host
        self.token = token
        self.httpd = ThreadingApiServer((host, port), service, token)
        self.port = int(self.httpd.server_address[1])
        self.url = f"http://{host}:{self.port}"
        self._thread: threading.Thread | None = None

    def serve_forever(self) -> None:
        try:
            self.httpd.serve_forever(poll_interval=0.2)
        finally:
            self.httpd.shutdown_requested = True

    def start_background(self) -> None:
        self._thread = threading.Thread(target=self.serve_forever, name="api-server", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self.httpd.shutdown_requested = True
        try:
            self.httpd.shutdown()
        except Exception:
            pass
        try:
            self.httpd.server_close()
        except Exception:
            pass
