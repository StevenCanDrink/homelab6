"""Chat queue management (port of GhostCore::CommandExecutor chat thread)."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from ..core.context import AppContext
from ..core.threads import StoppableThread
from ..vision.template import VisionUnavailable, require_vision
from .base import inven_tpl


@dataclass
class ChatQueueItem:
    message: str
    delay: float = 0.0
    repeat: bool = False
    is_party_request: bool = False
    ready_at: float = field(default_factory=time.monotonic)
    sending: bool = False
    sent: bool = False


class ChatManager(StoppableThread):
    """Threaded chat sender with delay/repeat/party-request semantics."""

    TICK = 0.2

    def __init__(self, ctx: AppContext) -> None:
        super().__init__("chat")
        self.ctx = ctx
        self._lock = threading.RLock()
        self._queue: list[ChatQueueItem] = []
        self._id_seq = 0
        self._chat_mode_template_checked = False
        # Auto-chat schedule from config.bot.chat.messages: index -> entry
        # {sig, text, delay, repeat, party_only, next, done}.
        self._auto: dict[int, dict[str, Any]] = {}
        self._chat_tpl_cache: Optional[tuple[Any, Any]] = None
        # InputManager uses this callback to verify chat input state before
        # opening (Enter) and after sending (Enter/retry).
        try:
            self.ctx.input.set_is_chat_mode_active_callback(self._is_chat_mode_active)
        except Exception:  # noqa: BLE001
            pass

    def reset_state(self) -> None:
        """Reset automatic template scheduling (called on every bot Start)."""
        with self._lock:
            self._auto.clear()

    # -- queue API --------------------------------------------------------
    def add_to_queue(self, message: str, delay: float = 0.0, repeat: bool = False,
                     is_party_request: bool = False) -> int:
        with self._lock:
            self._id_seq += 1
            item = ChatQueueItem(message=message, delay=float(delay), repeat=bool(repeat),
                                 is_party_request=bool(is_party_request),
                                 ready_at=time.monotonic() + float(delay))
            self._queue.append(item)
            self.log.info("Added message #%d to queue (immediate)", self._id_seq)
            return self._id_seq

    def remove_from_queue(self, index: int) -> bool:
        with self._lock:
            if 0 <= index < len(self._queue):
                self._queue.pop(index)
                self.log.info("Removed message #%d from queue", index)
                return True
            return False

    def clear_queue(self) -> None:
        with self._lock:
            self._queue.clear()
            self.log.info("Cleared chat queue")

    def get_queue(self) -> list[dict[str, Any]]:
        with self._lock:
            now = time.monotonic()
            out = []
            for i, it in enumerate(self._queue):
                out.append({
                    "index": i,
                    "message": it.message,
                    "delay": it.delay,
                    "repeat": it.repeat,
                    "is_party_request": it.is_party_request,
                    "remaining": max(0.0, it.ready_at - now),
                    "sending": it.sending,
                    "sent": it.sent,
                })
            return out

    def queue_size(self) -> int:
        with self._lock:
            return len(self._queue)

    # -- helpers ----------------------------------------------------------
    def _load_chat_templates(self) -> Optional[tuple[Any, Any]]:
        """Load dialog_chat_res3 template frames (0.png active, 1.png inactive)."""
        if self._chat_tpl_cache is not None:
            return self._chat_tpl_cache
        try:
            cv2, np = require_vision()
            path0 = self.ctx.vision.resolve(inven_tpl("dialog_chat_res3.spr"))
            path1 = path0.with_name("1.png")
            if not path0.is_file() or not path1.is_file():
                return None
            tmpl0 = cv2.imdecode(np.frombuffer(path0.read_bytes(), dtype=np.uint8),
                                 cv2.IMREAD_GRAYSCALE)
            tmpl1 = cv2.imdecode(np.frombuffer(path1.read_bytes(), dtype=np.uint8),
                                 cv2.IMREAD_GRAYSCALE)
            if tmpl0 is None or tmpl1 is None:
                return None
            self._chat_tpl_cache = (tmpl0, tmpl1)
            return self._chat_tpl_cache
        except (VisionUnavailable, OSError, ValueError):
            return None
        except Exception as exc:  # noqa: BLE001
            self.log.debug("[Chat] load templates failed: %s", exc)
            return None

    def _is_chat_mode_active(self) -> Optional[bool]:
        """Detect whether the game chat input box is currently open.

        Returns True (chat input open), False (closed/inactive bar visible) or
        None when detection is disabled or unavailable (headless/capture fail).
        """
        if not bool(self.ctx.config.item.general.get("enable_chat_check", True)):
            return None
        screen = self.ctx.input.capture_game_window()
        if screen is None:
            return None
        templates = self._load_chat_templates()
        if templates is None:
            return None
        tmpl0, tmpl1 = templates
        try:
            cv2, _np = require_vision()
            gray = cv2.cvtColor(screen, cv2.COLOR_BGR2GRAY) if len(screen.shape) == 3 else screen
            h, w = gray.shape[:2]
            roi = gray[max(0, h - 40):h, 0:min(w, 450)]
            if roi.size == 0:
                return None

            def score(tmpl) -> float:
                if tmpl.shape[0] > roi.shape[0] or tmpl.shape[1] > roi.shape[1]:
                    return 0.0
                return float(cv2.matchTemplate(roi, tmpl, cv2.TM_CCOEFF_NORMED).max())

            # Inactive/closed chat bar (light empty strip) matches frame 1.
            if score(tmpl1) >= 0.88:
                return False
            # Active chat input (dark box) matches the right (empty) patches
            # of frame 0 even when the tab label/text is present on the left.
            tw = tmpl0.shape[1]
            if tw >= 80:
                patches = [tmpl0[:, tw - 70:tw - 5], tmpl0[:, tw - 120:tw - 5],
                           tmpl0[:, 120:min(tw, 250)]]
            else:
                patches = [tmpl0]
            if any(p.size and score(p) >= 0.80 for p in patches if p.shape[1] > 4):
                return True
            return None
        except Exception as exc:  # noqa: BLE001
            self.log.debug("[Chat] chat mode detection failed: %s", exc)
            return None

    # -- worker -----------------------------------------------------------
    def loop(self) -> None:
        while not self.stop_requested():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("chat tick failed: %s", exc)
            self.sleep(self.TICK)

    def _sync_auto_schedule(self, now: float) -> None:
        """Reconcile auto-chat entries with config.bot.chat.messages."""
        chat_cfg = self.ctx.config.bot.chat
        enabled = bool(chat_cfg.get("chat_enabled", False))
        templates = list(chat_cfg.get("messages", []) or [])
        wanted: dict[int, dict[str, Any]] = {}
        if enabled:
            for i, m in enumerate(templates):
                if not bool(m.get("enabled", True)):
                    continue
                text = str(m.get("message", "") or "")
                if not text.strip():
                    continue
                try:
                    delay = max(0.0, float(m.get("delay", 60) or 0))
                except (TypeError, ValueError):
                    delay = 60.0
                repeat = bool(m.get("repeat", False))
                party_only = bool(m.get("is_party_request", False))
                sig = (text, delay, repeat, party_only)
                prev = self._auto.get(i)
                if prev is not None and prev.get("sig") == sig:
                    ent = dict(prev)
                else:
                    # New / edited template: first send immediately when the
                    # bot is running; repeats wait `delay` seconds.
                    ent = {"sig": sig, "text": text, "delay": delay,
                           "repeat": repeat, "party_only": party_only,
                           "next": now, "done": False, "startup_sent": False}
                    self.log.info("[Chat] Auto message #%d scheduled: %s", i, text)
                wanted[i] = ent
        self._auto = wanted

    def _tick(self) -> None:
        if not self.ctx.bot_running:
            return
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            return
        if coord.is_chat_sending():
            return
        if not self.ctx.input.is_game_window_focused():
            return
        state = self.ctx.state.get()
        if state.player.dead:
            return
        now = time.monotonic()
        startup = self.ctx.extra.get("startup")
        manual: ChatQueueItem | None = None
        auto_idx: int | None = None
        auto_sig = None
        text = ""
        startup_chat_mode = False
        with self._lock:
            self._sync_auto_schedule(now)
            # Startup order: send every enabled auto-chat template once
            # BEFORE any buff or combat activity; manual queue waits too.
            startup_chat_mode = bool(startup is not None and startup.get("chat"))
            if startup_chat_mode:
                if not self._auto or all(
                        e.get("startup_sent") or e.get("done")
                        for e in self._auto.values()):
                    startup["chat"] = False
                    startup_chat_mode = False
            if not startup_chat_mode:
                # Manual chat queue items have priority after startup chat.
                while True:
                    due = next((it for it in self._queue
                                if not it.sending and it.ready_at <= now), None)
                    if due is None:
                        break
                    if due.is_party_request and state.party_in_party:
                        try:
                            self._queue.remove(due)
                        except ValueError:
                            pass
                        self.log.info("Skipping party-request message (already in party): %s", due.message)
                        continue
                    manual = due
                    break
            if manual is None:
                for idx in sorted(self._auto):
                    ent = self._auto[idx]
                    if ent.get("done") or ent.get("next") is None or ent["next"] > now:
                        continue
                    if startup_chat_mode and ent.get("startup_sent"):
                        continue
                    if ent.get("party_only") and state.party_in_party:
                        # Retry shortly so it sends soon after leaving party.
                        ent["next"] = now + 1.0
                        continue
                    auto_idx = idx
                    auto_sig = ent.get("sig")
                    break
            if manual is None and auto_idx is None:
                return
            if state.player.hp_pct < 30:
                self.log.info("HP low, waiting 2s for recovery before sending chat...")
                if manual is not None:
                    manual.ready_at = now + 2.0
                elif auto_idx is not None:
                    self._auto[auto_idx]["next"] = now + 2.0
                return
            if manual is not None:
                manual.sending = True
                text = manual.message
            else:
                ent = self._auto[auto_idx]
                text = ent["text"]
                # Reserve the auto slot while sending; rescheduled below.
                ent["next"] = now + 2.0
        coord.set_chat_sending(True)
        ok = False
        try:
            # Stop skill casts / movement BEFORE opening the chat box so no
            # queued skill key can fire into chat or duplicate after repeat.
            app = getattr(self.ctx, "app", None)
            if app is not None and hasattr(app, "prepare_chat_input"):
                try:
                    app.prepare_chat_input()
                except Exception as exc:  # noqa: BLE001
                    self.log.debug("[Chat] prepare_chat_input error: %s", exc)
            if not self.ctx.input.dry_run and not self.ctx.input.simulate:
                time.sleep(0.12)  # let Combat/Buff/Heal ticks observe the gate
            self.log.info("Sending chat message: %s", text)
            ok = bool(self.ctx.input.send_chat(text))
        except Exception as exc:  # noqa: BLE001
            self.log.warning("[Chat] Failed to send message: %s", exc)
            ok = False
        finally:
            coord.set_chat_sending(False)
        with self._lock:
            now2 = time.monotonic()
            if manual is not None:
                manual.sending = False
                if ok:
                    manual.sent = True
                    if manual.repeat:
                        manual.ready_at = now2 + max(1.0, float(manual.delay))
                    else:
                        try:
                            self._queue.remove(manual)
                        except ValueError:
                            pass
                else:
                    manual.ready_at = now2 + 2.0
            elif auto_idx is not None:
                ent = self._auto.get(auto_idx)
                if ent is not None and ent.get("sig") == auto_sig:
                    if ok:
                        if startup_chat_mode:
                            ent["startup_sent"] = True
                        if ent.get("repeat"):
                            ent["next"] = now2 + max(1.0, float(ent.get("delay", 0.0)))
                        else:
                            ent["done"] = True
                            ent["next"] = None
                    else:
                        ent["next"] = now2 + 2.0
                if (ok and startup is not None and startup.get("chat")
                        and self._auto
                        and all(e.get("startup_sent") or e.get("done")
                                for e in self._auto.values())):
                    startup["chat"] = False


def Feature_find(ctx: AppContext, template: str):
    """Small helper to look up a template without instantiating a Feature."""
    try:
        from ..vision.template import VisionUnavailable
        screen = ctx.input.capture_game_window()
        if screen is None:
            return None
        return ctx.vision.match(screen, template, 0.7, None, "gray")
    except (VisionUnavailable, FileNotFoundError):
        return None
    except Exception:
        return None
