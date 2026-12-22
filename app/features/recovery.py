"""RecoveryFeature – reserved recovery worker (kept for feature parity)."""
from __future__ import annotations

import time

from ..core.context import AppContext
from .base import Feature


class RecoveryFeature(Feature):
    feature_name = "recovery"

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx, self.feature_name)
        self.recoveries = 0

    def loop(self) -> None:
        self.log.info("[RecoveryFeature] Started.")
        try:
            while not self.stop_requested():
                # The original client exposes this feature with only lifecycle logs;
                # it acts as a state watchdog for the item processor.
                st = self.ctx.state.get()
                if st.player.dead:
                    self.recoveries += 1
                self.sleep(1.0)
        finally:
            self.log.info("[RecoveryFeature] Stopped.")
