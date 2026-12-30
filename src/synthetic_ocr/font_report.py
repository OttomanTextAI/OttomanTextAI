"""
Per-font measurements: character coverage, joining, ligatures, marks, RTL.

Nothing is substituted: a character the font lacks is reported as missing
and lines containing it are rejected by the renderer (font_coverage).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .charsets import GROUPS, JOINING, OTTOMAN_JOINING_CHECK
from .fonts import BEH, LoadedFont

TATWEEL = "ـ"
ALLAH = "الله"


def joining_ok(font: LoadedFont, ch: str) -> bool | None:
    """
    True if the letter changes shape when joined. Dual-joining letters are
    checked in initial position (before beh), right-joining letters in final
    position (after beh). None if the font lacks the letter.
    """
    if not font.covers(ch + BEH):
        return None
    isolated = font.cluster_glyphs(ch)[0]
    if JOINING.get(ch) == "D":
        return font.cluster_glyphs(ch + BEH)[0] != isolated
    return font.cluster_glyphs(BEH + ch)[1] != isolated


def marks_are_positioned(font: LoadedFont) -> bool:
    """Fatha over beh gets a non-zero offset or zero advance (mark attachment)."""
    infos, positions = font.shape(BEH + "َ", 32, "rtl")
    base = set(font.cluster_glyphs(BEH)[0])
    mark = [pos for info, pos in zip(infos, positions) if info.codepoint not in base]
    return bool(mark) and any(pos.x_advance == 0 or pos.x_offset or pos.y_offset for pos in mark)


def rtl_order_ok(font: LoadedFont) -> bool:
    """Shaped RTL output puts the first logical letter rightmost."""
    infos, positions = font.shape("ابت", 32, "rtl")
    x = 0
    placed = []
    for info, pos in zip(infos, positions):
        placed.append((info.cluster, x))
        x += pos.x_advance
    xs = [x for _, x in sorted(placed)]
    return xs == sorted(xs, reverse=True)


def measure(font: LoadedFont) -> dict:
    groups = {}
    missing_all = []
    for name, chars in GROUPS.items():
        missing = font.missing_codepoints(chars)
        missing_all.extend(missing)
        groups[name] = {
            "covered": len(chars) - len(missing),
            "total": len(chars),
            "missing": [f"U+{ord(ch):04X}" for ch in missing],
        }

    allah_ligature = len(font.cluster_glyphs(ALLAH)) == 1 if font.covers(ALLAH) else None

    return {
        "font": font.name,
        "path": font.spec.path,
        "sha256": hashlib.sha256(font.data).hexdigest(),
        "groups": groups,
        "missing": [f"U+{ord(ch):04X}" for ch in missing_all],
        "joins_arabic": font.joins_arabic,
        "lam_alef": "ligature" if font.has_lam_alef_ligature else ("contextual" if font.forms_lam_alef else "none"),
        "allah_ligature": allah_ligature,
        "ottoman_joining": {f"U+{ord(ch):04X}": joining_ok(font, ch) for ch in OTTOMAN_JOINING_CHECK},
        "marks_positioned": marks_are_positioned(font),
        "rtl_order": rtl_order_ok(font),
        "tatweel_covered": font.covers(TATWEEL),
    }


def markdown_table(reports: list[dict]) -> str:
    names = list(GROUPS)
    header = ["Font"] + names + ["birleşme", "lam-elif", "Allah ligatürü", "Osmanlı harf birleşmesi", "hareke", "RTL"]
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for report in reports:
        cells = [report["font"]]
        for name in names:
            group = report["groups"][name]
            cell = f"{group['covered']}/{group['total']}"
            if group["missing"]:
                cell += " (eksik: " + ", ".join(group["missing"]) + ")"
            cells.append(cell)
        joining = report["ottoman_joining"]
        bad = [cp for cp, ok in joining.items() if ok is not True]
        cells += [
            "evet" if report["joins_arabic"] else "hayır",
            report["lam_alef"],
            {True: "evet", False: "hayır", None: "-"}[report["allah_ligature"]],
            "hepsi" if not bad else "sorunlu: " + ", ".join(bad),
            "evet" if report["marks_positioned"] else "hayır",
            "evet" if report["rtl_order"] else "hayır",
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def measure_paths(paths: list[str | Path]) -> list[dict]:
    return [measure(LoadedFont(str(path))) for path in paths]
