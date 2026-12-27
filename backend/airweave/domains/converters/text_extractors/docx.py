"""Text extraction from DOCX files, in the order in which it is read.

🔴 Gooclaim (T560). Upstream wrote all paragraphs and then all tables: the table of BENEFITS stood
under EXCLUSIONS. And what Word counts itself, "4.1" before a clause, was lost, as was what stands
in a content control, a tracked insertion, a text box, a footnote or the head of the page.

The file is read as it is built (paragraphs, tables, and boxes that hold them), not through
python-docx's lists, which leave those out:

- a heading by its outline level, whatever the style is called in the writer's language;
- the number or letter of a list as Word shows it (`_Numbers`): a clause is cited by it;
- the bold words that a paragraph begins with: many policies mark their clauses by these alone;
- a table where it stands, through `grid.py`; a table of one column is a box, and its text is text;
- the head and the foot of the first page once, over and under the text: the insurer is often only
  there.

Not read: pictures, and page numbers (a Word file has none until it is laid out).
"""

from __future__ import annotations

import asyncio
import os
import re
import zipfile
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import replace
from typing import Any, Optional

from airweave.core.logging import logger
from airweave.domains.converters.grid import Merged, to_markdown
from airweave.domains.converters.readable import unpacks_to_too_much
from airweave.domains.converters.symbols import in_signs, is_picture_font, sign
from airweave.domains.sync_pipeline.exceptions import SyncFailureError
from airweave.platform.chunkers.pages import may_be_page_number

MIN_TOTAL_CHARS = 50
#: A longer paragraph in a heading's style is a sentence.
HEADING = 300

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
#: Removed text, instructions of a field (" PAGE "), and what is written by itself elsewhere.
_NOT_TEXT = frozenset(
    {_FALLBACK, *(f"{_W}{name}" for name in ("del", "moveFrom", "instrText", "txbxContent", "pPr"))}
)
_MATHS = "{http://schemas.openxmlformats.org/officeDocument/2006/math}t"
_HEADING_STYLE = re.compile(r"heading ([1-9])$", re.IGNORECASE)
_BREAKS = {f"{_W}tab": " ", f"{_W}br": "\n", f"{_W}cr": "\n", f"{_W}noBreakHyphen": "-"}


async def extract_docx_text(path: str) -> Optional[str]:
    """Extract text from a DOCX and return markdown."""
    return await asyncio.to_thread(_extract, path)


def _extract(path: str) -> Optional[str]:
    try:
        from docx import Document  # noqa: PLC0415
    except ImportError as error:
        raise SyncFailureError("python-docx required for DOCX text extraction") from error
    name = os.path.basename(path)
    try:
        with zipfile.ZipFile(path) as file:
            if unpacks_to_too_much(file):
                logger.warning(f"DOCX {name}: it unpacks to too much")
                return None
        document = Document(path)
    except Exception as error:
        logger.warning(f"Failed to open DOCX {name}: {type(error).__name__}")
        return None
    markdown = _Reader(document).read()
    if len(markdown) < MIN_TOTAL_CHARS:
        logger.debug(f"DOCX {name}: only {len(markdown)} chars extracted, insufficient")
        return None
    return markdown


class _Reader:
    """One document."""

    def __init__(self, document: Any) -> None:
        self._document = document
        styles = document.styles.element
        self._styles = {style.get(f"{_W}styleId"): style for style in styles.iter(f"{_W}style")}
        self._usual = next(
            (
                key
                for key, style in self._styles.items()
                if style.get(f"{_W}default") in ("1", "true")
                and style.get(f"{_W}type") == "paragraph"
            ),
            None,
        )
        self._numbers = _Numbers(document, self)
        self._notes: dict[str, str] = {}
        self._marks: dict[tuple[str, str | None], str] = {}

    def read(self) -> str:
        """All of it."""
        body = [text for text in self._blocks(self._document.element.body) if text]
        section = self._document.sections[0] if self._document.sections else None
        over, under = (
            [text for part in parts for text in self._edge(part)]
            for parts in (
                (section.first_page_header, section.header) if section else (),
                (section.first_page_footer, section.footer) if section else (),
            )
        )
        notes = [f"[{key}] {text}" for key, text in self._notes.items()]
        return "\n\n".join([*over, *body, *notes, *under]).strip()

    def _edge(self, part: Any) -> list[str]:
        """The lines of a page's head or foot, without its number."""
        try:
            if part.is_linked_to_previous:
                return []
            texts = self._blocks(part._element)
            return [text for text in texts if text and not may_be_page_number(text)]
        except (KeyError, AttributeError):
            return []

    # ── blocks ───────────────────────────────────────────────────────

    def _blocks(self, parent: Any) -> Iterator[str]:
        """The paragraphs and tables under ``parent``, through what only wraps them."""
        for child in parent:
            if child.tag == f"{_W}p":
                yield self._paragraph(child)
                for box in _within(child, f"{_W}txbxContent"):
                    yield from self._blocks(box)
            elif child.tag == f"{_W}tbl":
                yield self._table(child)
            elif child.tag not in _NOT_TEXT and child.tag != f"{_W}sectPr":
                yield from self._blocks(child)

    def _paragraph(self, paragraph: Any) -> str:
        number = self._numbers.before(paragraph)  # also of an empty one: it counts
        lines = [" ".join(line.split()) for line in self._text(paragraph).split("\n")]
        text = "\n".join(filter(None, lines))
        if not text:
            return ""
        level = self.level(paragraph)
        if level is not None and len(text) <= HEADING:
            said = f"{number} {text}" if number and number != "-" else text
            return f"{'#' * min(level + 1, 6)} {said.replace(chr(10), ' ')}"
        bold = self._bold_at_the_start(paragraph)
        said = f"{number} " if number else ""
        if not bold or number == "-" or not text.startswith(bold):
            return said + text
        # "**12.** Treatment for …", "**4.1 War** is …": how a policy marks its clauses.
        return f"**{said}{bold}**{text[len(bold) :]}"

    def _text(self, element: Iterable[Any]) -> str:
        parts: list[str] = []
        for child in element:
            if child.tag in _NOT_TEXT:
                continue
            if child.tag == f"{_W}r":
                parts.append(self._run(child))
            elif child.tag in (f"{_W}t", _MATHS):
                parts.append(child.text or "")
            elif child.tag == f"{_W}sym":
                code = child.get(f"{_W}char") or "0"
                parts.append(sign(int(code, 16), child.get(f"{_W}font")))
            elif child.tag in _BREAKS:
                parts.append(_BREAKS[child.tag])
            elif child.tag in (f"{_W}footnoteReference", f"{_W}endnoteReference"):
                parts.append(self._note(child))
            else:
                parts.append(self._text(child))
        return "".join(parts)

    def _run(self, run: Any) -> str:
        """Letters of one look: none of what Word hides, and signs for a picture font's letters."""
        if _is_on(run.find(f"{_W}rPr/{_W}vanish")):
            return ""
        parts = self._text(list(run))
        fonts = run.find(f"{_W}rPr/{_W}rFonts")
        font = fonts.get(f"{_W}ascii") if fonts is not None else None
        return in_signs(parts, font) if is_picture_font(font) and _is_letters(run) else parts

    def _note(self, reference: Any) -> str:
        """The mark of a footnote; its text is written at the end, under the same mark."""
        key = (reference.tag, reference.get(f"{_W}id"))
        if key not in self._marks:  # asked for twice, it is one
            self._marks[key] = self._new_note(reference)
        return self._marks[key]

    def _new_note(self, reference: Any) -> str:
        kind = "footnotes" if reference.tag.endswith("footnoteReference") else "endnotes"
        wanted = reference.get(f"{_W}id")
        for relation in self._document.part.rels.values():
            if relation.reltype.endswith(f"/{kind}") and not relation.is_external:
                from lxml import etree  # noqa: PLC0415

                parser = etree.XMLParser(resolve_entities=False, no_network=True)
                for note in etree.fromstring(relation.target_part.blob, parser):
                    if note.get(f"{_W}id") == wanted:
                        text = " ".join(" ".join(self._blocks(note)).split())
                        if text:
                            key = str(len(self._notes) + 1)
                            self._notes[key] = text
                            return f"[{key}]"
        return ""

    # ── tables ───────────────────────────────────────────────────────

    def _table(self, table: Any) -> str:
        rows: list[list[str]] = []
        said: list[list[str]] = []  # what each cell holds, read once: reading it counts its clauses
        merged: list[Merged] = []
        begun: dict[int, Merged] = {}  # by its column, a merged cell that may go on
        for row in _within(table, f"{_W}tr"):
            at = len(rows)
            cells: list[str] = [""] * _value(row, "trPr/gridBefore")
            for cell in _within(row, f"{_W}tc"):
                column, wide = len(cells), max(1, _value(cell, "tcPr/gridSpan", 1))
                down = cell.find(f"{_W}tcPr/{_W}vMerge")
                goes_on = down is not None and down.get(f"{_W}val") != "restart"
                if goes_on and column in begun:
                    begun[column] = replace(begun[column], bottom=at)
                else:
                    if column in begun:
                        merged.append(begun.pop(column))
                    begun[column] = Merged(at, at, column, column + wide - 1)
                texts = [text for text in self._blocks(cell) if text]
                said.append(texts)
                cells.append("" if goes_on else " ".join(map(_in_a_cell, texts)))
                cells += [""] * (wide - 1)
            rows.append(cells)
        merged += begun.values()
        if max(map(len, rows), default=0) <= 1:  # a frame around text
            return "\n\n".join(text for texts in said for text in texts)
        return to_markdown(rows, [m for m in merged if m.bottom > m.top or m.right > m.left])

    # ── styles ───────────────────────────────────────────────────────

    def said_of(self, paragraph: Any, path: str) -> Any:
        """What the paragraph says of itself, or its style, or the style that one is based on."""
        steps = "/".join(f"{_W}{step}" for step in path.split("/"))
        if (found := paragraph.find(steps)) is not None:
            return found
        named = paragraph.find(f"{_W}pPr/{_W}pStyle")
        key = named.get(f"{_W}val") if named is not None else self._usual
        for _ in range(20):
            style = self._styles.get(key)
            if style is None:
                return None
            if (found := style.find(steps)) is not None:
                return found
            based = style.find(f"{_W}basedOn")
            key = based.get(f"{_W}val") if based is not None else None
        return None

    def level(self, paragraph: Any) -> int | None:
        """0 for a first heading; None for text."""
        found = self.said_of(paragraph, "pPr/outlineLvl")
        if found is not None:
            level = int(found.get(f"{_W}val") or 9)
            return level if level < 9 else None
        # Other programs leave the level out. The name of the style is English in every Word.
        named = paragraph.find(f"{_W}pPr/{_W}pStyle")
        key = named.get(f"{_W}val") if named is not None else None
        for _ in range(20):
            style = self._styles.get(key)
            if style is None:
                return None
            name = _value_of(style.find(f"{_W}name")) or ""
            if name.lower() == "title":
                return 0
            if heading := _HEADING_STYLE.match(name):
                return int(heading[1]) - 1
            key = _value_of(style.find(f"{_W}basedOn"))
        return None

    def rule_of_style(self, key: str | None) -> Any:
        """The list that a style of lists stands for."""
        style = self._styles.get(key)
        return None if style is None else style.find(f"{_W}pPr/{_W}numPr/{_W}numId")

    def _bold_at_the_start(self, paragraph: Any) -> str:
        """The bold words that a paragraph begins with; all of them when all is bold."""
        styled = _is_on(self.said_of(paragraph, "rPr/b"))
        bold: list[str] = []
        for run in _within(paragraph, f"{_W}r"):
            if not (said := self._text(run)).strip():
                bold.append(said)
                continue
            own = run.find(f"{_W}rPr/{_W}b")
            if not (styled if own is None else _is_on(own)):
                break
            bold.append(said)
        found = " ".join("".join(bold).split())
        return found if len(found) <= HEADING else ""


class _Numbers:
    """Word's own counting: "4.", "4.1", "(a)", "iii."; the file holds only the rule."""

    def __init__(self, document: Any, reader: _Reader) -> None:
        self._reader = reader
        self._lists: dict[str | None, tuple[str, dict[int, Any], dict[int, int]]] = {}
        self._at: dict[str, dict[int, int]] = defaultdict(dict)
        self._begun: set[str | None] = set()
        try:
            rules = document.part.numbering_part.element
        except (KeyError, NotImplementedError):
            return
        kinds = {kind.get(f"{_W}abstractNumId"): kind for kind in rules.iter(f"{_W}abstractNum")}
        lists = {one.get(f"{_W}numId"): one for one in rules.iter(f"{_W}num")}
        for key, one in lists.items():
            kind = _value_of(one.find(f"{_W}abstractNumId"))
            rule = kinds.get(kind)
            if rule is not None and (link := _value_of(rule.find(f"{_W}numStyleLink"))):
                other = lists.get(_value_of(reader.rule_of_style(link)))
                if other is not None:  # the rule is where the style of lists has it
                    kind = _value_of(other.find(f"{_W}abstractNumId"))
                    rule = kinds.get(kind)
            levels = {} if rule is None else _levels(rule)
            starts: dict[int, int] = {}
            for change in one.iter(f"{_W}lvlOverride"):
                number = int(change.get(f"{_W}ilvl") or 0)
                if (own := change.find(f"{_W}lvl")) is not None:
                    levels[number] = own
                if (start := _value_of(change.find(f"{_W}startOverride"))) and start.isdecimal():
                    starts[number] = int(start)
            # Lists of one kind count on together, but for the levels that one starts again.
            self._lists[key] = (f"kind-{kind}", levels, starts)

    def before(self, paragraph: Any) -> str:
        """What Word writes before this paragraph; "-" for a dot."""
        key, level = self._place(paragraph)
        count, levels, starts = self._lists.get(key, ("", {}, {}))
        if level not in levels:
            return ""
        first = {one: starts.get(one, _start(rule)) for one, rule in levels.items()}
        at = self._at[count]
        if key not in self._begun:
            self._begun.add(key)
            for one in starts:
                at.pop(one, None)
        at[level] = at[level] + 1 if level in at else first[level]
        for deeper in [one for one in at if one > level and _starts_after(levels.get(one), level)]:
            del at[deeper]
        if _format(levels[level]) == "bullet":
            return "-"
        text = _value_of(levels[level].find(f"{_W}lvlText")) or ""
        in_digits = _is_on(levels[level].find(f"{_W}isLgl"))  # "2.1" under the article "II."
        for one in range(level + 1):
            if one in levels and f"%{one + 1}" in text:
                form = "decimal" if in_digits else _format(levels[one])
                text = text.replace(f"%{one + 1}", _written(at.get(one, first[one]), form))
        return " ".join(text.split())

    def _place(self, paragraph: Any) -> tuple[str | None, int]:
        """The list a paragraph is in, and its level there."""
        if paragraph.find(f"{_W}pPr/{_W}rPr/{_W}del") is not None:
            return None, 0  # it was taken out, and is still in the file
        rule = self._reader.said_of(paragraph, "pPr/numPr")
        if rule is None:
            return None, 0
        key = _value_of(rule.find(f"{_W}numId"))  # 0 takes it out of its style's list
        if key is None and (styled := self._of_the_style(paragraph)) is not None:
            key = _value_of(styled.find(f"{_W}numId"))
        return key, int(_value_of(rule.find(f"{_W}ilvl")) or 0)

    def _of_the_style(self, paragraph: Any) -> Any:
        """The rule of the paragraph's style, when its own names a level and no list."""
        bare = paragraph.makeelement(paragraph.tag)
        properties = paragraph.makeelement(f"{_W}pPr")
        if (named := paragraph.find(f"{_W}pPr/{_W}pStyle")) is not None:
            copy = paragraph.makeelement(named.tag, dict(named.attrib))
            properties.append(copy)
        bare.append(properties)
        return self._reader.said_of(bare, "pPr/numPr")


def _levels(rule: Any) -> dict[int, Any]:
    return {int(level.get(f"{_W}ilvl") or 0): level for level in rule.iter(f"{_W}lvl")}


def _starts_after(level: Any, higher: int) -> bool:
    """Whether a level counts from its start again when a higher one has counted."""
    after = None if level is None else _value_of(level.find(f"{_W}lvlRestart"))
    return after is None or not after.isdecimal() or higher < int(after)


def _is_letters(run: Any) -> bool:
    """Whether a run has letters of its own, and not only signs that are known by their code."""
    return run.find(f"{_W}t") is not None and run.find(f"{_W}sym") is None


def _within(parent: Any, tag: str) -> Iterator[Any]:
    """The nearest elements of this kind under ``parent``: not those of a table inside a table."""
    for child in parent:
        if child.tag == tag:
            yield child
        elif child.tag not in (f"{_W}tbl", _FALLBACK, f"{_W}del", f"{_W}moveFrom"):
            yield from _within(child, tag)


def _in_a_cell(text: str) -> str:
    """Without the marks that make a line a heading: in a cell it is none."""
    return text.lstrip("# ") if text.startswith("#") else text


def _value_of(element: Any) -> str | None:
    return None if element is None else element.get(f"{_W}val")


def _value(element: Any, path: str, usual: int = 0) -> int:
    found = _value_of(element.find("/".join(f"{_W}{step}" for step in path.split("/"))))
    return min(int(found), 200) if found and found.isdecimal() else usual


def _is_on(element: Any) -> bool:
    return element is not None and _value_of(element) not in ("0", "false", "off", "none")


def _start(level: Any) -> int:
    found = _value_of(level.find(f"{_W}start"))
    return int(found) if found and found.isdecimal() else 1


def _format(level: Any) -> str:
    return _value_of(level.find(f"{_W}numFmt")) or "decimal"


def _written(number: int, form: str) -> str:
    if form in ("lowerLetter", "upperLetter") and number > 0:
        letters = chr(97 + (number - 1) % 26) * ((number - 1) // 26 + 1)  # z, then aa
        return letters.upper() if form == "upperLetter" else letters
    if form in ("lowerRoman", "upperRoman") and 0 < number < 4_000:
        roman, left = "", number
        for value, sign in _ROMAN:
            roman += sign * (left // value)
            left %= value
        return roman if form == "upperRoman" else roman.lower()
    if form == "none":
        return ""
    return f"{number:02d}" if form == "decimalZero" else str(number)


_ROMAN = (
    (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"),
    (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"),
)  # fmt: skip
