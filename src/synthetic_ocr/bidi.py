"""
Simplified Unicode Bidirectional Algorithm (UAX #9) for single lines.

Implemented: W1-W7, N0 (bracket pairs), N1-N2, I1-I2, L1 and L2 (on runs),
for one paragraph with a fixed base direction. HarfBuzz then shapes each run
in its own direction (and mirrors brackets inside RTL runs, L4), so only the
order of runs is decided here.

Not supported; such text raises BidiError instead of being drawn in a
possibly wrong order:
  - explicit embeddings, overrides and isolates (X1-X10)
    (normalize_text() refuses or strips them first)
  - paragraph separators inside a line (a line is one paragraph)
  - opening/closing punctuation (Ps/Pe) that is not in BRACKET_PAIRS, since
    N0 would need its pairing data
  - bracket nesting deeper than 63 (BD16 limit)
Paragraph direction detection (P2/P3) is not used: the base direction is
configured.

Default-ignorable boundary neutrals (BN, e.g. ZWNJ/ZWJ) are skipped during
resolution and take the level of the preceding character, so they stay in
the same run as the letters they separate (X9 and the note on retaining BNs).

tests/test_synthetic_ocr_validation.py compares the visual order with
python-bidi (Rust unicode-bidi, a full UAX #9 implementation) on generated
strings, without mirroring: python-bidi does not mirror brackets, HarfBuzz does.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

EXPLICIT = frozenset(["LRE", "LRO", "RLE", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"])
NEUTRAL = frozenset(["B", "S", "WS", "ON"])

# Bidi_Paired_Bracket pairs (Unicode BidiBrackets.txt) supported by N0.
BRACKET_PAIRS = {
    "(": ")", "[": "]", "{": "}",
    "\u0f3a": "\u0f3b", "\u0f3c": "\u0f3d", "\u169b": "\u169c",
    "\u2045": "\u2046", "\u207d": "\u207e", "\u208d": "\u208e",
    "\u2308": "\u2309", "\u230a": "\u230b", "\u2329": "\u232a",
    "\u2768": "\u2769", "\u276a": "\u276b", "\u276c": "\u276d", "\u276e": "\u276f",
    "\u2770": "\u2771", "\u2772": "\u2773", "\u2774": "\u2775",
    "\u27c5": "\u27c6", "\u27e6": "\u27e7", "\u27e8": "\u27e9", "\u27ea": "\u27eb",
    "\u27ec": "\u27ed", "\u27ee": "\u27ef",
    "\u2983": "\u2984", "\u2985": "\u2986", "\u2987": "\u2988", "\u2989": "\u298a",
    "\u298b": "\u298c", "\u298d": "\u2990", "\u298f": "\u298e", "\u2991": "\u2992",
    "\u2993": "\u2994", "\u2995": "\u2996", "\u2997": "\u2998",
    "\u29d8": "\u29d9", "\u29da": "\u29db", "\u29fc": "\u29fd",
    "\u2e22": "\u2e23", "\u2e24": "\u2e25", "\u2e26": "\u2e27", "\u2e28": "\u2e29",
    "\u3008": "\u3009", "\u300a": "\u300b", "\u300c": "\u300d", "\u300e": "\u300f",
    "\u3010": "\u3011", "\u3014": "\u3015", "\u3016": "\u3017", "\u3018": "\u3019",
    "\u301a": "\u301b",
    "\ufe59": "\ufe5a", "\ufe5b": "\ufe5c", "\ufe5d": "\ufe5e",
    "\uff08": "\uff09", "\uff3b": "\uff3d", "\uff5b": "\uff5d", "\uff5f": "\uff60",
    "\uff62": "\uff63",
}
CLOSING_BRACKETS = frozenset(BRACKET_PAIRS.values())
# BD16 compares canonical equivalents: U+2329/U+232A == U+3008/U+3009.
_CANONICAL_BRACKET = {"\u2329": "\u3008", "\u232a": "\u3009"}
MAX_BRACKET_DEPTH = 63


class BidiError(ValueError):
    pass


@dataclass(frozen=True)
class BidiRun:
    start: int  # logical start index (inclusive)
    end: int    # logical end index (exclusive)
    level: int
    text: str

    @property
    def rtl(self) -> bool:
        return self.level % 2 == 1


def bidi_class(ch: str) -> str:
    # Unassigned code points have no class; treat them as L (they are
    # reported separately by normalization.inspect_text).
    return unicodedata.bidirectional(ch) or "L"


def base_level(direction: str) -> int:
    if direction == "rtl":
        return 1
    if direction == "ltr":
        return 0
    raise ValueError("direction must be 'rtl' or 'ltr'")


def unsupported(text: str) -> list[tuple[int, str]]:
    """(position, reason) for every character this implementation refuses."""
    problems = []
    for i, ch in enumerate(text):
        kind = bidi_class(ch)
        if kind in EXPLICIT:
            problems.append((i, "explicit directional formatting character"))
        elif kind == "B":
            problems.append((i, "paragraph separator inside a line"))
        elif (unicodedata.category(ch) in ("Ps", "Pe")
              and ch not in BRACKET_PAIRS and ch not in CLOSING_BRACKETS):
            problems.append((i, "bracket without pairing data"))
    return problems


def _canonical(ch: str) -> str:
    return _CANONICAL_BRACKET.get(ch, ch)


def _strong(x):
    if x == "L":
        return "L"
    if x in ("R", "EN", "AN"):
        return "R"
    return None


def _resolve_brackets(chars, t, was_nsm, sos, embedding):
    """N0: paired brackets take a direction from their content and context."""
    stack = []
    pairs = []
    for k, ch in enumerate(chars):
        if t[k] != "ON":
            continue
        if ch in BRACKET_PAIRS:
            if len(stack) == MAX_BRACKET_DEPTH:
                raise BidiError("brackets nested deeper than 63 levels")
            stack.append((_canonical(BRACKET_PAIRS[ch]), k))
        elif ch in CLOSING_BRACKETS:
            closing = _canonical(ch)
            for depth in range(len(stack) - 1, -1, -1):
                if stack[depth][0] == closing:
                    pairs.append((stack[depth][1], k))
                    del stack[depth:]
                    break
    pairs.sort()

    n = len(t)
    for opening, closing in pairs:
        found_embedding = found_opposite = False
        for k in range(opening + 1, closing):
            direction = _strong(t[k])
            if direction == embedding:
                found_embedding = True
                break
            if direction is not None:
                found_opposite = True
        if found_embedding:
            resolved = embedding
        elif found_opposite:
            context = sos
            for k in range(opening - 1, -1, -1):
                direction = _strong(t[k])
                if direction is not None:
                    context = direction
                    break
            resolved = context if context != embedding else embedding
        else:
            continue
        for position in (opening, closing):
            t[position] = resolved
            k = position + 1
            while k < n and was_nsm[k]:
                t[k] = resolved
                k += 1


def resolve_levels(text: str, direction: str = "rtl") -> list[int]:
    """Embedding level of every character of text (logical order)."""
    e = base_level(direction)
    original = [bidi_class(ch) for ch in text]

    problems = unsupported(text)
    if problems:
        position, reason = problems[0]
        raise BidiError(f"{reason} at {position} (U+{ord(text[position]):04X})")

    index = [i for i, t in enumerate(original) if t != "BN"]
    t = [original[i] for i in index]
    chars = [text[i] for i in index]
    was_nsm = [x == "NSM" for x in t]
    n = len(t)
    sos = eos = "R" if e % 2 else "L"

    # W1: NSM takes the type of the previous character.
    prev = sos
    for k in range(n):
        if t[k] == "NSM":
            t[k] = prev
        prev = t[k]

    # W2: EN after AL becomes AN.
    last = sos
    for k in range(n):
        if t[k] in ("R", "L", "AL"):
            last = t[k]
        elif t[k] == "EN" and last == "AL":
            t[k] = "AN"

    # W3: AL -> R.
    t = ["R" if x == "AL" else x for x in t]

    # W4: single separators between numbers of the same kind.
    for k in range(1, n - 1):
        if t[k] == "ES" and t[k - 1] == "EN" and t[k + 1] == "EN":
            t[k] = "EN"
        elif t[k] == "CS" and t[k - 1] == t[k + 1] and t[k - 1] in ("EN", "AN"):
            t[k] = t[k - 1]

    # W5: terminators adjacent to European numbers.
    k = 0
    while k < n:
        if t[k] != "ET":
            k += 1
            continue
        j = k
        while j < n and t[j] == "ET":
            j += 1
        if (k > 0 and t[k - 1] == "EN") or (j < n and t[j] == "EN"):
            for m in range(k, j):
                t[m] = "EN"
        k = j

    # W6: remaining separators and terminators -> ON.
    t = ["ON" if x in ("ES", "ET", "CS") else x for x in t]

    # W7: EN after L (or an L start) -> L.
    last = sos
    for k in range(n):
        if t[k] in ("L", "R"):
            last = t[k]
        elif t[k] == "EN" and last == "L":
            t[k] = "L"

    embedding = "R" if e % 2 else "L"

    # N0: bracket pairs.
    _resolve_brackets(chars, t, was_nsm, sos, embedding)

    # N1 / N2: neutrals between equal strong directions take that
    # direction (numbers count as R), the rest the embedding direction.
    strong = _strong
    k = 0
    while k < n:
        if t[k] not in NEUTRAL:
            k += 1
            continue
        j = k
        while j < n and t[j] in NEUTRAL:
            j += 1
        before = sos if k == 0 else strong(t[k - 1])
        after = eos if j == n else strong(t[j])
        resolved = before if before == after else embedding
        for m in range(k, j):
            t[m] = resolved
        k = j

    # I1 / I2.
    resolved_levels = []
    for x in t:
        if e % 2 == 0:
            resolved_levels.append(e + 1 if x == "R" else e + 2 if x in ("AN", "EN") else e)
        else:
            resolved_levels.append(e + 1 if x in ("L", "EN", "AN") else e)

    levels = [e] * len(text)
    for k, i in enumerate(index):
        levels[i] = resolved_levels[k]

    # Retained BNs take the level of the preceding character.
    current = e
    for i, kind in enumerate(original):
        if kind == "BN":
            levels[i] = current
        else:
            current = levels[i]

    # L1: separators, and whitespace before them or at the end of the line,
    # go back to the paragraph level.
    trailing = True
    for i in range(len(text) - 1, -1, -1):
        kind = original[i]
        if kind in ("S", "B"):
            levels[i] = e
            trailing = True
        elif kind in ("WS", "BN") and trailing:
            levels[i] = e
        else:
            trailing = False

    return levels


def split_runs(text: str, levels: list[int]) -> list[BidiRun]:
    """Maximal runs of equal level, in logical order."""
    runs = []
    start = 0
    for i in range(1, len(text) + 1):
        if i == len(text) or levels[i] != levels[start]:
            runs.append(BidiRun(start, i, levels[start], text[start:i]))
            start = i
    return runs


def visual_run_order(runs: list[BidiRun]) -> list[int]:
    """L2 on runs: indices of runs from left to right on screen."""
    order = list(range(len(runs)))
    if not runs:
        return order

    levels = [run.level for run in runs]
    highest = max(levels)
    lowest = min(levels)
    lowest_odd = lowest if lowest % 2 else lowest + 1

    for level in range(highest, lowest_odd - 1, -1):
        i = 0
        while i < len(order):
            if levels[order[i]] < level:
                i += 1
                continue
            j = i
            while j < len(order) and levels[order[j]] >= level:
                j += 1
            order[i:j] = reversed(order[i:j])
            i = j

    return order


def visual_runs(text: str, direction: str = "rtl") -> list[BidiRun]:
    """Runs of text ordered left to right as they appear on the line."""
    runs = split_runs(text, resolve_levels(text, direction))
    return [runs[i] for i in visual_run_order(runs)]
