"""
Mild, seeded image degradations for rendered lines.

Operations (each with its own enable flag, probability and parameters):
  skew          rotation by at most +/-2 degrees; image, ink mask, baseline
                and polygon are transformed with the same affine matrix
  ink           slight thickening or thinning of strokes (grey morphology,
                blended with the original by a fraction "amount")
  paper         low-frequency paper texture plus fine grain
  illumination  linear brightness gradient across the line
  spots         a few small, soft, light spots
  blur          Gaussian blur
  noise         Gaussian pixel noise

They run in the order above. Every operation draws from its own random
generator seeded with (seed, index, operation), so enabling, disabling or
re-parameterising one operation never changes the others.

Levels "low" (default) and "medium" set conservative ranges; config values
override them within hard limits (MAX_*), so a configuration cannot produce
heavy degradation by accident. Spots are capped below half of the ink
contrast, so they never reach the ink threshold.

After augmentation the result is checked; failures raise RenderError:
  augment_blank       too little ink left
  augment_clipped     ink or baseline at/over the image border
  augment_unreadable  ink/background contrast too low, ink washed out, or
                      the amount of ink changed too much
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field

import numpy as np

try:  # OpenCV is needed to apply augmentations, not to validate their configuration
    import cv2
except ImportError:  # pragma: no cover - depends on the environment
    cv2 = None

from .errors import RenderError
from .render import RenderResult

OPERATIONS = ("skew", "ink", "paper", "illumination", "spots", "blur", "noise")
_OP_IDS = {name: i + 1 for i, name in enumerate(OPERATIONS)}

LEVELS = {
    "low": {
        "skew": {"probability": 0.5, "max_degrees": 1.0},
        "ink": {"probability": 0.2, "kernel": [2, 2], "amount": [0.25, 0.45], "modes": ["thicken", "thin"]},
        "paper": {"probability": 0.4, "strength": [3.0, 8.0], "scale": [12.0, 28.0], "grain": [1.0, 2.0]},
        "illumination": {"probability": 0.3, "strength": [4.0, 12.0]},
        "spots": {"probability": 0.15, "count": [1, 2], "radius": [1.5, 3.0], "strength": [0.08, 0.2]},
        "blur": {"probability": 0.3, "sigma": [0.3, 0.6]},
        "noise": {"probability": 0.4, "sigma": [1.5, 4.0]},
    },
    "medium": {
        "skew": {"probability": 0.7, "max_degrees": 2.0},
        "ink": {"probability": 0.35, "kernel": [2, 2], "amount": [0.35, 0.6], "modes": ["thicken", "thin"]},
        "paper": {"probability": 0.6, "strength": [6.0, 16.0], "scale": [10.0, 24.0], "grain": [1.5, 3.5]},
        "illumination": {"probability": 0.5, "strength": [8.0, 25.0]},
        "spots": {"probability": 0.3, "count": [1, 4], "radius": [2.0, 4.5], "strength": [0.12, 0.35]},
        "blur": {"probability": 0.5, "sigma": [0.5, 1.0]},
        "noise": {"probability": 0.6, "sigma": [3.0, 8.0]},
    },
}

# Hard limits for configured values.
MAX_SKEW_DEGREES = 2.0
MAX_INK_KERNEL = 3
MAX_INK_AMOUNT = 0.8
MAX_PAPER_STRENGTH = 30.0
MAX_ILLUMINATION_STRENGTH = 40.0
MAX_SPOTS = 6
MAX_SPOT_RADIUS = 6.0
MAX_SPOT_STRENGTH = 0.45
MAX_BLUR_SIGMA = 1.5
MAX_NOISE_SIGMA = 12.0


def _range(value, name, low, high):
    if not (isinstance(value, (list, tuple)) and len(value) == 2):
        raise ValueError(f"{name} must be [min, max]")
    a, b = float(value[0]), float(value[1])
    if not (low <= a <= b <= high):
        raise ValueError(f"{name} must satisfy {low} <= min <= max <= {high}")
    return [a, b]


def _validate_operation(name: str, params: dict) -> dict:
    allowed = set(LEVELS["low"][name]) | {"enabled"}
    unknown = sorted(set(params) - allowed)
    if unknown:
        raise ValueError(f"augmentation.{name}: unknown keys {unknown}")
    params = dict(params)
    params.setdefault("enabled", True)
    if not isinstance(params["enabled"], bool):
        raise ValueError(f"augmentation.{name}.enabled must be true/false")
    p = float(params["probability"])
    if not 0 <= p <= 1:
        raise ValueError(f"augmentation.{name}.probability must be in [0, 1]")
    params["probability"] = p

    where = f"augmentation.{name}"
    if name == "skew":
        degrees = float(params["max_degrees"])
        if not 0 <= degrees <= MAX_SKEW_DEGREES:
            raise ValueError(f"{where}.max_degrees must be in [0, {MAX_SKEW_DEGREES}]")
        params["max_degrees"] = degrees
    elif name == "ink":
        kernel = _range(params["kernel"], f"{where}.kernel", 2, MAX_INK_KERNEL)
        params["kernel"] = [int(kernel[0]), int(kernel[1])]
        params["amount"] = _range(params["amount"], f"{where}.amount", 0, MAX_INK_AMOUNT)
        modes = list(params["modes"])
        if not modes or any(mode not in ("thicken", "thin") for mode in modes):
            raise ValueError(f"{where}.modes must be a non-empty subset of ['thicken', 'thin']")
        params["modes"] = modes
    elif name == "paper":
        params["strength"] = _range(params["strength"], f"{where}.strength", 0, MAX_PAPER_STRENGTH)
        params["scale"] = _range(params["scale"], f"{where}.scale", 2, 200)
        params["grain"] = _range(params["grain"], f"{where}.grain", 0, 10)
    elif name == "illumination":
        params["strength"] = _range(params["strength"], f"{where}.strength", 0, MAX_ILLUMINATION_STRENGTH)
    elif name == "spots":
        count = _range(params["count"], f"{where}.count", 0, MAX_SPOTS)
        params["count"] = [int(count[0]), int(count[1])]
        params["radius"] = _range(params["radius"], f"{where}.radius", 0.5, MAX_SPOT_RADIUS)
        params["strength"] = _range(params["strength"], f"{where}.strength", 0, MAX_SPOT_STRENGTH)
    elif name == "blur":
        params["sigma"] = _range(params["sigma"], f"{where}.sigma", 0.1, MAX_BLUR_SIGMA)
    elif name == "noise":
        params["sigma"] = _range(params["sigma"], f"{where}.sigma", 0, MAX_NOISE_SIGMA)
    return params


@dataclass
class AugmentationConfig:
    enabled: bool = False
    level: str = "low"
    operations: dict = field(default_factory=dict)  # per-operation overrides
    min_contrast: float = 50.0     # median background - median ink, grey levels
    min_ink_kept: float = 0.7      # share of the core ink still darker than the ink threshold
    ink_ratio: list = field(default_factory=lambda: [0.6, 1.8])  # ink pixels after / before
    min_margin_px: int = 1
    min_ink_pixels: int = 20

    def __post_init__(self):
        if self.level not in LEVELS:
            raise ValueError(f"augmentation.level must be one of {sorted(LEVELS)}")
        if not isinstance(self.operations, dict):
            raise ValueError("augmentation.operations must be a mapping")
        unknown = sorted(set(self.operations) - set(OPERATIONS))
        if unknown:
            raise ValueError(f"augmentation.operations: unknown operations {unknown}")
        if not 0 <= self.min_contrast <= 255:
            raise ValueError("augmentation.min_contrast must be in [0, 255]")
        if not 0 <= self.min_ink_kept <= 1:
            raise ValueError("augmentation.min_ink_kept must be in [0, 1]")
        self.ink_ratio = _range(self.ink_ratio, "augmentation.ink_ratio", 0, 10)
        if self.min_margin_px < 0 or self.min_ink_pixels < 0:
            raise ValueError("augmentation margins/ink pixels must be >= 0")
        # Resolve and validate once.
        self.resolved = {
            name: _validate_operation(name, {**LEVELS[self.level][name], **(self.operations.get(name) or {})})
            for name in OPERATIONS
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> "AugmentationConfig":
        data = dict(data or {})
        known = {"enabled", "level", "operations", "min_contrast", "min_ink_kept",
                 "ink_ratio", "min_margin_px", "min_ink_pixels"}
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(f"augmentation: unknown keys {unknown}")
        return cls(**data)


@dataclass
class AugmentResult:
    image: np.ndarray
    baseline: list
    polygon: list
    operations: list          # [{"op": name, "params": {...}}] in applied order
    level: str
    seed: int
    index: int
    source: RenderResult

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
        data = self.source.metadata()
        data.update({
            "width": self.width,
            "height": self.height,
            "baseline": [[round(x, 2), round(y, 2)] for x, y in self.baseline],
            "polygon": [[round(x, 2), round(y, 2)] for x, y in self.polygon],
            "augmentation": {
                "level": self.level,
                "seed": self.seed,
                "index": self.index,
                "operations": copy.deepcopy(self.operations),
            },
            "source_size": [self.source.width, self.source.height],
        })
        return data


def _require_cv2():
    if cv2 is None:
        raise ImportError("augmentation needs OpenCV: pip install -r requirements/synthetic_ocr.txt")


def _rng(seed: int, index: int, name: str) -> np.random.Generator:
    return np.random.default_rng([seed, index, _OP_IDS[name]])


def _transform_points(matrix: np.ndarray, points) -> list:
    out = []
    for x, y in points:
        nx = matrix[0, 0] * x + matrix[0, 1] * y + matrix[0, 2]
        ny = matrix[1, 0] * x + matrix[1, 1] * y + matrix[1, 2]
        out.append((float(nx), float(ny)))
    return out


def rotation_matrix(width: int, height: int, degrees: float) -> tuple[np.ndarray, int, int]:
    """Affine matrix rotating about the centre, translated so nothing is cut off."""
    _require_cv2()
    centre = ((width - 1) / 2.0, (height - 1) / 2.0)
    matrix = cv2.getRotationMatrix2D(centre, degrees, 1.0)
    corners = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], dtype=np.float64)
    moved = corners @ matrix[:, :2].T + matrix[:, 2]
    min_xy = moved.min(axis=0)
    max_xy = moved.max(axis=0)
    new_width = int(math.ceil(max_xy[0] - min_xy[0])) + 1
    new_height = int(math.ceil(max_xy[1] - min_xy[1])) + 1
    matrix[:, 2] -= min_xy
    return matrix, new_width, new_height


class Augmenter:
    def __init__(self, config: AugmentationConfig | None = None, seed: int = 0):
        _require_cv2()
        self.config = config or AugmentationConfig(enabled=True)
        self.seed = int(seed)

    # -- public ---------------------------------------------------------

    def plan(self, index: int) -> list:
        """[(name, params)] of the operations that will be applied to sample index."""
        planned = []
        for name in OPERATIONS:
            spec = self.config.resolved[name]
            rng = _rng(self.seed, index, name)
            apply = rng.random() < spec["probability"]
            params = self._draw(name, spec, rng)
            if spec["enabled"] and apply:
                planned.append((name, params))
        return planned

    def augment(self, result: RenderResult, index: int) -> AugmentResult:
        fg, bg = float(result.foreground), float(result.background)
        threshold = (fg + bg) / 2.0
        image = result.image.astype(np.float32)
        ink_mask = (result.image < threshold).astype(np.float32)
        baseline = list(result.baseline)
        polygon = list(result.polygon)
        applied = []

        for name, params in self.plan(index):
            rng = _rng(self.seed, index, name)
            rng.random()            # same stream position as in plan()
            self._draw(name, self.config.resolved[name], rng)
            if name == "skew":
                image, ink_mask, baseline, polygon = self._skew(image, ink_mask, baseline, polygon, params, bg)
            elif name == "ink":
                image = self._ink(image, params)
            elif name == "paper":
                image = self._paper(image, params, rng)
            elif name == "illumination":
                image = self._illumination(image, params)
            elif name == "spots":
                image = self._spots(image, params, rng, contrast=bg - fg)
            elif name == "blur":
                image = cv2.GaussianBlur(image, (0, 0), params["sigma"])
            elif name == "noise":
                image = image + rng.normal(0.0, params["sigma"], image.shape).astype(np.float32)
            applied.append({"op": name, "params": params})

        out = np.clip(np.rint(image), 0, 255).astype(np.uint8)
        augmented = AugmentResult(
            image=out, baseline=baseline, polygon=polygon, operations=applied,
            level=self.config.level, seed=self.seed, index=index, source=result,
        )
        self.check(augmented, ink_mask > 0.5, threshold)
        return augmented

    # -- parameter drawing (deterministic per operation) ----------------

    @staticmethod
    def _draw(name, spec, rng) -> dict:
        def uniform(key):
            low, high = spec[key]
            return round(float(rng.uniform(low, high)), 4)

        if name == "skew":
            return {"degrees": round(float(rng.uniform(-spec["max_degrees"], spec["max_degrees"])), 4)}
        if name == "ink":
            low, high = spec["kernel"]
            return {"mode": spec["modes"][int(rng.integers(len(spec["modes"])))],
                    "kernel": int(rng.integers(low, high + 1)), "amount": uniform("amount")}
        if name == "paper":
            return {"strength": uniform("strength"), "scale": uniform("scale"), "grain": uniform("grain"),
                    "texture_seed": int(rng.integers(2**31))}
        if name == "illumination":
            return {"strength": uniform("strength"), "angle": round(float(rng.uniform(0, 360)), 2)}
        if name == "spots":
            low, high = spec["count"]
            return {"count": int(rng.integers(low, high + 1)), "radius": spec["radius"],
                    "strength": spec["strength"], "spot_seed": int(rng.integers(2**31))}
        if name == "blur":
            return {"sigma": uniform("sigma")}
        if name == "noise":
            return {"sigma": uniform("sigma"), "noise_seed": int(rng.integers(2**31))}
        raise ValueError(name)

    # -- operations -----------------------------------------------------

    @staticmethod
    def _skew(image, mask, baseline, polygon, params, background):
        height, width = image.shape
        matrix, new_width, new_height = rotation_matrix(width, height, params["degrees"])
        warped = cv2.warpAffine(image, matrix, (new_width, new_height), flags=cv2.INTER_LINEAR,
                                borderMode=cv2.BORDER_CONSTANT, borderValue=float(background))
        warped_mask = cv2.warpAffine(mask, matrix, (new_width, new_height), flags=cv2.INTER_LINEAR,
                                     borderMode=cv2.BORDER_CONSTANT, borderValue=0.0)
        return (warped, warped_mask, _transform_points(matrix, baseline), _transform_points(matrix, polygon))

    @staticmethod
    def _ink(image, params):
        kernel = np.ones((params["kernel"], params["kernel"]), np.uint8)
        # Dark ink on light paper: erosion (min filter) thickens, dilation thins.
        # Blending with the original by "amount" keeps the change sub-pixel.
        moved = cv2.erode(image, kernel) if params["mode"] == "thicken" else cv2.dilate(image, kernel)
        return image + params["amount"] * (moved - image)

    @staticmethod
    def _paper(image, params, rng):
        height, width = image.shape
        texture_rng = np.random.default_rng(params["texture_seed"])
        small = (max(2, int(round(width / params["scale"]))), max(2, int(round(height / params["scale"]))))
        field = texture_rng.normal(0.0, 1.0, (small[1], small[0])).astype(np.float32)
        field = cv2.resize(field, (width, height), interpolation=cv2.INTER_CUBIC)
        field /= max(1e-6, float(np.abs(field).max()))
        grain = texture_rng.normal(0.0, params["grain"], (height, width)).astype(np.float32)
        return image - params["strength"] * (field + 1.0) / 2.0 + grain

    @staticmethod
    def _illumination(image, params):
        height, width = image.shape
        angle = math.radians(params["angle"])
        ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
        ramp = xs * math.cos(angle) + ys * math.sin(angle)
        ramp -= ramp.min()
        ramp /= max(1e-6, float(ramp.max()))
        return image * (1.0 - (params["strength"] / 255.0) * ramp)

    @staticmethod
    def _spots(image, params, rng, contrast):
        height, width = image.shape
        spot_rng = np.random.default_rng(params["spot_seed"])
        ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
        # Overlapping spots are combined with max, not summed, so the
        # darkening never exceeds the strongest single spot (< half the contrast).
        darkening = np.zeros_like(image)
        spots = []
        for _ in range(params["count"]):
            cx, cy = spot_rng.uniform(0, width - 1), spot_rng.uniform(0, height - 1)
            radius = spot_rng.uniform(*params["radius"])
            rx, ry = radius * spot_rng.uniform(0.7, 1.3), radius * spot_rng.uniform(0.7, 1.3)
            strength = spot_rng.uniform(*params["strength"])
            alpha = np.exp(-(((xs - cx) / rx) ** 2 + ((ys - cy) / ry) ** 2))
            np.maximum(darkening, (strength * contrast) * alpha, out=darkening)
            spots.append([round(float(cx), 1), round(float(cy), 1), round(float(rx), 2),
                          round(float(ry), 2), round(float(strength), 3)])
        params["spots"] = spots
        return image - darkening

    # -- checks ---------------------------------------------------------

    def check(self, result: AugmentResult, ink_mask: np.ndarray, threshold: float) -> None:
        cfg = self.config
        image = result.image
        height, width = image.shape
        ink_now = image < threshold
        ink_before = int((result.source.image < threshold).sum())
        ink_after = int(ink_now.sum())

        if ink_after < cfg.min_ink_pixels:
            raise RenderError("augment_blank", f"only {ink_after} ink pixels left")

        margin = cfg.min_margin_px
        if margin:
            border = np.zeros_like(ink_mask)
            border[:margin, :] = border[-margin:, :] = True
            border[:, :margin] = border[:, -margin:] = True
            if (ink_mask & border).any():
                raise RenderError("augment_clipped", f"ink within {margin}px of the border")
        for x, y in result.baseline:
            if not (0 <= x <= width - 1 and 0 <= y <= height - 1):
                raise RenderError("augment_clipped", "baseline outside the image", point=(x, y))

        ratio = ink_after / max(1, ink_before)
        low, high = cfg.ink_ratio
        if not low <= ratio <= high:
            raise RenderError("augment_unreadable", f"ink amount changed by x{ratio:.2f}", ratio=ratio)

        core = cv2.erode(ink_mask.astype(np.uint8), np.ones((2, 2), np.uint8)).astype(bool)
        if not core.any():
            core = ink_mask
        far = ~cv2.dilate(ink_mask.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
        if not far.any():
            raise RenderError("augment_unreadable", "no background left")
        contrast = float(np.median(image[far])) - float(np.median(image[core]))
        if contrast < cfg.min_contrast:
            raise RenderError("augment_unreadable", f"contrast {contrast:.1f} < {cfg.min_contrast}", contrast=contrast)
        kept = float((image[core] < threshold).mean())
        if kept < cfg.min_ink_kept:
            raise RenderError("augment_unreadable", f"only {kept:.0%} of the ink is still dark", kept=kept)
