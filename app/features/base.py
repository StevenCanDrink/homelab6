"""Shared base classes and helpers for the automation features."""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Optional

from ..core.context import AppContext
from ..core.threads import StoppableThread
from ..vision.template import Match, VisionUnavailable

UI_VERSION = "1"  # folder version under data/images/inven|quest|login


def inven_tpl(name: str) -> str:
    return f"inven/{UI_VERSION}/{name}"


def quest_tpl(name: str, version: str = UI_VERSION) -> str:
    return f"quest/{version}/{name}"


def login_tpl(name: str) -> str:
    return f"login/{UI_VERSION}/{name}"


class Feature(StoppableThread):
    """Base for long-running automation features."""

    feature_name = "feature"

    def __init__(self, ctx: AppContext, name: str | None = None) -> None:
        self.feature_name = name or self.feature_name
        super().__init__(f"feat-{self.feature_name}")
        self.ctx = ctx
        self.status: dict[str, Any] = {"state": "idle", "detail": ""}
        self._last_log = 0.0

    # -- status -----------------------------------------------------------
    def set_status(self, state: str, **detail: Any) -> None:
        self.status = {"state": state, **detail}
        self.ctx.emit("feature_status", {"feature": self.feature_name, **self.status})

    def snapshot(self) -> dict[str, Any]:
        return {
            "name": self.feature_name,
            "running": self.is_alive() and not self.stop_requested(),
            "status": dict(self.status),
            "last_error": self.last_error,
        }

    def throttled_log(self, level: int, msg: str, *args: Any, interval: float = 2.0) -> None:
        now = time.monotonic()
        if now - self._last_log >= interval:
            self._last_log = now
            self.log.log(level, msg, *args)

    # -- vision helpers ---------------------------------------------------
    def vision_ready(self) -> bool:
        try:
            self.ctx.vision.load(inven_tpl("dialog.png"))
            return True
        except VisionUnavailable as exc:
            self.throttled_log(logging.WARNING, "Vision unavailable: %s", exc, interval=30.0)
            return False
        except Exception:
            return True

    def capture(self):
        try:
            return self.ctx.input.capture_game_window()
        except Exception as exc:  # noqa: BLE001
            self.log.debug("capture failed: %s", exc)
            return None

    def find_template(self, template: Any, screen=None, threshold: Optional[float] = None,
                      roi: tuple[int, int, int, int] | None = None, mode: str = "gray",
                      clahe: bool = False, canny: bool = False) -> Optional[Match]:
        if screen is None:
            screen = self.capture()
        if screen is None:
            return None
        if threshold is None:
            threshold = float(self.ctx.config.item.detection.get("detection_threshold", 0.7))
        try:
            return self.ctx.vision.match(screen, template, threshold, roi, mode, clahe, canny)
        except VisionUnavailable as exc:
            self.throttled_log(logging.WARNING, "Vision unavailable: %s", exc, interval=30.0, )
            return None
        except FileNotFoundError as exc:
            self.throttled_log(logging.DEBUG, "Template missing: %s", exc, interval=30.0)
            return None
        except Exception as exc:  # noqa: BLE001
            self.log.debug("find_template(%s) error: %s", template, exc)
            return None

    def click_match(self, match: Optional[Match], button: str = "left", double: bool = False) -> bool:
        if match is None:
            return False
        cx, cy = match.center
        return self.ctx.input.mouse_click(cx, cy, button=button, double=double)

    def confirm_dialog(self, screen=None, threshold: Optional[float] = None) -> bool:
        """Click the OK button of a confirmation dialog (FindInputDialog/OK)."""
        for name in ("ok.png", "ok1.png", "ok2.png"):
            m = self.find_template(inven_tpl(name), screen=screen, threshold=threshold)
            if m is not None:
                self.ctx.input.mouse_click(*m.center)
                return True
        return False

    def close_all_dialogs(self, screen=None) -> None:
        """Close open dialogs (ESC + CloseBox/CloseDialog templates)."""
        if screen is None:
            screen = self.capture()
        for name in ("btn_CloseDialog.spr", "btn_CloseBox.spr"):
            m = self.find_template(inven_tpl(name), screen=screen)
            if m is not None:
                self.ctx.input.mouse_click(*m.center)
                time.sleep(0.15)
        self.ctx.input.key_press(0x1B)  # VK_ESCAPE
        self.log.debug("[CloseDialog] sent ESC")


class VisionFeature(Feature):
    """Feature that needs a focused game window for screen capture actions."""

    def can_act(self) -> bool:
        if not self.ctx.bot_running:
            return False
        if not self.ctx.input.is_game_window_focused():
            return False
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            return False
        return True
