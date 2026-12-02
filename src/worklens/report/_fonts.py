"""Bundled Noto Sans (OFL) registered with ReportLab and matplotlib.

Files are located through ``importlib.resources`` so wheels, zipapps and frozen builds
work; a zipped package is extracted once to a temporary file kept for the process.
"""

from __future__ import annotations

import atexit
from contextlib import ExitStack
from functools import cache, lru_cache
from importlib import resources
from pathlib import Path

FAMILY = "NotoSans"
FACES = {
    "regular": ("NotoSans", "NotoSans-Regular.ttf"),
    "bold": ("NotoSans-Bold", "NotoSans-Bold.ttf"),
    "italic": ("NotoSans-Italic", "NotoSans-Italic.ttf"),
    "bolditalic": ("NotoSans-BoldItalic", "NotoSans-BoldItalic.ttf"),
}

_stack = ExitStack()
atexit.register(_stack.close)


@cache
def font_path(filename: str) -> Path:
    ref = resources.files("worklens.report").joinpath("fonts", filename)
    return Path(_stack.enter_context(resources.as_file(ref)))


@lru_cache(maxsize=1)
def register_reportlab() -> str:
    """Register the family with ReportLab; returns the regular face name."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    for name, filename in FACES.values():
        pdfmetrics.registerFont(TTFont(name, str(font_path(filename))))
    # <b>/<i> inside Paragraphs resolve through the family mapping
    pdfmetrics.registerFontFamily(
        FAMILY,
        normal=FACES["regular"][0],
        bold=FACES["bold"][0],
        italic=FACES["italic"][0],
        boldItalic=FACES["bolditalic"][0],
    )
    return FACES["regular"][0]


@lru_cache(maxsize=1)
def register_matplotlib() -> str:
    """Add the faces to matplotlib's font manager; returns the family name to use."""
    from matplotlib import font_manager

    for _, filename in FACES.values():
        font_manager.fontManager.addfont(str(font_path(filename)))
    return "Noto Sans"
