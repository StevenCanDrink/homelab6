"""Filesystem helpers.  All paths are resolved relative to the repository root
(the directory that contains go_client.exe / data / configs)."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def find_root() -> Path:
    """Return the project root.

    Order of preference:
    * ``GOC_ROOT`` environment variable
    * the current working directory if it contains a ``data`` folder
    * two levels above this package (``<root>/app/paths.py``)
    """
    env = os.environ.get("GOC_ROOT")
    if env:
        p = Path(env).expanduser().resolve()
        if p.exists():
            return p
    cwd = Path.cwd()
    if (cwd / "data").is_dir() or (cwd / "configs").is_dir():
        return cwd
    return Path(__file__).resolve().parent.parent


ROOT = find_root()
DATA_DIR = ROOT / "data"
IMAGES_DIR = DATA_DIR / "images"
CONFIGS_DIR = ROOT / "configs"
PATROL_DIR = ROOT / "patrol"
CAPTCHA_DIR = ROOT / "captcha"
APP_DIR = Path(__file__).resolve().parent


def resolve_path(value: str | os.PathLike, base: Path | None = None) -> Path:
    """Resolve an absolute or root-relative path."""
    p = Path(value)
    if p.is_absolute():
        return p
    return (base or ROOT) / p


def template_path(rel: str, cc_path: str = "data/images/") -> Path:
    """Resolve a GoC template path.

    GoC stores UI templates in ``data/images/<category>/<version>/<file>.spr/0.png``
    (e.g. ``inven/1/dialog.png``) or ``data/images/<category>/<file>.png`` for
    item icons (e.g. ``spend/hp/8820131.png``).

    ``rel`` may be:
    * an existing image file relative to root
    * ``inven/dialog.png`` -> tries ``inven/1/dialog.png`` then ``inven/dialog.png``
    * ``inven/1/btn_CloseBox.spr`` -> returns ``.../btn_CloseBox.spr/0.png``
    * an absolute path
    """
    raw = Path(rel)
    base = resolve_path(cc_path.rstrip("/\\") or "data/images") if cc_path else IMAGES_DIR
    candidates: list[Path] = []
    if raw.is_absolute():
        candidates.append(raw)
    else:
        candidates.append(ROOT / raw)
        candidates.append(IMAGES_DIR / raw)
        candidates.append(base / raw)
        # add version folder "1" for category/name style paths
        parts = raw.parts
        if len(parts) >= 2 and parts[0] in ("inven", "quest", "login", "pet", "spend", "bitmap_font_en"):
            candidates.append(base / parts[0] / "1" / Path(*parts[1:]))
        # bitmap font folders live directly under data/images in the new build
        candidates.append(DATA_DIR / raw)
    for c in candidates:
        if c.is_dir() and c.name.endswith(".spr"):
            f0 = c / "0.png"
            if f0.is_file():
                return f0
        if c.suffix.lower() == ".spr":
            f0 = Path(str(c) + "/0.png")
            if f0.is_file():
                return f0
        if c.is_file():
            return c
        if c.is_dir():
            return c
    # last resort: return the most specific candidate even if missing
    return candidates[0]
