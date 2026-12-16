"""
Render one text line to a grayscale image.

Steps:
  1. normalize_text()            (configured rules only)
  2. font coverage check          -> font_coverage
  3. Arabic joining capability    -> no_arabic_joining (if required)
  4. bidi runs in visual order    (bidi.visual_runs) -> unsupported_bidi
  5. HarfBuzz shaping per run     -> missing_glyph if glyph id 0 appears
  6. layout, width check          -> too_wide
  7. FreeType rasterisation, geometric clipping check -> clipped
  8. margin and blank checks      -> clipped / blank_image

The stored text is the normalised text in logical (storage) order, never
in visual order and never with presentation forms.
"""

from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass, field

import numpy as np

from .bidi import BidiError, visual_runs
from .config import NormalizationConfig, RenderConfig
from .errors import RenderError
from .fonts import LoadedFont
from .normalization import inspect_text, normalize_text


@dataclass(frozen=True)
class GlyphPlacement:
    glyph_id: int
    cluster: int      # index of the first character (logical order) this glyph belongs to
    x: float          # pen position + offset, pixels from the line origin
    y_offset: float   # pixels, positive = up
    advance: float
    rtl: bool


@dataclass
class RenderResult:
    image: np.ndarray            # (height, width) uint8, dark text on light background
    text: str                    # normalised text, logical order
    font_name: str
    font_path: str
    size_px: float
    baseline_y: int
    ink_bbox: tuple              # (x0, y0, x1, y1), end-exclusive
    runs: list                   # [(level, text)] left to right
    glyphs: list = field(default_factory=list)
    padding: tuple = ()
    foreground: int = 0
    background: int = 255
    warnings: list = field(default_factory=list)  # inspect_text finding codes
    params: object = None        # SampleParams when produced by LineSampler
    baseline: list = field(default_factory=list)  # [(x, y), ...] along the baseline, left to right
    polygon: list = field(default_factory=list)   # [(x, y), ...] line boundary, clockwise from top-left

    @property
    def width(self) -> int:
        return int(self.image.shape[1])

    @property
    def height(self) -> int:
        return int(self.image.shape[0])

    def save_png(self, path) -> None:
        from PIL import Image

        Image.fromarray(self.image).save(path)

    def metadata(self) -> dict:
        data = {
            "text": self.text,
            "font": self.font_name,
            "font_path": self.font_path,
            "size_px": round(self.size_px, 3),
            "width": self.width,
            "height": self.height,
            "baseline_y": self.baseline_y,
            "ink_bbox": list(self.ink_bbox),
            "runs": [[level, text] for level, text in self.runs],
            "padding": list(self.padding),
            "foreground": self.foreground,
            "background": self.background,
            "warnings": list(self.warnings),
            "baseline": [list(point) for point in self.baseline],
            "polygon": [list(point) for point in self.polygon],
        }
        if self.params is not None:
            data["params"] = self.params.to_dict()
        return data


def _has_arabic_letter(text: str) -> bool:
    return any(
        unicodedata.bidirectional(ch) == "AL" and unicodedata.category(ch).startswith("L")
        for ch in text
    )


class LineRenderer:
    def __init__(self, render: RenderConfig | None = None, normalization: NormalizationConfig | None = None):
        self.config = render or RenderConfig()
        self.normalization = normalization or NormalizationConfig()

    # -- public ---------------------------------------------------------

    def prepare_text(self, text: str) -> str:
        return normalize_text(text, self.normalization)

    def render(
        self,
        text: str,
        font: LoadedFont,
        *,
        size_px: float | None = None,
        padding: tuple | list | None = None,
        foreground: int | None = None,
        background: int | None = None,
    ) -> RenderResult:
        cfg = self.config
        size_px = float(size_px if size_px is not None else cfg.size_px)
        padding = tuple(int(p) for p in (padding if padding is not None else cfg.padding_px))
        foreground = cfg.foreground if foreground is None else int(foreground)
        background = cfg.background if background is None else int(background)
        if size_px <= 0:
            raise ValueError("size_px must be > 0")
        if len(padding) != 4 or min(padding) < 0:
            raise ValueError("padding must be 4 non-negative values")
        if not 0 <= foreground < background <= 255:
            raise ValueError("need 0 <= foreground < background <= 255")

        text = self.prepare_text(text)
        warnings = [finding.code for finding in inspect_text(text)]

        missing = font.missing_codepoints(text)
        if missing:
            raise RenderError(
                "font_coverage",
                f"{font.name} has no glyph for " + ", ".join(f"U+{ord(ch):04X}" for ch in missing),
                characters=missing,
                font=font.name,
            )

        if cfg.require_joining and _has_arabic_letter(text) and not font.joins_arabic:
            raise RenderError("no_arabic_joining", f"{font.name} does not join Arabic letters", font=font.name)

        try:
            runs = visual_runs(text, cfg.base_direction)
        except BidiError as error:
            raise RenderError("unsupported_bidi", str(error)) from error
        glyphs, advance = self._shape(text, runs, font, size_px)
        return self._rasterise(text, runs, glyphs, advance, font, size_px, padding,
                               foreground, background, warnings)

    # -- internals ------------------------------------------------------

    def _shape(self, text, runs, font, size_px):
        glyphs = []
        pen = 0.0
        for run in runs:
            infos, positions = font.shape(
                run.text, size_px, "rtl" if run.rtl else "ltr",
                language=self.config.language, features=self.config.features,
            )
            missing = sorted({run.start + info.cluster for info in infos if info.codepoint == 0})
            if missing:
                chars = [text[i] for i in missing]
                raise RenderError(
                    "missing_glyph",
                    f"{font.name} shaped .notdef for " + ", ".join(f"U+{ord(ch):04X}" for ch in chars),
                    characters=chars,
                    positions=missing,
                    font=font.name,
                )
            for info, pos in zip(infos, positions):
                glyphs.append(GlyphPlacement(
                    glyph_id=info.codepoint,
                    cluster=run.start + info.cluster,
                    x=pen + pos.x_offset / 64.0,
                    y_offset=pos.y_offset / 64.0,
                    advance=pos.x_advance / 64.0,
                    rtl=run.rtl,
                ))
                pen += pos.x_advance / 64.0
        return glyphs, pen

    def _rasterise(self, text, runs, glyphs, advance, font, size_px, padding,
                   foreground, background, warnings):
        cfg = self.config
        left_pad, top_pad, right_pad, bottom_pad = padding

        # Rasterise every glyph relative to the line origin (baseline y = 0,
        # y grows downwards) and collect the ink extents.
        font.set_size(size_px)
        bitmaps = []
        ink_x0 = ink_y0 = math.inf
        ink_x1 = ink_y1 = -math.inf
        for glyph in glyphs:
            buffer, width, rows, pitch, bearing_x, bearing_y = font.render_glyph(glyph.glyph_id)
            if width == 0 or rows == 0:
                continue
            array = np.frombuffer(bytes(buffer), dtype=np.uint8).reshape(rows, pitch)[:, :width]
            x0 = int(round(glyph.x)) + bearing_x
            y0 = -int(round(glyph.y_offset)) - bearing_y
            bitmaps.append((array, x0, y0))
            ink_x0, ink_y0 = min(ink_x0, x0), min(ink_y0, y0)
            ink_x1, ink_y1 = max(ink_x1, x0 + width), max(ink_y1, y0 + rows)

        if not bitmaps:
            raise RenderError("blank_image", "no visible glyphs", text=text)

        # Line box.
        origin_x = left_pad + max(0, -ink_x0)
        width = origin_x + int(math.ceil(max(advance, ink_x1))) + right_pad
        if cfg.height_mode == "font_metrics":
            ascender, descender = font.extents(size_px)
            baseline_y = top_pad + int(math.ceil(ascender))
            height = baseline_y + int(math.ceil(descender)) + bottom_pad
        else:
            baseline_y = top_pad + max(0, -ink_y0)
            height = baseline_y + max(0, ink_y1) + bottom_pad

        if width > cfg.max_width_px:
            raise RenderError("too_wide", f"line is {width}px wide (max {cfg.max_width_px})", width=width)

        coverage = np.zeros((height, width), dtype=np.float32)
        for array, x0, y0 in bitmaps:
            ax, ay = origin_x + x0, baseline_y + y0
            sx0, sy0 = max(0, -ax), max(0, -ay)
            ex = max(sx0, min(array.shape[1], width - ax))
            ey = max(sy0, min(array.shape[0], height - ay))
            inside = array[sy0:ey, sx0:ex]
            # Geometric clipping: ink of this glyph that falls outside the canvas.
            if int(inside.sum()) != int(array.sum()):
                raise RenderError(
                    "clipped",
                    "glyph outside the line box (increase padding or use height_mode='ink')",
                    box=(ax, ay, ax + array.shape[1], ay + array.shape[0]),
                    canvas=(width, height),
                )
            if inside.size:
                region = coverage[ay + sy0:ay + ey, ax + sx0:ax + ex]
                np.maximum(region, inside.astype(np.float32) / 255.0, out=region)

        inked = coverage > 0
        if not inked.any() or int((coverage >= cfg.ink_coverage).sum()) < cfg.min_ink_pixels:
            raise RenderError("blank_image", "too little ink", text=text)

        margin = cfg.min_margin_px
        if margin:
            border = np.zeros_like(inked)
            border[:margin, :] = border[-margin:, :] = True
            border[:, :margin] = border[:, -margin:] = True
            if (inked & border).any():
                raise RenderError("clipped", f"ink within {margin}px of the image border")

        ys, xs = np.nonzero(inked)
        ink_bbox = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)

        # Pixel-centre coordinates. The polygon always contains the baseline.
        x0, y0, x1, y1 = ink_bbox
        top = min(y0, baseline_y)
        bottom = max(y1 - 1, baseline_y)
        baseline = [(float(x0), float(baseline_y)), (float(x1 - 1), float(baseline_y))]
        polygon = [(float(x0), float(top)), (float(x1 - 1), float(top)),
                   (float(x1 - 1), float(bottom)), (float(x0), float(bottom))]

        image = background - (background - foreground) * coverage
        image = np.clip(np.rint(image), 0, 255).astype(np.uint8)

        return RenderResult(
            image=image,
            text=text,
            font_name=font.name,
            font_path=font.spec.path,
            size_px=size_px,
            baseline_y=baseline_y,
            ink_bbox=ink_bbox,
            runs=[(run.level, run.text) for run in runs],
            glyphs=glyphs,
            padding=padding,
            foreground=foreground,
            background=background,
            warnings=warnings,
            baseline=baseline,
            polygon=polygon,
        )
