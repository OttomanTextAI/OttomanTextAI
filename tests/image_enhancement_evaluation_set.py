"""
Independent synthetic evaluation pages (stage 5).

These pages are NOT used to choose methods or parameters: the development
probes in image_enhancement_fixtures.py are. They only measure the result
of choices made elsewhere, so they must not be tuned on. They differ from
the development probes in every respect that can be randomised:

  page size       520..760 x 680..980 (development probes: 480 x 640)
  layout          margins, line spacing, stroke width, word widths, baseline
                  wobble, kashida words and the faint area vary per page
  paper           tint, texture, noise, direction and amount of uneven light
  degradations    number, place, size, colour and rim of stains; strength,
                  blur and offset of bleed-through; number and place of folds
  headings        none, or one in red, blue, green or faded orange

Each page has a kind that sets the ranges it is drawn from (it is not the
"right" profile: which profile is best is measured):

  printed_clean     dark even print, little noise
  printed_degraded  print with stains, bleed-through, folds, uneven light
  delicate          thin low-contrast strokes, faint areas, light noise
  manuscript        varying strokes, wobbly baselines, coloured headings,
                    stains and bleed-through

Seeds are fixed (EVALUATION_SEED + index), so every page is the same on
every machine; rotation uses the NumPy rotation of the fixtures.

development_page() draws pages from the same ranges with other seeds
(DEVELOPMENT_SEED + index). Those may be used to set parameters (for
example the auto quality score); the evaluation pages may not. The two
seed ranges do not overlap.
"""

from __future__ import annotations

from functools import lru_cache

import cv2
import numpy as np

import image_enhancement_fixtures as fixtures

EVALUATION_SEED = 90_000
DEVELOPMENT_SEED = 50_000
KINDS = ("printed_clean", "printed_degraded", "delicate", "manuscript")
PAGES_PER_KIND = 5

HEADING_COLOURS = {
    "red": (40.0, 42.0, 170.0),
    "blue": (150.0, 70.0, 40.0),
    "green": (70.0, 120.0, 40.0),
    "orange": (90.0, 160.0, 225.0),
}


def page_ids(pages_per_kind: int = PAGES_PER_KIND) -> list[int]:
    """Indexes of the evaluation pages; kinds alternate."""
    return list(range(pages_per_kind * len(KINDS)))


def kind_of(index: int) -> str:
    return KINDS[index % len(KINDS)]


def _spec(index: int, seed_base: int = EVALUATION_SEED) -> dict:
    rng = np.random.default_rng(seed_base + index)
    kind = kind_of(index)
    height = int(rng.integers(520, 761))
    width = int(rng.integers(680, 981))
    spec = {
        "kind": kind,
        "shape": (height, width),
        "colour": bool(rng.random() < 0.8),
        "paper": tuple(float(v) for v in np.array([200.0, 226.0, 236.0]) + rng.uniform(-14, 10, 3)),
        "texture": float(rng.uniform(1.5, 6.0)),
        "noise": float(rng.uniform(1.5, 4.0)),
        "light": float(rng.uniform(0, 40)),
        "light_angle": float(rng.uniform(0, 2 * np.pi)),
        "stroke": int(rng.integers(2, 4)),
        "stroke_jitter": 0,
        "wobble": 0.0,
        "line_gap": int(rng.integers(36, 53)),
        "ink": float(rng.uniform(25, 55)),
        "faint": None,
        "stains": [],
        "bleed": None,
        "folds": [],
        "heading": None,
        "kashida": bool(rng.random() < 0.5),
    }
    if kind == "printed_clean":
        spec.update(light=float(rng.uniform(0, 20)), noise=float(rng.uniform(1.0, 2.5)))
    elif kind == "printed_degraded":
        spec["light"] = float(rng.uniform(30, 90))
        spec["stains"] = [_stain(rng, height, width) for _ in range(int(rng.integers(1, 4)))]
        spec["bleed"] = _bleed(rng, 0.25, 0.55)
        spec["folds"] = _folds(rng, height, width, int(rng.integers(1, 3)))
        spec["faint"] = float(rng.uniform(0.35, 0.5))
    elif kind == "delicate":
        spec.update(stroke=int(rng.integers(1, 3)), ink=float(rng.uniform(95, 140)),
                    noise=float(rng.uniform(2.0, 4.5)), light=float(rng.uniform(10, 60)))
        spec["faint"] = float(rng.uniform(0.45, 0.6))
        if rng.random() < 0.5:
            spec["bleed"] = _bleed(rng, 0.15, 0.3)
    else:  # manuscript
        spec.update(stroke=int(rng.integers(2, 5)), stroke_jitter=1, wobble=float(rng.uniform(1.0, 3.0)),
                    ink=float(rng.uniform(30, 70)), light=float(rng.uniform(10, 70)))
        spec["stains"] = [_stain(rng, height, width) for _ in range(int(rng.integers(0, 3)))]
        spec["bleed"] = _bleed(rng, 0.2, 0.5) if rng.random() < 0.7 else None
        spec["heading"] = str(rng.choice(list(HEADING_COLOURS)))
        spec["faint"] = float(rng.uniform(0.35, 0.55)) if rng.random() < 0.5 else None
    if kind != "manuscript" and rng.random() < 0.35:
        spec["heading"] = str(rng.choice(list(HEADING_COLOURS)))
    spec["seed"] = int(rng.integers(0, 2**31 - 1))
    return spec


def _stain(rng, height, width):
    return {
        "kind": str(rng.choice(["brown", "yellow"])),
        "cx": float(rng.uniform(0.15, 0.85) * width),
        "cy": float(rng.uniform(0.2, 0.85) * height),
        "radius": float(rng.uniform(25, 110)),
        "rim": float(rng.choice([0.0, 0.0, 0.4, 0.6])),
        "strength": float(rng.uniform(0.55, 0.9)),
    }


def _bleed(rng, low, high):
    return {"strength": float(rng.uniform(low, high)), "blur": float(rng.uniform(1.2, 2.4)),
            "shift": (int(rng.integers(-25, 26)), int(rng.integers(-30, 31)))}


def _folds(rng, height, width, count):
    folds = []
    for _ in range(count):
        if rng.random() < 0.5:
            folds.append(("h", int(rng.integers(int(0.25 * height), int(0.8 * height)))))
        else:
            folds.append(("v", int(rng.integers(int(0.25 * width), int(0.75 * width)))))
    return folds


def _text(spec, rng):
    height, width = spec["shape"]
    text = np.zeros((height, width), np.float32)
    masks = {"dots": [], "kashida": []}
    top = 70 if spec["heading"] is None else 105
    left, right = int(rng.integers(30, 70)), width - int(rng.integers(30, 70))
    line_index = 0
    for y in range(top, height - 40, spec["line_gap"]):
        x = right
        word_index = 0
        while x > left + 30:
            offset = int(round(rng.normal(0, spec["wobble"]))) if spec["wobble"] else 0
            stroke = max(1, spec["stroke"] + (int(rng.integers(-1, 2)) if spec["stroke_jitter"] else 0))
            if spec["kashida"] and line_index % 3 == 1 and word_index == 1:
                word_width = int(rng.integers(120, 200))
                if x - word_width < left:
                    break
                fixtures._kashida_word(text, x, y + offset, word_width, 1.0, rng, stroke=stroke, masks=masks)
            else:
                word_width = int(rng.integers(28, 85))
                if x - word_width < left:
                    break
                fixtures._word(text, x, y + offset, word_width, 1.0, rng, stroke=stroke, masks=masks)
            x -= word_width + int(rng.integers(9, 19))
            word_index += 1
        line_index += 1
    text_mask = text > 0.5
    faint = np.zeros_like(text_mask)
    if spec["faint"] is not None:
        y0 = int(rng.integers(top + spec["line_gap"], max(top + spec["line_gap"] + 1, height - 2 * spec["line_gap"])))
        x0 = int(rng.integers(left, max(left + 1, right - 260)))
        faint[y0 - 30:y0 + spec["line_gap"] + 15, x0:x0 + int(rng.integers(180, 320))] = True
        faint &= text_mask
    heading = np.zeros_like(text_mask)
    if spec["heading"] is not None:
        layer = np.zeros((height, width), np.float32)
        x = right - int(rng.integers(0, 120))
        stop = x - int(rng.integers(180, 330))
        while x > max(stop, left + 40):
            word_width = int(rng.integers(40, 75))
            fixtures._word(layer, x, 58, word_width, 1.0, rng, stroke=spec["stroke"] + 1)
            x -= word_width + 14
        heading = layer > 0.5
    return text_mask, faint, heading, masks


@lru_cache(maxsize=None)
def _page(index: int, scale: float, seed_base: int = EVALUATION_SEED):
    spec = _spec(index, seed_base)
    rng = np.random.default_rng(spec["seed"])
    height, width = spec["shape"]
    text, faint, heading, masks = _text(spec, rng)

    stain_fields = []
    for stain in spec["stains"]:
        field = fixtures._irregular_stain((height, width), stain["cx"], stain["cy"], stain["radius"], rng,
                                          rim=stain["rim"])
        stain_fields.append((stain["kind"], field, stain["strength"]))
    bleed_field = np.zeros((height, width), np.float32)
    if spec["bleed"] is not None:
        back_rng = np.random.default_rng(spec["seed"] + 1)
        back = np.zeros((height, width), np.float32)
        fixtures._text_block(back, back_rng, ink=1.0, top=70, line_gap=spec["line_gap"], stroke=spec["stroke"])
        back = np.roll(back[:, ::-1], spec["bleed"]["shift"], axis=(0, 1))
        bleed_field = cv2.GaussianBlur(back, (0, 0), spec["bleed"]["blur"]) * spec["bleed"]["strength"]
    fold_mask = np.zeros((height, width), bool)
    for direction, position in spec["folds"]:
        if direction == "h":
            fold_mask[position:position + 2, :] = True
        else:
            fold_mask[:, position:position + 2] = True

    def resize(layer):
        if scale == 1:
            return layer
        return cv2.resize(layer, (int(round(width * scale)), int(round(height * scale))),
                          interpolation=cv2.INTER_LINEAR)

    text_s, faint_s, heading_s, fold_s = (fixtures._scaled_mask(m, scale) for m in (text, faint, heading, fold_mask))
    bleed_s = resize(bleed_field)
    shape = text_s.shape
    page = np.stack([fixtures._paper(shape, level, rng, texture=spec["texture"]) for level in spec["paper"]], axis=2)
    stain_density = np.zeros(shape, np.float32)
    for kind, field, strength in stain_fields:
        field = resize(field)
        page *= 1.0 - (field * strength)[:, :, None] * np.asarray(fixtures.STAIN_ABSORPTION[kind], np.float32)
        stain_density = np.maximum(stain_density, field * strength)
    page *= 1.0 - bleed_s[:, :, None] * np.asarray(fixtures.BLEED_ABSORPTION, np.float32)
    page[fold_s] *= 0.62
    ink_bgr = (spec["ink"], spec["ink"] * 0.95, spec["ink"] * 1.1)

    def lay(mask, colour, alpha_scale=1.0):
        alpha = cv2.GaussianBlur(mask.astype(np.float32), (0, 0), 0.7 * max(1.0, scale)) * alpha_scale
        page[:] = page * (1.0 - alpha[:, :, None]) + alpha[:, :, None] * np.asarray(colour, np.float32)

    lay(text_s & ~faint_s, ink_bgr)
    if spec["faint"] is not None:
        lay(faint_s, ink_bgr, alpha_scale=spec["faint"])
    if spec["heading"] is not None:
        lay(heading_s, HEADING_COLOURS[spec["heading"]])
    ys, xs = np.mgrid[0:shape[0], 0:shape[1]].astype(np.float32)
    direction = np.cos(spec["light_angle"]) * xs / shape[1] + np.sin(spec["light_angle"]) * ys / shape[0]
    direction -= direction.min()
    page -= (spec["light"] * direction / max(float(direction.max()), 1e-6))[:, :, None]
    page += rng.normal(0.0, spec["noise"], page.shape).astype(np.float32)
    image = np.clip(np.rint(page), 0, 255).astype(np.uint8)
    if not spec["colour"]:
        image = cv2.cvtColor(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)

    ink = text_s | heading_s
    distance = cv2.distanceTransform((~ink).astype(np.uint8), cv2.DIST_L2, 3)
    paper = distance > 3
    truth = {
        "ink": ink, "text": text_s, "faint": faint_s, "heading": heading_s,
        "dots": [(int(round(cx * scale)), int(round(cy * scale)), r * scale) for cx, cy, r in masks["dots"]],
        "kashida": [tuple(int(round(v * scale)) for v in box) for box in masks["kashida"]],
        "stains": paper & (stain_density > 0.15) & ~(bleed_s > 0.08) & ~fold_s,
        "bleed": paper & (bleed_s > 0.12) & ~fold_s,
        "folds": paper & fold_s,
        "plain_paper": paper & (stain_density <= 0.05) & (bleed_s <= 0.03) & ~fold_s,
    }
    for array in [image] + [v for v in truth.values() if isinstance(v, np.ndarray)]:
        array.setflags(write=False)
    return image, truth, spec


def evaluation_page(index: int, scale: float = 1.0):
    """(image BGR uint8, truth masks, spec) of one evaluation page; arrays are read-only."""
    return _page(int(index), float(scale), EVALUATION_SEED)


def development_page(index: int, scale: float = 1.0):
    """A page from the same ranges with a development seed (may be used for tuning)."""
    return _page(int(index), float(scale), DEVELOPMENT_SEED)


def skewed_evaluation_page(index: int, angle: float, scale: float = 1.0):
    """An evaluation page turned by `angle` degrees (truth stays straight: compare after registration)."""
    image, truth, spec = evaluation_page(index, scale)
    paper = int(np.median(image))
    return fixtures._rotate(np.array(image), angle, paper), truth, spec
