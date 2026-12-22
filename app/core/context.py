"""Application context shared by all controllers/features."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..config import ConfigStore
from ..events import EventBus
from ..game.state import GameStateStore
from ..winapi.capture import ScreenCapture
from ..winapi.input import InputManager
from ..winapi.window import WindowFocusMonitor
from ..vision.template import TemplateMatcher
from .coordinator import ExecutionCoordinator


@dataclass
class AppContext:
    root: Path
    config: ConfigStore
    bus: EventBus
    state: GameStateStore
    input: InputManager
    window: WindowFocusMonitor
    capture: ScreenCapture
    coordinator: ExecutionCoordinator
    vision: TemplateMatcher
    log: logging.Logger
    dry_run: bool = False
    simulate: bool = False
    app: Any = None  # ApplicationService back-reference (set after construction)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def bot_running(self) -> bool:
        return bool(self.app and getattr(self.app, "bot_running", False))

    @property
    def bot(self):
        return self.config.bot

    @property
    def item_cfg(self):
        return self.config.item

    @property
    def party_cfg(self):
        return self.config.party

    def emit(self, topic: str, data: Any = None) -> None:
        self.bus.publish(topic, data)
