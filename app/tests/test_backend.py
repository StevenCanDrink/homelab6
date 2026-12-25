"""Unit / integration tests for the GoC Lite backend (stdlib unittest only).

Run from the repository root:
    python -m unittest discover -s app/tests -v
"""
from __future__ import annotations

import json
import shutil
import tempfile
import threading
import time
import unittest
import os
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from app.config import ConfigStore
from app.core.coordinator import ExecutionCoordinator, FeaturePriority
from app.game.controllers import select_target
from app.game.pathfinder import MapData, PathFinder, PlatformNode, PlatformEdge
from app.game.state import GameStateStore, MonsterInfo, PlayerState
from app.paths import ROOT


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="goc_test_"))
        # copy reference GoC files to test real-format parsing without touching the repo
        for name in ("config.ini", "item_processor.ini", "safeplace.ini"):
            src = ROOT / name
            if src.is_file():
                shutil.copy2(src, self.tmp / name)
        src_cfg = ROOT / "configs"
        if src_cfg.is_dir():
            shutil.copytree(src_cfg, self.tmp / "configs")
        self.store = ConfigStore(self.tmp)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_loads_reference_settings(self) -> None:
        self.assertTrue(self.store.bot.bot["auto_attack"])
        self.assertEqual(self.store.bot.heal["hp_heal1_keycode"], 33)
        self.assertIn("hp_heal3_keycode", self.store.bot.heal)
        self.assertIsInstance(self.store.bot.heal["hp_heal3_enabled"], bool)
        self.assertIn("hp_heal3_trigger", self.store.bot.heal)
        self.assertEqual(self.store.bot.key_config["key_start_stop"], 121)
        self.assertIsInstance(self.store.bot.bot["monster_filter"], int)
        self.assertIsInstance(self.store.bot.bot["enable_normal_attack"], bool)
        self.assertIsInstance(self.store.bot.bot["enable_jump"], bool)
        # Single Smart target mode; legacy target_mode values are normalised.
        self.assertEqual(self.store.bot.bot["target_mode"], 3)
        self.assertEqual(self.store.bot.bot["smart_x_threshold"], 100.0)
        # legacy key_buff=119 (F8) collides with AutoLogin F8 -> migrated to F12
        self.assertEqual(self.store.bot.key_config["key_buff"], 123)
        self.assertIn("key_buff=123", self.store.bot_path(self.store.bot_name).read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(self.store.bot.skills), 4)
        self.assertEqual(self.store.bot.skills[0]["key"], "C")
        self.assertEqual(self.store.item.general["interval_minutes"], 10)
        self.assertIsInstance(self.store.item.general["enable_trash_items"], bool)
        self.assertIsInstance(self.store.item.general["enable_item_management"], bool)

    def test_default_bot_flags_normal_attack_and_jump_off(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="goc_defaults_"))
        try:
            store = ConfigStore(tmp)
            self.assertFalse(store.bot.bot["enable_normal_attack"])
            self.assertFalse(store.bot.bot["enable_jump"])
            self.assertEqual(store.bot.bot["monster_filter"], 0)
            self.assertIs(store.bot.bot["auto_focus"], True)
            self.assertEqual(store.bot.bot["target_mode"], 3)
            self.assertEqual(store.bot.bot["smart_x_threshold"], 100.0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_apply_bot_patch_and_roundtrip(self) -> None:
        self.store.apply_bot_patch({
            "bot": {"auto_attack": False, "attack_range": 333, "lazy_mode": True,
                    "monster_filter": 12116, "target_mode": 1, "smart_x_threshold": 150,
                    "keep_distance_enabled": True, "keep_distance_keycode": 75,
                    "keep_distance_cooldown": 12, "keep_distance_hold": 6.5,
                    "keep_distance_facing": "away"},
            "heal": {"hp_heal1_trigger": 42.5, "hp_heal3_enabled": True,
                     "hp_heal3_keycode": 37, "hp_heal3_trigger": 25.0},
            "keys": {"key_jump": 0x20},
            "skills": [{"key": "Q", "keycode": 81, "cooldown": 2.5, "enabled": True}],
            "buffs": [{"keycode": 50, "cooldown": 120, "enabled": True}],
            "chat": {"chat_enabled": True, "messages": [
                {"enabled": True, "message": "hello", "delay": 30, "repeat": True, "is_party_request": False}
            ]},
        })
        reloaded = ConfigStore(self.tmp)
        self.assertFalse(reloaded.bot.bot["auto_attack"])
        self.assertEqual(reloaded.bot.bot["attack_range"], 333)
        self.assertTrue(reloaded.bot.bot["lazy_mode"])
        self.assertEqual(reloaded.bot.bot["monster_filter"], 12116)
        # legacy mode forced to Smart; smart X threshold persisted
        self.assertEqual(reloaded.bot.bot["target_mode"], 3)
        self.assertEqual(reloaded.bot.bot["smart_x_threshold"], 150.0)
        self.assertTrue(reloaded.bot.bot["keep_distance_enabled"])
        self.assertEqual(reloaded.bot.bot["keep_distance_keycode"], 75)
        self.assertAlmostEqual(reloaded.bot.bot["keep_distance_cooldown"], 12.0)
        self.assertAlmostEqual(reloaded.bot.bot["keep_distance_hold"], 6.5)
        self.assertEqual(reloaded.bot.bot["keep_distance_facing"], "away")
        self.assertAlmostEqual(reloaded.bot.heal["hp_heal1_trigger"], 42.5)
        self.assertTrue(reloaded.bot.heal["hp_heal3_enabled"])
        self.assertEqual(reloaded.bot.heal["hp_heal3_keycode"], 37)
        self.assertAlmostEqual(reloaded.bot.heal["hp_heal3_trigger"], 25.0)
        self.assertEqual(reloaded.bot.key_config["key_jump"], 32)
        self.assertEqual(len(reloaded.bot.skills), 1)
        self.assertEqual(reloaded.bot.skills[0]["keycode"], 81)
        self.assertAlmostEqual(reloaded.bot.skills[0]["cooldown"], 2.5)
        self.assertTrue(reloaded.bot.chat["chat_enabled"])
        self.assertEqual(reloaded.bot.chat["messages"][0]["message"], "hello")
        self.assertEqual(reloaded.bot.chat["messages"][0]["delay"], 30)

    def test_apply_party_and_item_patch(self) -> None:
        self.store.apply_party_patch({"party_auto_party": False, "party_magic_word": "party", "party_exp_share_type": 2})
        self.store.apply_item_patch({
            "general": {"interval_minutes": 5, "enable_buff_items": True},
            "shopping": {"enable_shopping": True, "buy_hp_quantity": 100},
            "items": {"trash_items": ["111", "222"], "used_items": ["spend/fragment/1103013.png"]},
            "autologin": {"al_channel_index": 3, "al_character_index": 1},
        })
        r = ConfigStore(self.tmp)
        self.assertFalse(r.party["party_auto_party"])
        self.assertEqual(r.party["party_magic_word"], "party")
        self.assertEqual(r.party["party_exp_share_type"], 2)
        self.assertEqual(r.item.general["interval_minutes"], 5)
        self.assertTrue(r.item.general["enable_buff_items"])
        self.assertTrue(r.item.shopping["enable_shopping"])
        self.assertEqual(r.item.shopping["buy_hp_quantity"], 100)
        self.assertEqual(r.item.items_cfg["trash_items"], ["111", "222"])
        self.assertEqual(r.item.items_cfg["used_items"], ["spend/fragment/1103013.png"])
        self.assertEqual(r.item.autologin["al_channel_index"], 3)
        self.assertEqual(r.item.autologin["al_character_index"], 1)

    def test_profiles_crud(self) -> None:
        name = self.store.save_bot_as("bot_s365_test_profile")
        self.assertEqual(name, "bot_s365_test_profile")
        names = [p["name"] for p in self.store.list_bot_configs()]
        self.assertIn(name, names)
        renamed = self.store.rename_profile("bot", name, "bot_s365_renamed")
        self.assertEqual(renamed, "bot_s365_renamed")
        self.assertTrue(self.store.load_bot("bot_s365_renamed"))
        self.assertTrue(self.store.delete_profile("bot", "bot_s365_renamed"))
        self.assertNotIn("bot_s365_renamed", [p["name"] for p in self.store.list_bot_configs()])

    def test_patrol_and_safeplace(self) -> None:
        lists = self.store.update_patrol("t32_s2", "default", {
            "working_min_x": -300, "working_max_x": 300,
            "waypoints": [{"x": 378, "y": 935.2, "dwell": 0}, {"x": 2133, "y": 934.8, "dwell": 500}],
        })
        self.assertIn("default", lists.lists)
        self.assertEqual(len(lists.lists["default"]["waypoints"]), 2)
        loaded = self.store.load_patrol("t32_s2")
        self.assertAlmostEqual(loaded.lists["default"]["waypoints"][1]["x"], 2133.0)
        self.assertEqual(loaded.lists["default"]["waypoints"][1]["dwell"], 500)
        self.store.set_safeplace("t32_s2", 100.5, 200.25)
        r = ConfigStore(self.tmp)
        self.assertAlmostEqual(r.safeplaces["t32_s2"]["x"], 100.5)
        self.assertAlmostEqual(r.safeplaces["t32_s2"]["y"], 200.25)


class HotkeyTests(unittest.TestCase):
    def test_resolve_hotkeys_drops_duplicates(self) -> None:
        from app.services.application import ApplicationService
        entries = [
            (5, 0x77, "auto_login", "cb_auto"),
            (1, 0x79, "start_stop", "cb_start"),
            (4, 0x77, "buff", "cb_buff"),
            (2, 0x79, "item_manager", "cb_item"),
            (3, 0x78, "shopping", "cb_shop"),
        ]
        mapping, conflicts = ApplicationService._resolve_hotkeys(entries)
        self.assertIn(5, mapping)
        self.assertEqual(mapping[5][0], 0x77)
        self.assertIn(1, mapping)
        self.assertIn(3, mapping)
        self.assertNotIn(4, mapping)  # buff dup F8 dropped
        self.assertNotIn(2, mapping)  # item dup F10 dropped
        self.assertEqual(len(conflicts), 2)
        self.assertEqual({c[1] for c in conflicts}, {"buff", "item_manager"})

    def test_hotkey_polling_fallback_edges(self) -> None:
        from app.winapi.hotkeys import HotkeyManager
        mgr = HotkeyManager()
        fired: list[str] = []
        state = {0x79: False}  # F10 start/stop
        # Simulate RegisterHotKey failing with error 1409 (another backend owns F10)
        mgr._do_register = lambda slot, vk: False  # type: ignore[method-assign]
        mgr._key_down = lambda vk: state.get(vk, False)  # type: ignore[method-assign]
        mgr.register_hotkey(1, 0x79, lambda: fired.append("start_stop"))
        mgr._process_pending()
        self.assertIn(1, mgr._polled)
        self.assertNotIn(1, mgr._registered)
        # key released at registration -> no trigger
        mgr._poll_once()
        self.assertEqual(fired, [])
        # rising edge fires once, holding does not repeat
        state[0x79] = True
        mgr._poll_once()
        self.assertEqual(fired, ["start_stop"])
        mgr._poll_once()
        self.assertEqual(fired, ["start_stop"])
        # release + press fires again
        state[0x79] = False
        mgr._poll_once()
        state[0x79] = True
        mgr._poll_once()
        self.assertEqual(fired, ["start_stop", "start_stop"])
        # unregister stops polling
        mgr.unregister_hotkey(1)
        mgr._process_pending()
        self.assertNotIn(1, mgr._polled)
        state[0x79] = False
        mgr._poll_once()
        state[0x79] = True
        mgr._poll_once()
        self.assertEqual(len(fired), 2)

    def test_process_alive(self) -> None:
        from app.winapi import user32 as u
        self.assertTrue(u.process_alive(os.getpid()))
        self.assertFalse(u.process_alive(0))
        self.assertFalse(u.process_alive(999999))


class StaleInstanceTests(unittest.TestCase):
    def test_parse_netstat_listeners(self) -> None:
        from app.winapi.instances import _parse_netstat_listeners
        text = """
  TCP    127.0.0.1:51723        0.0.0.0:0              LISTENING       21340
  TCP    0.0.0.0:8765           0.0.0.0:0              LISTENING       21892
  TCP    127.0.0.1:51723        127.0.0.1:50000        ESTABLISHED     21340
  TCP    192.168.1.5:139        0.0.0.0:0              LISTENING       4
  TCP    [::1]:62632            [::]:0                 LISTENING       948
  TCP    127.0.0.1:80           0.0.0.0:0              LISTENING       0
"""
        eps = _parse_netstat_listeners(text)
        self.assertIn((51723, 21340), eps)
        self.assertIn((8765, 21892), eps)
        self.assertIn((62632, 948), eps)
        self.assertNotIn((50000, 21340), eps)  # not a listener (foreign != zero)
        self.assertNotIn((139, 4), eps)       # not loopback
        self.assertFalse(any(pid == 0 for _, pid in eps))

    def test_cleanup_stale_backends_skips_self(self) -> None:
        from app.winapi import instances
        killed: list[int] = []
        self_pid = os.getpid()
        found = [
            {"pid": 424242, "port": 12345, "exe": "python.exe"},
            {"pid": self_pid, "port": 12346, "exe": "python.exe"},
        ]
        with mock.patch.object(instances, "_find_stale_backends", return_value=found), \
             mock.patch.object(instances, "_terminate_pid",
                               side_effect=lambda pid: killed.append(pid) or True), \
             mock.patch.object(instances.u, "process_alive", return_value=False):
            res = instances.cleanup_stale_backends(timeout=0.05)
        self.assertEqual(killed, [424242])
        self.assertEqual(res, [424242])


class CoordinatorTests(unittest.TestCase):
    def test_priority_and_critical(self) -> None:
        c = ExecutionCoordinator()
        self.assertTrue(c.request_action(FeaturePriority.ITEM_MANAGEMENT, "item"))
        self.assertFalse(c.request_action(FeaturePriority.SHOPPING, "shop"))
        c.release_action("item")
        self.assertTrue(c.request_action(FeaturePriority.SHOPPING, "shop"))
        c.engage_critical_mode()
        self.assertTrue(c.is_critical_mode_active())
        self.assertFalse(c.request_action(FeaturePriority.SHOPPING, "shop"))
        c.disengage_critical_mode()
        self.assertTrue(c.request_action(FeaturePriority.ITEM_MANAGEMENT, "item"))
        c.release_action("item")

    def test_item_management_timing(self) -> None:
        c = ExecutionCoordinator()
        c.set_item_management_active(True)
        self.assertTrue(c.is_item_management_active())
        c.notify_item_management_finished()
        self.assertFalse(c.is_item_management_active())
        self.assertGreater(c.get_last_item_management_finish_time(), 0)
        c.set_last_captcha_success_time(time.monotonic())
        self.assertTrue(c.is_captcha_expected_soon(interval_seconds=60, threshold_seconds=120))
        self.assertFalse(c.is_captcha_expected_soon(interval_seconds=600, threshold_seconds=120))


class TargetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.player = PlayerState(x=500, y=900, hp=1000, max_hp=1000)
        self.bot = {
            "ignore_fly_monster": False, "monster_filter": 0, "target_mode": 2,
            "higher_threshold": 31, "lower_threshold": 31, "attack_range": 200,
            "priority_boss": False, "working_min_x": 0, "working_min_y": 0,
            "working_max_x": 3000, "working_max_y": 2000,
        }
        self.monsters = [
            MonsterInfo(id=1, name="near", hp=100, max_hp=100, x=560, y=900, monster_type=1),
            MonsterInfo(id=2, name="far", hp=50, max_hp=100, x=900, y=900, monster_type=2, is_boss=True),
            MonsterInfo(id=3, name="fly", hp=100, max_hp=100, x=520, y=900, is_fly=True, monster_type=1),
        ]

    def test_closest(self) -> None:
        m = select_target(self.monsters, self.player, self.bot)
        self.assertEqual(m.id, 3)

    def test_ignore_fly(self) -> None:
        bot = dict(self.bot, ignore_fly_monster=True)
        m = select_target(self.monsters, self.player, bot)
        self.assertEqual(m.id, 1)
        m2 = select_target([self.monsters[0], self.monsters[2]], self.player, bot)
        self.assertEqual(m2.id, 1)

    def test_priority_boss(self) -> None:
        bot = dict(self.bot, priority_boss=True)
        m = select_target(self.monsters, self.player, bot)
        self.assertEqual(m.id, 2)

    def test_legacy_target_modes_all_use_smart(self) -> None:
        # Only one target mode exists now: Smart.  Legacy target_mode values
        # from old configs must not switch to Follow/Best/Closest/Segment.
        for mode in (0, 1, 2, 3, 4, 99):
            bot = dict(self.bot, target_mode=mode)
            m = select_target(self.monsters, self.player, bot)
            self.assertEqual(m.id, 3, f"mode={mode}")

    def test_smart_majority_side_within_x_threshold(self) -> None:
        from app.game.state import MonsterInfo
        # Player at x=500.  Within +/-100: 1 monster on the right (dx +20,
        # closest) vs 2 on the left (dx -40, -60) -> left side wins and the
        # nearest left monster becomes the target so the character faces left.
        right = MonsterInfo(id=1, name="right", hp=100, max_hp=100, x=520, y=900, monster_type=1)
        left_a = MonsterInfo(id=2, name="left-a", hp=100, max_hp=100, x=460, y=900, monster_type=1)
        left_b = MonsterInfo(id=3, name="left-b", hp=100, max_hp=100, x=440, y=900, monster_type=1)
        m = select_target([right, left_a, left_b], self.player, self.bot)
        self.assertEqual(m.id, 2)
        # Narrow window (50): only right (+20) and left_a (-40) are inside ->
        # 1 vs 1 tie -> nearest wins (right).
        bot_narrow = dict(self.bot, smart_x_threshold=50)
        self.assertEqual(select_target([right, left_a, left_b], self.player, bot_narrow).id, 1)
        # A monster outside +/-100 does not count for its side.
        far_left = MonsterInfo(id=4, name="far-left", hp=100, max_hp=100, x=380, y=900, monster_type=1)
        self.assertEqual(select_target([right, far_left], self.player, self.bot).id, 1)
        # Tied sides -> nearest monster overall (left at -10 beats right at +20).
        near_left = MonsterInfo(id=5, name="near-left", hp=100, max_hp=100, x=490, y=900, monster_type=1)
        near_right = MonsterInfo(id=6, name="near-right", hp=100, max_hp=100, x=520, y=900, monster_type=1)
        self.assertEqual(select_target([near_right, near_left], self.player, self.bot).id, 5)

    def test_smart_side_only_counts_ground_monsters(self) -> None:
        from app.game.state import MonsterInfo
        right_ground = MonsterInfo(id=1, name="right-ground", hp=100, max_hp=100,
                                   x=560, y=900, monster_type=1)
        fly_left_a = MonsterInfo(id=2, name="fly-a", hp=100, max_hp=100,
                                 x=440, y=860, is_fly=True, monster_type=1)
        fly_left_b = MonsterInfo(id=3, name="fly-b", hp=100, max_hp=100,
                                 x=420, y=860, is_fly=True, monster_type=1)
        # 2 flying monsters on the left vs 1 walking monster on the right:
        # flying ones are NOT counted -> right walking side wins.
        m = select_target([right_ground, fly_left_a, fly_left_b], self.player, self.bot)
        self.assertEqual(m.id, 1)
        # Two walking monsters on the left now outnumber the right one ->
        # left wins using walking counts only.
        left_ground_a = MonsterInfo(id=4, name="left-ground-a", hp=100, max_hp=100,
                                    x=450, y=900, monster_type=1)
        left_ground_b = MonsterInfo(id=5, name="left-ground-b", hp=100, max_hp=100,
                                    x=430, y=900, monster_type=1)
        m = select_target([right_ground, fly_left_a, fly_left_b, left_ground_a, left_ground_b],
                          self.player, self.bot)
        self.assertEqual(m.id, 4)
        # Flying monsters remain valid targets when nothing filters them out.
        m = select_target([fly_left_a], self.player, self.bot)
        self.assertEqual(m.id, 2)

    def test_smart_prefers_same_height_band_and_strict_monster_filter(self) -> None:
        from app.game.state import MonsterInfo
        near_far_y = MonsterInfo(id=1, name="far-y", hp=100, max_hp=100, x=510, y=950, monster_type=1)
        same_y = MonsterInfo(id=2, name="same-y", hp=100, max_hp=100, x=600, y=905, monster_type=1)
        # |dy| <= 25 (same height band) is preferred even if slightly farther.
        m = select_target([near_far_y, same_y], self.player, self.bot)
        self.assertEqual(m.id, 2)
        # No monster in +/-25Y band -> falls back to the next closest.
        far_y = MonsterInfo(id=3, name="far-y2", hp=100, max_hp=100, x=650, y=960, monster_type=1)
        m = select_target([near_far_y, far_y], self.player, self.bot)
        self.assertEqual(m.id, 1)
        # Strict monster-name/type filter: selected type absent from working
        # area -> no target at all (bot must stand still, no other monsters).
        other = MonsterInfo(id=4, name="other", hp=100, max_hp=100, x=560, y=900, monster_type=1)
        bot_filter = dict(self.bot, monster_filter=999)
        self.assertIsNone(select_target([other], self.player, bot_filter))
        matching = MonsterInfo(id=5, name="filtered", hp=100, max_hp=100, x=580, y=900, monster_type=999)
        self.assertEqual(select_target([other, matching], self.player, bot_filter).id, 5)

    def test_working_area_filter(self) -> None:
        bot = dict(self.bot, working_min_x=530, working_max_x=600)
        m = select_target(self.monsters, self.player, bot)
        self.assertEqual(m.id, 1)


class PathFinderTests(unittest.TestCase):
    def test_tile_path(self) -> None:
        grid = [
            [1, 1, 1, 0, 1],
            [0, 0, 1, 0, 1],
            [1, 1, 1, 1, 1],
        ]
        pf = PathFinder()
        pf.init(MapData(key="t", grid=grid), tile_mode=True)
        path = pf.find_path_tile(0, 0, 4, 0)
        self.assertTrue(path)
        self.assertEqual(path[0], (0, 0))
        self.assertEqual(path[-1], (4, 0))
        # non-walkable target -> retargets to the closest walkable tile
        path2 = pf.find_path_tile(0, 0, 3, 0)
        self.assertEqual(path2[-1], (2, 0))
        self.assertEqual(pf.find_path_tile(0, 0, 10, 10), [])
        self.assertEqual(pf.get_raw_attr(2, 0), 1)

    def test_platform_graph(self) -> None:
        md = MapData(key="m", platforms=[
            PlatformNode(0, 0, 100, 100), PlatformNode(1, 120, 220, 100),
            PlatformNode(2, 240, 340, 100),
        ], edges=[PlatformEdge(0, 1, "walk", 120, 100), PlatformEdge(1, 2, "walk", 240, 100)])
        pf = PathFinder()
        pf.init(md)
        edges = pf.find_path(50, 100, 300, 100)
        self.assertEqual([e.src for e in edges], [0, 1])
        self.assertEqual([e.dst for e in edges], [1, 2])
        self.assertEqual(pf.get_platform_at(150, 100), 1)
        sim = pf.simulate_move(0, 50, 100)
        self.assertTrue(sim.success)
        self.assertEqual(sim.platform_id, 1)

    def test_stuck(self) -> None:
        pf = PathFinder()
        now = time.monotonic()
        self.assertFalse(pf.is_stuck([(now, 0, 0)]))
        self.assertTrue(pf.is_stuck([(now - 2.0, 10, 10), (now, 10.5, 10.2)]))
        self.assertFalse(pf.is_stuck([(now - 2.0, 10, 10), (now, 80, 10)]))


class ApiIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="goc_api_"))
        from app.api.server import ApiServer
        from app.services.application import ApplicationService
        cls.service = ApplicationService(root=cls.tmp, simulate=True, log_level=40, console_log=False)
        cls.service.start()
        cls.server = ApiServer(cls.service, host="127.0.0.1", port=0, token="test-token")
        cls.server.start_background()
        cls.base = cls.server.url
        time.sleep(0.3)

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.server.shutdown()
        finally:
            cls.service.shutdown()
            shutil.rmtree(cls.tmp, ignore_errors=True)

    def _req(self, method: str, path: str, body: dict | None = None, token: str = "test-token"):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if token is not None:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_health_and_auth(self) -> None:
        st, obj = self._req("GET", "/api/health", token=None)
        self.assertEqual(st, 200)
        self.assertTrue(obj["ok"])
        st, obj = self._req("GET", "/api/state", token=None)
        self.assertEqual(st, 401)
        st, obj = self._req("GET", "/api/state", token="wrong")
        self.assertEqual(st, 401)

    def test_state_and_config_flow(self) -> None:
        st, obj = self._req("GET", "/api/state")
        self.assertEqual(st, 200)
        self.assertIn("config", obj)
        self.assertIn("state", obj)
        self.assertTrue(obj["app"]["simulate"])
        st, obj = self._req("POST", "/api/config/bot", {"bot": {"attack_range": 222, "auto_attack": True}})
        self.assertEqual(st, 200)
        st, obj = self._req("GET", "/api/state")
        self.assertEqual(obj["config"]["bot"]["bot"]["attack_range"], 222)

    def test_bot_start_stop_and_sim_state(self) -> None:
        st, obj = self._req("POST", "/api/bot/start", {})
        self.assertEqual(st, 200)
        self.assertTrue(obj["bot_running"])
        time.sleep(1.2)
        st, obj = self._req("GET", "/api/state")
        self.assertEqual(obj["state"]["player"]["name"], "GoCLite")
        self.assertTrue(obj["state"]["monsters"])
        self.assertGreaterEqual(obj["executed_count"], 0)
        st, obj = self._req("POST", "/api/bot/stop", {})
        self.assertFalse(obj["bot_running"])

    def test_chat_queue_and_events(self) -> None:
        st, obj = self._req("POST", "/api/chat/add", {"message": "hello world", "delay": 5})
        self.assertEqual(st, 200)
        st, obj = self._req("GET", "/api/chat/queue")
        self.assertEqual(len(obj["queue"]), 1)
        self.assertEqual(obj["queue"][0]["message"], "hello world")
        st, obj = self._req("POST", "/api/chat/clear", {})
        st, obj = self._req("GET", "/api/chat/queue")
        self.assertEqual(obj["queue"], [])

    def test_patrol_endpoints(self) -> None:
        st, obj = self._req("POST", "/api/patrol/t32_s2/waypoints", {
            "list": "default", "waypoints": [{"x": 100, "y": 200, "dwell": 100}]
        })
        self.assertEqual(st, 200)
        self.assertEqual(len(obj["lists"]["default"]["waypoints"]), 1)
        st, obj = self._req("POST", "/api/patrol/t32_s2/add-current", {"list": "default"})
        self.assertEqual(st, 200)
        self.assertEqual(len(obj["lists"]["default"]["waypoints"]), 2)
        st, obj = self._req("GET", "/api/patrol/t32_s2")
        self.assertEqual(st, 200)
        self.assertIn("default", obj["lists"])

    def test_event_endpoints(self) -> None:
        st, obj = self._req("POST", "/api/party/chat", {"sender": "Alice", "message": "pt"})
        self.assertEqual(st, 200)
        st, obj = self._req("POST", "/api/event/captcha", {})
        self.assertEqual(st, 200)
        time.sleep(0.3)
        st, obj = self._req("POST", "/api/features/auto_login/trigger", {})
        self.assertEqual(st, 200)
        st, obj = self._req("POST", "/api/features/auto_login/cancel", {})
        self.assertEqual(st, 200)

    def test_quests_and_items_catalog(self) -> None:
        st, obj = self._req("GET", "/api/quests")
        self.assertEqual(st, 200)
        # temp root has no data/images -> empty catalog, still valid JSON
        self.assertIn("categories", obj)
        st, obj = self._req("GET", "/api/items")
        self.assertEqual(st, 200)
        self.assertIn("items", obj)

    def test_unknown_endpoint(self) -> None:
        st, obj = self._req("POST", "/api/nope", {})
        self.assertEqual(st, 400)


if __name__ == "__main__":
    unittest.main()
