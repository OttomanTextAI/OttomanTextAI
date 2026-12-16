"""
Character inventory used to measure font coverage for Ottoman Turkish.

This is a measurement list, not a normalisation rule: it includes variant
letters (e.g. both U+064A and U+06CC) so that a font's coverage is known
whichever convention the ground truth eventually uses.

JOINING gives the Arabic joining type of the letters whose joining is
checked per font: D = dual-joining, R = right-joining only.
"""

from __future__ import annotations

GROUPS = {
    "arabic_letters": (
        "ابتثجحخدذرزسشص"
        "ضطظعغفقكلمنهوي"
    ),
    "ottoman_persian_letters": (
        "پ"  # پ PEH
        "چ"  # چ TCHEH
        "ژ"  # ژ JEH
        "گ"  # گ GAF
        "ڭ"  # ڭ NG (sağır kef)
        "ک"  # ک KEHEH
        "ی"  # ی FARSI YEH
        "ۋ"  # ۋ VE
        "ۀ"  # ۀ HEH WITH YEH ABOVE
    ),
    "hamza_and_variants": (
        "ءآأؤإئ"  # ء آ أ ؤ إ ئ
        "ةىٱ"                    # ة ى ٱ
    ),
    "combining_marks": (
        "ًٌٍَُِّْ"  # tanwin, harakat, shadda, sukun
        "ٰٕٓٔ"                          # madda, hamza above/below, superscript alef
    ),
    "arabic_indic_digits": "".join(chr(c) for c in range(0x0660, 0x066A)),
    "extended_arabic_indic_digits": "".join(chr(c) for c in range(0x06F0, 0x06FA)),
    "punctuation": "،؛؟٪٫٬۔«»().:!-",  # ، ؛ ؟ ٪ ٫ ٬ ۔ « »
    "tatweel": "ـ",
}

DUAL_JOINING = (
    "بتثجحخسشصضطظعغ"
    "فقكلمنهيئى"
    "پچگڭکی"
)
RIGHT_JOINING = "ادذرزوآأؤإةژۋۀ"

JOINING = {**{ch: "D" for ch in DUAL_JOINING}, **{ch: "R" for ch in RIGHT_JOINING}}

# Letters whose joining is reported individually in the font report.
OTTOMAN_JOINING_CHECK = "پچژگڭکیۋۀ"


def all_characters() -> str:
    return "".join(dict.fromkeys("".join(GROUPS.values())))
