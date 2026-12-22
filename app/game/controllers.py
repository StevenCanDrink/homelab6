"""Core bot threads: auto combat, heal, buff and loot.

These correspond to GhostCore::CommandExecutor threads (AttackThread,
HealThread, BuffThread, LootThread) with the decision logic running locally in
Python.  The controllers read the latest configuration on every tick so UI
changes apply immediately.
"""
from __future__ import annotations

import logging
import math
import os
import time
from typing import Optional

from ..core.context import AppContext
from ..core.threads import StoppableThread
from ..winapi import user32 as u
from .navigator import CELL_SIZE, JUMP_UP_DOUBLE, JUMP_UP_SINGLE
from .state import MonsterInfo, PlayerState, GameStateStore

# Target selection has a single mode now: Smart (value 3 kept for config
# compatibility).  Legacy target_mode values from older configs are treated
# as Smart everywhere.
TARGET_MODE_NAMES = ["Follow", "Best", "Closest", "Smart", "Segment"]
SMART_TARGET_MODE = 3
# Horizontal window (+/- px around the player) used by Smart targeting to
# count nearby monsters per side.  The side with more monsters is preferred.
SMART_X_THRESHOLD = 100.0
# Skill spam speed: runtime cooldowns are divided by this factor (the game
# accepts faster manual skill chains than the conservative GoC config values).
SKILL_CAST_SPEEDUP = 3.5
SKILL_COOLDOWN_SCALE = 1.0 / SKILL_CAST_SPEEDUP
# If the current target cannot be reached (same floor / attack range) within
# this many seconds, skip it temporarily instead of jumping forever.
TARGET_REACH_TIMEOUT = 10.0
TARGET_UNREACHABLE_SKIP = 30.0
# Buff casting coordination with CombatController.  Buff keys are sent one at
# a time (never in a same-tick burst), with a short settle delay after the
# last attack cast so the game accepts the buff skill instead of dropping it.
BUFF_CAST_GAP = 0.45
BUFF_AFTER_ATTACK_DELAY = 0.15
ATTACK_AFTER_BUFF_DELAY = 0.25
BUFF_CAST_RESERVED = "buff_cast_reserved"
LAST_ATTACK_CAST = "last_attack_cast"
LAST_BUFF_CAST = "last_buff_cast"


class _AreaGoal:
    """Pseudo target used to navigate back into the working area."""
    id = -1
    name = "Working Area"
    hp = 0
    max_hp = 0
    is_fly = False

    def __init__(self, x: float, y: float) -> None:
        self.x = float(x)
        self.y = float(y)


def _in_working_area(m: MonsterInfo, bot) -> bool:
    min_x = float(bot.get("working_min_x", 0))
    max_x = float(bot.get("working_max_x", 0))
    min_y = float(bot.get("working_min_y", 0))
    max_y = float(bot.get("working_max_y", 0))
    if max_x <= 0 and max_y <= 0:
        return True
    return min_x <= m.x <= max_x and min_y <= m.y <= max_y


def working_area_configured(bot) -> bool:
    """True when the bot has a usable working-area rectangle configured."""
    min_x = float(bot.get("working_min_x", 0) or 0)
    max_x = float(bot.get("working_max_x", 0) or 0)
    min_y = float(bot.get("working_min_y", 0) or 0)
    max_y = float(bot.get("working_max_y", 0) or 0)
    if max_x <= 0 and max_y <= 0:
        return False
    return max_x > min_x and max_y > min_y


def _monster_matches_target_filters(m: MonsterInfo, bot) -> bool:
    """Alive / fly / selected monster-name filter (no area check)."""
    # Live monsters arrive without HP info (hp=0, max_hp=0): treat them as
    # alive; only apply the hp<=0 filter when max HP is known.
    if not m.alive or (m.max_hp > 0 and m.hp <= 0):
        return False
    if bool(bot.get("ignore_fly_monster", False)) and m.is_fly:
        return False
    monster_filter = int(bot.get("monster_filter", 0) or 0)
    if monster_filter and m.monster_type != monster_filter:
        return False
    return True


def monster_matches_target_filters(m: MonsterInfo, bot) -> bool:
    """Public helper shared with PatrolController."""
    return _monster_matches_target_filters(m, bot)


def monster_targetable_in_working_area(m: MonsterInfo, bot) -> bool:
    """True if the monster matches the name/fly filters and lies in the working area."""
    return _monster_matches_target_filters(m, bot) and _in_working_area(m, bot)


def must_hold_for_working_area(monsters: list[MonsterInfo], bot) -> bool:
    """Working area + specific monster name selected: no matching target means
    the bot must stay still instead of walking around searching."""
    if int(bot.get("monster_filter", 0) or 0) == 0:
        return False
    if not working_area_configured(bot):
        return False
    return not any(monster_targetable_in_working_area(m, bot) for m in monsters)


def _target_candidates(monsters: list[MonsterInfo], player: PlayerState, bot
                       ) -> list[tuple[MonsterInfo, float, float]]:
    candidates: list[tuple[MonsterInfo, float, float]] = []
    for m in monsters:
        if not monster_targetable_in_working_area(m, bot):
            continue
        dx = m.x - player.x
        dy = m.y - player.y
        # True 2D distance so "Closest" really picks the nearest monster
        # (including vertical gap), deterministic with id tie-break later.
        dist = math.hypot(dx, dy)
        candidates.append((m, abs(dx), dist))
    return candidates


def _in_attack_range(m: MonsterInfo, player: PlayerState, bot) -> bool:
    dx = m.x - player.x
    dy = m.y - player.y
    attack_range = float(bot.get("attack_range", 200))
    higher_tol = float(bot.get("higher_threshold", 31))
    lower_tol = float(bot.get("lower_threshold", 31))
    return abs(dx) <= attack_range and (
        (dy >= 0 and dy <= lower_tol + 40) or (dy < 0 and -dy <= higher_tol + 40)
    )


def smart_preferred_side(monsters, player: PlayerState,
                         x_threshold: float = SMART_X_THRESHOLD) -> int:
    """Return the side with more nearby monsters: -1 left, +1 right, 0 tie/none.

    Only monsters within ``abs(m.x - player.x) <= x_threshold`` (default
    +/-100px) are counted.  Monsters directly aligned with the player
    (dx == 0) belong to neither side.
    """
    if x_threshold <= 0:
        return 0
    left = right = 0
    for m in monsters:
        dx = m.x - player.x
        if abs(dx) > x_threshold:
            continue
        if dx < 0:
            left += 1
        elif dx > 0:
            right += 1
    if left > right:
        return -1
    if right > left:
        return 1
    return 0


def select_target(monsters: list[MonsterInfo], player: PlayerState, bot,
                  exclude: Optional[set[int]] = None) -> MonsterInfo | None:
    """Smart target selection (the only target mode).

    Monsters within the horizontal smart window (+/-``smart_x_threshold``,
    default 100px) are counted on each side; when one side has strictly more
    monsters, targets on that side are preferred so the character turns to
    face the larger group.  Ties (or no monsters inside the window) fall back
    to nearest-first.  Within the preferred side, monsters already in attack
    range come first, then nearest 2D distance, then lowest id (deterministic).
    Filters: working area, monster type/name, flying, y thresholds, boss.
    """
    candidates = _target_candidates(monsters, player, bot)
    if exclude:
        candidates = [c for c in candidates if c[0].id not in exclude]
    if not candidates:
        return None
    attack_range = float(bot.get("attack_range", 200))
    try:
        smart_x = float(bot.get("smart_x_threshold", SMART_X_THRESHOLD))
    except (TypeError, ValueError):
        smart_x = SMART_X_THRESHOLD
    side = smart_preferred_side([c[0] for c in candidates], player, smart_x)

    def _smart_key(it):
        m, adx, dist = it
        # Preferred majority side first; x == 0 is neutral and never matches.
        side_rank = 1 if (side and (m.x - player.x) * side <= 0) else 0
        return (side_rank, 0 if adx <= attack_range else 1, dist, m.id)

    candidates.sort(key=_smart_key)
    if bool(bot.get("priority_boss", False)):
        bosses = [c for c in candidates if c[0].is_boss]
        if bosses:
            return bosses[0][0]
    return candidates[0][0]


class CombatController(StoppableThread):
    """AttackThread + movement/targeting logic (local implementation)."""

    TICK = 0.025  # 40 FPS like GhostCore PathfindingThread

    def __init__(self, ctx: AppContext) -> None:
        super().__init__("combat")
        self.ctx = ctx
        self.executed_count = 0
        self._skill_ready_at: dict[int, float] = {}
        self._skill_index = 0
        self._origin: tuple[str, float, float] = ("", 0.0, 0.0)
        self._away_since = 0.0
        # Position saved when Start (F10) is pressed: the character returns
        # here whenever it leaves the configured working area.
        self._start_pos: tuple[str, float, float] = ("", 0.0, 0.0)
        self._return_watch_pos: Optional[tuple[float, float]] = None
        self._return_watch_since = 0.0
        self._return_nudge_until = 0.0
        self._return_nudge_dir = 1
        self._last_fury = 0.0
        self._last_attack = 0.0
        self._last_jump = 0.0
        self._move_dir = 0
        self._stuck_history: list[tuple[float, float, float]] = []
        self._last_pos_log = 0.0
        self._last_focus_warn = 0.0
        # platform navigation state
        self._nav_plan: list = []
        self._nav_key = None
        self._nav_step_started = 0.0
        self._nav_phase = ""
        self._nav_jumped = False
        self._nav_retries = 0
        self._nav_arrow_key = 0
        self._nav_last_y: float | None = None
        self._nav_rope_last_y = 0.0
        self._nav_rope_progress = 0.0
        self._nav_nopath_log = 0.0
        self._nav_failed: dict[tuple, float] = {}
        self._nav_nopath_key = None
        self._nav_replan_at = 0.0
        self._last_floor_sig = None
        self._last_floor_log = 0.0
        self._last_area_hold_log = 0.0
        # target reach timeout / jump escalation state
        self._reach_target_id = 0
        self._reach_target_since = 0.0
        self._unreachable_targets: dict[tuple[str, int], dict] = {}
        self._jumpup_target = 0
        self._jumpup_map = ""
        self._jumpup_attempts = 0
        self._jumpup_since = 0.0
        self._nav_air_seen = False
        self._nav_air_action = ""
        # FIFO queue of manual-style key operations (move/jump/jump_down)
        self._manual_queue: list[tuple[str, object]] = []
        # sticky nearest-first target lock: keep attacking the same target
        # until it dies/disappears before moving to the next nearest one
        self._locked_target_id = 0
        self._locked_target_uid = 0
        self._locked_target_map = ""

    # -- helpers ----------------------------------------------------------
    def _bot(self):
        return self.ctx.config.bot.bot

    def _set_state(self, name: str) -> None:
        p = self.ctx.state.get().player
        if p.state_name != name:
            self.ctx.state.update_player(state_name=name)

    def _stop(self) -> None:
        if self._nav_arrow_key:
            self.ctx.input.key_up(self._nav_arrow_key)
            self._nav_arrow_key = 0
        if self._move_dir:
            self.ctx.input.stop_move()
            self._move_dir = 0

    def stop_immediately(self) -> None:
        """Release navigation/movement input right away (F10 stop)."""
        self._clear_nav()
        self._stop()
        self._manual_queue.clear()
        self._clear_target_lock()
        self._reset_reach_timer()
        self._reset_jumpup()
        self._unreachable_targets.clear()
        self._reset_return_watch()

    def set_start_position(self, map_key: str, x: float, y: float) -> None:
        """Save the character position from the moment Start was pressed."""
        self._start_pos = (str(map_key or ""), float(x), float(y))
        self._reset_return_watch()

    def _reset_return_watch(self) -> None:
        self._return_watch_pos = None
        self._return_watch_since = 0.0
        self._return_nudge_until = 0.0
        self._return_nudge_dir = 1

    def _clear_target_lock(self) -> None:
        self._locked_target_id = 0
        self._locked_target_uid = 0
        self._locked_target_map = ""

    # -- manual-style action queue ----------------------------------------
    def _queue_manual(self, kind: str, value: object = None) -> None:
        self._manual_queue.append((kind, value))

    def _run_manual_queue(self, now: float) -> None:
        """Execute queued manual-style key operations in FIFO order.

        Actions are applied back-to-back (like a human pressing keys) instead
        of waiting for separate path/controller ticks.
        """
        if not self._manual_queue:
            return
        queue = self._manual_queue
        self._manual_queue = []
        for kind, value in queue:
            if kind == "move":
                self._move(int(value))
            elif kind == "stop":
                self._stop()
            elif kind == "jump":
                self._press_jump_action(str(value))
            elif kind == "jump_down":
                self.ctx.input.jump_down()
            elif kind == "face" and value is not None:
                try:
                    self._face(int(value), self.ctx.state.get().player,
                               float(self._bot().get("facing_tolerance", 12)))
                except Exception:
                    pass

    # -- reach timeout / jump escalation helpers --------------------------
    def _reset_reach_timer(self) -> None:
        self._reach_target_id = 0
        self._reach_target_since = 0.0

    def _reset_jumpup(self) -> None:
        self._jumpup_target = 0
        self._jumpup_map = ""
        self._jumpup_attempts = 0
        self._jumpup_since = 0.0

    @staticmethod
    def _jump_action_for_attempt(planned: str, attempt: int, bot,
                                 gap: float | None = None) -> str:
        """Pick the jump method for an upward target / retry *attempt*.

        Target above: prioritize double jump (Up twice, if enabled) for
        low/medium ledges or high jump (Ctrl+Up) for big gaps.  A single Up
        is no longer the primary upward method.  On failure double jump
        escalates to high jump.
        """
        allow_double = bool(bot.get("double_jump", False))
        if gap is None:
            if planned == "high_jump":
                gap = JUMP_UP_DOUBLE + 1.0
            elif planned == "double_jump":
                gap = JUMP_UP_SINGLE + 1.0
            else:
                gap = 0.0
        if gap > JUMP_UP_DOUBLE or not allow_double:
            seq = ["high_jump"]
        else:
            seq = ["double_jump", "high_jump"]
        return seq[min(max(0, int(attempt)), len(seq) - 1)]

    def _press_jump_action(self, action: str) -> None:
        if action == "double_jump":
            self.ctx.input.double_jump()
        elif action == "high_jump":
            self.ctx.input.high_jump()
        else:
            self.ctx.input.jump()

    def _mark_target_unreachable(self, target, now: float) -> None:
        mk = self.ctx.state.get().map_key
        self._unreachable_targets[(mk, int(target.id))] = {
            "until": now + TARGET_UNREACHABLE_SKIP,
            "x": float(target.x), "y": float(target.y),
        }
        if self._locked_target_id == target.id:
            self._clear_target_lock()
        self._clear_nav()
        self._stop()
        self._set_state("Idle")
        self._reset_reach_timer()
        self._reset_jumpup()
        if self.ctx.state.get().player.target_id == target.id:
            self.ctx.state.set_target(0)
        self.log.info("[Nav] Không tới được mục tiêu #%s sau %.0fs — bỏ qua tạm thời",
                      target.id, TARGET_REACH_TIMEOUT)

    def _unreachable_ids(self, state, now: float) -> set[int]:
        """IDs of targets temporarily skipped after reach timeout (prune old)."""
        mk = state.map_key
        by_id = {m.id: m for m in state.monsters}
        ids: set[int] = set()
        for key, info in list(self._unreachable_targets.items()):
            kmap, tid = key
            if kmap != mk or now >= float(info.get("until", 0.0)):
                self._unreachable_targets.pop(key, None)
                continue
            cur = by_id.get(tid)
            if cur is not None and (
                    abs(cur.x - float(info.get("x", cur.x))) > 48.0
                    or abs(cur.y - float(info.get("y", cur.y))) > 48.0):
                # Target moved: it may now be reachable -> retry it.
                self._unreachable_targets.pop(key, None)
                continue
            ids.add(tid)
        return ids

    @staticmethod
    def _working_x_bounds(bot) -> tuple[float | None, float | None]:
        max_x = float(bot.get("working_max_x", 0) or 0)
        max_y = float(bot.get("working_max_y", 0) or 0)
        if max_x <= 0 and max_y <= 0:
            return None, None
        return float(bot.get("working_min_x", 0) or 0), max_x

    def _boundary_face_dir(self, player: PlayerState, bot, nav=None) -> int:
        """Inward facing direction when standing against the left/right wall.

        Left boundary -> face right (+1); right boundary -> face left (-1).
        Uses the working-area X bounds when configured (clamped to the map),
        otherwise the map world bounds.
        """
        world_w = float(getattr(nav, "width", 0) * CELL_SIZE) if nav is not None else 0.0
        wx_min, wx_max = self._working_x_bounds(bot)
        if wx_min is not None and wx_max is not None:
            left, right = wx_min, wx_max
            if world_w > 0:
                left = max(left, 0.0)
                right = min(right, world_w)
        else:
            if world_w <= 0:
                return 0
            left, right = 0.0, world_w
        if right <= left:
            return 0
        margin = max(10.0, float(bot.get("facing_tolerance", 12)))
        at_left = player.x <= left + margin
        at_right = player.x >= right - margin
        if at_left and at_right:
            return 1 if (player.x - left) <= (right - player.x) else -1
        if at_left:
            return 1
        if at_right:
            return -1
        return 0

    def _face_boundary(self, player: PlayerState, bot, nav=None) -> int:
        direction = self._boundary_face_dir(player, bot, nav)
        if direction:
            self._face(direction, player, float(bot.get("facing_tolerance", 12)))
        return direction

    # -- working area return ----------------------------------------------
    @staticmethod
    def _point_in_working_area(x: float, y: float, bot) -> bool:
        if not working_area_configured(bot):
            return False
        min_x = float(bot.get("working_min_x", 0) or 0)
        max_x = float(bot.get("working_max_x", 0) or 0)
        min_y = float(bot.get("working_min_y", 0) or 0)
        max_y = float(bot.get("working_max_y", 0) or 0)
        return min_x <= x <= max_x and min_y <= y <= max_y

    @classmethod
    def _outside_working_area(cls, player: PlayerState, bot) -> bool:
        if not working_area_configured(bot):
            return False
        return not cls._point_in_working_area(player.x, player.y, bot)

    def _return_goal(self, player: PlayerState, bot, nav, map_key: str):
        """Return target: the position saved at Start when it is still inside
        the current working area on this map; otherwise the nearest point
        inside the working area."""
        smap, sx, sy = self._start_pos
        if not smap and map_key and (sx or sy):
            # Map key was not known yet when Start was pressed: bind it on
            # the first identified map.
            self._start_pos = (map_key, sx, sy)
            smap = map_key
        if (smap == map_key and (sx or sy)
                and self._point_in_working_area(sx, sy, bot)):
            return sx, sy
        return self._working_area_goal(player, bot, nav)

    @staticmethod
    def _working_area_goal(player: PlayerState, bot, nav):
        min_x = float(bot.get("working_min_x", 0) or 0)
        max_x = float(bot.get("working_max_x", 0) or 0)
        min_y = float(bot.get("working_min_y", 0) or 0)
        max_y = float(bot.get("working_max_y", 0) or 0)
        if nav is not None and nav.platforms:
            best = None
            for p in nav.platforms:
                lo = max(p.x1, min_x)
                hi = min(p.x2, max_x)
                if hi - lo < 1.0:
                    continue
                xs = {lo + 0.5, hi - 0.5, (lo + hi) * 0.5,
                      min(max(player.x, lo + 0.5), hi - 0.5)}
                for cx in xs:
                    sy = nav.platform_y_at(p.id, cx)
                    if sy is None:
                        sy = p.y
                    if not (min_y <= sy <= max_y):
                        continue
                    d = math.hypot(cx - player.x, sy - player.y)
                    if best is None or d < best[0]:
                        best = (d, cx, sy)
            if best is not None:
                return best[1], best[2]
            # No platform surface exactly inside Y bounds: nearest platform to
            # the area centre.
            cx = (min_x + max_x) * 0.5
            cy = (min_y + max_y) * 0.5
            pid = nav.nearest_platform(cx, cy)
            if pid >= 0:
                p = nav.platforms[pid]
                gx = min(max(cx, p.x1), p.x2)
                sy = nav.platform_y_at(pid, gx)
                return gx, (sy if sy is not None else p.y)
            return cx, cy
        return (min(max(player.x, min_x), max_x),
                min(max(player.y, min_y), max_y))

    def _return_to_working_area(self, player: PlayerState, bot, nav,
                                state, now: float) -> bool:
        """If the player is outside the working area, go back to the saved
        Start position (or the nearest working-area point) first.

        Returns True while the tick has been consumed by returning (no
        monster target is selected/attacked until the character is inside the
        working area).  Never freezes: off-surface positions skip the platform
        graph (which could otherwise loop pressing Ctrl+Down), and a watchdog
        nudges the character when no progress is made.
        """
        if not self._outside_working_area(player, bot):
            self._reset_return_watch()
            return False
        goal = self._return_goal(player, bot, nav, state.map_key)
        if goal is None:
            return False
        tx, ty = goal
        self._clear_target_lock()
        self._reset_reach_timer()
        self._reset_jumpup()
        if player.target_id or player.target_hp:
            self.ctx.state.set_target(0)
        self._set_state("Returning To Area")
        fake = _AreaGoal(tx, ty)
        jump_enabled = bool(bot.get("enable_jump", False))
        higher_tol = float(bot.get("higher_threshold", 31))
        lower_tol = float(bot.get("lower_threshold", 31))

        # Progress watchdog: if the character stays in the same place for
        # >1.2s while returning, drop/blacklist the stuck nav step and nudge
        # sideways/jump so it can never stay frozen outside the area.
        if self._return_watch_pos is None:
            self._return_watch_pos = (player.x, player.y)
            self._return_watch_since = now
        elif math.hypot(player.x - self._return_watch_pos[0],
                        player.y - self._return_watch_pos[1]) >= 6.0:
            self._return_watch_pos = (player.x, player.y)
            self._return_watch_since = now
            self._return_nudge_until = 0.0
        if (self._return_watch_since > 0.0
                and now - self._return_watch_since >= 1.2):
            if self._nav_plan:
                st = self._nav_plan[0]
                self._nav_failed[(state.map_key, st.src, st.dst, st.action)] = now + 20.0
            self._clear_nav()
            self._return_nudge_dir = -1 if self._return_nudge_dir >= 0 else 1
            self._return_nudge_until = now + 0.6
            self._return_watch_pos = (player.x, player.y)
            self._return_watch_since = now
            if jump_enabled:
                if ty - player.y > lower_tol + 40.0:
                    self.ctx.input.jump_down()
                elif ty - player.y < -max(4.0, higher_tol):
                    self.ctx.input.jump()
            self.log.debug("[Nav] Kẹt khi quay về vùng hoạt động — thử di chuyển trực tiếp")

        pad = nav.platform_at(player.x, player.y, y_tol=20.0) if nav is not None else -1
        grounded = bool(nav is None or pad >= 0)
        nudge_active = bool(now < self._return_nudge_until)

        # Platform navigation only when the character actually stands on a
        # known terrain surface.  Off-surface (mid-air / rope / stale coords)
        # must not follow a drop_down graph step that only presses Ctrl+Down.
        if nav is not None and grounded and not nudge_active:
            goal_pid = nav.floor_at(tx, ty)
            if goal_pid >= 0 and pad != goal_pid:
                if self._follow_path(nav, fake, player, bot, now,
                                     pad, goal_pid, False, False):
                    return True

        dx = tx - player.x
        dy = ty - player.y
        if nudge_active:
            self._move(self._return_nudge_dir)
        elif abs(dx) > 4.0:
            self._move(1 if dx > 0 else -1)
        else:
            self._stop()
        if jump_enabled and not nudge_active and now - self._last_jump >= 0.40:
            if dy < -max(4.0, higher_tol):
                # Target above -> double/high jump preferred, not single only.
                gap = -dy
                self._last_jump = now
                action = self._jump_action_for_attempt("jump", 0, bot, gap=gap)
                self._press_jump_action(action)
            elif dy > lower_tol + 40.0 and grounded:
                # Ctrl+Down only when standing on a terrain surface; pressing
                # it in mid-air/on a rope did nothing and froze the return.
                self._last_jump = now
                self.ctx.input.jump_down()
        return True

    def _move(self, direction: int) -> None:
        if not direction:
            self._stop()
            return
        bot = self._bot()
        min_x, max_x = self._working_x_bounds(bot)
        if min_x is not None and max_x is not None:
            p = self.ctx.state.get().player
            # Never chase targets past the working-area edge: portals usually
            # sit near map edges and walking into them warps to another map.
            if direction < 0 and p.x <= min_x + 2.0:
                self._stop()
                return
            if direction > 0 and p.x >= max_x - 2.0:
                self._stop()
                return
        if direction == self._move_dir:
            return
        if self._nav_arrow_key:
            self.ctx.input.key_up(self._nav_arrow_key)
            self._nav_arrow_key = 0
        self.ctx.input.stop_move()
        self._move_dir = 0
        self._move_dir = direction
        if direction < 0:
            self.ctx.input.move_left()
        elif direction > 0:
            self.ctx.input.move_right()
        # Moving updates the game facing immediately; mirror it so _face()
        # does not needlessly tap/release a held movement key.
        try:
            if self.ctx.state.get().player.direction != direction:
                self.ctx.state.update_player(direction=direction)
        except Exception:
            pass

    def _face(self, direction: int, player: PlayerState, tolerance: float) -> None:
        try:
            cur_dir = self.ctx.state.get().player.direction
        except Exception:
            cur_dir = player.direction
        desired_vk = u.VK_RIGHT if direction > 0 else u.VK_LEFT
        opposite_vk = u.VK_LEFT if direction > 0 else u.VK_RIGHT
        # If we are holding the opposite movement key (backing away / patrol
        # moving the other way), the game keeps facing the movement direction;
        # re-send the facing tap before each attack.
        moving_opposite = self.ctx.input.is_pressed(opposite_vk)
        if cur_dir == direction and not moving_opposite:
            return
        if self.ctx.input.is_pressed(desired_vk):
            # Already moving that way -> already facing it; just mirror state.
            self.ctx.state.update_player(direction=direction)
            return
        if direction > 0:
            self.ctx.input.facing_right()
        else:
            self.ctx.input.facing_left()
        self.ctx.state.update_player(direction=direction)

    @staticmethod
    def _skill_cooldown(sk) -> float:
        """Effective runtime cooldown (configured value sped up 3.5x)."""
        return max(0.08, float(sk.get("cooldown", 1.0)) * SKILL_COOLDOWN_SCALE)

    def _choose_skill(self, now: float) -> int | None:
        bot = self._bot()
        skills = self.ctx.config.bot.skills
        n = len(skills)
        if n == 0:
            return None
        sequential = bool(bot.get("sequential_skill", True))
        if sequential:
            # Strict rotation: always use the next enabled skill in list order.
            # If that skill is still on cooldown, wait for it instead of
            # skipping ahead to later skills (which scrambled the order).
            for step in range(n):
                i = (self._skill_index + step) % n
                sk = skills[i]
                if not sk.get("enabled", True):
                    continue
                keycode = int(sk.get("keycode", 0))
                if keycode <= 0:
                    continue
                if now < self._skill_ready_at.get(i, 0.0):
                    self._skill_index = i
                    return None
                self._skill_ready_at[i] = now + self._skill_cooldown(sk)
                self._skill_index = (i + 1) % n
                return keycode
            return None
        # Non-sequential mode: use whichever ready skill becomes available first.
        indices = sorted(range(n), key=lambda i: self._skill_ready_at.get(i, 0.0))
        for i in indices:
            sk = skills[i]
            if not sk.get("enabled", True):
                continue
            keycode = int(sk.get("keycode", 0))
            if keycode <= 0:
                continue
            if now < self._skill_ready_at.get(i, 0.0):
                continue
            self._skill_ready_at[i] = now + self._skill_cooldown(sk)
            return keycode
        return None

    def _hold_cast_for_buff(self, now: float) -> bool:
        """True while BuffController owns the next key press.

        Buffs reserve a short casting slot; Combat yields so the buff key is
        not dropped inside a burst of attack skill presses.  Attack casting
        also pauses briefly right after a buff key was sent.
        """
        if bool(self.ctx.extra.get(BUFF_CAST_RESERVED)):
            return True
        last_buff = self.ctx.extra.get(LAST_BUFF_CAST)
        if last_buff is not None and now - float(last_buff) < ATTACK_AFTER_BUFF_DELAY:
            return True
        return False

    def _mark_attack_cast(self, now: float) -> None:
        self.ctx.extra[LAST_ATTACK_CAST] = now

    def _jump_up_to(self, now: float, dx: float, dy: float, dist: float,
                    attack_range: float, lazy: bool, patrol_active: bool, bot,
                    target=None) -> None:
        """Monster is on a higher platform: walk under it and jump up.

        Starts with the jump tier matching the vertical gap, then escalates on
        retries (single jump -> double jump -> Ctrl+Up high jump).  If the
        target still cannot be reached after TARGET_REACH_TIMEOUT seconds it is
        skipped temporarily instead of hopping forever.
        """
        if lazy or patrol_active:
            self._set_state("Idle")
            self._stop()
            return
        if target is not None:
            tid = int(target.id)
            mk = self.ctx.state.get().map_key
            if self._jumpup_target != tid or self._jumpup_map != mk:
                self._jumpup_target = tid
                self._jumpup_map = mk
                self._jumpup_attempts = 0
                self._jumpup_since = now
            elif self._jumpup_since <= 0.0:
                self._jumpup_since = now
            if now - self._jumpup_since >= TARGET_REACH_TIMEOUT:
                self._mark_target_unreachable(target, now)
                return
        self._set_state("Jumping Up")
        gap = -dy
        higher_tol = float(bot.get("higher_threshold", 31))
        # Queue manual-style operations: move toward target x, then jump with
        # the preferred upward method (double jump / high jump).
        self._manual_queue.clear()
        if abs(dx) > 14.0:
            self._queue_manual("move", 1 if dx > 0 else -1)
        else:
            self._queue_manual("stop")
        if dist <= attack_range + 20.0 and now - self._last_jump >= 0.40:
            self._last_jump = now
            attempt = self._jumpup_attempts
            action = self._jump_action_for_attempt("jump", attempt, bot, gap=gap)
            self._queue_manual("jump", action)
            self._jumpup_attempts += 1
            if attempt > 0:
                self.log.debug("[Jump] Thử lại mục tiêu #%s lần %d bằng %s",
                               getattr(target, "id", 0), attempt + 1, action)
        self._run_manual_queue(now)
        if dist > attack_range + 20.0:
            return
        # If the target is close enough vertically and "attack while jumping"
        # is enabled, cast a skill mid-jump too.
        if (bool(bot.get("allow_attack_while_jumping", False))
                and dist <= attack_range and gap <= higher_tol + 40.0
                and not self._hold_cast_for_buff(now)):
            keycode = self._choose_skill(now)
            if keycode is not None:
                if bool(bot.get("face_target", True)) and abs(dx) > 1.0:
                    self._face(1 if dx > 0 else -1, self.ctx.state.get().player,
                               float(bot.get("facing_tolerance", 12)))
                self.ctx.input.use_skill(keycode)
                self._mark_attack_cast(now)
                self._last_attack = now
                self.executed_count += 1
                self.log.debug("Using skill while jumping up: %s", keycode)

    # -- platform navigation ----------------------------------------------
    def _clear_nav(self) -> None:
        if self._nav_arrow_key:
            self.ctx.input.key_up(self._nav_arrow_key)
            self._nav_arrow_key = 0
        self._nav_plan = []
        self._nav_key = None
        self._nav_phase = ""
        self._nav_jumped = False
        self._nav_step_started = 0.0
        self._nav_last_y = None
        self._nav_retries = 0
        self._nav_nopath_key = None
        self._nav_replan_at = 0.0
        self._nav_air_seen = False
        self._nav_air_action = ""

    def _nav_reset_phase(self, now: float) -> None:
        self._nav_phase = ""
        self._nav_jumped = False
        self._nav_step_started = now
        self._nav_last_y = None
        self._nav_air_seen = False
        self._nav_air_action = ""

    def _nav_fail(self, now: float, reason: str) -> None:
        self._stop()
        self._nav_retries += 1
        self.log.debug("[Nav] Bước di chuyển thất bại (%s), thử lại %d", reason, self._nav_retries)
        if self._nav_retries >= 3 and self._nav_plan:
            step = self._nav_plan[0]
            mk = self.ctx.state.get().map_key
            self._nav_failed[(mk, step.src, step.dst, step.action)] = now + 20.0
            self.log.info("[Nav] Bỏ qua bước %s (%s→%s) 20s vì thất bại nhiều lần",
                          step.action, step.src, step.dst)
            self._clear_nav()
            self._set_state("Idle")
        else:
            self._nav_reset_phase(now)

    def _log_floors(self, nav, map_key: str, target, start_pid: int,
                    goal_pid: int, now: float) -> None:
        sig = (map_key, start_pid, goal_pid, bool(target.is_fly), target.id)
        if sig == self._last_floor_sig:
            return
        self._last_floor_sig = sig
        if nav is None or start_pid < 0 or goal_pid < 0:
            return
        same = start_pid == goal_pid
        if not same and now - self._last_floor_log < 0.8:
            return
        self._last_floor_log = now
        if same:
            self.log.debug("[Nav] Tầng: nhân vật %s · mục tiêu #%s %s → cùng tầng",
                           nav.floor_label(start_pid), target.id, nav.floor_label(goal_pid))
        else:
            self.log.info("[Nav] Tầng: nhân vật %s · mục tiêu #%s %s%s → khác tầng, di chuyển tới cùng tầng rồi đánh",
                          nav.floor_label(start_pid), target.id, nav.floor_label(goal_pid),
                          " (quái bay)" if target.is_fly else "")

    @staticmethod
    def _nav_step_target_y(nav, step) -> float:
        """Expected landing surface y (exact heightfield when available)."""
        if step.land_y != 0.0:
            return float(step.land_y)
        sy = nav.platform_y_at(step.dst, step.land_x)
        if sy is not None:
            return float(sy)
        return float(nav.platforms[step.dst].y)

    @staticmethod
    def _nav_platform_surface_y(nav, pid: int, x: float) -> float:
        sy = nav.platform_y_at(pid, x)
        if sy is not None:
            return float(sy)
        return float(nav.platforms[pid].y)

    @classmethod
    def _nav_landed(cls, nav, step, cur_pid: int, player, prev_y: float | None) -> bool:
        target_y = cls._nav_step_target_y(nav, step)
        if step.action in ("jump", "double_jump", "high_jump"):
            if cur_pid != step.dst:
                return False
            if abs(player.y - target_y) > 16.0:
                return False
            if prev_y is not None and player.y < prev_y - 0.5:
                return False
            return True
        if step.action in ("fall_left", "fall_right", "drop_down"):
            return cur_pid == step.dst and abs(player.y - target_y) <= 18.0
        return False

    def _follow_path(self, nav, target, player, bot, now: float,
                     start_pid: int, goal_pid: int, lazy: bool,
                     patrol_active: bool) -> bool:
        """Execute the platform path to *target*; True when the tick is handled."""
        if lazy or patrol_active:
            self._clear_nav()
            self._stop()
            self._set_state("Idle")
            return True
        state_map = self.ctx.state.get().map_key
        key = (state_map, target.id, goal_pid)
        if key != self._nav_key:
            self._clear_nav()
            self._nav_key = key
            self._nav_replan_at = 0.0
        if not self._nav_plan:
            if self._nav_nopath_key == key and now < self._nav_replan_at:
                return False
            self._stop()
            for fk in [k for k, until in self._nav_failed.items() if until <= now]:
                self._nav_failed.pop(fk, None)
            avoid = {(s, d, a) for (mk, s, d, a) in self._nav_failed if mk == state_map}
            plan = nav.find_path(
                player.x, player.y, target.x, target.y,
                allow_jump=bool(bot.get("enable_jump", False)),
                allow_double_jump=bool(bot.get("double_jump", False)),
                avoid=avoid or None,
            )
            if not plan:
                self._nav_nopath_key = key
                self._nav_replan_at = now + 1.5
                if now - self._nav_nopath_log >= 3.0:
                    self._nav_nopath_log = now
                    self.log.info("[Nav] Không có đường tới #%s (map=%s, tầng %s→%s) — thử di chuyển trực tiếp",
                                  target.id, state_map or "?",
                                  nav.floor_label(start_pid), nav.floor_label(goal_pid))
                return False
            self._nav_nopath_key = None
            self._nav_plan = list(plan)
            self._nav_step_started = now
            self._nav_phase = ""
            self._nav_retries = 0
            self._stop()
            self.log.debug("[Nav] Lộ trình tới #%s: %s", target.id,
                           " → ".join(f"{s.action}@{s.takeoff_x:.0f}" for s in plan[:10]))

        step = self._nav_plan[0]
        if self._nav_step_started <= 0.0:
            self._nav_step_started = now
        if self._nav_phase == "" and self._nav_last_y is None:
            self._nav_last_y = player.y
        prev_y = self._nav_last_y
        self._nav_last_y = player.y
        elapsed = now - self._nav_step_started

        # -- jump / double jump / high jump up ----------------------------
        if step.action in ("jump", "double_jump", "high_jump"):
            self._set_state("Jumping Up")
            if self._nav_phase != "air":
                dx = step.takeoff_x - player.x
                if abs(dx) > 12.0:
                    self._move(1 if dx > 0 else -1)
                    if elapsed > 6.0:
                        self._nav_fail(now, "approach")
                    return True
                self._stop()
                self._nav_phase = "air"
                self._nav_jumped = True
                self._nav_step_started = now
                self._nav_last_y = player.y
                ddx = step.land_x - player.x
                self._last_jump = now
                jump_action = self._jump_action_for_attempt(
                    step.action, self._nav_retries, bot, gap=step.gap)
                self._nav_air_seen = False
                self._nav_air_action = jump_action
                # Manual-style queue: keep moving toward landing x, then jump.
                self._manual_queue.clear()
                if abs(ddx) > 6.0:
                    self._queue_manual("move", 1 if ddx > 0 else -1)
                else:
                    self._queue_manual("stop")
                self._queue_manual("jump", jump_action)
                self._run_manual_queue(now)
                if jump_action != step.action or self._nav_retries > 0:
                    self.log.debug(
                        "[Nav] Bước nhảy %s→%s lần %d dùng %s (kế hoạch %s)",
                        step.src, step.dst, self._nav_retries + 1,
                        jump_action, step.action)
                return True
            cur_pid = nav.platform_at(player.x, player.y, y_tol=20.0)
            if self._nav_landed(nav, step, cur_pid, player, prev_y):
                self._stop()
                self._nav_plan.pop(0)
                self._nav_reset_phase(now)
                self._nav_retries = 0
                return bool(self._nav_plan)
            src_surface = self._nav_platform_surface_y(nav, step.src, player.x)
            if cur_pid != step.src or player.y < src_surface - 10.0:
                self._nav_air_seen = True
            if (self._nav_air_seen and cur_pid == step.src
                    and abs(player.y - src_surface) <= 10.0
                    and now - self._nav_step_started > 0.35):
                # Jump ended back on the takeoff platform -> escalate method.
                self._nav_fail(now, f"{self._nav_air_action or step.action}_miss")
                return True
            if (cur_pid >= 0 and cur_pid not in (step.src, step.dst)
                    and abs(player.y - self._nav_platform_surface_y(nav, cur_pid, player.x)) <= 10.0):
                # landed on another platform than planned (skipped a step)
                self.log.debug("[Nav] Đáp xuống nền khác dự kiến (%s→%s, thực tế %s) — tính lại đường",
                               step.src, step.dst, cur_pid)
                self._stop()
                self._clear_nav()
                return True
            ddx = step.land_x - player.x
            if abs(ddx) > 12.0:
                self._move(1 if ddx > 0 else -1)
            else:
                self._stop()
            jump_timeout = 3.2 if self._nav_air_action == "high_jump" else 2.4
            if now - self._nav_step_started > jump_timeout:
                self._nav_fail(now, f"{self._nav_air_action or step.action}_timeout")
            return True

        # -- walk off ledge / fall ----------------------------------------
        if step.action in ("fall_left", "fall_right"):
            self._set_state("Falling")
            direction = -1 if step.action == "fall_left" else 1
            cur_pid = nav.platform_at(player.x, player.y, y_tol=20.0)
            if self._nav_landed(nav, step, cur_pid, player, prev_y):
                self._stop()
                self._nav_plan.pop(0)
                self._nav_reset_phase(now)
                self._nav_retries = 0
                return bool(self._nav_plan)
            if (cur_pid >= 0 and cur_pid not in (step.src, step.dst)
                    and abs(player.y - self._nav_platform_surface_y(nav, cur_pid, player.x)) <= 10.0):
                self.log.debug("[Nav] Hạ xuống nền khác dự kiến (%s→%s, thực tế %s) — tính lại đường",
                               step.src, step.dst, cur_pid)
                self._stop()
                self._clear_nav()
                return True
            self._move(direction)
            if elapsed > 3.5:
                self._nav_fail(now, "fall")
            return True

        # -- drop down through the platform (Ctrl + Down) ------------------
        if step.action == "drop_down":
            self._set_state("Falling")
            cur_pid = nav.platform_at(player.x, player.y, y_tol=20.0)
            if self._nav_landed(nav, step, cur_pid, player, prev_y):
                self._stop()
                self._nav_plan.pop(0)
                self._nav_reset_phase(now)
                self._nav_retries = 0
                return bool(self._nav_plan)
            if (cur_pid >= 0 and cur_pid not in (step.src, step.dst)
                    and abs(player.y - self._nav_platform_surface_y(nav, cur_pid, player.x)) <= 10.0):
                self.log.debug("[Nav] Rơi xuống nền khác dự kiến (%s→%s, thực tế %s) — tính lại đường",
                               step.src, step.dst, cur_pid)
                self._stop()
                self._clear_nav()
                return True
            if self._nav_phase != "drop":
                dx = step.takeoff_x - player.x
                if abs(dx) > 12.0:
                    self._move(1 if dx > 0 else -1)
                    if elapsed > 6.0:
                        self._nav_fail(now, "drop_approach")
                    return True
                self._stop()
                self._nav_phase = "drop"
                self._nav_step_started = now
                self._last_jump = now
                self._manual_queue.clear()
                self._queue_manual("jump_down")
                self._run_manual_queue(now)
                return True
            if now - self._nav_step_started > 2.5:
                self._nav_fail(now, "drop")
            return True

        # -- climb rope/vine ----------------------------------------------
        if step.action in ("rope_up", "rope_down"):
            return self._follow_rope(nav, step, player, now, elapsed)

        # unknown action: skip
        self._nav_plan.pop(0)
        self._nav_reset_phase(now)
        return bool(self._nav_plan)

    def _follow_rope(self, nav, step, player, now: float, elapsed: float) -> bool:
        dst = nav.platforms[step.dst]
        dst_y = self._nav_platform_surface_y(nav, step.dst, step.land_x)
        rope_vk = u.VK_UP if step.action == "rope_up" else u.VK_DOWN
        cur_pid = nav.platform_at(player.x, player.y, y_tol=20.0)
        self._set_state("Climbing Up" if step.action == "rope_up" else "Climbing Down")
        if self._nav_phase == "rope_off":
            dx = step.land_x - player.x
            if abs(dx) > 10.0:
                self._move(1 if dx > 0 else -1)
            else:
                self._stop()
            if (cur_pid == step.dst and abs(player.y - dst_y) <= 18.0) or (
                    abs(player.y - dst_y) <= 14.0 and dst.contains_x(player.x, 18.0)):
                self._stop()
                self._nav_plan.pop(0)
                self._nav_reset_phase(now)
                self._nav_retries = 0
                return bool(self._nav_plan)
            if now - self._nav_step_started > 2.5:
                self._nav_fail(now, "rope_off")
            return True
        if self._nav_phase != "rope":
            if self._nav_arrow_key:
                self.ctx.input.key_up(self._nav_arrow_key)
                self._nav_arrow_key = 0
            dx = step.takeoff_x - player.x
            if abs(dx) > 10.0:
                self._move(1 if dx > 0 else -1)
                if elapsed > 6.0:
                    self._nav_fail(now, "rope_approach")
                return True
            self._stop()
            self._nav_phase = "rope"
            self._nav_step_started = now
            self._nav_rope_last_y = player.y
            self._nav_rope_progress = now
            self._nav_arrow_key = rope_vk
            self.ctx.input.key_down(rope_vk)
            self._set_state("Climbing Up" if step.action == "rope_up" else "Climbing Down")
            return True
        # holding the climb key
        if self._nav_arrow_key != rope_vk:
            self._nav_arrow_key = rope_vk
            self.ctx.input.key_down(rope_vk)
        if step.action == "rope_up":
            reached = (player.y <= dst_y + 12.0) or (
                cur_pid == step.dst and abs(player.y - dst_y) <= 20.0)
        else:
            reached = (player.y >= dst_y - 10.0) or (
                cur_pid == step.dst and abs(player.y - dst_y) <= 20.0)
        if reached:
            self._stop()
            if not dst.contains_x(player.x, 6.0):
                self._nav_phase = "rope_off"
                self._nav_step_started = now
                return True
            if cur_pid == step.dst or abs(player.y - dst_y) <= 20.0:
                self._nav_plan.pop(0)
                self._nav_reset_phase(now)
                self._nav_retries = 0
                return bool(self._nav_plan)
            self._nav_phase = "rope_off"
            self._nav_step_started = now
            return True
        if abs(player.y - self._nav_rope_last_y) > 2.0:
            self._nav_rope_last_y = player.y
            self._nav_rope_progress = now
        elif now - self._nav_rope_progress > 1.0:
            self.log.debug("[Nav] Không leo được dây tại x=%.0f y=%.0f (thử %d)",
                           player.x, player.y, self._nav_retries + 1)
            self._nav_fail(now, "rope_climb")
        return True

    # -- main tick --------------------------------------------------------
    def loop(self) -> None:
        log = self.log
        while not self.stop_requested():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                log.exception("combat tick failed: %s", exc)
            self.sleep(self.TICK)
        self._clear_nav()
        self._stop()
        self.ctx.input.stop_move()

    def _tick(self) -> None:
        if not self.ctx.bot_running:
            self._clear_nav()
            self._stop()
            self._clear_target_lock()
            self._reset_reach_timer()
            self._reset_jumpup()
            self._unreachable_targets.clear()
            return
        state = self.ctx.state.get()
        player = state.player
        bot = self._bot()
        inp = self.ctx.input
        coord = self.ctx.coordinator
        if player.dead:
            self._clear_nav()
            self._stop()
            self._set_state("Idle")
            self._reset_reach_timer()
            self._reset_jumpup()
            return
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            self._clear_nav()
            self._stop()
            self._reset_reach_timer()
            self._reset_jumpup()
            return
        if not inp.is_game_window_focused():
            self._clear_nav()
            self._stop()
            self._set_state("Idle")
            self._reset_reach_timer()
            self._reset_jumpup()
            now_f = time.monotonic()
            if now_f - self._last_focus_warn >= 5.0:
                self._last_focus_warn = now_f
                self.log.info("[Combat] Cửa sổ game chưa focus — tạm dừng tìm quái/đánh")
            return
        lock = self.ctx.extra.get("lockmap")
        if lock is not None and lock.is_blocking():
            self._clear_nav()
            self._stop()
            self._set_state("Returning To Map")
            self._reset_reach_timer()
            self._reset_jumpup()
            return
        if self.ctx.extra.get("warp_pending"):
            self._clear_nav()
            self._stop()
            self._set_state("Waiting For Map")
            self._reset_reach_timer()
            self._reset_jumpup()
            return
        if not bool(bot.get("auto_attack", True)):
            self._clear_nav()
            self._stop()
            self._set_state("Idle")
            self._face_boundary(player, bot, self.ctx.extra.get("navigator"))
            self._reset_reach_timer()
            self._reset_jumpup()
            return

        now = time.monotonic()
        nav_now = self.ctx.extra.get("navigator")

        # Priority order: working area first.  If the character leaves the
        # configured working area (even in lazy mode), return to the position
        # saved at Start before doing anything else.
        if not bool(self.ctx.extra.get("patrol_active")):
            if self._return_to_working_area(player, bot, nav_now, state, now):
                return

        # remember origin for lazy-mode pullback
        if self._origin[0] != state.map_key or (self._origin[1] == 0 and self._origin[2] == 0):
            self._origin = (state.map_key, player.x, player.y)
            self._away_since = 0.0

        # return to origin (LazyMode)
        if bool(bot.get("lazy_mode", False)) and bool(bot.get("return_to_original_location", False)):
            ox, oy = self._origin[1], self._origin[2]
            tol_x = float(bot.get("return_tolerance_x", 48))
            tol_y = float(bot.get("return_tolerance_y", 49))
            away = abs(player.x - ox) > tol_x or abs(player.y - oy) > tol_y
            if away:
                if self._away_since <= 0.0:
                    self._away_since = now
                delay = float(bot.get("return_delay", 0))
                if now - self._away_since >= delay:
                    self._set_state("Returning To Origin")
                    self._move(-1 if player.x > ox else 1)
                    if abs(player.x - ox) < 6:
                        self._stop()
                    return
            else:
                self._away_since = 0.0
                if self._move_dir:
                    self._stop()

        unreachable_ids = self._unreachable_ids(state, now)
        candidates = [
            (m, adx, d) for m, adx, d in _target_candidates(state.monsters, player, bot)
            if m.id not in unreachable_ids
        ]
        # Same-floor priority: select monsters standing on the same floor as
        # the player first; only target another floor when no same-floor
        # monster is available.
        player_floor = -1
        same_floor_candidates = []
        if nav_now is not None:
            player_floor = nav_now.floor_at(player.x, player.y)
            if player_floor >= 0:
                same_floor_candidates = [
                    c for c in candidates
                    if nav_now.floor_at(c[0].x, c[0].y) == player_floor
                ]
        pool = same_floor_candidates or candidates
        try:
            smart_x = float(bot.get("smart_x_threshold", SMART_X_THRESHOLD))
        except (TypeError, ValueError):
            smart_x = SMART_X_THRESHOLD
        # Smart side majority: within +/-smart_x around the player, the side
        # with more monsters wins -> target on that side (character turns to
        # face it).  Tied/no nearby monsters -> 0 (nearest-first fallback).
        preferred_side = smart_preferred_side([c[0] for c in pool], player, smart_x)
        # Sticky nearest-first lock: keep the current target until it dies /
        # disappears / is filtered out / a same-floor target becomes available
        # while the locked one is on another floor / the nearby majority side
        # changes.  Then pick the next smart target.
        locked = None
        if self._locked_target_id:
            if self._locked_target_map != state.map_key:
                self._clear_target_lock()
            else:
                for m, _adx, _d in pool:
                    if m.id != self._locked_target_id:
                        continue
                    if (self._locked_target_uid and m.uid
                            and m.uid != self._locked_target_uid):
                        continue
                    locked = m
                    break
                if locked is not None and preferred_side:
                    ldx = locked.x - player.x
                    if ldx * preferred_side <= 0:
                        # More monsters are now on the other side: turn around.
                        locked = None
                if locked is None:
                    self._clear_target_lock()
        if locked is not None:
            target = locked
        else:
            pool_monsters = [c[0] for c in pool]
            target = select_target(pool_monsters, player, bot,
                                   exclude=unreachable_ids or None)
        if target is None:
            self._clear_nav()
            self._stop()
            self._clear_target_lock()
            self._reset_reach_timer()
            self._reset_jumpup()
            hold = must_hold_for_working_area(state.monsters, bot)
            # keep walking with patrol controller if it is active and allowed
            if hold or not self.ctx.extra.get("patrol_active"):
                self._set_state("Idle")
            if player.target_id or player.target_hp:
                self.ctx.state.set_target(0)
            if hold:
                if now - self._last_area_hold_log >= 10.0:
                    self._last_area_hold_log = now
                    self.log.info("[Combat] Không có mục tiêu đã chọn trong vùng hoạt động — đứng yên")
            # Standing against a wall/edge: face inward (left wall -> right,
            # right wall -> left).
            self._face_boundary(player, bot, self.ctx.extra.get("navigator"))
            return

        # Attack a valid monster met on the way (in front / within attack
        # range) instead of running past it.  While the locked target is
        # already in attack range we keep fighting it (sticky nearest-first);
        # if it is out of range and another valid monster is right here, we
        # switch to that encountered monster and lock it until it dies.
        if not _in_attack_range(target, player, bot):
            alt, alt_d = None, float("inf")
            for m, _adx, _dd in pool:
                if m.id == target.id:
                    continue
                # Keep facing the side with more nearby monsters: only attack
                # an encountered monster on that same side.
                if preferred_side and (m.x - player.x) * preferred_side <= 0:
                    continue
                if not _in_attack_range(m, player, bot):
                    continue
                d = math.hypot(m.x - player.x, m.y - player.y)
                if d < alt_d or (d == alt_d and alt is not None and m.id < alt.id):
                    alt, alt_d = m, d
            if alt is not None:
                target = alt

        if locked is None or locked.id != target.id:
            self._locked_target_id = target.id
            self._locked_target_uid = int(getattr(target, "uid", 0) or 0)
            self._locked_target_map = state.map_key
            self.log.info("[Target] Khóa mục tiêu gần nhất #%s %s (cách %.0f)",
                          target.id, target.name or "", math.hypot(target.x - player.x,
                                                                   target.y - player.y))

        # update target info in state
        if player.target_id != target.id or player.target_hp != target.hp:
            self.ctx.state.set_target(target.id, target.hp, target.max_hp)

        dx = target.x - player.x
        dy = target.y - player.y
        dist = abs(dx)
        attack_range = float(bot.get("attack_range", 200))
        min_range = float(bot.get("min_range", 120))
        facing_tol = float(bot.get("facing_tolerance", 12))
        higher_tol = float(bot.get("higher_threshold", 31))
        lower_tol = float(bot.get("lower_threshold", 31))
        lazy = bool(bot.get("lazy_mode", False))
        patrol_active = bool(self.ctx.extra.get("patrol_active"))
        jump_enabled = bool(bot.get("enable_jump", False))
        normal_attack_enabled = bool(bot.get("enable_normal_attack", False))

        # Determine the map floor/tier the player stands on and the floor of
        # the target.  Ground targets on a different floor must be reached
        # (same floor) before attacking; flying monsters are jump-attacked.
        nav = self.ctx.extra.get("navigator")
        start_pid = goal_pid = -1
        if nav is not None:
            start_pid = nav.floor_at(player.x, player.y)
            goal_pid = nav.floor_at(target.x, target.y)
        self._log_floors(nav, state.map_key, target, start_pid, goal_pid, now)
        mismatch_floor = bool(nav is not None and start_pid >= 0
                              and goal_pid >= 0 and start_pid != goal_pid)
        must_navigate = bool(mismatch_floor and not target.is_fly)
        target_lower_floor = bool(must_navigate and dy > 0)
        in_range = _in_attack_range(target, player, bot) and not must_navigate
        too_close = dist < min_range

        # While a navigation step is in flight (jumping / falling / dropping /
        # climbing) do not let the floor heuristic cancel it mid-air.
        active_step = self._nav_plan[0] if self._nav_plan else None
        in_flight = bool(active_step is not None and (
            self._nav_phase in ("air", "drop", "rope", "rope_off")
            or active_step.action in ("fall_left", "fall_right")))

        # 10s reach threshold: if the exact target is still not reachable
        # (same floor + attack range), skip it temporarily and stand still (or
        # pick another valid target) instead of jumping/moving forever.
        waiting_for_map = (not in_range and nav is None and not state.map_key
                           and not self.ctx.simulate)
        if (in_range and not in_flight) or waiting_for_map or lazy or patrol_active:
            self._reset_reach_timer()
        elif self._reach_target_id != target.id or self._reach_target_since <= 0.0:
            self._reach_target_id = target.id
            self._reach_target_since = now
        elif now - self._reach_target_since >= TARGET_REACH_TIMEOUT:
            self._mark_target_unreachable(target, now)
            return

        if in_range and not in_flight:
            self._clear_nav()
        nav_nopath = False
        if nav is not None and (not in_range or in_flight):
            if mismatch_floor or in_flight:
                if self._follow_path(nav, target, player, bot, now,
                                     start_pid, goal_pid, lazy, patrol_active):
                    return
                nav_nopath = bool(
                    self._nav_nopath_key == (state.map_key, target.id, goal_pid)
                    and now < self._nav_replan_at)
                if nav_nopath:
                    # No graph route: still allow direct fallback movement and
                    # attacking if already in range ("bằng mọi cách"), except
                    # when the target is below and jumping is allowed: prefer
                    # dropping down with Ctrl+Down first.
                    if not (target_lower_floor and jump_enabled):
                        in_range = _in_attack_range(target, player, bot)
            elif self._nav_plan or self._nav_arrow_key or self._nav_phase:
                self._clear_nav()
        if (not in_range and nav is None and not state.map_key
                and not self.ctx.simulate):
            # Live mode: wait for the map to be identified (and its platform
            # graph built) instead of blindly walking off ledges.
            self._stop()
            self._set_state("Waiting For Map")
            return

        # Monster above on a higher platform (fallback when no map graph,
        # flying monster, or no route found by the graph): jump up toward it.
        above_gap = -dy if dy < 0 else 0.0
        needs_jump_up = (jump_enabled and above_gap > max(4.0, higher_tol)
                         and (nav is None or target.is_fly or nav_nopath))
        if needs_jump_up:
            self._jump_up_to(now, dx, dy, dist, attack_range, lazy, patrol_active,
                             bot, target=target)
            return

        if in_range:
            self._reset_jumpup()
            if patrol_active:
                # Move + attack at the same time (like manual play / GoC's
                # separate AttackThread + PathfindingThread): keep whatever
                # direction PatrolController is holding and cast skills.
                self._set_state("Attacking")
            elif too_close and bool(bot.get("backing_away", False)) and not lazy:
                # back away from the target while attacking
                self._set_state("Backing Away")
                self._move(-1 if dx > 0 else 1)
                if now - self._last_attack < 0.25:
                    return
                self._set_state("Attacking")
            else:
                self._stop()
                self._set_state("Attacking")

            # Always face the target right before attacking (also while
            # patrolling/moving or backing away — the facing tap is sent
            # before the skill/attack key in the same tick).  If standing
            # right against a wall and the target overlaps horizontally, face
            # inward away from the wall.
            if bool(bot.get("face_target", True)) and abs(dx) > 1.0:
                self._face(1 if dx > 0 else -1, player, facing_tol)
            elif abs(dx) <= 1.0:
                self._face_boundary(player, bot, nav)

            # fury usage
            if bool(bot.get("auto_fury", False)) and player.fury >= int(bot.get("fury_skill_points", 5)):
                if now - self._last_fury >= 3.0:
                    self._last_fury = now
                    inp.use_fury()
                    self._mark_attack_cast(now)
                    self.executed_count += 1

            # Jump attack is only for flying monsters (ground monsters are
            # fought on their platform; no needless hopping while attacking).
            if (jump_enabled and target.is_fly
                    and bool(bot.get("double_jump", False))
                    and dy < -higher_tol * 0.5
                    and now - self._last_attack > 0.8):
                inp.double_jump()
                self.executed_count += 1
            elif (jump_enabled and target.is_fly
                    and bool(bot.get("allow_attack_while_jumping", False))
                    and abs(dy) > 40
                    and now - self._last_attack > 0.8):
                inp.jump()

            hold_for_buff = self._hold_cast_for_buff(now)
            keycode = None if hold_for_buff else self._choose_skill(now)
            if keycode is not None:
                inp.use_skill(keycode)
                self._mark_attack_cast(now)
                self._last_attack = now
                self.executed_count += 1
                self.log.debug("Using attack skill: %s", keycode)
            elif normal_attack_enabled and not hold_for_buff:
                inp.attack()
                self._mark_attack_cast(now)
                self._last_attack = now
                self.executed_count += 1
            return

        # out of range -> approach
        if lazy or patrol_active:
            self._set_state("Idle")
            self._stop()
            self._reset_jumpup()
            return
        self._set_state("Approaching")
        # Manual-style queue: move toward target x, and if the target is on a
        # lower floor/clearly below, prioritize Ctrl+Down like a human would.
        if nav is not None and start_pid >= 0 and goal_pid >= 0:
            sy = nav.floor_y(start_pid)
            gy = nav.floor_y(goal_pid)
            target_below = bool(sy is not None and gy is not None
                                and gy > sy + 8.0 and dy > 0)
        else:
            target_below = dy > max(lower_tol + 24.0, 40.0)
        self._manual_queue.clear()
        self._queue_manual("move", 1 if dx > 0 else -1)
        if (jump_enabled and target_below
                and now - self._last_jump >= 0.40):
            self._last_jump = now
            self._queue_manual("jump_down")
        self._run_manual_queue(now)
        # stuck detection
        self._stuck_history.append((now, player.x, player.y))
        if len(self._stuck_history) > 40:
            self._stuck_history.pop(0)
        if (jump_enabled and len(self._stuck_history) >= 15
                and now - self._stuck_history[0][0] > 1.5
                and now - self._last_jump >= 0.60):
            old = self._stuck_history[0]
            if math.hypot(player.x - old[1], player.y - old[2]) < 6.0:
                self._last_jump = now
                self.log.debug("Stuck detected while approaching; jumping")
                # Deterministic (no random) manual-style jump: double jump /
                # Ctrl+Up high jump instead of a lone single jump.
                if bool(bot.get("double_jump", False)):
                    inp.double_jump()
                else:
                    inp.high_jump()


class HealController(StoppableThread):
    TICK = 0.1

    def __init__(self, ctx: AppContext) -> None:
        super().__init__("heal")
        self.ctx = ctx
        self._last_press: dict[str, float] = {}
        self._last_log: dict[str, float] = {}

    def loop(self) -> None:
        while not self.stop_requested():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("heal tick failed: %s", exc)
            self.sleep(self.TICK)

    def _press(self, slot: str, keycode: int, now: float, cooldown: float = 0.5) -> bool:
        if keycode <= 0:
            return False
        if now - self._last_press.get(slot, 0.0) < cooldown:
            return False
        self._last_press[slot] = now
        self.ctx.input.key_press(keycode)
        return True

    @staticmethod
    def _choose_slot(heal, prefix: str, pct: float, now: float):
        """Pick the enabled heal slot that should fire for *pct*.

        A slot is eligible when enabled, has a keycode > 0 and ``pct <= trigger``.
        Supports numbered slots (heal1, heal2, heal3, ...).  When several
        slots are eligible we prefer the lower trigger (the more specific
        threshold, e.g. MP Heal 1 at 10% over MP Heal 2 at 50%); equal
        triggers prefer the higher-numbered slot (heal3 > heal2 > heal1).
        Returns ``(slot, keycode, trigger)`` or ``None``.
        """
        best = None
        slots: list[tuple[int, str]] = []
        for key in heal.keys():
            if not (key.startswith(f"{prefix}_heal") and key.endswith("_enabled")):
                continue
            slot_name = key[:-len("_enabled")]
            try:
                idx = int(slot_name.rsplit("_heal", 1)[1])
            except (IndexError, ValueError):
                idx = 0
            slots.append((idx, slot_name))
        slots.sort()
        for idx, slot in slots:
            if not bool(heal.get(f"{slot}_enabled", False)):
                continue
            keycode = int(heal.get(f"{slot}_keycode", 0) or 0)
            if keycode <= 0:
                continue
            trigger = float(heal.get(f"{slot}_trigger", 50.0))
            if pct > trigger:
                continue
            # Lower trigger (more specific emergency threshold) wins; equal
            # triggers prefer the higher-numbered slot (heal3 > heal2 > heal1).
            order = -idx
            cand = (trigger, order, slot, keycode)
            if best is None or cand < best:
                best = cand
        if best is None:
            return None
        return best[2], best[3], best[0]

    def _tick(self) -> None:
        if not self.ctx.bot_running:
            return
        state = self.ctx.state.get()
        p = state.player
        if p.dead:
            return
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            return
        if coord.is_chat_sending():
            return
        if not self.ctx.input.is_game_window_focused():
            return
        heal = self.ctx.config.bot.heal
        now = time.monotonic()
        hp_pct = p.hp_pct
        mp_pct = p.mp_pct
        if p.max_hp > 0:
            choice = self._choose_slot(heal, "hp", hp_pct, now)
            if choice is not None:
                slot, keycode, trigger = choice
                if self._press(slot, keycode, now):
                    if now - self._last_log.get(slot, 0.0) >= 3.0:
                        self._last_log[slot] = now
                        self.log.info("[Heal] %s: HP %.1f%% <= %.1f%% -> phím %d",
                                      slot, hp_pct, trigger, keycode)
        if p.max_mp > 0:
            choice = self._choose_slot(heal, "mp", mp_pct, now)
            if choice is not None:
                slot, keycode, trigger = choice
                if self._press(slot, keycode, now):
                    if now - self._last_log.get(slot, 0.0) >= 3.0:
                        self._last_log[slot] = now
                        self.log.info("[Heal] %s: MP %.1f%% <= %.1f%% -> phím %d",
                                      slot, mp_pct, trigger, keycode)
        if bool(heal.get("pet_heal_enabled", False)) and p.pet_max_hp > 0 and not p.pet_dead:
            if p.pet_hp <= int(heal.get("pet_heal_trigger_hp", 100)):
                self._press("pet_heal", int(heal.get("pet_heal_keycode", 0)), now, cooldown=1.0)


class BuffController(StoppableThread):
    TICK = 0.05

    def __init__(self, ctx: AppContext) -> None:
        super().__init__("buff")
        self.ctx = ctx
        self._last_cast: dict[int, float] = {}
        self._next_cast_at = 0.0

    def reset_state(self) -> None:
        """Clear all buff cooldowns so every enabled buff is cast again."""
        self._last_cast.clear()
        self._next_cast_at = 0.0
        self.ctx.extra.pop(BUFF_CAST_RESERVED, None)

    def force_start_buff_thread(self) -> None:
        """Reset buff state so all buffs are cast immediately."""
        self.reset_state()
        self.log.info("Buff state reset: forcing all buffs to cast immediately.")

    def _clear_reservation(self) -> None:
        self.ctx.extra.pop(BUFF_CAST_RESERVED, None)

    def _due_buff(self, bot, now: float):
        """Return ``(index, keycode)`` of the next enabled buff due to cast."""
        for i, buff in enumerate(bot.buffs):
            if not buff.get("enabled", False):
                continue
            try:
                keycode = int(buff.get("keycode", 0))
            except (TypeError, ValueError):
                continue
            if keycode <= 0:
                continue
            try:
                cooldown = max(1.0, float(buff.get("cooldown", 180.0)))
            except (TypeError, ValueError):
                cooldown = 180.0
            last = self._last_cast.get(i)
            if last is not None and now - last < cooldown:
                continue
            return i, keycode
        return None

    def loop(self) -> None:
        while not self.stop_requested():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self._clear_reservation()
                self.log.exception("buff tick failed: %s", exc)
            self.sleep(self.TICK)

    def _tick(self) -> None:
        if not self.ctx.bot_running:
            self._clear_reservation()
            return
        bot = self.ctx.config.bot
        if not bool(bot.bot.get("auto_buff", False)):
            self._clear_reservation()
            return
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            self._clear_reservation()
            return
        if coord.is_chat_sending():
            self._clear_reservation()
            return
        p = self.ctx.state.get().player
        if p.dead or not self.ctx.input.is_game_window_focused():
            self._clear_reservation()
            return
        now = time.monotonic()
        if now < self._next_cast_at:
            self._clear_reservation()
            return
        due = self._due_buff(bot, now)
        if due is None:
            self._clear_reservation()
            return
        # Ask CombatController to hold attack casts for a moment so the buff
        # key is not sent in the same burst as an attack skill.
        self.ctx.extra[BUFF_CAST_RESERVED] = True
        last_attack = self.ctx.extra.get(LAST_ATTACK_CAST)
        if last_attack is not None and now - float(last_attack) < BUFF_AFTER_ATTACK_DELAY:
            return
        i, keycode = due
        buff = bot.buffs[i]
        ok = False
        try:
            ok = bool(self.ctx.input.use_skill(keycode))
        finally:
            self._clear_reservation()
        if not ok:
            # Blocked (e.g. another action owns the input); retry next tick
            # without consuming the buff cooldown.
            return
        self._last_cast[i] = now
        self._next_cast_at = now + BUFF_CAST_GAP
        self.ctx.extra[LAST_BUFF_CAST] = now
        self.log.info("Using buff: %s (slot %d)", buff.get("key", ""), i)


class LootController(StoppableThread):
    TICK = 0.3

    def __init__(self, ctx: AppContext) -> None:
        super().__init__("loot")
        self.ctx = ctx
        self._last_conflict = ""
        self._last_conflict_log = 0.0

    def loop(self) -> None:
        while not self.stop_requested():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("loot tick failed: %s", exc)
            self.sleep(self.TICK)

    def _tick(self) -> None:
        if not self.ctx.bot_running:
            return
        bot = self.ctx.config.bot
        if not bool(bot.bot.get("auto_loot", False)):
            return
        p = self.ctx.state.get().player
        if p.dead or not self.ctx.input.is_game_window_focused():
            return
        if self.ctx.coordinator.is_critical_mode_active() or self.ctx.coordinator.is_chat_sending():
            return
        inp = self.ctx.input
        vk = int(bot.key_config.get("key_loot", 0) or 0)
        if vk <= 0:
            return
        conflict = inp.loot_conflict(vk)
        if conflict is not None:
            now = time.monotonic()
            sig = f"{vk}:{conflict}"
            if sig != self._last_conflict or now - self._last_conflict_log >= 60.0:
                self._last_conflict = sig
                self._last_conflict_log = now
                self.log.warning(
                    "[Loot] Bỏ qua phím nhặt đồ %d vì trùng phím %s — đặt Loot key khác (hoặc 0 để tắt)",
                    vk, conflict)
            return
        inp.loot()


class AutoFocusController(StoppableThread):
    """Keep the game window focused while auto is running (config auto_focus)."""

    TICK = 0.25
    RETRY = 1.0

    def __init__(self, ctx: AppContext) -> None:
        super().__init__("autofocus")
        self.ctx = ctx
        self._last_attempt = 0.0
        self._last_result_log = 0.0

    def loop(self) -> None:
        while not self.stop_requested():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("autofocus tick failed: %s", exc)
            self.sleep(self.TICK)

    @staticmethod
    def _app_in_front() -> bool:
        """Do not steal focus when the user is using the GoC Lite UI."""
        try:
            fg = int(u.user32.GetForegroundWindow() or 0)
            if not fg:
                return False
            title = u.window_title(fg) or ""
            if title.startswith("GoC Lite"):
                return True
            import ctypes
            from ctypes import wintypes
            pid = wintypes.DWORD(0)
            u.user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
            # The Tauri shell is the parent process of this Python backend.
            return bool(pid.value and int(pid.value) == os.getppid())
        except Exception:
            return False

    def _tick(self) -> None:
        ctx = self.ctx
        if not ctx.bot_running or ctx.simulate or not u.IS_WINDOWS:
            return
        try:
            enabled = bool(ctx.config.bot.bot.get("auto_focus", True))
        except Exception:
            enabled = True
        if not enabled:
            return
        wm = ctx.window
        now = time.monotonic()
        hwnd = int(wm.hwnd or 0)
        if hwnd:
            try:
                fg = int(u.user32.GetForegroundWindow() or 0)
                if fg == hwnd or (fg and u.user32.IsChild(hwnd, fg)):
                    return
            except Exception:
                pass
        if self._app_in_front():
            return
        if now - self._last_attempt < self.RETRY:
            return
        self._last_attempt = now
        if not hwnd or not u.user32.IsWindow(hwnd) or not u.user32.IsWindowVisible(hwnd):
            wm.refresh_window()
            hwnd = int(wm.hwnd or 0)
        if not hwnd:
            if now - self._last_result_log >= 10.0:
                self._last_result_log = now
                self.log.info("[AutoFocus] Chưa tìm thấy cửa sổ game")
            return
        ok = wm.focus_game_window()
        if now - self._last_result_log >= 10.0:
            self._last_result_log = now
            if ok:
                self.log.info("[AutoFocus] Game mất focus — đã tự focus lại")
            else:
                self.log.info("[AutoFocus] Chưa focus lại được cửa sổ game (sẽ thử tiếp)")


class LockMapController(StoppableThread):
    """Lock the current map when auto starts and return if teleported away.

    Warp detection uses large UDP position jumps from the live protocol; the
    service then clears stale map/monster state.  While returning, this
    controller walks back to the portal entry position (spawn point on the new
    map), sweeps around it and presses the portal keys (Up/Down) until the
    character warps back onto the lock map.
    """

    TICK = 0.05
    # A normal jump/fall changes Y by up to ~380 between UDP packets and long
    # horizontal movement can reach a few hundred units.  Map warps in this
    # game move much farther (town <-> hunting maps ~3000-4600 units).
    WARP_DX = 1200.0
    WARP_DY = 1200.0
    GRACE = 2.6
    KEY_INTERVAL = 0.55
    OFFSET_HOLD = 1.1
    SWEEP_OFFSETS = (0.0, -35.0, 35.0, -70.0, 70.0, -105.0, 105.0, -140.0, 140.0)
    MAX_TRANSITIONS = 12

    def __init__(self, ctx: AppContext) -> None:
        super().__init__("lockmap")
        self.ctx = ctx
        self.lock_map = ""
        self.returning = False
        self._pending = False
        self._pending_since = 0.0
        self._transitions: list[dict] = []
        self._last_pos: tuple[float, float, float] | None = None
        self._portal: tuple[float, float] | None = None
        self._portal_map = ""
        self._sweep_idx = 0
        self._offset_since = 0.0
        self._last_key = 0.0
        self._key_toggle = 0
        self._move_dir = 0
        self._last_log = 0.0

    # -- config / status helpers -----------------------------------------
    def _cfg_enabled(self) -> bool:
        try:
            return bool(self.ctx.config.bot.bot.get("return_to_previous_map", False))
        except Exception:
            return False

    def is_blocking(self) -> bool:
        """True while combat/patrol must stay out of the way (returning)."""
        if not self._cfg_enabled() or not self.lock_map:
            return False
        return bool(self.returning or self._pending)

    def snapshot(self) -> dict:
        return {
            "enabled": self._cfg_enabled(),
            "lock_map": self.lock_map,
            "returning": bool(self.returning),
            "pending": bool(self._pending),
            "portal": list(self._portal) if self._portal else None,
        }

    # -- lifecycle / events ------------------------------------------------
    def on_bot_start(self, current_map: str = "") -> None:
        self._stop_move()
        self.lock_map = ""
        self.returning = False
        self._pending = False
        self._transitions.clear()
        self._last_pos = None
        self._portal = None
        self._portal_map = ""
        self._sweep_idx = 0
        self._key_toggle = 0
        if self._cfg_enabled():
            self.lock_map = str(current_map or "")
            if self.lock_map:
                self.log.info("[LockMap] Đã lấy map hiện tại làm lockmap: %s", self.lock_map)
            else:
                self.log.info("[LockMap] Chưa biết map hiện tại — sẽ khóa map đầu tiên nhận diện được")

    def on_bot_stop(self) -> None:
        self._stop_move()
        self.lock_map = ""
        self.returning = False
        self._pending = False
        self._transitions.clear()
        self._last_pos = None
        self._portal = None
        self._portal_map = ""

    def note_map_identified(self, key: str) -> None:
        key = str(key or "")
        if not key or not self._cfg_enabled():
            return
        if not self.lock_map:
            self.lock_map = key
            self.log.info("[LockMap] Đã lấy map hiện tại làm lockmap: %s", key)
            return
        if key == self.lock_map:
            if self.returning or self._pending:
                self.log.info("[LockMap] Đã về map khóa: %s", key)
            self.returning = False
            self._pending = False
            self._portal = None
            self._portal_map = ""
            self._transitions.clear()
            # player position from the old map may still be pending; re-baseline
            # the warp detector instead of mistaking that catch-up for a warp.
            self._last_pos = None
            self._stop_move()
            return
        if not self.ctx.bot_running:
            return
        if self._transitions:
            last = self._transitions[-1]
            if not last.get("to_map") or last.get("to_map") == key:
                last["to_map"] = key
        else:
            p = self.ctx.state.get().player
            self._transitions.append({
                "from_map": self.lock_map,
                "exit": (p.x, p.y),
                "entry": (p.x, p.y),
                "to_map": key,
                "t": time.monotonic(),
            })
        if not self.returning:
            self.log.info("[LockMap] Phát hiện map khác: %s (lockmap=%s) → quay về",
                          key, self.lock_map)
            self.returning = True
        self._last_pos = None
        self._pending = False
        self._begin_return(key)

    def track_position(self, x: float, y: float, now: float | None = None
                       ) -> Optional[dict]:
        """Feed a live UDP player position; return warp candidate info or None.

        This only tracks the previous sample and detects a large teleport; the
        service decides whether it is a real map change (confirmed by the live
        entity/map identification stream) or an intra-map teleport/skill.
        """
        now = time.monotonic() if now is None else float(now)
        x, y = float(x), float(y)
        prev = self._last_pos
        self._last_pos = (x, y, now)
        if prev is None:
            return None
        px, py, _pt = prev
        if abs(x - px) < self.WARP_DX and abs(y - py) < self.WARP_DY:
            return None
        try:
            old_key = self.ctx.state.get().map_key or ""
        except Exception:
            old_key = ""
        return {"old_key": old_key, "exit": (px, py), "entry": (x, y), "t": now}

    def apply_warp(self, info: dict) -> None:
        """Apply a confirmed map warp (from track_position info)."""
        px, py = info.get("exit", (0.0, 0.0))
        x, y = info.get("entry", (0.0, 0.0))
        now = float(info.get("t") or time.monotonic())
        old_key = info.get("old_key")
        self._handle_warp(float(px), float(py), float(x), float(y), now,
                          old_key=old_key)

    def on_player_position(self, x: float, y: float, now: float | None = None) -> bool:
        """Backward-compatible immediate warp handling (track + apply)."""
        info = self.track_position(x, y, now)
        if info is None:
            return False
        self.apply_warp(info)
        return True

    # -- internals ---------------------------------------------------------
    def _portal_for_map(self, map_key: str) -> tuple[float, float]:
        if map_key:
            for t in reversed(self._transitions):
                if t.get("to_map") == map_key:
                    ex, ey = t.get("entry", (0.0, 0.0))
                    return float(ex), float(ey)
        if self._transitions:
            ex, ey = self._transitions[-1].get("entry", (0.0, 0.0))
            return float(ex), float(ey)
        p = self.ctx.state.get().player
        return float(p.x), float(p.y)

    def _begin_return(self, map_key: str) -> None:
        self._portal_map = str(map_key or "")
        self._portal = self._portal_for_map(self._portal_map)
        self._sweep_idx = 0
        self._offset_since = time.monotonic()
        self._last_key = 0.0
        self._key_toggle = 0

    def _handle_warp(self, px: float, py: float, x: float, y: float, now: float,
                     old_key: Optional[str] = None) -> None:
        if old_key is None:
            try:
                old_key = self.ctx.state.get().map_key or ""
            except Exception:
                old_key = ""
        old_key = str(old_key or "")
        enabled = bool(self.ctx.bot_running and self._cfg_enabled() and self.lock_map)
        if enabled and self.returning and not old_key:
            # On maps without live entity identification (town) map_key is
            # empty: landing near the portal we left the lock map through means
            # the portal brought us back home.  On maps with entity data the
            # map identification result decides (avoids false matches between
            # similar portal coordinates on intermediate maps).
            for t in reversed(self._transitions):
                if t.get("from_map") == self.lock_map:
                    ex, ey = t.get("exit", (0.0, 0.0))
                    if abs(x - ex) <= 360.0 and abs(y - ey) <= 260.0:
                        self.log.info("[LockMap] Đã quay lại map khóa %s (≈ %.0f, %.0f)",
                                      self.lock_map, x, y)
                        self.returning = False
                        self._pending = False
                        self._portal = None
                        self._portal_map = ""
                        self._transitions.clear()
                        self._stop_move()
                        return
        if not enabled:
            return
        self._transitions.append({
            "from_map": old_key,
            "exit": (px, py),
            "entry": (x, y),
            "to_map": "",
            "t": now,
        })
        if len(self._transitions) > self.MAX_TRANSITIONS:
            self._transitions = self._transitions[-self.MAX_TRANSITIONS:]
        if not self.returning:
            if old_key == self.lock_map:
                self.log.info("[LockMap] Rời map khóa %s (≈ %.0f, %.0f) → chờ xác định map mới",
                              self.lock_map, px, py)
            self.returning = True
        self._pending = True
        self._pending_since = now
        self._portal = None
        self._portal_map = ""
        self._sweep_idx = 0
        self._stop_move()

    def _move(self, direction: int) -> None:
        if direction == self._move_dir:
            return
        self.ctx.input.stop_move()
        self._move_dir = 0
        if direction < 0:
            self.ctx.input.move_left()
            self._move_dir = -1
        elif direction > 0:
            self.ctx.input.move_right()
            self._move_dir = 1

    def _stop_move(self) -> None:
        if self._move_dir:
            self.ctx.input.stop_move()
            self._move_dir = 0

    def loop(self) -> None:
        while not self.stop_requested():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("lockmap tick failed: %s", exc)
            self.sleep(self.TICK)
        self._stop_move()

    def _tick(self) -> None:
        ctx = self.ctx
        app = getattr(ctx, "app", None)
        if app is not None and hasattr(app, "check_warp_timeout"):
            try:
                app.check_warp_timeout(time.monotonic())
            except Exception:
                pass
        if not ctx.bot_running:
            self._stop_move()
            return
        if ctx.extra.get("warp_pending"):
            self._stop_move()
            return
        enabled = self._cfg_enabled()
        if not enabled:
            if self.returning or self._pending or self._move_dir:
                self._stop_move()
                self.returning = False
                self._pending = False
                self._transitions.clear()
                self._portal = None
                self._portal_map = ""
                self.lock_map = ""
            return
        if not self.lock_map:
            key = ctx.state.get().map_key or ""
            if key and not self._pending:
                self.lock_map = key
                self.log.info("[LockMap] Đã lấy map hiện tại làm lockmap: %s", key)
            return
        if not self.returning:
            self._stop_move()
            return
        p = ctx.state.get().player
        if p.dead or not ctx.input.is_game_window_focused():
            self._stop_move()
            return
        coord = ctx.coordinator
        if (coord.is_critical_mode_active() or coord.is_captcha_pending()
                or coord.is_captcha_inputting() or coord.is_chat_sending()):
            self._stop_move()
            return
        now = time.monotonic()
        cur_map = ctx.state.get().map_key or ""
        if cur_map and cur_map == self.lock_map:
            self.returning = False
            self._pending = False
            self._transitions.clear()
            self._portal = None
            self._stop_move()
            return
        if self._pending:
            self._stop_move()
            if now - self._pending_since < self.GRACE:
                return
            self._pending = False
            self._begin_return(cur_map)
        if not self._portal:
            self._begin_return(cur_map)
        px, py = self._portal
        if now - self._offset_since >= self.OFFSET_HOLD:
            self._sweep_idx = (self._sweep_idx + 1) % len(self.SWEEP_OFFSETS)
            self._offset_since = now
        target_x = px + self.SWEEP_OFFSETS[self._sweep_idx]
        dx = target_x - p.x
        if abs(dx) > 10.0:
            self._move(1 if dx > 0 else -1)
        else:
            self._stop_move()
        if abs(p.x - px) <= 175.0 and now - self._last_key >= self.KEY_INTERVAL:
            self._last_key = now
            vk = u.VK_UP if (self._key_toggle % 2 == 0) else u.VK_DOWN
            self._key_toggle += 1
            ctx.input.key_press(vk, 120)
        if now - self._last_log >= 5.0:
            self._last_log = now
            self.log.info("[LockMap] Đang quay về map khóa %s (map hiện tại=%s, cổng≈%.0f,%.0f)",
                          self.lock_map, cur_map or "?", px, py)
