"""OpenCV based template matching, colour verification and lightweight OCR.

Ported from the GoC feature helpers (FeatureUtils / ActionFindSpecificItem /
CaptchaFeature / PartyFeature OCR).  OpenCV/numpy/Pillow are imported lazily so
that the backend still starts (with vision features disabled) when they are
not installed.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

from ..paths import CAPTCHA_DIR, DATA_DIR, IMAGES_DIR, ROOT, template_path

log = logging.getLogger("goc.vision")


class VisionUnavailable(RuntimeError):
    """Raised when OpenCV/numpy (or Pillow for font OCR) is missing."""


def require_vision() -> tuple[Any, Any]:
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
        return cv2, np
    except Exception as exc:  # noqa: BLE001
        raise VisionUnavailable(
            "opencv-python and numpy are required for vision features "
            "(pip install -r app/requirements.txt)"
        ) from exc


@dataclass
class Match:
    score: float
    x: int
    y: int
    w: int
    h: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.x + self.w // 2, self.y + self.h // 2)

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.w, self.h)

    def as_dict(self) -> dict:
        return {"score": round(float(self.score), 4), "x": self.x, "y": self.y,
                "w": self.w, "h": self.h}


def _preprocess(cv2, img, mode: str = "gray"):
    if img is None:
        return None
    if mode == "bgr":
        return img
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
    if mode == "clahe":
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        return clahe.apply(gray)
    if mode == "canny":
        return cv2.Canny(gray, 50, 150)
    if mode == "binary":
        _, th = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        return th
    if mode == "binary_inv":
        _, th = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        return th
    return gray


class TemplateMatcher:
    def __init__(self, root: Path | None = None, cc_path: str = "data/images/",
                 logger: logging.Logger | None = None) -> None:
        self.root = Path(root or ROOT)
        self.cc_path = cc_path
        self.log = logger or log
        self._cache: dict[str, Any] = {}

    # -- template loading -------------------------------------------------
    def resolve(self, rel: str) -> Path:
        if Path(rel).is_file():
            return Path(rel)
        return template_path(rel, self.cc_path)

    def load(self, rel: str):
        cv2, _ = require_vision()
        key = str(rel)
        if key in self._cache:
            return self._cache[key]
        path = self.resolve(rel)
        if not path.is_file():
            raise FileNotFoundError(f"Template not found: {rel} ({path})")
        # cv2.imread cannot handle unicode paths on Windows reliably
        try:
            data = path.read_bytes()
            import numpy as np
            img = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        except Exception:
            img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError(f"Failed to read template: {path}")
        self._cache[key] = img
        return img

    def clear_cache(self) -> None:
        self._cache.clear()

    # -- matching ---------------------------------------------------------
    def match(self, screen, template: Any, threshold: float = 0.7,
              roi: tuple[int, int, int, int] | None = None,
              mode: str = "gray", clahe: bool = False, canny: bool = False) -> Optional[Match]:
        """Match a template in ``screen`` (BGR ndarray).  ``roi`` = (x, y, w, h)."""
        cv2, np = require_vision()
        if screen is None:
            return None
        tmpl = self.load(template) if isinstance(template, (str, Path)) else template
        if tmpl is None:
            return None
        sh, sw = screen.shape[:2]
        ox = oy = 0
        region = screen
        if roi is not None:
            rx, ry, rw, rh = [int(v) for v in roi]
            rx, ry = max(0, rx), max(0, ry)
            rw, rh = min(rw, sw - rx), min(rh, sh - ry)
            if rw <= 0 or rh <= 0:
                return None
            region = screen[ry:ry + rh, rx:rx + rw]
            ox, oy = rx, ry
        th, tw = tmpl.shape[:2]
        if th > region.shape[0] or tw > region.shape[1]:
            return None
        m = "clahe" if clahe and mode == "gray" else ("canny" if canny and mode == "gray" else mode)
        try:
            s_img = _preprocess(cv2, region, m)
            t_img = _preprocess(cv2, tmpl, m)
            res = cv2.matchTemplate(s_img, t_img, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
        except Exception as exc:  # noqa: BLE001
            self.log.debug("matchTemplate error: %s", exc)
            return None
        if max_val >= threshold:
            return Match(float(max_val), int(max_loc[0] + ox), int(max_loc[1] + oy), tw, th)
        return None

    def match_many(self, screen, template: Any, threshold: float = 0.7,
                   roi: tuple[int, int, int, int] | None = None,
                   mode: str = "gray", max_results: int = 50) -> list[Match]:
        cv2, np = require_vision()
        if screen is None:
            return []
        tmpl = self.load(template) if isinstance(template, (str, Path)) else template
        if tmpl is None:
            return []
        th, tw = tmpl.shape[:2]
        sh, sw = screen.shape[:2]
        ox = oy = 0
        region = screen
        if roi is not None:
            rx, ry, rw, rh = [int(v) for v in roi]
            rx, ry = max(0, rx), max(0, ry)
            rw, rh = min(rw, sw - rx), min(rh, sh - ry)
            if rw <= 0 or rh <= 0:
                return []
            region = screen[ry:ry + rh, rx:rx + rw]
            ox, oy = rx, ry
        if th > region.shape[0] or tw > region.shape[1]:
            return []
        try:
            res = cv2.matchTemplate(_preprocess(cv2, region, mode), _preprocess(cv2, tmpl, mode),
                                    cv2.TM_CCOEFF_NORMED)
        except Exception:
            return []
        ys, xs = np.where(res >= threshold)
        cands = sorted(
            [(float(res[y, x]), int(x + ox), int(y + oy)) for y, x in zip(ys, xs)],
            reverse=True,
        )
        out: list[Match] = []
        for score, x, y in cands:
            if any(abs(x - m.x) < tw * 0.6 and abs(y - m.y) < th * 0.6 for m in out):
                continue
            out.append(Match(score, x, y, tw, th))
            if len(out) >= max_results:
                break
        return out

    # -- colour verification ---------------------------------------------
    @staticmethod
    def mean_color(screen, rect: tuple[int, int, int, int]):
        cv2, np = require_vision()
        x, y, w, h = [int(v) for v in rect]
        if w <= 0 or h <= 0:
            return None
        crop = screen[max(0, y):y + h, max(0, x):x + w]
        if crop.size == 0:
            return None
        return np.mean(crop.reshape(-1, 3), axis=0)  # BGR mean

    @classmethod
    def color_matches(cls, screen, rect, expected_bgr: Iterable[float], tolerance: float = 30.0) -> bool:
        mean = cls.mean_color(screen, rect)
        if mean is None:
            return False
        exp = list(expected_bgr)[:3]
        if len(exp) != 3:
            return False
        dist = sum((float(mean[i]) - float(exp[i])) ** 2 for i in range(3)) ** 0.5
        return dist <= tolerance

    # -- bitmap-font OCR (captcha / dialogs) ------------------------------
    def ocr_bitmap(self, screen, roi: tuple[int, int, int, int],
                   glyph_dir: str, threshold: float = 0.6) -> tuple[str, float]:
        """Recognise characters in ``roi`` using glyph PNG templates named
        ``<char>.png`` inside ``glyph_dir`` (e.g. data/images/captcha/number)."""
        cv2, np = require_vision()
        if screen is None:
            return "", 0.0
        x, y, w, h = [int(v) for v in roi]
        crop = screen[max(0, y):max(0, y + h), max(0, x):max(0, x + w)]
        if crop.size == 0:
            return "", 0.0
        glyphs: list[tuple[str, Any]] = []
        d = self.resolve(glyph_dir)
        if not d.is_dir():
            return "", 0.0
        for p in sorted(d.glob("*.png")):
            try:
                g = self.load(str(p))
                glyphs.append((p.stem, _preprocess(cv2, g, "binary")))
            except Exception:
                continue
        if not glyphs:
            return "", 0.0
        binary = _preprocess(cv2, crop, "binary_inv")
        contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        boxes = []
        for c in contours:
            bx, by, bw, bh = cv2.boundingRect(c)
            if bw >= 3 and bh >= 5 and 0.0 <= (bh / max(1, h)) <= 1.0:
                boxes.append((bx, by, bw, bh))
        boxes.sort(key=lambda b: b[0])
        text = []
        scores = []
        for bx, by, bw, bh in boxes:
            ch = binary[by:by + bh, bx:bx + bw]
            best_ch, best_score = "", 0.0
            for name, g in glyphs:
                try:
                    gg = cv2.resize(g, (bw, bh))
                    res = cv2.matchTemplate(ch, gg, cv2.TM_CCOEFF_NORMED)
                    sc = float(res.max())
                except Exception:
                    continue
                if sc > best_score:
                    best_score, best_ch = sc, name
            if best_ch and best_score >= threshold:
                text.append(best_ch)
                scores.append(best_score)
        if not text:
            return "", 0.0
        return "".join(text), sum(scores) / len(scores)

    # -- debug images -----------------------------------------------------
    def save_debug(self, name: str, image, directory: Path | None = None) -> Optional[Path]:
        if image is None:
            return None
        directory = directory or (self.root / "debug")
        directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        path = directory / f"{name}_{stamp}.png"
        if self.save_image(path, image):
            return path
        return None

    @staticmethod
    def save_image(path: Path, image) -> bool:
        cv2, _ = require_vision()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            ok, buf = cv2.imencode(".png", image)
            if ok:
                path.write_bytes(buf.tobytes())
                return True
        except Exception:
            pass
        return False


class FontAtlasOCR:
    """Simple OCR for a TTF font using Pillow to render glyph templates.

    Used by the party scanner for character names rendered with
    ``data/font/WOD.ttf``.
    """

    def __init__(self, font_path: Path, size: int = 14,
                 charset: str = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_") -> None:
        try:
            from PIL import Image, ImageDraw, ImageFont  # type: ignore
            import numpy as np  # type: ignore
        except Exception as exc:  # noqa: BLE001
            raise VisionUnavailable("Pillow is required for font based OCR (pip install Pillow)") from exc
        self.cv2, self.np = require_vision()
        self.charset = charset
        self.font_path = Path(font_path)
        self.size = size
        self.glyphs: list[tuple[str, Any]] = []
        if not self.font_path.is_file():
            raise FileNotFoundError(f"Font not found: {self.font_path}")
        font = ImageFont.truetype(str(self.font_path), size)
        for ch in charset:
            img = Image.new("L", (size * 2, size * 2), 0)
            draw = ImageDraw.Draw(img)
            draw.text((2, 2), ch, fill=255, font=font)
            arr = np.array(img)
            cols = self.np.where(arr.max(axis=0) > 30)[0]
            rows = self.np.where(arr.max(axis=1) > 30)[0]
            if len(cols) == 0 or len(rows) == 0:
                continue
            crop = arr[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
            self.glyphs.append((ch, crop))

    def ocr_line(self, gray_image, threshold: float = 0.55) -> tuple[str, float]:
        cv2, np = self.cv2, self.np
        if gray_image is None or getattr(gray_image, "size", 0) == 0:
            return "", 0.0
        if len(gray_image.shape) == 3:
            gray_image = cv2.cvtColor(gray_image, cv2.COLOR_BGR2GRAY)
        _, binary = cv2.threshold(gray_image, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        boxes = [cv2.boundingRect(c) for c in contours]
        boxes = [b for b in boxes if b[2] >= 2 and b[3] >= 4]
        boxes.sort(key=lambda b: b[0])
        out, scores = [], []
        for bx, by, bw, bh in boxes:
            glyph = binary[by:by + bh, bx:bx + bw]
            best_ch, best_score = "?", 0.0
            for ch, tmpl in self.glyphs:
                try:
                    t = cv2.resize(tmpl, (bw, bh))
                    sc = float(cv2.matchTemplate(glyph, t, cv2.TM_CCOEFF_NORMED).max())
                except Exception:
                    continue
                if sc > best_score:
                    best_score, best_ch = sc, ch
            if best_score >= threshold:
                out.append(best_ch)
                scores.append(best_score)
        if not out:
            return "", 0.0
        return "".join(out), sum(scores) / len(scores)


def list_item_templates(category: str | None = None) -> list[str]:
    """List item template images under data/images used by the Item Selector UI.

    Returns paths relative to ``data/images`` (e.g. ``spend/hp/8820131.png``).
    """
    base = IMAGES_DIR
    if not base.is_dir():
        base = DATA_DIR / "images"
    out: list[str] = []
    if not base.is_dir():
        return out
    for p in base.rglob("*.png"):
        rel = p.relative_to(base).as_posix()
        top = rel.split("/", 1)[0]
        if top in ("bitmap_font", "bitmap_font_en", "captcha", "inven", "login", "quest"):
            continue
        if category and top != category:
            continue
        out.append(rel)
    return sorted(out)
