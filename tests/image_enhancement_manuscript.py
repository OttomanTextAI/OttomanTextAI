"""Stage 7 synthetic probes only. No training images or historical transcriptions."""
from pathlib import Path
import hashlib
import json

import cv2
import numpy as np

FEATURES = ("faint mixed thin thick detached groups marks links kashida irregular "
            "fibres spots bleed spine uneven yellow coloured blur noise curved").split()
COMBINATIONS = {
    "ink": FEATURES[:10] + ["coloured"],
    "paper": ["faint", "groups", "links", "spots", "fibres", "bleed", "yellow"],
    "book": ["mixed", "thin", "marks", "curved", "spine", "uneven", "blur"],
    "all": FEATURES,
}
CASES = {**{key: [key] for key in FEATURES}, **COMBINATIONS}
SEEDS = {"development": 710000, "validation": 720000, "locked": 730000}
SHAPE = (600, 1120)
REGIONS = "body dots marks links thin thick faint kashida bleed fibres spots coloured".split()


def specs():
    for split, start in SEEDS.items():
        for i, (case, features) in enumerate(CASES.items()):
            seed = start + i
            yield dict(split=split, case=case, source=f"synthetic-v1-{seed}", seed=seed,
                       features=features, parameters=dict(noise_sd=6, blur_sigma=1.2,
                       spine_depth=95, light_range=60, faint_alpha=0.16))


def page(spec):
    """Stroke sketches of isolated baa/taa/thaa bowls and joined forms with anchors."""
    rng = np.random.default_rng(spec["seed"])
    flags = set(spec["features"])
    p = spec["parameters"]
    h, w = SHAPE
    m = {name: np.zeros(SHAPE, np.uint8) for name in REGIONS}
    words, gaps, links, dots = [], [], [], []
    for row in range(5):
        previous = None
        for col in range(5):
            x = 28 + col * 216 + int(rng.integers(-7, 8))
            y = 70 + row * 112 + int(rng.integers(-3, 4))
            if "irregular" in flags:
                y += int(rng.integers(-10, 11))
            if "curved" in flags:
                y += round(14 * np.sin(col * np.pi / 4))
            width = 2 if "thin" in flags and row == 1 else 5
            if "thick" in flags and row == 2:
                width = 17
            region = np.s_[y-51:y+43, x-13:x+191]
            anchors = [(x+23, y), (x+146, y)]
            if previous:
                gaps.append([previous, anchors[0]])
            previous = anchors[1]
            words.append(anchors)
            # Two pen bowls with a variable ascender and a horizontal join.
            for offset, length in ((0, 53), (114, 53)):
                a = x + offset
                rise = int(rng.integers(16, 30))
                stroke = [(a, y-rise), (a+2, y-7), (a+9, y), (a+length-6, y),
                          (a+length, y-5), (a+length, y-15)]
                cv2.polylines(m["body"], [np.int32(stroke)], False, 1, width)
            join = [(x+47, y), (x+123, y)]
            pen = 1 if "links" in flags and row != 2 else width
            cv2.line(m["body"], *join, 1, pen)
            cv2.line(m["links"], (x+59, y), (x+106, y), 1, pen)
            links.append([(x+47, y), (x+123, y)])
            if "kashida" in flags:
                cv2.line(m["body"], (x+54, y-5), (x+116, y-5), 1, 2)
                cv2.line(m["kashida"], (x+54, y-5), (x+116, y-5), 1, 2)
            if width == 2:
                m["thin"][region] = m["body"][region]
            if width == 17:
                m["thick"][region] = m["body"][region]
            if flags & {"detached", "groups"}:
                count = 1 + col % 3 if "groups" in flags else 1
                for index in range(count):
                    dx = (0 if count == 1 else [-6, 6, 0][index])
                    dy = (27 if "detached" in flags else 16) if count == 1 else -18
                    center = (x+27+dx, y+dy-10*(index == 2))
                    radius = int(rng.integers(2, 4))
                    cv2.circle(m["dots"], center, radius, 1, -1)
                    dots.append([*center, radius])
            if "marks" in flags:
                cv2.line(m["marks"], (x+133, y-29), (x+150, y-36), 1, 2)
            if "coloured" in flags and row == 0:
                m["coloured"][region] = m["body"][region]
            if ("faint" in flags and row == 3) or ("mixed" in flags and col == 3):
                m["faint"][region] = (m["body"] | m["dots"] | m["marks"])[region]

    ink = m["body"] | m["dots"] | m["marks"]
    # Clean page retains the actual pen colour and geometry, without fading.
    clean = np.full((h, w, 3), 242, np.uint8)
    clean[ink > 0] = (38, 38, 38)
    clean[m["coloured"] > 0] = (45, 45, 172)
    paper = np.full_like(clean, 242, dtype=np.float32)
    if "yellow" in flags:
        paper[:] = (170, 211, 236)
    if "fibres" in flags:
        for x, y in rng.integers([0, 0], [w, h], (1500, 2)).tolist():
            cv2.line(m["fibres"], (x, y), (x+13, y+int(rng.integers(-6, 7))), 1)
        paper -= 18 * m["fibres"][..., None]
    if "spots" in flags:
        for point in rng.integers([0, 0], [w, h], (90, 2)).tolist():
            cv2.circle(m["spots"], point, int(rng.integers(1, 4)), 1, -1)
        paper -= 132 * m["spots"][..., None]
    if "bleed" in flags:
        m["bleed"] = np.roll(ink[:, ::-1], 39, axis=0)
        paper -= 50 * cv2.GaussianBlur(m["bleed"].astype(np.float32), (7, 7), 1.6)[..., None]
    alpha = ink.astype(np.float32)
    if "mixed" in flags:
        alpha[:, 240:450] *= 0.55
    alpha[m["faint"] > 0] = p["faint_alpha"]
    image = paper + alpha[..., None] * (clean - paper)
    light = np.zeros(SHAPE, np.float32)
    if "spine" in flags:
        light += p["spine_depth"] * np.exp(-np.arange(w) / 96)
    if "uneven" in flags:
        light += p["light_range"] * np.linspace(0, 1, h)[:, None]
    image *= 1 - light[..., None] / 255
    if "blur" in flags:
        image = cv2.GaussianBlur(image, (7, 7), p["blur_sigma"])
    if "noise" in flags:
        image += rng.normal(0, p["noise_sd"], image.shape)
    m.update(ink=ink, illumination=np.rint(light).astype(np.uint8))
    truth = {k: v.astype(bool) for k, v in m.items() if k != "illumination"}
    truth["illumination"] = m["illumination"]
    truth.update(words=words, gaps=gaps, joins=links, centers=dots)
    return np.clip(image, 0, 255).astype(np.uint8), clean, truth


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export(root):
    records = []
    for spec in specs():
        image, clean, truth = page(spec)
        folder = Path(root) / spec["split"] / spec["case"]
        folder.mkdir(parents=True, exist_ok=True)
        files = {}
        for key, value in dict(image=image, clean=clean, **truth).items():
            if isinstance(value, list):
                continue
            path = folder / (key + ".png")
            if not cv2.imwrite(str(path), value.astype(np.uint8)*255 if value.dtype == bool else value):
                raise OSError(path)
            files[key] = dict(path=path.relative_to(root).as_posix(), sha256=digest(path))
        records.append(dict(**spec, files=files, anchors={k: v for k, v in truth.items()
                                                          if isinstance(v, list)}))
    (Path(root) / "manifest.json").write_text(json.dumps(records, indent=2), encoding="utf8")
    return records
