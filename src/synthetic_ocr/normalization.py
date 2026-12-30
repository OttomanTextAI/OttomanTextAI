"""
Text normalisation (configurable) and inspection (read-only).

normalize_text() applies only what NormalizationConfig asks for. With the
default config it trims surrounding whitespace and refuses presentation
forms / bidi control characters; it never maps letters by itself. Which
letters to unify (e.g. U+064A vs U+06CC, U+0643 vs U+06A9) is a ground-truth
convention to be configured via char_map once it is agreed.

inspect_text() reports what such a convention would have to decide, without
changing the text.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .config import NormalizationConfig
from .errors import RenderError

PRESENTATION_RANGES = ((0xFB50, 0xFDFF), (0xFE70, 0xFEFF))

# Directional formatting characters (marks, embeddings, overrides, isolates).
BIDI_CONTROLS = frozenset(
    [0x061C, 0x200E, 0x200F] + list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A))
)

TATWEEL = "ـ"
ZWNJ = "‌"
ZWJ = "‍"

ARABIC_INDIC_DIGITS = frozenset(chr(c) for c in range(0x0660, 0x066A))
EXTENDED_ARABIC_INDIC_DIGITS = frozenset(chr(c) for c in range(0x06F0, 0x06FA))
ASCII_DIGITS = frozenset("0123456789")

# Letter pairs whose use must follow one ground-truth convention.
VARIANT_PAIRS = {
    "mixed_yeh": ("ي", "ی"),   # ARABIC YEH / FARSI YEH
    "mixed_kaf": ("ك", "ک"),   # ARABIC KAF / KEHEH
    "mixed_heh_hamza": ("هٔ", "ۀ"),  # HEH + HAMZA ABOVE / HEH WITH YEH ABOVE
}


def is_presentation_form(ch: str) -> bool:
    code = ord(ch)
    return any(lo <= code <= hi for lo, hi in PRESENTATION_RANGES)


def is_bidi_control(ch: str) -> bool:
    return ord(ch) in BIDI_CONTROLS


@dataclass(frozen=True)
class Finding:
    code: str
    detail: str
    positions: tuple = ()


def inspect_text(text: str) -> list[Finding]:
    """Conventions / problems present in text. Never modifies it."""
    findings = []

    def positions(predicate):
        return tuple(i for i, ch in enumerate(text) if predicate(ch))

    checks = [
        ("presentation_form", "Arabic presentation forms (U+FB50-FDFF, U+FE70-FEFF)", is_presentation_form),
        ("bidi_control", "directional formatting characters", is_bidi_control),
        ("tatweel", "ARABIC TATWEEL U+0640", lambda ch: ch == TATWEEL),
        ("ae_letter", "ARABIC LETTER AE U+06D5 (Kurdish/Uyghur letter, often a mistaken heh)",
         lambda ch: ch == "ە"),
        ("zwnj", "ZERO WIDTH NON-JOINER U+200C", lambda ch: ch == ZWNJ),
        ("zwj", "ZERO WIDTH JOINER U+200D", lambda ch: ch == ZWJ),
        ("unassigned", "unassigned code points", lambda ch: unicodedata.category(ch) == "Cn"),
        ("private_use", "private use code points", lambda ch: unicodedata.category(ch) == "Co"),
    ]
    for code, detail, predicate in checks:
        found = positions(predicate)
        if found:
            findings.append(Finding(code, detail, found))

    for code, variants in VARIANT_PAIRS.items():
        present = [v for v in variants if v in text]
        if len(present) > 1:
            findings.append(Finding(code, "both " + " and ".join(
                "+".join(f"U+{ord(c):04X}" for c in v) for v in present)))

    digit_sets = [
        name for name, digits in (
            ("ascii", ASCII_DIGITS),
            ("arabic_indic", ARABIC_INDIC_DIGITS),
            ("extended_arabic_indic", EXTENDED_ARABIC_INDIC_DIGITS),
        ) if any(ch in digits for ch in text)
    ]
    if len(digit_sets) > 1:
        findings.append(Finding("mixed_digits", "digit sets: " + ", ".join(digit_sets)))

    if unicodedata.normalize("NFC", text) != text:
        findings.append(Finding("not_nfc", "text changes under NFC"))
    if unicodedata.normalize("NFD", text) != text:
        findings.append(Finding("not_nfd", "text changes under NFD"))

    return findings


_WHITESPACE_RUN = re.compile(r"\s+")


def normalize_text(text: str, config: NormalizationConfig | None = None) -> str:
    """
    Apply the configured normalisation, in this order:
      unicode_form, char_map, unicode_form again (so mapped text stays in
      the same form), bidi controls, presentation form check, whitespace.
    Raises RenderError(empty_text | presentation_form | unsupported_bidi_control).
    """
    config = config or NormalizationConfig()

    if not isinstance(text, str):
        raise TypeError("text must be a string")

    if config.unicode_form:
        text = unicodedata.normalize(config.unicode_form, text)

    if config.char_map:
        # Longest keys first so multi-character sequences win over single ones.
        for source in sorted(config.char_map, key=len, reverse=True):
            text = text.replace(source, config.char_map[source])
        if config.unicode_form:
            text = unicodedata.normalize(config.unicode_form, text)

    controls = [i for i, ch in enumerate(text) if is_bidi_control(ch)]
    if controls:
        if config.bidi_controls == "strip":
            text = "".join(ch for ch in text if not is_bidi_control(ch))
        else:
            raise RenderError(
                "unsupported_bidi_control",
                "directional formatting characters are not supported",
                positions=controls,
            )

    if config.presentation_forms == "error":
        forms = [i for i, ch in enumerate(text) if is_presentation_form(ch)]
        if forms:
            raise RenderError(
                "presentation_form",
                "text contains Arabic presentation forms; store base letters in logical order",
                positions=forms,
            )

    if config.collapse_whitespace:
        text = _WHITESPACE_RUN.sub(" ", text)
    if config.strip:
        text = text.strip()

    if not text:
        raise RenderError("empty_text", "nothing to render")

    return text
