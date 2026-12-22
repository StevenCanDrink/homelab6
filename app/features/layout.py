"""Configurable screen ROIs / coordinates for vision based features.

The exact pixel positions depend on the game resolution/UI scale.  The original
client hard-codes them for a 100% scale game client; here every ROI can be
overridden without touching code in ``layout.json`` at the project root:

    {
      "inventory_window": [x, y, w, h],
      "inventory_grid": [x, y, w, h],
      "shop_items": [x, y, w, h],
      "quest_window": [x, y, w, h],
      "captcha_dialog": [x, y, w, h],
      "party_tab_area": [x, y, w, h]
    }

A value of ``null`` (the default) means "search the whole window capture".
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from ..paths import ROOT

ROI = tuple[int, int, int, int]
_layout: Optional[dict] = None


def _load() -> dict:
    global _layout
    if _layout is None:
        _layout = {}
        path = ROOT / "layout.json"
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    _layout = data
            except Exception:
                _layout = {}
    return _layout


def reload() -> None:
    global _layout
    _layout = None


def get_roi(name: str, default: Optional[ROI] = None) -> Optional[ROI]:
    val = _load().get(name)
    if isinstance(val, (list, tuple)) and len(val) == 4:
        try:
            return tuple(int(v) for v in val)  # type: ignore[return-value]
        except (TypeError, ValueError):
            return default
    if isinstance(val, dict):
        try:
            return (int(val["x"]), int(val["y"]), int(val["w"]), int(val["h"]))
        except (KeyError, TypeError, ValueError):
            return default
    return default


def get_point(name: str, default: Optional[tuple[int, int]] = None) -> Optional[tuple[int, int]]:
    val = _load().get(name)
    if isinstance(val, (list, tuple)) and len(val) == 2:
        try:
            return int(val[0]), int(val[1])
        except (TypeError, ValueError):
            return default
    return default
