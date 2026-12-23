"""Local, read-only adapters. Never download data or infer a licence."""
import hashlib
from pathlib import Path

import cv2
import numpy as np

CATALOG = {
    "PHIBD": ("https://tc11.cvc.uab.es/datasets/PHIBD%202012_1", "binary"),
    "H-DIBCO": ("https://users.iit.demokritos.gr/~bgat/DIA_web/08583809.pdf", "binary"),
    "BADAM": ("https://zenodo.org/records/3274428", "baseline"),
}


def read_sample(root, record):
    """Read a verified local pair. BADAM uses normalized JSON polylines in pixel xy."""
    import json
    root = Path(root).resolve()
    _, task = CATALOG[record["dataset"]]
    for key in ("source_url", "version", "license", "terms", "source_id", "split"):
        if not record.get(key):
            raise ValueError(key)
    if record.get("rights_verified") is not True:
        raise ValueError("verify source rights before use")

    def read(key):
        item = record[key]
        path = (root / item["path"]).resolve()
        if not path.is_relative_to(root):
            raise ValueError("path outside dataset")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise ValueError("checksum mismatch")
        return data

    def decode(key):
        image = cv2.imdecode(np.frombuffer(read(key), np.uint8), cv2.IMREAD_GRAYSCALE)
        if image is None:
            raise ValueError("invalid image")
        return image

    image = decode("image")
    if task == "binary":
        target = decode("target")
        if target.shape != image.shape or not np.isin(target, [0, 255]).all():
            raise ValueError("expected aligned binary mask")
        if record.get("ink_value") not in (0, 255):
            raise ValueError("specify foreground polarity")
        return image, target == record["ink_value"]
    lines = json.loads(read("target"))
    if not lines:
        raise ValueError("empty baseline annotation")
    for line in lines:
        points = np.asarray(line, dtype=float)
        if (points.ndim != 2 or points.shape[1] != 2 or len(points) < 2 or
                not np.isfinite(points).all() or (points < 0).any() or
                (points >= image.shape[::-1]).any()):
            raise ValueError("invalid baseline coordinates")
    return image, lines


def evaluate(root, record, predict, baseline_metric=None):
    """Fixed-coordinate masks or an explicit baseline evaluator, never mix the two."""
    image, target = read_sample(root, record)
    if CATALOG[record["dataset"]][1] == "baseline":
        if baseline_metric is None:
            raise ValueError("supply a baseline evaluator")
        return baseline_metric(predict(image), target)
    prediction = predict(image)
    if prediction.shape != image.shape or prediction.dtype != bool:
        raise ValueError("expected a registered boolean prediction")
    tp = int((prediction & target).sum())
    return dict(precision=tp/max(1, int(prediction.sum())), recall=tp/max(1, int(target.sum())),
                f1=2*tp/max(1, int(prediction.sum()+target.sum())))
