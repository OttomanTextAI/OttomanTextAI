"""
Deterministic synthetic document images for image-enhancement tests.

Every image is drawn from a fixed seed with NumPy and OpenCV drawing
primitives (lines, circles, ellipses, rectangles), so no local data file is
needed. The "words" imitate Arabic-script printed text: a baseline stroke,
vertical teeth, small loops and dots/harakat above and below the line.

Two kinds of fixture:
  documents()  page-like images used for golden-output regression tests
  probes       images with ground-truth masks used to measure known quality
               issues (dot loss, thick-stroke hollowing, thin-line loss,
               deskew cropping)

The drawing code must not change once golden outputs are recorded: a
change here changes the inputs, not the pipeline. FIXTURE_VERSION is
stored with the golden files and checked by the tests.
"""

from __future__ import annotations

import math

import cv2
import numpy as np

FIXTURE_VERSION = 1

PAGE_SIZE = (480, 640)  # height, width (below 1000 px: upscaling profiles upscale)


# ---------------------------------------------------------------------------
# drawing helpers
# ---------------------------------------------------------------------------

def _paper(shape, level, rng, texture=0.0):
    height, width = shape
    paper = np.full((height, width), float(level), np.float32)
    if texture:
        small = rng.normal(0.0, 1.0, (max(2, height // 24), max(2, width // 24))).astype(np.float32)
        field = cv2.resize(small, (width, height), interpolation=cv2.INTER_CUBIC)
        paper += texture * field
    return paper


def _word(canvas, x, y, width, ink, rng, stroke=3, masks=None, dot_radius=None):
    """Draw one RTL-looking word ending at x (right edge), baseline y."""
    left = x - width
    cv2.line(canvas, (left, y), (x, y), ink, stroke)
    position = x - int(rng.integers(4, 9))
    while position > left + 4:
        kind = int(rng.integers(0, 4))
        if kind == 0:   # tooth
            height = int(rng.integers(6, 12))
            cv2.line(canvas, (position, y), (position, y - height), ink, stroke)
        elif kind == 1:  # tall letter (alef / lam)
            height = int(rng.integers(16, 24))
            cv2.line(canvas, (position, y), (position, y - height), ink, stroke)
        elif kind == 2:  # loop (mim / waw)
            cv2.circle(canvas, (position, y - 5), 4, ink, max(1, stroke - 1))
        else:            # descender
            cv2.ellipse(canvas, (position - 4, y + 4), (6, 6), 0, 0, 180, ink, max(1, stroke - 1))
        if rng.random() < 0.45:  # dot / haraka above or below
            radius = dot_radius if dot_radius is not None else float(rng.choice([1.5, 2.0, 2.5]))
            above = rng.random() < 0.7
            cy = y - int(rng.integers(26, 31)) if above else y + int(rng.integers(12, 16))
            cx = position + int(rng.integers(-2, 3))
            cv2.circle(canvas, (cx, cy), int(round(radius)), ink, -1)
            if masks is not None:
                masks["dots"].append((cx, cy, radius))
        position -= int(rng.integers(7, 13))


def _text_block(canvas, rng, ink, top=60, bottom=None, left=40, right=None, line_gap=44,
                stroke=3, masks=None, dot_radius=None):
    height, width = canvas.shape[:2]
    bottom = height - 50 if bottom is None else bottom
    right = width - 40 if right is None else right
    y = top
    while y < bottom:
        x = right
        while x > left + 30:
            word_width = int(rng.integers(30, 80))
            if x - word_width < left:
                break
            _word(canvas, x, y, word_width, ink, rng, stroke=stroke, masks=masks, dot_radius=dot_radius)
            x -= word_width + int(rng.integers(10, 18))
        y += line_gap


def _rotate(image, angle, fill):
    """
    Rotate about the centre with bilinear interpolation, in NumPy only.

    cv2.warpAffine gives slightly different pixels across OpenCV versions;
    fixture inputs must be identical everywhere, so rotation is done here.
    Positive angles turn counter-clockwise (as cv2.getRotationMatrix2D).
    """
    height, width = image.shape[:2]
    theta = math.radians(angle)
    cos, sin = math.cos(theta), math.sin(theta)
    cx, cy = (width - 1) / 2.0, (height - 1) / 2.0
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float64)
    # inverse mapping: output pixel -> source position
    sx = cos * (xs - cx) - sin * (ys - cy) + cx
    sy = sin * (xs - cx) + cos * (ys - cy) + cy
    x0, y0 = np.floor(sx).astype(np.int64), np.floor(sy).astype(np.int64)
    fx, fy = sx - x0, sy - y0
    source = image.astype(np.float64)
    if source.ndim == 2:
        source = source[:, :, None]
    out = np.zeros((height, width, source.shape[2]), np.float64)
    for dy, wy in ((0, 1 - fy), (1, fy)):
        for dx, wx in ((0, 1 - fx), (1, fx)):
            px, py = x0 + dx, y0 + dy
            inside = (px >= 0) & (px < width) & (py >= 0) & (py < height)
            values = np.where(inside[:, :, None], source[np.clip(py, 0, height - 1), np.clip(px, 0, width - 1)],
                              float(fill))
            out += (wx * wy)[:, :, None] * values
    out = np.clip(np.rint(out), 0, 255).astype(np.uint8)
    return out[:, :, 0] if image.ndim == 2 else out


def _to_bgr(gray, tint=(1.0, 1.0, 1.0)):
    gray = np.clip(gray, 0, 255).astype(np.float32)
    bgr = np.stack([gray * tint[0], gray * tint[1], gray * tint[2]], axis=2)
    return np.clip(np.rint(bgr), 0, 255).astype(np.uint8)


def _finish(gray, rng, noise=0.0, tint=(1.0, 1.0, 1.0)):
    if noise:
        gray = gray + rng.normal(0.0, noise, gray.shape).astype(np.float32)
    return _to_bgr(gray, tint)


# ---------------------------------------------------------------------------
# page fixtures (golden outputs)
# ---------------------------------------------------------------------------

def printed_clean():
    rng = np.random.default_rng(101)
    page = _paper(PAGE_SIZE, 238, rng, texture=2.0)
    _text_block(page, rng, ink=25.0)
    return _finish(page, rng, noise=3.0)


def printed_degraded():
    rng = np.random.default_rng(202)
    page = _paper(PAGE_SIZE, 215, rng, texture=6.0)
    _text_block(page, rng, ink=70.0)
    height, width = PAGE_SIZE
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
    page -= 35.0 * (xs / width) * (ys / height)                          # uneven illumination
    for cx, cy, radius in ((180, 150, 45), (470, 330, 60)):              # stains
        page -= 30.0 * np.exp(-(((xs - cx) ** 2 + (ys - cy) ** 2) / (2.0 * radius ** 2)))
    cv2.line(page, (width // 2, 0), (width // 2, height - 1), 150.0, 2)  # fold line
    return _finish(page, rng, noise=7.0)


def faint():
    rng = np.random.default_rng(303)
    page = _paper(PAGE_SIZE, 205, rng, texture=3.0)
    _text_block(page, rng, ink=150.0, stroke=2)
    return _finish(page, rng, noise=4.0)


def manuscript():
    rng = np.random.default_rng(404)
    page = _paper(PAGE_SIZE, 222, rng, texture=8.0)
    height, width = PAGE_SIZE
    y = 70
    while y < height - 50:
        x = width - 50
        while x > 90:
            length = int(rng.integers(40, 110))
            thickness = int(rng.integers(3, 7))
            cv2.ellipse(page, (x - length // 2, y), (length // 2, int(rng.integers(6, 14))), 0,
                        180, 360, 60.0, thickness)
            for _ in range(int(rng.integers(1, 4))):
                cx = x - int(rng.integers(5, max(6, length - 5)))
                cv2.line(page, (cx, y), (cx + int(rng.integers(-6, 7)), y - int(rng.integers(12, 26))),
                         60.0, thickness)
            if rng.random() < 0.5:
                cv2.circle(page, (x - length // 3, y - 28), 3, 60.0, -1)
            x -= length + int(rng.integers(14, 24))
        y += 52
    return _finish(page, rng, noise=5.0, tint=(0.82, 0.93, 1.0))  # yellowish paper (BGR)


def skewed():
    return _rotate(printed_clean(), 4.0, fill=238)


DOCUMENTS = {
    "printed_clean": printed_clean,
    "printed_degraded": printed_degraded,
    "faint": faint,
    "manuscript": manuscript,
    "skewed": skewed,
}


def documents():
    return {name: build() for name, build in DOCUMENTS.items()}


# ---------------------------------------------------------------------------
# probe fixtures (ground truth for quality measurements)
# ---------------------------------------------------------------------------

def dot_probe(radius, ink=30.0, background=236.0, seed=11):
    """Text lines whose dots all have the given radius; masks['dots'] lists them."""
    rng = np.random.default_rng(seed)
    page = _paper(PAGE_SIZE, background, rng, texture=1.5)
    masks = {"dots": []}
    _text_block(page, rng, ink=ink, masks=masks, dot_radius=radius)
    return _finish(page, rng, noise=2.0), masks


def thick_stroke_probe(widths=(4, 8, 16, 24, 40), ink=30.0, background=236.0, seed=12):
    """
    Short filled strokes of different widths plus some text.

    Strokes are at most 100 px long, well below the long-line limits of the
    fold/line removers (18 % of the width), so only stroke width matters.
    """
    rng = np.random.default_rng(seed)
    page = _paper(PAGE_SIZE, background, rng, texture=1.5)
    _text_block(page, rng, ink=ink, top=330, bottom=440)
    bars = []
    x = 40
    for width in widths:
        length = min(100, max(40, 3 * width))
        y0 = 60
        page[y0:y0 + width, x:x + length] = ink
        bars.append((x, y0, x + length, y0 + width))
        x += length + 30
    return _finish(page, rng, noise=2.0), {"bars": bars}


def thin_line_probe(ink_levels=(30.0, 110.0, 160.0), thicknesses=(1, 2), background=236.0, seed=13):
    """Short thin lines (hairlines, as in fine pen strokes) next to normal text."""
    rng = np.random.default_rng(seed)
    page = _paper(PAGE_SIZE, background, rng, texture=1.5)
    _text_block(page, rng, ink=30.0, top=330, bottom=440)
    lines = []
    y = 40
    for ink in ink_levels:
        for thickness in thicknesses:
            x0, x1 = 140, 200   # 60 px: far below the long-line limits
            page[y:y + thickness, x0:x1] = ink
            lines.append({"box": (x0, y, x1, y + thickness), "ink": ink, "thickness": thickness})
            y += 30
    return _finish(page, rng, noise=1.5), {"lines": lines}


def skew_probe(angle, background=238.0, seed=14):
    """
    A tightly cropped photo of a skewed page: text runs into the image corners.

    A taller page (text block with left/right margins) is rotated by angle
    degrees and centre-cropped to PAGE_SIZE, so the crop holds skewed text
    up to its top and bottom corners. Rotating it back on a canvas of the
    same size cannot keep the corner text.
    """
    rng = np.random.default_rng(seed)
    height, width = PAGE_SIZE
    big = (int(height * 1.5), width)
    page = _paper(big, background, rng, texture=1.0)
    _text_block(page, rng, ink=25.0, top=30, bottom=big[0] - 20, left=50, right=width - 50, line_gap=44)
    rotated = _rotate(_finish(page, rng, noise=2.0), angle, fill=background)
    top = (big[0] - height) // 2
    return rotated[top:top + height]


def text_mask(seed, stroke=3, dot_radius=None):
    """Ground-truth text layer (True = ink) and the dot list, drawn on PAGE_SIZE."""
    rng = np.random.default_rng(seed)
    layer = np.zeros(PAGE_SIZE, np.float32)
    masks = {"dots": []}
    _text_block(layer, rng, ink=1.0, stroke=stroke, masks=masks, dot_radius=dot_radius)
    return layer > 0.5, masks


def compose(mask, ink, background, seed, texture=0.0, noise=0.0, illumination=0.0, stains=()):
    """Page from a ground-truth mask with the given degradations."""
    rng = np.random.default_rng(seed)
    page = _paper(mask.shape, background, rng, texture=texture)
    page[mask] = ink
    height, width = mask.shape
    if illumination or stains:
        ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
        page -= illumination * (xs / width) * (ys / height)
        for cx, cy, radius, depth in stains:
            page -= depth * np.exp(-(((xs - cx) ** 2 + (ys - cy) ** 2) / (2.0 * radius ** 2)))
    return _finish(page, rng, noise=noise)


AUTO_PROBES = {
    # name: (stroke, compose kwargs)
    "clean": (3, dict(ink=25.0, background=238.0, texture=2.0, noise=3.0)),
    "low_contrast": (3, dict(ink=150.0, background=205.0, texture=3.0, noise=4.0)),
    "degraded": (3, dict(ink=70.0, background=215.0, texture=6.0, noise=7.0, illumination=35.0,
                         stains=((180, 150, 45, 30.0), (470, 330, 60, 30.0)))),
    "thin_strokes": (1, dict(ink=60.0, background=225.0, texture=2.0, noise=3.0)),
    # strong shading across the page (photo with a shadow): one global
    # threshold cannot separate ink from paper on both sides
    "shadow": (3, dict(ink=40.0, background=225.0, texture=2.0, noise=3.0, illumination=150.0)),
}


def auto_probe(name, seed=21):
    """(image, ground-truth mask) for auto-profile experiments."""
    stroke, kwargs = AUTO_PROBES[name]
    mask, _ = text_mask(seed, stroke=stroke)
    return compose(mask, seed=seed + 1, **kwargs), mask


def ink_mask(image, threshold=128):
    """Dark pixels of a (BGR or grey) image or of a binary output."""
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return gray < threshold


# ---------------------------------------------------------------------------
# probes for comparing algorithm alternatives (stage 2)
#
# Added after the golden recording; they are not golden inputs. Size,
# stroke width, contrast and noise are parameters, so the same page can be
# measured at several resolutions and degradation levels.
# ---------------------------------------------------------------------------

def _scaled_mask(mask, scale):
    if scale == 1:
        return mask
    height, width = mask.shape
    size = (int(round(width * scale)), int(round(height * scale)))
    return cv2.resize(mask.astype(np.float32), size, interpolation=cv2.INTER_LINEAR) > 0.5


def speckle_probe(dot_radius=2.0, stroke=3, ink=30.0, background=236.0, noise_count=160,
                  noise_sigma=2.0, scale=1.0, illumination=0.0, seed=31):
    """
    Text with dots/harakat plus small noise specks at known positions.

    Specks keep at least 4 px (scaled) away from text. Each speck is
    recorded with its radius, ink level class ("dark": like text, "mid":
    halfway to paper) and whether it is "near" text (within 30 px, scaled:
    between words or lines) or "far" (margins). Returns
    (image, {"text": mask, "dots": [...], "noise": [...]}).
    """
    rng = np.random.default_rng(seed)
    base_mask, masks = text_mask(seed, stroke=stroke, dot_radius=dot_radius)
    mask = _scaled_mask(base_mask, scale)
    dots = [(int(round(cx * scale)), int(round(cy * scale)), r * scale) for cx, cy, r in masks["dots"]]
    height, width = mask.shape

    page = _paper(mask.shape, background, rng, texture=1.5)
    page[mask] = ink
    distance = cv2.distanceTransform((~mask).astype(np.uint8), cv2.DIST_L2, 3)
    noise = []
    attempts = 0
    while len(noise) < noise_count and attempts < noise_count * 50:
        attempts += 1
        cx, cy = int(rng.integers(3, width - 3)), int(rng.integers(3, height - 3))
        radius = float(rng.choice([0.5, 1.0, 1.5])) * scale
        if distance[cy, cx] < 4 * scale + radius + 1:
            continue
        if any(abs(cx - x) < 6 * scale and abs(cy - y) < 6 * scale for x, y, *_ in noise):
            continue
        level = "dark" if rng.random() < 0.5 else "mid"
        value = ink if level == "dark" else ink + 0.45 * (background - ink)
        if radius < 1:
            page[cy, cx] = value
        else:
            cv2.circle(page, (cx, cy), int(round(radius)), value, -1)
        noise.append((cx, cy, radius, level, "near" if distance[cy, cx] <= 30 * scale else "far"))

    if illumination:
        ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
        page -= illumination * (xs / width) * (ys / height)
    image = _finish(page, rng, noise=noise_sigma)
    return image, {"text": mask, "dots": dots, "noise": noise}


def illumination_probe(illumination=80.0, stroke=3, ink=40.0, background=225.0, noise_sigma=3.0,
                       scale=1.0, stains=True, bars=True, seed=41):
    """
    Text under uneven illumination and stains, with thick strokes.

    Returns (image, {"text": ink mask, "paper": paper mask,
    "bars": [(x0, y0, x1, y1), ...]}) for background-normalization tests:
    flat paper after normalization, kept ink, filled thick strokes.
    """
    rng = np.random.default_rng(seed)
    base_mask, _ = text_mask(seed, stroke=stroke)
    base_mask = base_mask.copy()
    bar_boxes = []
    if bars:
        base_mask[:150] = False      # top band: thick strokes only
        x = 40
        for bar_width in (8, 16, 24, 40):
            length = min(100, max(40, 3 * bar_width))
            base_mask[60:60 + bar_width, x:x + length] = True
            bar_boxes.append((x, 60, x + length, 60 + bar_width))
            x += length + 30
    mask = _scaled_mask(base_mask, scale)
    bar_boxes = [tuple(int(round(v * scale)) for v in box) for box in bar_boxes]
    height, width = mask.shape
    page = _paper(mask.shape, background, rng, texture=2.0)
    page[mask] = ink
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
    page -= illumination * (xs / width) * (ys / height)
    if stains:
        for cx, cy, radius, depth in ((0.3, 0.6, 0.09, 35.0), (0.75, 0.35, 0.12, 30.0)):
            page -= depth * np.exp(-(((xs - cx * width) ** 2 + (ys - cy * height) ** 2)
                                     / (2.0 * (radius * width) ** 2)))
    image = _finish(page, rng, noise=noise_sigma)
    distance = cv2.distanceTransform((~mask).astype(np.uint8), cv2.DIST_L2, 3)
    return image, {"text": mask, "paper": distance > 3, "bars": bar_boxes}


# ---------------------------------------------------------------------------
# probes for deskew and threshold alternatives (stage 3)
# ---------------------------------------------------------------------------

def skew_page(angle, scale=1.0, ink=25.0, background=238.0, stroke=3, crop=True, seed=14):
    """
    Skewed page with a known angle at several resolutions and contrasts.

    crop=True: a taller page is rotated and centre-cropped (text runs into
    the corners, as skew_probe); crop=False: a page with margins rotated
    on its own canvas. Returns the image; positive angles turn
    counter-clockwise, so the correct deskew rotation is -angle.
    """
    rng = np.random.default_rng(seed)
    height, width = PAGE_SIZE
    big = (int(height * 1.5), width) if crop else PAGE_SIZE
    layer = np.zeros(big, np.float32)
    _text_block(layer, rng, ink=1.0, top=30 if crop else 60, bottom=big[0] - (20 if crop else 50),
                left=50, right=width - 50, line_gap=44, stroke=stroke)
    mask = _scaled_mask(layer > 0.5, scale)
    page = _paper(mask.shape, background, rng, texture=1.0)
    page[mask] = ink
    image = _rotate(_finish(page, rng, noise=2.0), angle, fill=background)
    if crop:
        out_h = int(round(height * scale))
        top = (image.shape[0] - out_h) // 2
        image = image[top:top + out_h]
    return image


def threshold_probe(scale=1.0, stroke=3, ink=40.0, background=225.0, illumination=60.0, texture=4.0,
                    noise_sigma=3.0, stains=True, seed=51):
    """
    One page with every structure a threshold must keep or reject.

      top band     filled strokes 8, 16, 24, 40 px wide          truth["bars"]
      line band    60 px lines, 1 and 2 px thick, at full, 60 % and 37 %
                   of the ink-paper contrast                     truth["lines"]
      text block   words with dots / harakat                     truth["dots"]
      paper        texture, stains without ink (darkening up to 40 grey
                   levels), uneven illumination                  truth["paper"], truth["stains"]

    truth["ink"] is the union of all ink. Sizes scale with `scale`.
    """
    rng = np.random.default_rng(seed)
    text, masks = text_mask(seed, stroke=stroke)
    text = text.copy()
    text[:180] = False
    dots = [(cx, cy, r) for cx, cy, r in masks["dots"] if cy >= 186]
    bars_mask = np.zeros(PAGE_SIZE, bool)
    bars, x = [], 40
    for width in (8, 16, 24, 40):
        length = min(100, max(40, 3 * width))
        bars_mask[30:30 + width, x:x + length] = True
        bars.append((x, 30, x + length, 30 + width))
        x += length + 30
    lines, line_masks = [], []
    y = 110
    for share in (1.0, 0.6, 0.37):
        x0 = 60
        for thickness in (1, 2):
            line = np.zeros(PAGE_SIZE, bool)
            line[y:y + thickness, x0:x0 + 60] = True
            line_masks.append((share, line))
            lines.append({"box": (x0, y, x0 + 60, y + thickness), "contrast": share, "thickness": thickness})
            x0 += 90
        y += 20

    def scaled(m):
        return _scaled_mask(m, scale)

    def box(b):
        return tuple(int(round(v * scale)) for v in b)

    text_s, bars_s = scaled(text), scaled(bars_mask)
    shape = text_s.shape
    page = _paper(shape, background, rng, texture=texture)
    page[text_s | bars_s] = ink
    all_ink = text_s | bars_s
    for share, line in line_masks:
        line_s = scaled(line)
        page[line_s] = background - share * (background - ink)
        all_ink |= line_s
    height, width = shape
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
    stain_depth = np.zeros(shape, np.float32)
    if stains:
        for cx, cy, radius, depth in ((0.78, 0.25, 0.06, 40.0), (0.3, 0.7, 0.08, 35.0), (0.7, 0.75, 0.05, 40.0)):
            stain_depth += depth * np.exp(-(((xs - cx * width) ** 2 + (ys - cy * height) ** 2)
                                            / (2.0 * (radius * width) ** 2)))
    page -= stain_depth + illumination * (xs / width) * (ys / height)
    image = _finish(page, rng, noise=noise_sigma)
    distance = cv2.distanceTransform((~all_ink).astype(np.uint8), cv2.DIST_L2, 3)
    paper = distance > 3
    return image, {
        "ink": all_ink, "text": text_s, "paper": paper, "stains": paper & (stain_depth > 12),
        "dots": [(int(round(cx * scale)), int(round(cy * scale)), r * scale) for cx, cy, r in dots],
        "bars": [box(b) for b in bars],
        "lines": [{**line, "box": box(line["box"])} for line in lines],
    }


# ---------------------------------------------------------------------------
# probe for stain, bleed-through, fold-line and contrast alternatives (stage 4)
#
# Evaluation only, never training data. Every layer is drawn separately, so
# the clean ink mask and the mask of every degradation are known exactly.
# ---------------------------------------------------------------------------

PAPER_BGR = (200.0, 228.0, 238.0)          # cream paper
INK_BGR = (38.0, 36.0, 44.0)               # near-black ink
HEADING_BGR = {
    "red": (40.0, 45.0, 175.0),            # rubric heading, dark in luminance
    "orange": (130.0, 190.0, 250.0),       # faded heading, little luminance contrast
}
STAIN_ABSORPTION = {
    "yellow": (0.42, 0.16, 0.05),          # share of each channel absorbed at full density
    "brown": (0.50, 0.40, 0.28),
}
BLEED_ABSORPTION = (0.30, 0.26, 0.20)      # ink from the back seen through the paper


def _kashida_word(canvas, x, y, width, ink, rng, stroke=3, masks=None):
    """A word stretched by a long kashida: letters only near both ends of a long baseline."""
    left = x - width
    cv2.line(canvas, (left, y), (x, y), ink, stroke)
    for position in (x - 5, x - 14, left + 12, left + 4):
        height = int(rng.integers(8, 22))
        cv2.line(canvas, (position, y), (position, y - height), ink, stroke)
    cv2.circle(canvas, (left + 8, y - 28), 2, ink, -1)
    if masks is not None:
        masks["dots"].append((left + 8, y - 28, 2.0))
        masks["kashida"].append((left, y - stroke, x, y + stroke + 1))


def _degradation_text(seed, stroke=3):
    """Ground-truth layers of the front side: text, kashida words, faint words, headings."""
    rng = np.random.default_rng(seed)
    text = np.zeros(PAGE_SIZE, np.float32)
    masks = {"dots": [], "kashida": []}
    height, width = PAGE_SIZE
    for line_index, y in enumerate(range(110, height - 40, 44)):
        x = width - 40
        word_index = 0
        while x > 70:
            if line_index in (1, 4) and word_index == 1:
                word_width = 190 if line_index == 1 else 150
                if x - word_width < 40:
                    break
                _kashida_word(text, x, y, word_width, 1.0, rng, stroke=stroke, masks=masks)
            else:
                word_width = int(rng.integers(30, 80))
                if x - word_width < 40:
                    break
                _word(text, x, y, word_width, 1.0, rng, stroke=stroke, masks=masks)
            x -= word_width + int(rng.integers(10, 18))
            word_index += 1
    text_mask = text > 0.5
    faint = np.zeros(PAGE_SIZE, bool)
    faint[240:300, 40:260] = True               # two lines of faded words
    faint &= text_mask
    headings = {}
    for name, (x0, x1) in (("red", (360, 600)), ("orange", (60, 300))):
        layer = np.zeros(PAGE_SIZE, np.float32)
        x = x1
        while x > x0 + 30:
            word_width = int(rng.integers(40, 70))
            _word(layer, x, 52, word_width, 1.0, rng, stroke=stroke + 1)
            x -= word_width + 14
        headings[name] = layer > 0.5
    return text_mask, faint, headings, masks


def _irregular_stain(shape, cx, cy, radius, rng, rim=0.0):
    """Stain density 0..1: a blob with a ragged edge, optionally a darker tide-line rim."""
    height, width = shape
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
    angle = np.arctan2(ys - cy, xs - cx)
    edge = np.ones_like(angle)
    for harmonic in (2, 3, 5, 7):
        edge += rng.uniform(0.05, 0.14) * np.cos(harmonic * angle + rng.uniform(0, 2 * np.pi))
    distance = np.hypot(xs - cx, ys - cy) / (radius * edge)
    density = np.clip((1.15 - distance) / 0.35, 0.0, 1.0) ** 1.5
    density = cv2.GaussianBlur(density, (0, 0), 2.0)
    if rim:
        ring = np.exp(-((distance - 1.0) ** 2) / (2 * 0.025 ** 2)) * rim
        density = np.clip(density + ring, 0.0, 1.0)
    return density


def degradation_probe(colour=True, stains=True, bleed=True, folds=True, illumination=50.0, texture=4.0,
                      noise_sigma=2.5, bleed_strength=0.55, bleed_blur=1.8, bleed_shift=(9, -13), faint_share=0.35,
                      scale=1.0, seed=61):
    """
    Page with the degradations of stage 4 and a clean reference for each.

      text        words with dots / harakat, two kashida words, two lines of faded words
      headings    a dark red and a faded orange heading (little luminance contrast)
      stains      a large irregular brown stain with a tide-line rim, a yellow stain,
                  a small dark brown spot; real text runs through them
      bleed       mirrored text of another page, blurred and brownish; bleed_shift
                  (rows, columns) places it on the front lines (default) or
                  between them (e.g. (22, -13))
      folds       one horizontal and one vertical fold line across the whole page
      paper       texture, noise, uneven light

    colour=False gives the same page converted to grey (B = G = R), for
    methods that must not depend on colour. Returns (image, truth) where
    truth["ink"] is the clean ink mask (front text and headings) and the other
    masks mark paper pixels that must stay white.
    """
    rng = np.random.default_rng(seed)
    text, faint, headings, masks = _degradation_text(seed)
    height, width = PAGE_SIZE

    stain_fields = []
    if stains:
        stain_fields = [
            ("brown", _irregular_stain(PAGE_SIZE, 450, 300, 95, rng, rim=0.55), 0.85),
            ("yellow", _irregular_stain(PAGE_SIZE, 170, 360, 80, rng), 0.9),
            ("brown", _irregular_stain(PAGE_SIZE, 560, 140, 22, rng), 0.75),
        ]
    back, _ = text_mask(seed + 7)
    back = back[:, ::-1].astype(np.float32)
    back = np.roll(back, tuple(bleed_shift), axis=(0, 1))
    bleed_field = cv2.GaussianBlur(back, (0, 0), bleed_blur) * bleed_strength if bleed else np.zeros(PAGE_SIZE, np.float32)
    fold_mask = np.zeros(PAGE_SIZE, bool)
    if folds:
        fold_mask[245:247, :] = True
        fold_mask[:, 236:238] = True

    def resize(layer, interpolation=cv2.INTER_LINEAR):
        if scale == 1:
            return layer
        size = (int(round(width * scale)), int(round(height * scale)))
        return cv2.resize(layer, size, interpolation=interpolation)

    text_s, faint_s, fold_s = (_scaled_mask(m, scale) for m in (text, faint, fold_mask))
    headings_s = {name: _scaled_mask(m, scale) for name, m in headings.items()}
    bleed_s = resize(bleed_field)
    stains_s = [(kind, resize(field), strength) for kind, field, strength in stain_fields]
    shape = text_s.shape
    h_s, w_s = shape

    page = np.stack([_paper(shape, level, rng, texture=texture) for level in PAPER_BGR], axis=2)
    stain_density = np.zeros(shape, np.float32)
    for kind, field, strength in stains_s:
        absorb = np.asarray(STAIN_ABSORPTION[kind], np.float32)
        page *= 1.0 - (field * strength)[:, :, None] * absorb
        stain_density = np.maximum(stain_density, field * strength)
    page *= 1.0 - bleed_s[:, :, None] * np.asarray(BLEED_ABSORPTION, np.float32)
    if folds:
        page[fold_s] *= 0.62

    def lay(mask, colour_bgr, alpha_scale=1.0):
        alpha = cv2.GaussianBlur(mask.astype(np.float32), (0, 0), 0.7 * max(1.0, scale)) * alpha_scale
        page[:] = page * (1.0 - alpha[:, :, None]) + alpha[:, :, None] * np.asarray(colour_bgr, np.float32)

    lay(text_s & ~faint_s, INK_BGR)
    lay(faint_s, INK_BGR, alpha_scale=faint_share)
    for name, mask in headings_s.items():
        lay(mask, HEADING_BGR[name])

    ys, xs = np.mgrid[0:h_s, 0:w_s].astype(np.float32)
    page -= (illumination * (xs / w_s) * (ys / h_s))[:, :, None]
    page += rng.normal(0.0, noise_sigma, page.shape).astype(np.float32)
    image = np.clip(np.rint(page), 0, 255).astype(np.uint8)
    if not colour:
        image = cv2.cvtColor(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)

    heading_any = np.zeros(shape, bool)
    for mask in headings_s.values():
        heading_any |= mask
    ink = text_s | heading_any
    distance = cv2.distanceTransform((~ink).astype(np.uint8), cv2.DIST_L2, 3)
    paper = distance > 3
    return image, {
        "ink": ink, "text": text_s, "faint": faint_s, "headings": headings_s,
        "dots": [(int(round(cx * scale)), int(round(cy * scale)), r * scale) for cx, cy, r in masks["dots"]],
        "kashida": [tuple(int(round(v * scale)) for v in b) for b in masks["kashida"]],
        "paper": paper,
        "stains": paper & (stain_density > 0.15) & ~(bleed_s > 0.08) & ~fold_s,
        "bleed": paper & (bleed_s > 0.12) & ~fold_s,
        "folds": paper & fold_s,
        "plain_paper": paper & (stain_density <= 0.05) & (bleed_s <= 0.03) & ~fold_s,
    }
