"""Built-in simulation data source used with ``--simulate``.

It feeds GameStateStore with a moving player, monsters and a party member so
the UI and feature threads can be exercised without the real game running.
Input actions are sent to a dry-run InputManager in this mode.
"""
from __future__ import annotations

import math
import random
import time

from ..core.threads import StoppableThread
from .state import MonsterInfo, PartyMember


class SimulationSource(StoppableThread):
    def __init__(self, ctx) -> None:
        super().__init__("simulator")
        self.ctx = ctx
        self._t0 = time.time()
        self._next_spawn = 0.0
        self._monsters: dict[int, MonsterInfo] = {}
        self._next_id = 100

    def loop(self) -> None:
        st = self.ctx.state
        st.set_connection(connected=True, logged_in=True, session_count=1, max_sessions=1)
        st.set_map("t32_s2", "t32_s2")
        st.update_player(session_id=4242, name="GoCLite", level=45, exp=125000,
                         hp=820, max_hp=1000, mp=310, max_mp=500, fury=6, max_fury=10,
                         x=480.0, y=935.0, direction=1, state_name="Idle")
        st.set_party([
            PartyMember(session_id=4242, name="GoCLite", level=45, hp=820, max_hp=1000,
                        mp=310, max_mp=500, is_leader=True, slot=0),
        ])
        for i in range(4):
            m = MonsterInfo(id=self._next_id + i, name=f"Quái {i + 1}",
                            hp=400 + i * 50, max_hp=400 + i * 50,
                            x=560 + i * 120, y=930 + (i % 2) * 40,
                            is_boss=(i == 3), is_fly=(i == 2), monster_type=1 + i % 3)
            self._monsters[m.id] = m
        st.set_monsters(list(self._monsters.values()))

        tick = 0
        while not self.stop_requested():
            tick += 1
            now = time.time()
            # animate monsters slightly
            for m in list(self._monsters.values()):
                m.x += math.sin(now * 0.8 + m.id) * 6.0
            st.set_monsters(list(self._monsters.values()))
            # simulated player auto locomotion
            p = st.get().player
            x = p.x + math.sin(now * 0.5) * 15.0
            st.update_player(x=max(100.0, min(2200.0, x)),
                             state_name="Attacking" if tick % 10 < 4 else "Idle",
                             hp=max(50, min(1000, p.hp + (3 if tick % 7 == 0 else 0))),
                             fury=(tick // 5) % 11,
                             avatar_state=2 if tick % 40 < 10 else 0,
                             avatar_duration=max(0, 300 - (tick % 40) * 8))
            # occasionally respawn / kill a monster to exercise UI
            if tick % 180 == 0 and self._monsters:
                mid = random.choice(list(self._monsters))
                st.remove_monster(mid)
                self._monsters.pop(mid, None)
            if tick % 150 == 0 and len(self._monsters) < 6:
                self._next_id += 1
                m = MonsterInfo(id=self._next_id, name=f"Quái {self._next_id}",
                                hp=500, max_hp=500, x=random.uniform(500, 1900),
                                y=random.choice([880, 930, 980]), is_boss=False,
                                is_fly=random.random() < 0.2, monster_type=random.randint(1, 3))
                self._monsters[m.id] = m
                st.upsert_monster(m)
            self.sleep(0.5)
