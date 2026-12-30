"""
Font loading for shaping (HarfBuzz) and rasterisation (FreeType).

The font file is read once; HarfBuzz and FreeType both work from the same
bytes, so glyph ids from shaping are valid for rendering. FreeType gets the
bytes as a stream, which also avoids path-encoding problems on Windows.

A LoadedFont is not thread-safe (the FreeType face keeps the current size);
use one per thread or process.
"""

from __future__ import annotations

import io
import unicodedata
from functools import cached_property
from pathlib import Path

import freetype
import uharfbuzz as hb
from fontTools.ttLib import TTFont

from .config import FontSpec

BEH = "ب"
LAM_ALEF = "لا"


def _is_default_ignorable(ch: str) -> bool:
    # Format characters (ZWNJ, ZWJ, ...) are handled by the shaper and need
    # no glyph of their own.
    return unicodedata.category(ch) == "Cf"


class LoadedFont:
    def __init__(self, spec: FontSpec | str):
        if isinstance(spec, str):
            spec = FontSpec(path=spec)
        self.spec = spec
        path = Path(spec.path)
        if not path.is_file():
            raise FileNotFoundError(f"font not found: {path}")
        self.data = path.read_bytes()

        self.hb_face = hb.Face(hb.Blob(self.data), spec.index)
        self.ft_face = freetype.Face(io.BytesIO(self.data), index=spec.index)
        self._hb_fonts = {}

        ttfont = TTFont(io.BytesIO(self.data), fontNumber=spec.index, lazy=True)
        self.cmap = frozenset((ttfont.getBestCmap() or {}).keys())
        self.has_gsub = "GSUB" in ttfont
        ttfont.close()

    @property
    def name(self) -> str:
        return self.spec.name

    def __repr__(self):
        return f"LoadedFont({self.name!r})"

    # -- coverage -------------------------------------------------------

    def missing_codepoints(self, text: str) -> list[str]:
        """Characters of text without a cmap entry (default ignorables excluded)."""
        missing = []
        for ch in dict.fromkeys(text):
            if _is_default_ignorable(ch):
                continue
            if ord(ch) not in self.cmap:
                missing.append(ch)
        return missing

    def covers(self, text: str) -> bool:
        return not self.missing_codepoints(text)

    # -- shaping --------------------------------------------------------

    @staticmethod
    def scale_for(size_px: float) -> int:
        """26.6 fixed-point scale shared by HarfBuzz and FreeType."""
        return max(1, int(round(size_px * 64)))

    def hb_font(self, size_px: float):
        scale = self.scale_for(size_px)
        font = self._hb_fonts.get(scale)
        if font is None:
            font = hb.Font(self.hb_face)
            font.scale = (scale, scale)
            self._hb_fonts[scale] = font
        return font

    def shape(self, text: str, size_px: float, direction: str, language: str | None = "ota",
              features: dict | None = None):
        """(glyph_infos, glyph_positions) with clusters = code point indices."""
        buffer = hb.Buffer()
        buffer.add_codepoints([ord(ch) for ch in text])
        buffer.direction = direction
        if language:
            buffer.language = language
        buffer.guess_segment_properties()
        hb.shape(self.hb_font(size_px), buffer, features or {})
        return buffer.glyph_infos, buffer.glyph_positions

    def extents(self, size_px: float):
        """(ascender, descender) in pixels; descender is positive below the baseline."""
        extents = self.hb_font(size_px).get_font_extents("ltr")
        return extents.ascender / 64.0, -extents.descender / 64.0

    # -- capabilities ---------------------------------------------------

    def cluster_glyphs(self, text: str, direction: str = "rtl") -> dict[int, tuple]:
        """
        {cluster: glyph ids} after shaping. Comparing whole clusters (not
        single glyphs) also works for fonts that draw a letter as a dotless
        base plus separate dot glyphs (e.g. Noto Naskh Arabic, Aref Ruqaa).
        """
        infos, _ = self.shape(text, 32, direction)
        clusters: dict[int, list] = {}
        for info in infos:
            clusters.setdefault(info.cluster, []).append(info.codepoint)
        return {cluster: tuple(sorted(gids)) for cluster, gids in clusters.items()}

    @cached_property
    def joins_arabic(self) -> bool:
        """True if beh takes a different (initial) form before another beh."""
        if not self.covers(BEH):
            return False
        return self.cluster_glyphs(BEH + BEH)[0] != self.cluster_glyphs(BEH)[0]

    @cached_property
    def has_lam_alef_ligature(self) -> bool:
        """True if lam+alef shapes into one cluster (a ligature)."""
        if not self.covers(LAM_ALEF):
            return False
        return len(self.cluster_glyphs(LAM_ALEF)) == 1

    @cached_property
    def forms_lam_alef(self) -> bool:
        """
        True if lam+alef is drawn as lam-alef: either a ligature or (as in
        Segoe UI or Amiri) a lam form that differs from lam before other letters.
        """
        if self.has_lam_alef_ligature:
            return True
        if not self.covers(LAM_ALEF + BEH):
            return False
        return self.cluster_glyphs(LAM_ALEF)[0] != self.cluster_glyphs("\u0644" + BEH)[0]

    # -- rasterisation --------------------------------------------------

    def set_size(self, size_px: float) -> None:
        scale = self.scale_for(size_px)
        self.ft_face.set_char_size(scale, scale, 72, 72)

    def render_glyph(self, glyph_id: int):
        """(coverage rows as bytes-like list, width, rows, pitch, left, top) for the current size."""
        self.ft_face.load_glyph(glyph_id, freetype.FT_LOAD_RENDER | freetype.FT_LOAD_NO_HINTING)
        slot = self.ft_face.glyph
        bitmap = slot.bitmap
        return bitmap.buffer, bitmap.width, bitmap.rows, bitmap.pitch, slot.bitmap_left, slot.bitmap_top
