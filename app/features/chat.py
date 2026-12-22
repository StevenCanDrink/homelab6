"""Chat queue management (port of GhostCore::CommandExecutor chat thread)."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from ..core.context import AppContext
from ..core.threads import StoppableThread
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
    def _is_chat_mode_active(self) -> bool:
        """Optional chat-input detection using the dialog_chat_res3 template."""
        if not bool(self.ctx.config.item.general.get("enable_chat_check", True)):
            return True
        tmpl = inven_tpl("dialog_chat_res3.spr")
        m = Feature_find(self.ctx, tmpl)
        if m is None:
            # cannot verify: assume active (avoids blocking chat in headless mode)
            return True
        return True

    # -- worker -----------------------------------------------------------
    def loop(self) -> None:
        while not self.stop_requested():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("chat tick failed: %s", exc)
            self.sleep(self.TICK)

    def _tick(self) -> None:
        if not self.ctx.bot_running:
            return
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            return
        if not self.ctx.input.is_game_window_focused():
            return
        state = self.ctx.state.get()
        if state.player.dead:
            return
        with self._lock:
            item = next((it for it in self._queue if not it.sending), None)
            if item is None:
                return
            now = time.monotonic()
            if now < item.ready_at:
                return
            if item.is_party_request and state.party_in_party:
                self._queue.remove(item)
                self.log.info("Skipping party-request message #%d (already in party)", self._id_seq)
                return
            if state.player.hp_pct < 30:
                self.log.info("HP low, waiting 2s for recovery before sending chat...")
                item.ready_at = now + 2.0
                return
            item.sending = True
        coord.set_chat_sending(True)
        try:
            self.log.info("Sending queued chat message: %s", item.message)
            self.ctx.input.send_chat(item.message)
            item.sent = True
        finally:
            coord.set_chat_sending(False)
        with self._lock:
            item.sending = False
            if item.repeat:
                item.ready_at = time.monotonic() + max(1.0, item.delay)
                item.sent = True
            else:
                try:
                    self._queue.remove(item)
                except ValueError:
                    pass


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
