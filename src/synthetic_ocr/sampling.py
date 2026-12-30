"""
Seeded choice of per-sample rendering parameters.

Parameters of sample i depend only on (config.seed, i), not on how many
samples were drawn before, so samples can be regenerated individually or in
parallel and remain identical. All random values are always drawn in the same
order, so changing one jitter setting does not reshuffle the others.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from .config import SyntheticOCRConfig
from .fonts import LoadedFont
from .render import LineRenderer, RenderResult


@dataclass(frozen=True)
class SampleParams:
    index: int
    seed: int
    font_index: int
    font_name: str
    size_px: float
    padding: tuple
    foreground: int
    background: int

    def to_dict(self) -> dict:
        data = asdict(self)
        data["padding"] = list(self.padding)
        return data


class LineSampler:
    def __init__(self, config: SyntheticOCRConfig, fonts: list[LoadedFont] | None = None):
        self.config = config
        self.fonts = fonts if fonts is not None else [LoadedFont(spec) for spec in config.fonts]
        if not self.fonts:
            raise ValueError("no fonts configured")
        weights = np.array([font.spec.weight for font in self.fonts], dtype=float)
        self._weights = weights / weights.sum()
        self.renderer = LineRenderer(config.render, config.normalization)

    def params(self, index: int) -> SampleParams:
        if index < 0:
            raise ValueError("index must be >= 0")
        cfg = self.config.render
        rng = np.random.default_rng([self.config.seed, index])

        font_index = int(rng.choice(len(self.fonts), p=self._weights))
        size_factor = rng.uniform(-1.0, 1.0)
        padding_deltas = rng.integers(-cfg.padding_jitter_px, cfg.padding_jitter_px + 1, size=4)
        foreground_delta = int(rng.integers(-cfg.foreground_jitter, cfg.foreground_jitter + 1))
        background_delta = int(rng.integers(-cfg.background_jitter, cfg.background_jitter + 1))

        size_px = cfg.size_px * (1.0 + cfg.size_jitter * size_factor)
        padding = tuple(max(0, int(p) + int(d)) for p, d in zip(cfg.padding_px, padding_deltas))
        background = int(np.clip(cfg.background + background_delta, 1, 255))
        foreground = int(np.clip(cfg.foreground + foreground_delta, 0, background - 1))

        return SampleParams(
            index=index,
            seed=self.config.seed,
            font_index=font_index,
            font_name=self.fonts[font_index].name,
            size_px=round(size_px, 4),
            padding=padding,
            foreground=foreground,
            background=background,
        )

    def render(self, text: str, index: int) -> RenderResult:
        params = self.params(index)
        result = self.renderer.render(
            text,
            self.fonts[params.font_index],
            size_px=params.size_px,
            padding=params.padding,
            foreground=params.foreground,
            background=params.background,
        )
        result.params = params
        return result
