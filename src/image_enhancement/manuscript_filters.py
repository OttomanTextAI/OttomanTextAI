"""Optional manuscript filters. Intensities and guided epsilon use the 8-bit scale."""
import cv2
import numpy as np

from .background_estimation import estimate_max_stroke_width
from .paper_background import coarse_background, normalized_convolution, to_working_size
from .pipeline_config import validate_stage_parameters
from .utils import validate_image


def _check(image, colour=False):
    validate_image(image)
    if image.dtype != np.uint8 or (image.ndim != 2 and not (
            colour and image.ndim == 3 and image.shape[2] == 3)):
        raise ValueError("Expected uint8 grayscale" + (" or BGR" if colour else ""))


def _box(values, radius):
    return cv2.boxFilter(values, cv2.CV_32F, (2*radius+1, 2*radius+1),
                         borderType=cv2.BORDER_REFLECT_101)


def _paper_gain(gray, max_side, max_gain, ink_delta, min_support):
    small, _ = to_working_size(gray, max_side)
    pixels = small.astype(np.float32)
    sigma = max(2., min(small.shape) / 48)
    # A closing is only the initial envelope. Remove even weak negative
    # residuals before estimating paper at two independent spatial scales.
    envelope = coarse_background(small, 0.10)
    # Closing extrapolates bright paper across a shaded binding. At the
    # margins allow a lower paper estimate only when supported along the
    # entire edge direction, so isolated pen marks cannot set the level.
    for surface, samples in ((envelope, pixels), (envelope.T, pixels.T)):
        edge = max(1, round(samples.shape[1]*0.06))
        for span in (slice(None, edge), slice(-edge, None)):
            level = np.percentile(samples[:, span], 90, axis=0)
            np.minimum(surface[:, span], level, out=surface[:, span])
    weights = np.clip(1 - (envelope-pixels)/ink_delta, 0, 1)
    weights[pixels < 40] = 0
    wide = normalized_convolution(pixels, weights, 3*sigma, envelope)
    near = normalized_convolution(pixels, weights, sigma, wide)
    support = _box(weights, round(2*sigma))
    confidence = np.clip((support-min_support)/(1-min_support), 0, 1)
    # Prefer the fine field where there are enough nearby samples. Smooth
    # the gain, never the ink. Completely unsupported areas remain unchanged.
    field = wide + confidence * (near-wide)
    usable = (support > min_support) & (field > 40)
    if not usable.any():
        return np.ones_like(field)
    target = min(245., float(np.percentile(field[usable], 95)))
    gain = np.clip(target/np.maximum(field, 1), 1, max_gain)
    gain = cv2.GaussianBlur((gain-1)*confidence, (0, 0), sigma/2)
    gain[~usable] = 0
    return gain + 1


def correct_illumination(image, *, max_side=640, max_gain=1.45, ink_delta=12.,
                         min_support=0.18):
    """Return corrected gray or BGR plus diagnostics. Share one gain across channels."""
    _check(image, colour=True)
    validate_stage_parameters("background_normalization", dict(
        max_side=max_side, max_gain=max_gain, ink_delta=ink_delta, min_support=min_support))
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    gain = _paper_gain(gray, max_side, max_gain, ink_delta, min_support)
    h, w = gray.shape
    result = np.empty_like(image)
    # Horizontal resizing on the small grid, then linear interpolation by
    # full-page coordinates. Avoid a full-page float32 copy of the image.
    strip = cv2.resize(gain, (w, gain.shape[0]), interpolation=cv2.INTER_LINEAR)
    for y in range(0, h, 96):
        source = image[y:y+96]
        pos = (np.arange(y, y+len(source), dtype=np.float32)+.5)*len(gain)/h-.5
        pos = np.clip(pos, 0, len(gain)-1)
        low = pos.astype(np.int32)
        high = np.minimum(low+1, len(gain)-1)
        weight = (pos-low.astype(np.float32))[:, None]
        local = strip[low]*(1-weight) + strip[high]*weight
        if image.ndim == 3:
            # Avoid clipping a single channel and changing ink hue.
            np.minimum(local, 255.0/np.maximum(source.max(axis=2).astype(np.float32), 1), out=local)
            local = local[..., None]
        result[y:y+96] = np.clip(np.rint(source*local), 0, 255)
    return result, dict(grid=gain.shape, peak_gain=float(gain.max()))


def guided_filter(gray, *, radius=4, epsilon=64., adaptive_radius=False,
                  protected=False, ink_delta=12.):
    """Self-guided linear regression, with optional dark residual protection."""
    _check(gray)
    if not isinstance(protected, bool):
        raise TypeError("protected must be boolean")
    validate_stage_parameters("denoise", dict(radius=radius, epsilon=epsilon,
                                              adaptive_radius=adaptive_radius, ink_delta=ink_delta))
    if adaptive_radius:
        small, scale = to_working_size(gray, 640)
        width = estimate_max_stroke_width(small, percentile=75)/scale
        if width:
            radius = int(np.clip(round(width/2), 1, 16))
    output = np.empty_like(gray)
    # Two passes of radius r require a 2r overlap on both sides.
    for y in range(0, len(gray), 96):
        top = max(0, y-2*radius)
        x = gray[top:y+96+2*radius].astype(np.float32)
        mean = _box(x, radius)
        var = np.maximum(_box(x*x, radius)-mean*mean, 0)
        a = var/(var+epsilon)
        q = _box(a, radius)*x + _box(mean*(1-a), radius)
        if protected:
            protect = np.clip((mean-x)/ink_delta, 0, 1)
            q += protect*(x-q)
        output[y:y+96] = np.clip(np.rint(q[y-top:y-top+96]), 0, 255)
    return output, dict(radius=radius, epsilon=epsilon, protected=protected)
