"""
Configuration for synthetic line rendering.

All values can come from a YAML file (see configs/synthetic_ocr.yaml).
Unknown keys are rejected so that typos do not silently fall back to
defaults. Relative font paths are resolved against the config file's folder;
environment variables in paths are expanded.

The normalisation defaults change nothing but surrounding whitespace: the
character mapping rules are still to be agreed with the OCR owner and are
therefore empty until configured explicitly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from pathlib import Path

UNICODE_FORMS = (None, "NFC", "NFD")
HEIGHT_MODES = ("font_metrics", "ink")
DIRECTIONS = ("rtl", "ltr")


def _from_dict(cls, data: dict, where: str):
    if data is None:
        return cls()
    if not isinstance(data, dict):
        raise ValueError(f"{where}: expected a mapping, got {type(data).__name__}")
    known = {f.name for f in fields(cls)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(f"{where}: unknown keys {unknown}")
    return cls(**data)


@dataclass
class FontSpec:
    path: str
    index: int = 0          # face index inside .ttc collections
    name: str | None = None
    weight: float = 1.0     # relative probability in LineSampler

    def __post_init__(self):
        if not self.path:
            raise ValueError("font path must not be empty")
        if self.index < 0:
            raise ValueError("font index must be >= 0")
        if self.weight <= 0:
            raise ValueError("font weight must be > 0")
        if self.name is None:
            self.name = Path(self.path).stem


@dataclass
class NormalizationConfig:
    unicode_form: str | None = None            # None | "NFC" | "NFD"
    char_map: dict = field(default_factory=dict)  # explicit "from": "to" replacements
    strip: bool = True                         # trim surrounding whitespace
    collapse_whitespace: bool = False          # runs of whitespace -> one space
    presentation_forms: str = "error"          # "error" | "allow"
    bidi_controls: str = "error"               # "error" | "strip"

    def __post_init__(self):
        if self.unicode_form not in UNICODE_FORMS:
            raise ValueError(f"unicode_form must be one of {UNICODE_FORMS}")
        if self.presentation_forms not in ("error", "allow"):
            raise ValueError("presentation_forms must be 'error' or 'allow'")
        if self.bidi_controls not in ("error", "strip"):
            raise ValueError("bidi_controls must be 'error' or 'strip'")
        if not isinstance(self.char_map, dict) or not all(
            isinstance(k, str) and k and isinstance(v, str) for k, v in self.char_map.items()
        ):
            raise ValueError("char_map must map non-empty strings to strings")


@dataclass
class RenderConfig:
    font_size_px: float | None = 32.0   # em size in pixels; ignored if font_size_pt is set
    font_size_pt: float | None = None   # with dpi: px = pt * dpi / 72
    dpi: int = 300
    size_jitter: float = 0.0            # +/- fraction of the size (LineSampler)
    padding_px: list = field(default_factory=lambda: [12, 8, 12, 8])  # left, top, right, bottom
    padding_jitter_px: int = 0          # +/- per side (LineSampler)
    background: int = 255
    foreground: int = 0
    background_jitter: int = 0
    foreground_jitter: int = 0
    height_mode: str = "font_metrics"   # box from ascender/descender, or tight ink box that keeps the baseline
    base_direction: str = "rtl"
    language: str = "ota"               # HarfBuzz language tag
    features: dict = field(default_factory=dict)  # OpenType features, e.g. {"liga": False}
    min_margin_px: int = 1              # ink closer to the border than this = clipped
    min_ink_pixels: int = 20
    ink_coverage: float = 0.5           # glyph coverage at/above which a pixel counts as ink
    max_width_px: int = 4000
    require_joining: bool = True        # refuse fonts that do not join Arabic letters

    def __post_init__(self):
        if self.font_size_pt is None and (self.font_size_px is None or self.font_size_px <= 0):
            raise ValueError("font_size_px must be > 0 (or set font_size_pt)")
        if self.font_size_pt is not None and self.font_size_pt <= 0:
            raise ValueError("font_size_pt must be > 0")
        if self.dpi <= 0:
            raise ValueError("dpi must be > 0")
        if not 0 <= self.size_jitter < 1:
            raise ValueError("size_jitter must be in [0, 1)")
        if len(self.padding_px) != 4 or any(int(p) < 0 for p in self.padding_px):
            raise ValueError("padding_px must be 4 non-negative values (left, top, right, bottom)")
        self.padding_px = [int(p) for p in self.padding_px]
        for name in ("padding_jitter_px", "background_jitter", "foreground_jitter",
                     "min_margin_px", "min_ink_pixels"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be >= 0")
        if not 0 < self.ink_coverage <= 1:
            raise ValueError("ink_coverage must be in (0, 1]")
        for name in ("background", "foreground"):
            if not 0 <= getattr(self, name) <= 255:
                raise ValueError(f"{name} must be in 0..255")
        if self.foreground >= self.background:
            raise ValueError("foreground must be darker than background")
        if self.height_mode not in HEIGHT_MODES:
            raise ValueError(f"height_mode must be one of {HEIGHT_MODES}")
        if self.base_direction not in DIRECTIONS:
            raise ValueError(f"base_direction must be one of {DIRECTIONS}")
        if self.max_width_px <= 0:
            raise ValueError("max_width_px must be > 0")

    @property
    def size_px(self) -> float:
        if self.font_size_pt is not None:
            return self.font_size_pt * self.dpi / 72.0
        return float(self.font_size_px)


@dataclass
class SyntheticOCRConfig:
    fonts: list = field(default_factory=list)
    render: RenderConfig = field(default_factory=RenderConfig)
    normalization: NormalizationConfig = field(default_factory=NormalizationConfig)
    seed: int = 0
    augmentation: dict = field(default_factory=dict)  # raw; see augment.AugmentationConfig

    @classmethod
    def from_dict(cls, data: dict | None, base_dir: Path | None = None) -> "SyntheticOCRConfig":
        data = dict(data or {})
        known = {"fonts", "render", "normalization", "seed", "augmentation"}
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(f"config: unknown keys {unknown}")

        fonts = []
        for i, item in enumerate(data.get("fonts") or []):
            if isinstance(item, str):
                item = {"path": item}
            spec = _from_dict(FontSpec, item, f"fonts[{i}]")
            spec.path = _resolve_path(spec.path, base_dir)
            fonts.append(spec)

        seed = data.get("seed", 0)
        if not isinstance(seed, int) or isinstance(seed, bool) or seed < 0:
            raise ValueError("seed must be a non-negative integer")

        return cls(
            fonts=fonts,
            render=_from_dict(RenderConfig, data.get("render"), "render"),
            normalization=_from_dict(NormalizationConfig, data.get("normalization"), "normalization"),
            seed=seed,
            augmentation=_validated_augmentation(data.get("augmentation")),
        )

    def augmentation_config(self):
        from .augment import AugmentationConfig

        return AugmentationConfig.from_dict(self.augmentation)


def _validated_augmentation(data):
    from .augment import AugmentationConfig

    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("augmentation: expected a mapping")
    AugmentationConfig.from_dict(data)   # raises on invalid values
    return dict(data)


def _resolve_path(path: str, base_dir: Path | None) -> str:
    expanded = Path(os.path.expandvars(os.path.expanduser(path)))
    if not expanded.is_absolute() and base_dir is not None:
        expanded = base_dir / expanded
    return str(expanded)


def load_config(path: str | Path) -> SyntheticOCRConfig:
    import yaml

    path = Path(path)
    with open(path, "r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    return SyntheticOCRConfig.from_dict(data, base_dir=path.parent)
