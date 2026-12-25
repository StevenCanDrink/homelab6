"""Live HUD reader: reads character name from the game folder and HP/MP/level/
fury from the 1024x768 Ghost Online HUD via :mod:`app.game.hud_ocr`."""
from __future__ import annotations

import ctypes
import logging
import os
import time
from pathlib import Path

from ..core.threads import StoppableThread
from ..winapi import user32 as u
from .hud_ocr import ocr_hud

log = logging.getLogger("goc.hud")

DEFAULT_GAME_DIRS = [
    Path(r"C:\VTCZone\Games\Ghost_Online_PC_VTC"),
    Path(r"C:\Mgame\Common"),
]


def _game_dir_from_window(title: str) -> Path | None:
    """Return the install directory of the process owning the game window."""
    if not u.IS_WINDOWS or not title:
        return None
    hwnd = u.find_window(title)
    if not hwnd:
        return None
    try:
        from ctypes import wintypes
        pid = wintypes.DWORD(0)
        u.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return None
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                   wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)) and buf.value:
                return Path(buf.value).resolve().parent
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return None
    return None


def discover_character_name(game_dirs: list[Path] | None = None) -> str:
    """Discover the active character name from the game folder.

    The client stores an empty marker file ``data/<slot>_<Name>.oqd`` per
    character (e.g. ``0_NhatNgau.oqd``); ``UserData/<Name> - *.gso`` is used as
    fallback.
    """
    dirs: list[Path] = []
    env = os.environ.get("GOC_GAME_DIR")
    if env:
        for part in env.split(os.pathsep):
            if part:
                dirs.append(Path(part))
    if game_dirs:
        dirs.extend(Path(d) for d in game_dirs)
    dirs.extend(DEFAULT_GAME_DIRS)
    seen: set[str] = set()
    for d in dirs:
        try:
            key = str(d.resolve()).lower()
        except OSError:
            key = str(d).lower()
        if key in seen:
            continue
        seen.add(key)
        data_dir = d / "data"
        if data_dir.is_dir():
            try:
                oqds = list(data_dir.glob("*.oqd"))
            except OSError:
                oqds = []
            if oqds:
                def sort_key(p: Path):
                    stem = p.stem
                    slot = stem.split("_", 1)[0]
                    try:
                        mtime = p.stat().st_mtime
                    except OSError:
                        mtime = 0.0
                    return (0 if slot == "0" else 1, -mtime, stem.lower())
                oqds.sort(key=sort_key)
                stem = oqds[0].stem
                name = stem.split("_", 1)[1] if "_" in stem else stem
                if name:
                    return name
        user_dir = d / "UserData"
        if user_dir.is_dir():
            try:
                gsos = [p for p in user_dir.glob("*.gso") if " - " in p.name]
            except OSError:
                gsos = []
            if gsos:
                gsos.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0.0, reverse=True)
                name = gsos[0].name.split(" - ", 1)[0].strip()
                if name:
                    return name
    return ""


class LiveHudReader(StoppableThread):
    """Periodically OCR the game HUD and update GameStateStore (live mode)."""

    def __init__(self, service, interval: float = 0.9) -> None:
        super().__init__("live-hud")
        self.svc = service
        self.ctx = service.ctx
        self.interval = float(interval)
        self._last_name_check = 0.0
        self._last_sig = None
        self._name = ""

    def _game_dirs(self, title: str) -> list[Path]:
        dirs: list[Path] = []
        d = _game_dir_from_window(title)
        if d is not None:
            dirs.append(d)
        return dirs

    def step(self, force_name: bool = False) -> None:
        state = self.ctx.state
        title = str(self.ctx.config.item.autologin.get("al_game_window", "GhostOnlineVTC") or "GhostOnlineVTC")
        now = time.time()
        if not self._name or force_name or now - self._last_name_check > 30.0:
            self._last_name_check = now
            name = discover_character_name(self._game_dirs(title))
            if name and name != state.get().player.name:
                self._name = name
                state.update_player(name=name)
                log.info("[HUD] Character: %s", name)
        hwnd = u.find_window(title)
        if not hwnd:
            return
        img = self.svc.capture.capture_client(hwnd)
        if img is None:
            return
        data = ocr_hud(img)
        if not data:
            return
        player = state.get().player
        upd: dict = {}
        if data.get("hp") is not None and data.get("hp_max"):
            upd["hp"] = int(data["hp"])
            upd["max_hp"] = int(data["hp_max"])
        if data.get("mp") is not None and data.get("mp_max"):
            upd["mp"] = int(data["mp"])
            upd["max_mp"] = int(data["mp_max"])
        if data.get("level") is not None:
            upd["level"] = int(data["level"])
        if data.get("fury_pct") is not None:
            upd["fury"] = int(data["fury_pct"])
            upd["max_fury"] = 100
        changed = {k: v for k, v in upd.items() if getattr(player, k, None) != v}
        if changed:
            state.update_player(**changed)
        if upd:
            state.set_connection(connected=True, logged_in=True)
            signed = state.get().player
            sig = (signed.name, signed.level, signed.max_hp, signed.max_mp)
            if sig != self._last_sig:
                self._last_sig = sig
                log.info("[HUD] %s Lv.%s | HP %s/%s | MP %s/%s | Fury %s%%",
                         signed.name or "?", signed.level, signed.hp, signed.max_hp,
                         signed.mp, signed.max_mp, signed.fury)

    def loop(self) -> None:
        log.info("[HUD] Live HUD reader started")
        while not self.stop_requested():
            try:
                self.step()
            except Exception as exc:  # noqa: BLE001
                log.debug("[HUD] reader error: %s", exc)
            self.sleep(self.interval)
        log.info("[HUD] Live HUD reader stopped")
