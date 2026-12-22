"""OCR for the fixed 1024x768 Ghost Online HUD (HP/MP text, level, fury bar).

The HUD numbers use a crisp 5x8 pixel font.  Digit templates below were
extracted from live screenshots (see ``TEMPLATES``); matching is done by Dice
similarity on binarized 5x8 cells at the fixed right-aligned HUD layout:

    HP line: y = 8..15     MP line: y = 22..29     Level: y = 28..35 (x 48..73)
    number text right edge = 235px, digit pitch 6px, slash slot 4px

Fury is a thin red fill bar under the MP bar (track x 82..241, row 37); its
percentage is measured from the red fill width.
"""
from __future__ import annotations

from typing import Any, Optional

# 5x8 binary glyphs ('#' = bright text pixel, '.' = background/outline)
TEMPLATES: dict[str, list[str]] = {
    "0": [".###./##.##/#..##/#..##/#..##/#..##/##.##/.###."],
    "1": ["..##./.###./####./..##./..##./..##./..##./..##.",
          "..##./.###./####./..##./..##./#.##./..##./..##.",
          "..##./.###./####./..##./#.##./#.##./#.##./..##."],
    "2": ["####./#..##/....#/...##/..##./.##../##.../#####",
          "####./#..##/....#/#..##/..##./.##../##.../#####"],
    "3": ["####./#..##/...##/..##./...##/....#/#..##/####.",
          "####./#..##/...##/..##./...##/.#..#/#..##/####.",
          "####./#..##/...##/#.##./##.##/.#..#/#..##/####."],
    "4": ["...#./..##./.###./.#.#./#..#./#####/...#./...#.",
          "#..#./..##./.###./.#.#./#..#./#####/...#./...#."],
    "5": ["#####/##.../#..../####./....#/....#/#...#/####.",
          "#####/##.../#...#/####./....#/.#..#/#...#/####."],
    "6": [".###./#..##/#..../####./#..##/#...#/#..##/.###."],
    "7": ["#####/...##/..##./..#../.##../.##../.#.../.#...",
          "#####/...##/..##./..#../.##../.##.#/.#.../.#...",
          "#####/...##/#.##./..#../.##.#/.##.#/.#..#/.#..."],
    "8": [".###./#..##/#..##/.###./#..##/#...#/#..##/####."],
    "9": ["####./#..##/#...#/#..##/#####/...##/#..##/####."],
}

HUD_SIZE = (768, 1024)
THRESHOLD = 125
MIN_SCORE = 0.85
FURY_TRACK = (82, 241, 37)  # x0 inclusive, x1 exclusive, row y


def _to_mask(pattern: str):
    import numpy as np
    return np.array([[1 if ch == "#" else 0 for ch in row] for row in pattern.split("/")],
                    dtype=np.uint8)


def _best_digit(cell, norm_templates):
    total = int(cell.sum())
    if total < 4:
        return None, 0.0
    best_d, best_s = None, -1.0
    for digit, tmpls in norm_templates:
        for tmpl, tmpl_sum in tmpls:
            inter = int((cell & tmpl).sum())
            score = 2.0 * inter / (total + tmpl_sum)
            if score > best_s:
                best_d, best_s = digit, score
    return best_d, best_s


def _cell(mask, x: int, y: int, w: int = 5, h: int = 8):
    if y < 0 or x < 0 or y + h > mask.shape[0] or x + w > mask.shape[1]:
        return None
    return mask[y:y + h, x:x + w]


def _ocr_line(mask, y: int, templates) -> Optional[tuple[int, int]]:
    # max value: digits right-aligned, last cell starts at x=230, pitch 6
    x = 230
    max_digits: list[str] = []
    while len(max_digits) < 6 and x >= 150:
        cell = _cell(mask, x, y)
        if cell is None:
            break
        d, sc = _best_digit(cell, templates)
        if d is None or sc < MIN_SCORE:
            break
        max_digits.append(d)
        x -= 6
    if not max_digits:
        return None
    max_digits.reverse()
    n_max = len(max_digits)
    max_start = 230 - 6 * (n_max - 1)
    slash_start = max_start - 4
    cur_last = slash_start - 5
    cur_digits: list[str] = []
    x = cur_last
    while len(cur_digits) < 6 and x >= 140:
        cell = _cell(mask, x, y)
        if cell is None:
            break
        d, sc = _best_digit(cell, templates)
        if d is None or sc < MIN_SCORE:
            break
        cur_digits.append(d)
        x -= 6
    cur_digits.reverse()
    if not cur_digits:
        return None
    try:
        cur = int("".join(cur_digits))
        mx = int("".join(max_digits))
    except ValueError:
        return None
    if mx <= 0 or cur < 0 or cur > mx or mx > 9_999_999:
        return None
    return cur, mx


def _ocr_level(mask, templates) -> Optional[int]:
    y = 28
    hits: list[tuple[float, int, str]] = []
    for x in range(48, 74):
        cell = _cell(mask, x, y)
        if cell is None:
            continue
        d, sc = _best_digit(cell, templates)
        if d is not None and sc >= MIN_SCORE:
            hits.append((sc, x, d))
    hits.sort(reverse=True)
    chosen: list[tuple[float, int, str]] = []
    for sc, x, d in hits:
        if all(abs(x - cx) > 4 for _, cx, _ in chosen):
            chosen.append((sc, x, d))
    chosen.sort(key=lambda t: t[1])
    if not chosen or len(chosen) > 4:
        return None
    try:
        level = int("".join(d for _, _, d in chosen))
    except ValueError:
        return None
    if 1 <= level <= 9999:
        return level
    return None


def _fury_pct(image_bgr) -> Optional[int]:
    x0, x1, y = FURY_TRACK
    try:
        row = image_bgr[y, x0:x1]
    except Exception:
        return None
    if row.size == 0:
        return None
    b = row[:, 0].astype("int16")
    g = row[:, 1].astype("int16")
    r = row[:, 2].astype("int16")
    filled = (r > 140) & (g < 110) & (b < 130)
    idx = None
    for i in range(filled.size - 1, -1, -1):
        if filled[i]:
            idx = i
            break
    if idx is None:
        return 0
    pct = 100.0 * (idx + 1) / float(x1 - x0)
    return int(max(0, min(100, round(pct))))


def ocr_hud(image) -> Optional[dict[str, Any]]:
    """Read HUD values from a 1024x768 BGR client screenshot.

    Returns ``{"hp", "hp_max", "mp", "mp_max", "level", "fury_pct"}`` with
    ``None`` for fields that could not be decoded, or ``None`` when the image
    is unusable (wrong size / missing OpenCV).
    """
    if image is None:
        return None
    try:
        import cv2  # noqa: F401
        import numpy as np
    except Exception:
        return None
    shape = getattr(image, "shape", None)
    if shape is None or len(shape) < 2:
        return None
    if shape[0] != HUD_SIZE[0] or shape[1] != HUD_SIZE[1]:
        return None
    try:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(shape) == 3 else image
    except Exception:
        return None
    mask = (gray > THRESHOLD).astype(np.uint8)
    templates = [(d, [(_to_mask(p), int(_to_mask(p).sum())) for p in ps])
                 for d, ps in TEMPLATES.items()]
    hp = _ocr_line(mask, 8, templates)
    mp = _ocr_line(mask, 22, templates)
    level = _ocr_level(mask, templates)
    fury = _fury_pct(image) if len(shape) == 3 else None
    out: dict[str, Any] = {
        "hp": hp[0] if hp else None,
        "hp_max": hp[1] if hp else None,
        "mp": mp[0] if mp else None,
        "mp_max": mp[1] if mp else None,
        "level": level,
        "fury_pct": fury,
    }
    if hp is None and mp is None and level is None:
        return None
    return out
