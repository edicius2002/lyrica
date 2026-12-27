"""Rasterise a linked Windows font into an off-screen opacity mask."""
import ctypes as ct
from ctypes import wintypes as wt

from lyrica.chrome.layered import BITMAPINFO, BITMAPINFOHEADER, gdi32

if gdi32 is not None:
    gdi32.CreateFontW.argtypes = [ct.c_int] * 5 + [wt.DWORD] * 8 + [wt.LPCWSTR]
    gdi32.CreateFontW.restype = wt.HFONT
    gdi32.GetGlyphIndicesW.argtypes = [
        wt.HDC, wt.LPCWSTR, ct.c_int, ct.POINTER(wt.WORD), wt.DWORD]
    gdi32.GetGlyphIndicesW.restype = wt.DWORD
    gdi32.SetTextColor.argtypes = [wt.HDC, wt.DWORD]
    gdi32.SetBkColor.argtypes = [wt.HDC, wt.DWORD]
    gdi32.SetTextAlign.argtypes = [wt.HDC, wt.UINT]
    gdi32.TextOutW.argtypes = [wt.HDC, ct.c_int, ct.c_int, wt.LPCWSTR, ct.c_int]


def linked_mask(char: str, font, pixels: int, pad: int):
    """Use the same family, advance and baseline as Tk, even for .ttc faces.

    GetGlyphIndicesW works in UTF-16 code units. Leave supplementary characters
    to the original canvas item instead of animating half a surrogate pair.
    """
    if gdi32 is None or ord(char) > 0xFFFF:
        return None
    from PIL import Image

    family = font._tk.call("font", "actual", font.name, "-family", "--", char)
    width = font.measure(char) + 2 * pad
    height = font.metrics("linespace") + 2 * pad
    dc = gdi32.CreateCompatibleDC(None)
    if not dc:
        return None
    face = bitmap = None
    try:
        # DEFAULT_CHARSET, ANTIALIASED_QUALITY. A grayscale mask can be
        # tinted by any palette without carrying ClearType colour fringes.
        face = gdi32.CreateFontW(
            -pixels, 0, 0, 0, 700 if font.actual("weight") == "bold" else 400,
            font.actual("slant") == "italic", 0, 0, 1, 0, 0, 4, 0, family)
        if not face or not gdi32.SelectObject(dc, face):
            return None
        index = wt.WORD()
        # GGI_MARK_NONEXISTING_GLYPHS. Never replace readable text with .notdef.
        if (gdi32.GetGlyphIndicesW(dc, char, 1, ct.byref(index), 1) != 1
                or index.value in (0, 0xFFFF)):
            return None

        info = BITMAPINFO()
        info.bmiHeader = BITMAPINFOHEADER(ct.sizeof(BITMAPINFOHEADER), width, -height, 1, 32)
        bits = ct.c_void_p()
        bitmap = gdi32.CreateDIBSection(dc, ct.byref(info), 0, ct.byref(bits), None, 0)
        if not bitmap or not gdi32.SelectObject(dc, bitmap):
            return None
        ct.memset(bits, 0, width * height * 4)
        gdi32.SetTextAlign(dc, 24)  # TA_BASELINE
        gdi32.SetTextColor(dc, 0xFFFFFF)
        gdi32.SetBkColor(dc, 0)
        if not gdi32.TextOutW(dc, pad, pad + font.metrics("ascent"), char, 1):
            return None
        gdi32.GdiFlush()
        mask = Image.frombytes("L", (width, height), ct.string_at(bits, width * height * 4)[1::4])
        return mask if mask.getbbox() else None
    finally:
        # Destroy the private DC first to deselect both GDI objects.
        gdi32.DeleteDC(dc)
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if face:
            gdi32.DeleteObject(face)
