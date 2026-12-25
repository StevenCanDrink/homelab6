"""CaptchaFeature – solves the in-game captcha dialog automatically.

Flow (from go_client.exe strings):
packet 0x73D -> EngageCriticalMode -> SetCaptchaPending ->
find captcha dialog -> close Monster Dictionary -> OCR (bitmap font templates)
-> retry up to 6 passes / 10s timeout -> SetCaptchaInputting -> type answer ->
SetLastCaptchaSuccessTime -> DisengageCriticalMode.
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from ..core.coordinator import FeaturePriority
from ..core.context import AppContext
from ..winapi import user32 as u
from . import layout
from .base import VisionFeature

log = logging.getLogger("goc.captcha")


class CaptchaFeature(VisionFeature):
    feature_name = "captcha"

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx, self.feature_name)
        self._pending = threading.Event()
        self._cancel = threading.Event()
        self._last_result = ""
        self._solves = 0
        self._last_solve_ts = 0.0

    # -- trigger ----------------------------------------------------------
    def on_captcha_packet(self) -> None:
        self.log.info("[CaptchaFeature] Packet Detected! Engaging Critical Mode...")
        self._cancel.clear()
        self.ctx.coordinator.engage_critical_mode()
        self.ctx.coordinator.set_captcha_pending(True)
        self._pending.set()
        self.set_status("pending")

    def trigger_manual(self) -> None:
        self.on_captcha_packet()

    def request_cancel(self) -> None:
        """Abort captcha handling and leave critical mode (F10 stop)."""
        self._cancel.set()
        self._pending.clear()
        self._cleanup()

    def reset_cancel(self) -> None:
        self._cancel.clear()

    def _aborted(self) -> bool:
        return bool(self._cancel.is_set() or self.stop_requested()
                    or not self.ctx.bot_running)

    # -- worker -----------------------------------------------------------
    def loop(self) -> None:
        while not self.stop_requested():
            try:
                if self._pending.is_set():
                    self._pending.clear()
                    self._run_workflow()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("[CaptchaFeature] error: %s", exc)
                self._cleanup()
            self.sleep(0.1)

    def _cleanup(self) -> None:
        coord = self.ctx.coordinator
        coord.set_captcha_inputting(False)
        coord.set_captcha_pending(False)
        coord.disengage_critical_mode()
        self.set_status("idle")

    def _find_captcha_dialog(self):
        screen = self.capture()
        if screen is None:
            return None, None
        m = self.find_template("captcha/captcha.png", screen=screen)
        if m is not None:
            return m, screen
        roi = layout.get_roi("captcha_dialog")
        if roi is not None:
            # dialog configured via layout: treat ROI itself as the dialog area
            from ..vision.template import Match
            return Match(1.0, roi[0], roi[1], roi[2], roi[3]), screen
        return None, screen

    def _run_workflow(self) -> None:
        coord = self.ctx.coordinator
        self.log.info("[CaptchaFeature] Started.")
        self.set_status("running")
        map_key = self.ctx.state.get().map_key
        try:
            if self._aborted():
                self.log.info("[CaptchaFeature] Stop bot — cancelling captcha solve.")
                return
            # 1. wait for the captcha dialog (5 checks)
            match = None
            screen = None
            for i in range(1, 6):
                if self._aborted():
                    self.log.info("[CaptchaFeature] Stop bot — cancelling captcha solve.")
                    return
                self.log.info("[CaptchaFeature] Dialog not found check %d/5...", i)
                p = self.ctx.state.get().player
                if p.dead:
                    self.log.info("[CaptchaFeature] Player Died. Aborting.")
                    return
                if self.ctx.state.get().map_key != map_key:
                    self.log.info("[CaptchaFeature] Map Warped. Aborting.")
                    return
                match, screen = self._find_captcha_dialog()
                if match is not None:
                    break
                time.sleep(0.3)
            if self._aborted():
                return
            if match is None:
                self.log.info("[CaptchaFeature] Dialog not found timeout. Aborting and disengaging.")
                return
            self.log.info("[CaptchaFeature] Captcha Dialog Found at (%d, %d)", match.x, match.y)
            self.log.info("[CaptchaFeature] Checking Captcha...")
            self.log.info("[CaptchaFeature] Closing Monster Dictionary...")
            self.ctx.input.key_press(u.VK_ESCAPE)
            time.sleep(0.15)
            if self._aborted():
                return
            if self._solve_and_input(match):
                self.log.info("[CaptchaFeature] Solved.")
                self._solves += 1
                self._last_solve_ts = time.time()
                coord.set_last_captcha_success_time()
            else:
                self.log.info("[CaptchaFeature] Failed to solve captcha in this pass. Re-checking timeout...")
        finally:
            self.log.info("[CaptchaFeature] Workflow Finished.")
            self._cleanup()
            self.log.info("[CaptchaFeature] Stopped.")

    def _solve_and_input(self, dialog) -> bool:
        coord = self.ctx.coordinator
        inp = self.ctx.input
        start = time.monotonic()
        deadline = start + 10.0
        text = ""
        for attempt in range(1, 7):
            if self._aborted():
                return False
            if time.monotonic() > deadline:
                self.log.info("[CaptchaFeature] Solve timeout (>10s). Requesting new captcha...")
                # refresh caption button if configured
                pt = layout.get_point("captcha_refresh_button")
                if pt is not None:
                    inp.mouse_click(*pt)
                    time.sleep(0.4)
                deadline = time.monotonic() + 10.0
            screen = self.capture()
            if screen is None:
                time.sleep(0.2)
                continue
            roi = layout.get_roi("captcha_text")
            if roi is None:
                # use area inside the dialog center
                roi = (dialog.x + dialog.w // 4, dialog.y + dialog.h // 3,
                       max(20, dialog.w // 2), max(16, dialog.h // 3))
            try:
                text, score = self.ctx.vision.ocr_bitmap(screen, roi, "captcha/number", threshold=0.55)
            except Exception as exc:  # noqa: BLE001
                self.log.debug("captcha OCR error: %s", exc)
                text, score = "", 0.0
            if len(text) >= 3 and score >= 0.55:
                break
            self.log.info("[CaptchaFeature] Captcha Scan Low Score (%.3f). Retrying (%d/6)...", score, attempt)
            text = ""
            time.sleep(0.3)
        if not text:
            return False
        self._last_result = text
        self.log.info("[CaptchaFeature] Result: %s", text)
        coord.set_captcha_inputting(True)
        self.log.info("[CaptchaFeature] Checking Captcha...")
        # save debug image
        try:
            screen = self.capture()
            if screen is not None:
                stamp = time.strftime("%Y%m%d_%H%M%S")
                from ..vision.template import TemplateMatcher
                TemplateMatcher.save_image(self.ctx.root / "captcha" / f"{stamp}_{text}.png", screen)
        except Exception:
            pass
        # type the answer
        for ch in text:
            if self._aborted():
                return False
            vk = self._char_to_vk(ch)
            if vk:
                inp.key_down(vk)
                time.sleep(0.04)
                inp.key_up(vk)
                time.sleep(0.05)
        if self._aborted():
            return False
        inp.key_press(u.VK_RETURN)
        time.sleep(0.3)
        return True

    @staticmethod
    def _char_to_vk(ch: str) -> int:
        if ch.isdigit():
            return 0x30 + int(ch)
        if ch.isalpha():
            return 0x41 + (ord(ch.upper()) - ord("A"))
        return 0
