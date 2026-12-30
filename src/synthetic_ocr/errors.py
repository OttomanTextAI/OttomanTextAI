"""Errors raised while preparing or rendering a line."""


class RenderError(Exception):
    """
    A line that must not become a training sample.

    code is a stable identifier for filtering and statistics:
      empty_text, presentation_form, unsupported_bidi_control, unsupported_bidi,
      font_coverage, missing_glyph, no_arabic_joining,
      blank_image, clipped, too_wide,
      augment_blank, augment_clipped, augment_unreadable
    """

    def __init__(self, code: str, message: str, **details):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.details = details
