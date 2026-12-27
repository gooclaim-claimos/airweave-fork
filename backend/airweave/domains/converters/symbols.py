"""Gooclaim (T560): the signs that Office writes as letters of a picture font.

🔴 A tick in a table of plans is the letter "ü" in the font Wingdings, or a code with no letter:
read as text, "covered" and "not covered" were both empty (review, 2026-12-27).
"""

from __future__ import annotations

_TICK, _CROSS, _YES, _NO, _BOX = "✓", "✗", "☑", "☒", "☐"
_FONTS: dict[str, dict[int, str]] = {
    "wingdings": {
        0xFC: _TICK, 0xFB: _CROSS, 0xFE: _YES, 0xFD: _NO, 0xA8: _BOX, 0x6F: _BOX, 0x71: _BOX,
        0xA7: "▪", 0x6E: "■", 0x6C: "●", 0x9F: "•", 0xD8: "➢", 0xE0: "→", 0xDF: "←", 0xF0: "→",
        0x76: "❖", 0x46: "☞", 0x28: "☎", 0x2A: "✉",
    },
    "wingdings 2": {
        0x50: _TICK, 0x4F: _CROSS, 0x52: _YES, 0x51: _NO, 0x54: _NO, 0xA3: _BOX, 0x97: "●",
    },
    "webdings": {0x61: _TICK, 0x72: _CROSS, 0x63: _BOX},
    "symbol": {
        0xB7: "•", 0xB3: "≥", 0xA3: "≤", 0xB0: "°", 0xB1: "±", 0xB4: "×", 0xB8: "÷", 0xB9: "≠",
        0xAE: "→", 0x61: "α", 0x62: "β", 0x6D: "μ", 0xD6: "√", 0xA5: "∞", 0xE5: "Σ",
    },
}  # fmt: skip
#: What the font Symbol writes as any other does: "≥ 18", "5%".
_ORDINARY = frozenset("0123456789%()+,./<=>:;!?&[]{}|")
#: For a code that is not above: something is there, and an AI must not take it for nothing.
UNKNOWN = "[symbol]"


def is_picture_font(name: str | None) -> bool:
    """Whether a letter in this font is no letter."""
    return (name or "").strip().lower() in _FONTS


def sign(code: int, font: str | None) -> str:
    """The sign of a code (Office adds 0xF000 to it) in a picture font."""
    code = code - 0xF000 if 0xF000 <= code <= 0xF0FF else code
    name = (font or "").strip().lower()
    known = _FONTS.get(name, {})
    if name == "symbol" and chr(code) in _ORDINARY:
        return chr(code)
    return known.get(code) or (chr(code) if not known and code > 0x20 else UNKNOWN)


def in_signs(text: str, font: str | None) -> str:
    """The text of a cell or a run in a picture font."""
    return "".join(letter if letter.isspace() else sign(ord(letter), font) for letter in text)
