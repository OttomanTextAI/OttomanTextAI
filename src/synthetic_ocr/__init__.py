"""
Synthetic Ottoman Turkish (Arabic-script) OCR line rendering.

Text is shaped with HarfBuzz (uharfbuzz) and rasterised with FreeType
(freetype-py), so joining, lam-alef and mark positioning come from the font
itself and do not depend on Pillow/libraqm (which is not available on Windows
wheels). Bidirectional text is ordered with a simplified Unicode Bidirectional
Algorithm (see bidi.py).

Modules:
  config         dataclass configuration (fonts, rendering, normalisation, seed)
  normalization  configurable text normalisation and read-only inspection
  bidi           embedding levels and visual run order
  fonts          font loading, cmap coverage and Arabic joining capability
  render         shaping + rasterisation of one line, with image checks
  sampling       seeded per-sample parameter choice
  augment        mild seeded degradations with geometry and readability checks
                 (needs OpenCV; import synthetic_ocr.augment explicitly)
  charsets       Ottoman character groups used for font coverage
  font_report    per-font coverage, joining, ligature and RTL measurements
  export         page PNG + ALTO XML and line PNG + .gt.txt, text kept unchanged
  export_check   checks exported files by reading them back from disk
"""

from .config import FontSpec, NormalizationConfig, RenderConfig, SyntheticOCRConfig, load_config
from .errors import RenderError
from .fonts import LoadedFont
from .normalization import inspect_text, normalize_text
from .render import LineRenderer, RenderResult
from .sampling import LineSampler, SampleParams

__all__ = [
    "FontSpec",
    "LineRenderer",
    "LineSampler",
    "LoadedFont",
    "NormalizationConfig",
    "RenderConfig",
    "RenderError",
    "RenderResult",
    "SampleParams",
    "SyntheticOCRConfig",
    "inspect_text",
    "load_config",
    "normalize_text",
]
