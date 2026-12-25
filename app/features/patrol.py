"""Patrol / waypoint controller (Waypoints tab behaviour).

Modes (mirroring GoC):
* ``patrol_loop_cycle`` True: last -> first (cycle), False: ping-pong.
* ``patrol_sweep_mode`` True: keep moving between waypoints and attack monsters
  along the way (requires attack_on_move); False: stop at each waypoint and
  clear monsters in the working area up to ``patrol_killall_goal_pct``.
* ``use_attack_range``: working area is the current Attack Range, otherwise the
  Min/Max X-Y offsets around each waypoint.
"""
from __future__ import annotations

import logging
import time

from ..core.context import AppContext
from ..core.threads import StoppableThread
from ..game.controllers import (
    monster_matches_target_filters,
    monster_targetable_in_working_area,
    must_hold_for_working_area,
)
from ..game.navigator import JUMP_UP_DOUBLE, JUMP_UP_SINGLE
from ..game.state import MonsterInfo

log = logging.getLogger("goc.patrol")


class PatrolController(StoppableThread):
    TICK = 0.1

    def __init__(self, ctx: AppContext) -> None:
        super().__init__("patrol")
        self.ctx = ctx
        self.active_list_name = "default"
        self.waypoint_index = 0
        self._direction = 1
        self._arrived_at: float | None = None
        self._active = False
        self._last_missing_log = 0.0
        self._last_hold_log = 0.0
        self._last_jump = 0.0

    # -- helpers ----------------------------------------------------------
    def _bot(self):
        return self.ctx.config.bot

    def _current_map(self) -> str:
        return self.ctx.state.get().map_key

    def active_list(self):
        map_key = self._current_map()
        if not map_key:
            return None
        patrol = self.ctx.config.load_patrol(map_key)
        chosen = self.ctx.extra.get("patrol_lists")
        if not isinstance(chosen, dict):
            chosen = {}
            self.ctx.extra["patrol_lists"] = chosen
        name = chosen.get(map_key, self.active_list_name)
        lst = patrol.lists.get(name) or patrol.lists.get("default")
        return lst

    def set_list(self, map_key: str, list_name: str) -> None:
        chosen = self.ctx.extra.get("patrol_lists")
        if not isinstance(chosen, dict):
            chosen = {}
            self.ctx.extra["patrol_lists"] = chosen
        chosen[map_key] = list_name
        self.active_list_name = list_name
        self.waypoint_index = 0
        self._arrived_at = None
        self._direction = 1

    def _in_working_area(self, m: MonsterInfo, wp, bot_bot) -> bool:
        # live monsters have unknown HP (hp=0, max_hp=0) and must count as alive
        if not monster_matches_target_filters(m, bot_bot):
            return False
        if bool(wp.get("use_attack_range", False)):
            rng = float(bot_bot.get("attack_range", 200))
            return abs(m.x - wp["x"]) <= rng and abs(m.y - wp["y"]) <= float(bot_bot.get("higher_threshold", 31)) + 60
        min_x = float(wp["x"]) + float(wp.get("working_min_x", -300))
        max_x = float(wp["x"]) + float(wp.get("working_max_x", 300))
        min_y = float(wp["y"]) + float(wp.get("working_min_y", -100))
        max_y = float(wp["y"]) + float(wp.get("working_max_y", 100))
        return min_x <= m.x <= max_x and min_y <= m.y <= max_y

    def _goal_reached(self, wp, bot_bot) -> bool:
        monsters = [m for m in self.ctx.state.get().monsters
                    if self._in_working_area(m, wp, bot_bot)
                    and monster_targetable_in_working_area(m, bot_bot)]
        if not monsters:
            return True
        alive = sum(1 for m in monsters if m.alive and (m.max_hp <= 0 or m.hp > 0))
        total = len(monsters)
        cleared_pct = 100.0 * (total - alive) / total
        goal = float(bot_bot.get("patrol_killall_goal_pct", 75))
        return cleared_pct >= goal

    # -- loop -------------------------------------------------------------
    def loop(self) -> None:
        log_i = self.log
        while not self.stop_requested():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                log_i.exception("patrol tick failed: %s", exc)
            self.sleep(self.TICK)
        self.ctx.extra["patrol_active"] = False
        self.ctx.input.stop_move()

    def _tick(self) -> None:
        ctx = self.ctx
        bot = self._bot()
        patrol_cfg = bot.patrol
        player = ctx.state.get().player
        if not ctx.bot_running or player.dead or not bool(patrol_cfg.get("patrol_use_waypoints", False)):
            self._deactivate()
            return
        lock = ctx.extra.get("lockmap")
        if lock is not None and lock.is_blocking():
            self._deactivate()
            return
        if ctx.extra.get("warp_pending"):
            self._deactivate()
            return
        if ctx.coordinator.is_critical_mode_active() or ctx.coordinator.is_captcha_pending() or ctx.coordinator.is_captcha_inputting():
            self._deactivate()
            return
        if ctx.coordinator.is_chat_sending():
            # Do not hold movement keys while an auto-chat message is typed.
            self._deactivate()
            return
        startup = ctx.extra.get("startup")
        if startup and (startup.get("chat") or startup.get("buff")):
            # Startup order: auto chat -> buff -> working area -> skills/patrol.
            self._deactivate()
            return
        if not ctx.input.is_game_window_focused():
            self._deactivate()
            return
        # Working area + selected monster name: if that monster is absent from
        # the area, stand still instead of patrolling/searching.
        if must_hold_for_working_area(ctx.state.get().monsters, bot.bot):
            self._deactivate()
            now_h = time.monotonic()
            if now_h - self._last_hold_log >= 10.0:
                self._last_hold_log = now_h
                self.log.info("[Patrol] No selected targets in working area — holding position")
            return
        lst = self.active_list()
        if lst is None or not lst.get("waypoints"):
            self._deactivate()
            now = time.monotonic()
            if now - self._last_missing_log > 10:
                self._last_missing_log = now
                self.log.info("[Patrol] useWaypoints on but no list/waypoints for map %s", self._current_map())
            return
        waypoints = lst["waypoints"]
        if self.waypoint_index >= len(waypoints):
            self.waypoint_index = 0
        wp = waypoints[self.waypoint_index]
        bot_bot = bot.bot
        dx = float(wp["x"]) - player.x
        dy = float(wp["y"]) - player.y
        arrived = abs(dx) <= 14.0

        if not arrived:
            self._active = True
            ctx.extra["patrol_active"] = True
            self._arrived_at = None
            if dx > 0:
                ctx.input.move_right()
            elif dx < 0:
                ctx.input.move_left()
            # horizontal walking by default; vertical jumps only when enabled
            if bool(bot_bot.get("enable_jump", False)):
                now_j = time.monotonic()
                high = float(bot_bot.get("higher_threshold", 31))
                low = float(bot_bot.get("lower_threshold", 31))
                gap = -dy if dy < 0 else 0.0
                if gap > high and now_j - self._last_jump >= 0.6:
                    self._last_jump = now_j
                    if gap > JUMP_UP_DOUBLE:
                        ctx.input.high_jump()
                    elif gap > JUMP_UP_SINGLE:
                        if bool(bot_bot.get("double_jump", False)):
                            ctx.input.double_jump()
                        else:
                            ctx.input.high_jump()
                    else:
                        ctx.input.jump()
                elif dy > low + 40 and now_j - self._last_jump >= 0.6:
                    self._last_jump = now_j
                    ctx.input.jump_down()
            return

        # arrived at waypoint
        ctx.input.stop_move()
        now = time.monotonic()
        if self._arrived_at is None:
            self._arrived_at = now
            self._active = True
            ctx.extra["patrol_active"] = True
        dwell = float(wp.get("dwell", 0)) / 1000.0
        sweep = bool(patrol_cfg.get("patrol_sweep_mode", True))
        if sweep:
            # keep moving on once dwell elapsed; attacks handled by CombatController
            if now - self._arrived_at >= dwell:
                self._advance(len(waypoints), bool(patrol_cfg.get("patrol_loop_cycle", True)))
            return
        # KillAll mode: stay until dwell passed and goal percent cleared
        if now - self._arrived_at >= dwell and self._goal_reached(wp, bot_bot):
            self._advance(len(waypoints), bool(patrol_cfg.get("patrol_loop_cycle", True)))

    def _advance(self, count: int, loop_cycle: bool) -> None:
        self._arrived_at = None
        if count <= 1:
            self.waypoint_index = 0
            return
        if loop_cycle:
            self.waypoint_index = (self.waypoint_index + 1) % count
        else:
            nxt = self.waypoint_index + self._direction
            if nxt >= count:
                self._direction = -1
                nxt = count - 2
            elif nxt < 0:
                self._direction = 1
                nxt = 1
            self.waypoint_index = nxt

    def _deactivate(self) -> None:
        if self._active:
            self.ctx.input.stop_move()
            self._active = False
        self.ctx.extra["patrol_active"] = False
        self._arrived_at = None

    def stop_immediately(self) -> None:
        """Stop patrol movement right away (F10 stop)."""
        self._deactivate()
        self.ctx.input.stop_move()

    # -- snapshot ---------------------------------------------------------
    def snapshot(self) -> dict:
        lst = None
        try:
            lst = self.active_list()
        except Exception:
            lst = None
        wps = [dict(w) for w in (lst.get("waypoints", []) if lst else [])]
        return {
            "active": bool(self.ctx.extra.get("patrol_active", False)),
            "map_key": self._current_map(),
            "list_name": lst.get("name") if lst else None,
            "waypoint_index": self.waypoint_index,
            "waypoints": wps,
        }
