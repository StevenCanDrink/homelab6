"""Coordination between mutually exclusive automation features.

Ported from GhostCore::ExecutionCoordinator (exported API names kept in
snake_case): critical/captcha mode, item management, quick quest and captcha
timing windows.  Only one feature action may own the "action slot" at a time.
"""
from __future__ import annotations

import threading
import time
from enum import IntEnum
from typing import Optional


class FeaturePriority(IntEnum):
    CRITICAL = 0
    ITEM_MANAGEMENT = 10
    SHOPPING = 20
    QUICK_QUEST = 30
    REVIVE_PET = 40
    FILL_CASH_SHOP = 50
    ITEM_BUFF = 60
    CHAT = 70
    NONE = 999


PRIORITY_NAMES = {
    FeaturePriority.CRITICAL: "Critical Mode (Captcha)",
    FeaturePriority.ITEM_MANAGEMENT: "Item Management Active",
    FeaturePriority.SHOPPING: "Shopping",
    FeaturePriority.QUICK_QUEST: "Quick Quest Active",
    FeaturePriority.REVIVE_PET: "Revive Pet",
    FeaturePriority.FILL_CASH_SHOP: "Fill Cash Shop",
    FeaturePriority.ITEM_BUFF: "Item Buff",
    FeaturePriority.CHAT: "Chat Sending",
    FeaturePriority.NONE: "Idle",
}


class ExecutionCoordinator:
    def __init__(self) -> None:
        self._cond = threading.Condition(threading.RLock())
        self._active_priority: FeaturePriority = FeaturePriority.NONE
        self._active_owner: Optional[str] = None
        self._critical_mode = False
        self._item_management_active = False
        self._item_management_run_count = 0
        self._last_item_management_finish = 0.0
        self._quick_quest_active = False
        self._last_captcha_success = 0.0
        self._captcha_pending = False
        self._captcha_inputting = False
        self._chat_sending = False

    # -- action slot ------------------------------------------------------
    def get_current_priority(self) -> FeaturePriority:
        with self._cond:
            return self._active_priority

    def get_current_owner(self) -> Optional[str]:
        with self._cond:
            return self._active_owner

    def request_action(self, priority: FeaturePriority, owner: Optional[str] = None,
                       wait: float = 0.0) -> bool:
        """Acquire the exclusive action slot.

        ``wait`` > 0 blocks until the slot becomes free or the timeout expires.
        Critical mode rejects every non-critical request.
        """
        owner = owner or PRIORITY_NAMES.get(priority, str(priority))
        deadline = time.monotonic() + max(0.0, wait)
        with self._cond:
            while True:
                if self._critical_mode and priority != FeaturePriority.CRITICAL:
                    return False
                if self._active_priority == FeaturePriority.NONE or self._active_override_granted(priority, owner):
                    self._active_priority = priority
                    self._active_owner = owner
                    return True
                if wait <= 0:
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(min(remaining, 0.25))

    def _active_override_granted(self, priority: FeaturePriority, owner: str) -> bool:
        # CRITICAL may preempt any running action
        return priority == FeaturePriority.CRITICAL

    def release_action(self, owner: Optional[str] = None) -> None:
        with self._cond:
            if owner is not None and self._active_owner not in (None, owner):
                return
            self._active_priority = FeaturePriority.NONE
            self._active_owner = None
            self._cond.notify_all()

    # -- critical (captcha) mode -----------------------------------------
    def engage_critical_mode(self) -> None:
        with self._cond:
            self._critical_mode = True
            self._active_priority = FeaturePriority.CRITICAL
            self._active_owner = "CaptchaFeature"
            self._cond.notify_all()

    def disengage_critical_mode(self) -> None:
        with self._cond:
            self._critical_mode = False
            if self._active_priority == FeaturePriority.CRITICAL:
                self._active_priority = FeaturePriority.NONE
                self._active_owner = None
            self._cond.notify_all()

    def is_critical_mode_active(self) -> bool:
        with self._cond:
            return self._critical_mode

    # -- item management --------------------------------------------------
    def set_item_management_active(self, active: bool) -> None:
        with self._cond:
            self._item_management_active = bool(active)
            if active:
                self._item_management_run_count += 1

    def is_item_management_active(self) -> bool:
        with self._cond:
            return self._item_management_active

    def notify_item_management_finished(self) -> None:
        with self._cond:
            self._item_management_active = False
            self._last_item_management_finish = time.monotonic()
            self._cond.notify_all()

    def get_last_item_management_finish_time(self) -> float:
        with self._cond:
            return self._last_item_management_finish

    def get_item_management_run_count(self) -> int:
        with self._cond:
            return self._item_management_run_count

    # -- quick quest ------------------------------------------------------
    def set_quick_quest_active(self, active: bool) -> None:
        with self._cond:
            self._quick_quest_active = bool(active)

    def is_quick_quest_active(self) -> bool:
        with self._cond:
            return self._quick_quest_active

    # -- captcha timing ---------------------------------------------------
    def set_last_captcha_success_time(self, when: Optional[float] = None) -> None:
        with self._cond:
            self._last_captcha_success = time.monotonic() if when is None else float(when)

    def get_last_captcha_success_time(self) -> float:
        with self._cond:
            return self._last_captcha_success

    def is_captcha_expected_soon(self, interval_seconds: int = 1800,
                                 threshold_seconds: int = 120) -> bool:
        """True when the next captcha is predicted within ``threshold_seconds``.

        GoC's ItemManagement/Shopping skip their run when a captcha is about to
        happen.  The prediction is based on the time since the last solved
        captcha relative to the expected interval.
        """
        with self._cond:
            last = self._last_captcha_success
        if last <= 0:
            return False
        elapsed = time.monotonic() - last
        remaining = interval_seconds - elapsed
        return 0 <= remaining <= threshold_seconds

    # -- misc flags -------------------------------------------------------
    def set_captcha_pending(self, pending: bool) -> None:
        with self._cond:
            self._captcha_pending = bool(pending)

    def is_captcha_pending(self) -> bool:
        with self._cond:
            return self._captcha_pending

    def set_captcha_inputting(self, inputting: bool) -> None:
        with self._cond:
            self._captcha_inputting = bool(inputting)

    def is_captcha_inputting(self) -> bool:
        with self._cond:
            return self._captcha_inputting

    def set_chat_sending(self, sending: bool) -> None:
        with self._cond:
            self._chat_sending = bool(sending)

    def is_chat_sending(self) -> bool:
        with self._cond:
            return self._chat_sending

    def is_busy_for_chat(self) -> bool:
        with self._cond:
            return (self._critical_mode or self._captcha_pending or self._captcha_inputting
                    or self._item_management_active or self._quick_quest_active)

    # -- snapshot ---------------------------------------------------------
    def snapshot(self) -> dict:
        with self._cond:
            return {
                "current_priority": int(self._active_priority),
                "current_priority_name": PRIORITY_NAMES.get(self._active_priority, "Idle"),
                "owner": self._active_owner,
                "critical_mode": self._critical_mode,
                "item_management_active": self._item_management_active,
                "quick_quest_active": self._quick_quest_active,
                "captcha_pending": self._captcha_pending,
                "captcha_inputting": self._captcha_inputting,
                "chat_sending": self._chat_sending,
                "last_item_management_finish": self._last_item_management_finish,
                "last_captcha_success": self._last_captcha_success,
                "item_management_run_count": self._item_management_run_count,
            }
