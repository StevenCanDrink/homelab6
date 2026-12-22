"""Reusable background thread helper."""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable


class StoppableThread(threading.Thread):
    """Thread with cooperative stop event and exception-safe loop wrapper."""

    def __init__(self, name: str, target: Callable[[threading.Event], None] | None = None,
                 daemon: bool = True) -> None:
        super().__init__(name=name, daemon=daemon)
        self._stop_event = threading.Event()
        self._target_fn = target
        self.log = logging.getLogger(f"goc.{name}")
        self._started_at = 0.0
        self.last_error: str | None = None

    # -- lifecycle --------------------------------------------------------
    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=timeout)

    def stop_requested(self) -> bool:
        return self._stop_event.is_set()

    def sleep(self, seconds: float) -> bool:
        """Sleep but wake immediately when stop is requested. Returns False if stopped."""
        if seconds <= 0:
            return not self._stop_event.is_set()
        return not self._stop_event.wait(seconds)

    def run(self) -> None:  # pragma: no cover - thread wrapper
        self._started_at = time.time()
        try:
            if self._target_fn is not None:
                self._target_fn(self._stop_event)
            else:
                self.loop()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.log.exception("Thread %s crashed: %s", self.name, exc)
        finally:
            self.on_exit()

    def loop(self) -> None:
        """Override in subclasses."""

    def on_exit(self) -> None:
        """Hook called when the thread finishes."""
