"""
Context-aware speckle removal for binary document images.

remove_isolated_speckles_v4() removes every component up to a fixed area
that does not touch the protected text mask. Dots and harakat of Arabic
script lie just above or below the letters, often outside that mask, and
are removed with the noise.

remove_isolated_speckles_contextual() decides per small component with
measurements taken from the page itself:

  stroke width   2 * area / boundary of the large components; the area
                 limits scale with it, so the decision does not depend on
                 the scan resolution
  line height    area-weighted median height of the large components
                 (words count more than letter fragments)
  line geometry  text rows per vertical strip of the page; a candidate must
                 lie in (or within a margin of) a text row
  nearby text    large components inside an anisotropic window, taller than
                 wide, because diacritics sit above or below their letter
  shape          fill ratio and aspect ratio of dots and short strokes
  ink density    darkness of the component in the grey image before
                 thresholding, relative to the local text ink and the
                 local paper (so faint pages and faint regions keep their
                 own reference)

A small component is kept when it is not tiny, is about as dark as the
nearby text and either touches the protected text mask or lies near text
in a text row with a plausible dot/haraka shape. Everything else that is
small is removed: specks in margins, between lines away from letters, too
small for a dot, or clearly lighter than the ink - also inside the
protected mask, where v4 keeps every component.

It is an alternative to v4, selected with
speckle_removal_v4.method = "contextual"; the default stays "area" (v4).
"""

from __future__ import annotations

import cv2
import numpy as np

from src.image_enhancement.debug import debug_log
from src.image_enhancement.utils import validate_image

DEFAULT_CONTEXTUAL_PARAMETERS = {
    "reference_stroke_width": 4.0,
    "min_component_area": 3,
    "neighbourhood_width": 0.6,
    "neighbourhood_height": 1.1,
    "line_band_margin": 0.5,
    "min_fill_ratio": 0.3,
    "max_aspect_ratio": 4.0,
    "min_relative_darkness": 0.65,
}


def _odd(value: float, minimum: int = 3) -> int:
    size = max(minimum, int(round(value)))
    return size if size % 2 == 1 else size + 1


def estimate_stroke_width(foreground: np.ndarray) -> float | None:
    """
    Typical stroke width of a binary foreground (uint8, ink > 0).

    A stroke of width w and length L has area w*L and about 2*L boundary
    pixels, so w = 2 * area / boundary. Summed over the whole foreground
    this is dominated by the long strokes of letters. None without ink.
    """
    ink = (foreground > 0).astype(np.uint8)
    area = int(ink.sum())
    if area == 0:
        return None
    eroded = cv2.erode(ink, cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3)),
                       borderType=cv2.BORDER_CONSTANT, borderValue=0)
    boundary = int(np.count_nonzero(ink & (eroded == 0)))
    return float(2.0 * area / max(1, boundary))


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    order = np.argsort(values)
    cumulative = np.cumsum(weights[order])
    return float(values[order][np.searchsorted(cumulative, cumulative[-1] / 2.0)])


def _text_row_bands(body: np.ndarray, line_height: float, margin: float) -> np.ndarray:
    """
    Boolean map of text rows: per vertical strip, the rows that contain
    large-component ink, with small gaps closed and widened by a margin of
    the line height. Strips follow multi-column layouts and slight skew.
    """
    height, width = body.shape
    strip = max(32, int(round(6 * line_height)))
    gap = max(1, int(round(0.5 * line_height)))
    reach = max(1, int(round(margin * line_height)))
    bands = np.zeros_like(body, dtype=bool)
    for x0 in range(0, width, strip):
        x1 = min(width, x0 + strip)
        # neighbouring strips are included so a word near a strip edge counts
        rows = body[:, max(0, x0 - strip // 2):min(width, x1 + strip // 2)].any(axis=1)
        if not rows.any():
            continue
        rows = rows.astype(np.uint8)[:, None]
        rows = cv2.morphologyEx(rows, cv2.MORPH_CLOSE, np.ones((2 * gap + 1, 1), np.uint8))
        rows = cv2.dilate(rows, np.ones((2 * reach + 1, 1), np.uint8))
        bands[:, x0:x1] = rows[:, :1].astype(bool)
    return bands


def _label_percentile(labels: np.ndarray, values: np.ndarray, selected: np.ndarray, count: int,
                      percentile: float) -> np.ndarray:
    """
    Per-label percentile of values (linear interpolation, as numpy.percentile)
    for the selected labels; NaN elsewhere.
    """
    pixels = selected[labels]
    label_values = labels[pixels]
    pixel_values = values[pixels].astype(np.float64)
    result = np.full(count, np.nan)
    if label_values.size == 0:
        return result
    order = np.lexsort((pixel_values, label_values))
    label_values, pixel_values = label_values[order], pixel_values[order]
    counts = np.bincount(label_values, minlength=count)
    starts = np.concatenate([[0], np.cumsum(counts)[:-1]])
    present = np.flatnonzero(counts)
    position = (percentile / 100.0) * (counts[present] - 1)
    low = np.floor(position).astype(int)
    high = np.minimum(low + 1, counts[present] - 1)
    fraction = position - low
    first = pixel_values[starts[present] + low]
    second = pixel_values[starts[present] + high]
    result[present] = first + fraction * (second - first)
    return result


def _local_levels(intensity: np.ndarray, body: np.ndarray, paper: np.ndarray, line_height: float,
                  xs: np.ndarray, ys: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """
    Local text-ink and paper grey levels at the points (xs, ys): means of
    the intensity over body (large-component) pixels and over non-ink
    pixels in a window of three line heights around each point (clipped at
    the image border); global medians where a window has none. Integral
    images keep the cost independent of the window size.
    """
    height, width = intensity.shape
    half = _odd(3 * line_height) // 2
    x0, x1 = np.clip(xs - half, 0, width), np.clip(xs + half + 1, 0, width)
    y0, y1 = np.clip(ys - half, 0, height), np.clip(ys + half + 1, 0, height)
    levels = []
    # The sums are integers (8-bit values over 0/1 weights), so integrating
    # the masked 8-bit image straight into float64 gives exactly the sums of
    # a float64 product, without full-size float64 copies (memory).
    eight_bit = intensity.dtype == np.uint8
    for select in (body, paper):
        if eight_bit:
            total = cv2.integral(np.where(select, intensity, 0).astype(np.uint8), sdepth=cv2.CV_64F)
        else:
            total = cv2.integral(intensity.astype(np.float64) * select, sdepth=cv2.CV_64F)
        count = cv2.integral(select.astype(np.uint8), sdepth=cv2.CV_64F)

        def window(table):
            return table[y1, x1] - table[y0, x1] - table[y1, x0] + table[y0, x0]

        sums, counts = window(total), window(count)
        del total, count
        fallback = float(np.median(intensity[select].astype(np.float64))) if select.any() else 255.0
        levels.append(np.where(counts > 0.5, sums / np.maximum(counts, 1e-9), fallback))
    return levels[0], levels[1]


KEEP_DECISIONS = ("body", "protected", "kept_as_mark")


def classify_components(
    image: np.ndarray,
    text_mask: np.ndarray | None = None,
    intensity_image: np.ndarray | None = None,
    max_speckle_area: int = 20,
    text_protection_margin: int = 3,
    reference_stroke_width: float = 4.0,
    min_component_area: int = 3,
    neighbourhood_width: float = 0.6,
    neighbourhood_height: float = 1.1,
    line_band_margin: float = 0.5,
    min_fill_ratio: float = 0.3,
    max_aspect_ratio: float = 4.0,
    min_relative_darkness: float = 0.65,
) -> tuple[np.ndarray, list[str], dict]:
    """
    Decide for every ink component of a binary image.

    Returns (labels, decisions, measurements): the component label image,
    one decision per label (index 0 is the background) and the page
    measurements. Kept decisions are KEEP_DECISIONS; removal decisions name
    the failed test: "tiny", "isolated", "outside_rows", "shape", "light".
    Arguments as in remove_isolated_speckles_contextual().
    """
    validate_image(image)
    if image.ndim != 2:
        raise ValueError("Speckle removal requires a 2D binary image.")
    if text_mask is not None and text_mask.shape != image.shape:
        raise ValueError("text_mask must have the same shape as image.")
    if intensity_image is not None:
        if intensity_image.ndim == 3 and intensity_image.shape[2] == 1:
            intensity_image = intensity_image[:, :, 0]
        if intensity_image.shape != image.shape:
            raise ValueError("intensity_image must have the same shape as image.")

    foreground = (image < 128).astype(np.uint8)
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(foreground, connectivity=8)
    decisions = ["background"] + ["body"] * (count - 1)
    measurements = {"stroke_width": None, "line_height": None, "area_limit": None, "min_area": None}
    if count <= 1:
        return labels, decisions, measurements

    areas = stats[1:, cv2.CC_STAT_AREA]

    # -- page measurements -------------------------------------------------
    provisional_body = np.zeros(count, bool)
    provisional_body[1:] = areas > max_speckle_area
    stroke_width = estimate_stroke_width((provisional_body[labels]).astype(np.uint8))
    if stroke_width is None:
        stroke_width = float(reference_stroke_width)
    scale = max(1.0, (stroke_width / float(reference_stroke_width)) ** 2)
    area_limit = int(round(max_speckle_area * scale))
    min_area = max(1, int(round(min_component_area * scale)))

    is_body = np.zeros(count, bool)
    is_body[1:] = areas > area_limit
    body = is_body[labels]

    if text_mask is not None:
        margin = (2 * text_protection_margin) + 1
        protected = cv2.dilate(
            (text_mask > 0).astype(np.uint8),
            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (margin, margin)),
        ) > 0
    else:
        protected = None

    if body.any():
        line_height = _weighted_median(
            stats[1:, cv2.CC_STAT_HEIGHT][is_body[1:]].astype(np.float64),
            stats[1:, cv2.CC_STAT_AREA][is_body[1:]].astype(np.float64),
        )
        line_height = max(line_height, 2.0 * stroke_width)
        window = (
            _odd(2 * neighbourhood_width * line_height),
            _odd(2 * neighbourhood_height * line_height),
        )
        near_text = cv2.dilate(body.astype(np.uint8), np.ones((window[1], window[0]), np.uint8)) > 0
        text_rows = _text_row_bands(body, line_height, line_band_margin)
    else:
        line_height = None
        near_text = text_rows = None

    use_intensity = intensity_image is not None and body.any()

    measurements = {"stroke_width": stroke_width, "line_height": line_height,
                    "area_limit": area_limit, "min_area": min_area}

    # -- per-component decision (vectorised over labels) --------------------------
    height, width = image.shape
    candidate = ~is_body
    candidate[0] = False
    ink = foreground > 0

    def any_per_label(region):
        return np.bincount(labels[region & ink], minlength=count) > 0

    is_protected = any_per_label(protected) if protected is not None else np.zeros(count, bool)
    cx = np.clip(np.rint(centroids[:, 0]).astype(int), 0, width - 1)
    cy = np.clip(np.rint(centroids[:, 1]).astype(int), 0, height - 1)
    w = stats[:, cv2.CC_STAT_WIDTH].astype(np.float64)
    h = stats[:, cv2.CC_STAT_HEIGHT].astype(np.float64)
    area = stats[:, cv2.CC_STAT_AREA]

    decision = np.full(count, "", dtype=object)
    undecided = candidate.copy()

    def decide(mask, reason):
        chosen = undecided & mask
        decision[chosen] = reason
        undecided[chosen] = False

    if line_height is None:
        decide(~is_protected, "isolated")
    else:
        decide(area < min_area, "tiny")
        decide(~is_protected & ~any_per_label(near_text), "isolated")
        decide(~is_protected & ~text_rows[cy, cx], "outside_rows")
        decide(
            ~is_protected & (
                (area / np.maximum(1.0, w * h) < min_fill_ratio)
                | (np.maximum(w, h) / np.maximum(1.0, np.minimum(w, h)) > max_aspect_ratio)
                | (np.maximum(w, h) > line_height)
            ),
            "shape",
        )
        if use_intensity and undecided.any():
            ink_level, paper_level = _local_levels(intensity_image, body, foreground == 0, line_height, cx, cy)
            contrast = paper_level - ink_level
            darkest = _label_percentile(labels, intensity_image, undecided, count, 25.0)
            relative = (paper_level - darkest) / np.where(contrast > 1.0, contrast, 1.0)
            decide((contrast > 1.0) & (relative < min_relative_darkness), "light")

    decide(is_protected, "protected")
    decide(np.ones(count, bool), "kept_as_mark")
    for label in np.flatnonzero(candidate):
        decisions[label] = decision[label]

    return labels, decisions, measurements


def remove_isolated_speckles_contextual(
    image: np.ndarray,
    text_mask: np.ndarray | None = None,
    intensity_image: np.ndarray | None = None,
    max_speckle_area: int = 20,
    text_protection_margin: int = 3,
    reference_stroke_width: float = 4.0,
    min_component_area: int = 3,
    neighbourhood_width: float = 0.6,
    neighbourhood_height: float = 1.1,
    line_band_margin: float = 0.5,
    min_fill_ratio: float = 0.3,
    max_aspect_ratio: float = 4.0,
    min_relative_darkness: float = 0.65,
) -> np.ndarray:
    """
    Remove small noise components while keeping dots, harakat and small
    letter parts. See the module docstring for the criteria.

    Args:
        image: Binary image, text black (0) on white (255).
        text_mask: Optional protected text mask of the same shape; small
            components touching it (dilated by text_protection_margin)
            skip the position and shape tests, but tiny or light ones are
            still removed.
        intensity_image: Optional grey image the binary image was
            thresholded from; enables the ink-density test.
        max_speckle_area: Largest candidate area at reference_stroke_width;
            scaled with the squared stroke-width ratio.
        min_component_area: Candidates below this area (scaled likewise)
            are removed even near text.
        neighbourhood_width, neighbourhood_height: Half-size of the window,
            in line heights, in which a candidate must have text.
        line_band_margin: Widening of the text rows, in line heights.
        min_fill_ratio, max_aspect_ratio: Shape limits of kept candidates.
        min_relative_darkness: 0 = local paper, 1 = local text ink.

    Returns:
        Cleaned binary image.
    """
    labels, decisions, measurements = classify_components(
        image,
        text_mask=text_mask,
        intensity_image=intensity_image,
        max_speckle_area=max_speckle_area,
        text_protection_margin=text_protection_margin,
        reference_stroke_width=reference_stroke_width,
        min_component_area=min_component_area,
        neighbourhood_width=neighbourhood_width,
        neighbourhood_height=neighbourhood_height,
        line_band_margin=line_band_margin,
        min_fill_ratio=min_fill_ratio,
        max_aspect_ratio=max_aspect_ratio,
        min_relative_darkness=min_relative_darkness,
    )
    keep = np.array([decision == "background" or decision in KEEP_DECISIONS for decision in decisions])

    if measurements["stroke_width"] is not None:
        counts = {}
        for decision in decisions[1:]:
            counts[decision] = counts.get(decision, 0) + 1
        debug_log(
            "[DEBUG] contextual speckle removal:",
            f"stroke_width={measurements['stroke_width']:.2f}",
            f"line_height={measurements['line_height']}",
            f"area_limit={measurements['area_limit']}",
            counts,
        )

    cleaned = image.copy()
    cleaned[~keep[labels] & (image < 128)] = 255
    return cleaned
