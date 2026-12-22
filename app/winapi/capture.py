"""Screen capture of the game window using GDI BitBlt (no extra deps).
Requires ``numpy`` for returning an image array; methods return ``None`` when
numpy is unavailable or capture fails.
"""
from __future__ import annotations

import ctypes
import logging
from pathlib import Path
from typing import Any

from . import user32 as u
from .user32 import BITMAPINFO, BITMAPINFOHEADER, DIB_RGB_COLORS, SRCCOPY, RECT

log = logging.getLogger("goc.capture")


class ScreenCapture:
    def __init__(self, logger: logging.Logger | None = None) -> None:
        self.log = logger or log

    # ------------------------------------------------------------------
    def _capture_rect(self, hwnd: int, use_window_dc: bool = False, window_rect: bool = False):
        if not u.IS_WINDOWS or not hwnd:
            return None
        try:
            import numpy as np
        except Exception:
            self.log.warning("numpy is not installed; screen capture is unavailable")
            return None

        if window_rect:
            l, t, r, b = u.get_window_rect(hwnd)
            w, h = r - l, b - t
            x0, y0 = 0, 0
        else:
            cl, ct, cr, cb = u.get_client_rect(hwnd)
            w, h = cr - cl, cb - ct
            x0, y0 = cl, ct
        if w <= 0 or h <= 0:
            return None

        src_dc = u.user32.GetWindowDC(hwnd) if use_window_dc else u.user32.GetDC(hwnd)
        if not src_dc:
            return None
        mem_dc = u.gdi32.CreateCompatibleDC(src_dc)
        bmp = u.gdi32.CreateCompatibleBitmap(src_dc, w, h)
        old = u.gdi32.SelectObject(mem_dc, bmp)
        try:
            ok = u.gdi32.BitBlt(mem_dc, 0, 0, w, h, src_dc, x0, y0, SRCCOPY)
            if not ok:
                return None
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h  # top-down
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0  # BI_RGB
            buf = ctypes.create_string_buffer(w * h * 4)
            lines = u.gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
            if lines == 0:
                return None
            arr = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 4)).copy()
            return arr[:, :, :3]  # BGR
        finally:
            u.gdi32.SelectObject(mem_dc, old)
            u.gdi32.DeleteObject(bmp)
            u.gdi32.DeleteDC(mem_dc)
            if use_window_dc:
                u.user32.ReleaseDC(hwnd, src_dc)
            else:
                u.user32.ReleaseDC(hwnd, src_dc)

    def capture_client(self, hwnd: int):
        """Capture the client area of *hwnd* as a BGR ndarray (H, W, 3)."""
        try:
            return self._capture_rect(hwnd, use_window_dc=False, window_rect=False)
        except Exception as exc:  # pragma: no cover - GDI errors
            self.log.debug("capture_client failed: %s", exc)
            return None

    def capture_window_rect(self, hwnd: int):
        try:
            return self._capture_rect(hwnd, use_window_dc=True, window_rect=True)
        except Exception as exc:  # pragma: no cover
            self.log.debug("capture_window_rect failed: %s", exc)
            return None

    def _capture_print_window(self, hwnd: int):
        """PrintWindow-based fallback (may ask the window to repaint)."""
        if not u.IS_WINDOWS or not hwnd:
            return None
        try:
            import numpy as np
        except Exception:
            return None
        cl, ct, cr, cb = u.get_client_rect(hwnd)
        w, h = cr - cl, cb - ct
        if w <= 0 or h <= 0:
            return None
        try:
            hdc = u.user32.GetDC(hwnd)
            mem = u.gdi32.CreateCompatibleDC(hdc)
            bmp = u.gdi32.CreateCompatibleBitmap(hdc, w, h)
            old = u.gdi32.SelectObject(mem, bmp)
            ok = u.user32.PrintWindow(hwnd, mem, u.PW_CLIENTONLY)
            img = None
            if ok:
                bmi = BITMAPINFO()
                bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
                bmi.bmiHeader.biWidth = w
                bmi.bmiHeader.biHeight = -h
                bmi.bmiHeader.biPlanes = 1
                bmi.bmiHeader.biBitCount = 32
                buf = ctypes.create_string_buffer(w * h * 4)
                if u.gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS):
                    arr = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 4)).copy()
                    img = arr[:, :, :3]
            u.gdi32.SelectObject(mem, old)
            u.gdi32.DeleteObject(bmp)
            u.gdi32.DeleteDC(mem)
            u.user32.ReleaseDC(hwnd, hdc)
            if img is not None and img.any():
                return img
        except Exception:
            pass
        return None

    def capture_window(self, hwnd: int):
        """Capture the client area of *hwnd* as BGR ndarray.

        GDI BitBlt is tried first because it only reads the window surface and
        never asks the game to repaint.  ``PrintWindow`` is kept as a fallback
        for hardware-overlay/occluded windows, but it must not be polled
        periodically: it makes the live Ghost Online window flicker.
        """
        if not u.IS_WINDOWS or not hwnd:
            return None
        img = self.capture_client(hwnd)
        if img is not None and img.any():
            return img
        return self._capture_print_window(hwnd)

    @staticmethod
    def save_image(path: str | Path, image) -> bool:
        if image is None:
            return False
        try:
            import cv2
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            return bool(cv2.imwrite(str(path), image))
        except Exception:
            return False
