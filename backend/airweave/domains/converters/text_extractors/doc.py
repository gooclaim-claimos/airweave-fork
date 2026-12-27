"""Direct text extraction from legacy .doc (Word Binary Format) files using olefile.

🔴 Gooclaim (T560). Upstream took the text to stand right after the file's header, in one byte a
letter: real files gave nothing, or the first half of a text of two bytes a letter, and nothing said
so. Now the text is read as Word reads it, by [MS-DOC] 2.4.1: the piece table says where each part
stands and how it is written. From the paragraphs' properties: which are headings, and which are
cells of a table (`grid.py` writes it where it stands).

Left out, as in Word: text that is hidden, or taken out while changes were tracked. Not read: the
numbers that Word counts itself ("4.1"), and pictures. A file with no piece table is
read as before; none that Word 97 or later wrote is without one.

A 50 MB file-size cap is enforced to keep memory bounded (~1.5x file size).
"""

from __future__ import annotations

import asyncio
import os
import struct
from array import array
from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Any, Optional, Tuple

import olefile  # type: ignore[import-untyped]

from airweave.core.logging import logger
from airweave.domains.converters.grid import Merged, to_markdown
from airweave.platform.chunkers.pages import may_be_page_number

MIN_TOTAL_CHARS = 50
MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024  # 50 MB

# Character mapping for Word control codes
_CHAR_MAP = {
    0x0D: "\n",  # Paragraph mark
    0x07: "\t",  # Cell/row mark (tables)
    0x0C: "\n\n",  # Page break
    0x0B: "\n",  # Vertical tab / soft return
}


#: Where in the header's list of places each stands ([MS-DOC] 2.5.6).
_PLACE_OF_PIECES, _PLACE_OF_PARAGRAPHS, _PLACE_OF_LETTERS = 33, 13, 12
#: The parts of the text, in their order, by where their lengths stand (2.5.4). Not read: comments.
_PARTS = (
    ("text", 12),
    ("notes", 16),
    ("edges", 20),
    ("comments", 28),
    ("notes", 32),
    ("boxes", 36),
)
#: What a property takes, in bytes, by the last three bits of its name (2.6.1); 6 says it itself.
_SIZES = (1, 1, 2, 4, 2, 2, 0, 3)
_IN_TABLE, _ENDS_ROW, _DEFINES_TABLE = 0x2416, 0x2417, 0xD608
_DELETED, _HIDDEN, _BOLD = 0x0800, 0x083C, 0x0835
#: What ends a paragraph, a cell, a page.
_ENDS = frozenset("\r\x07\x0c")
#: A longer bold text is a text in bold.
HEADING = 300
#: Edges of cells nearer than this, in twentieths of a point, are one line that a hand drew.
_NEAR = 160


@dataclass(frozen=True)
class _Cells:
    """Where a row's cells stand: their edges, and for each how it is merged."""

    edges: tuple[int, ...]
    merged: tuple[int, ...]


@dataclass(frozen=True)
class _Look:
    """What the file says of a stretch of paragraphs."""

    #: 1 to 9: "Heading 1" to "Heading 9", which every Word file has under these numbers
    style: int = 0
    in_table: bool = False
    ends_row: bool = False
    cells: Optional[_Cells] = None


@dataclass(frozen=True)
class _Paragraph:
    text: str
    #: The bold words it begins with.
    bold: str
    look: _Look
    ends_cell: bool


def _by_the_piece_table(ole: olefile.OleFileIO, word: bytes) -> Optional[str]:
    """The text as Markdown; None for a file without a piece table, or one with a password."""
    if len(word) < 154 or struct.unpack_from("<H", word)[0] != 0xA5EC:
        return None
    flags = struct.unpack_from("<H", word, 10)[0]
    if flags & 0x0100:  # a password
        return None
    places = _places(word)
    name = "1Table" if flags & 0x0200 else "0Table"
    if places is None or not ole.exists(name):
        return None
    table = ole.openstream(name).read()
    start, size = places(_PLACE_OF_PIECES)
    pieces = _pieces(table[start : start + size])
    if not pieces:
        return None
    if sum(length for length, *_ in pieces) > len(word):  # pieces that name the same place again
        return None
    letters: list[str] = []
    where = array("Q")
    for length, at, width in pieces:
        raw = word[at : at + length * width]
        said = raw.decode("cp1252" if width == 1 else "utf-16-le", errors="replace")
        # A letter outside the first 65,536 (an emoji) is two of Word's and one of ours.
        said = (
            said
            if len(said) == length
            else "".join(chr(c[0]) for c in struct.iter_unpack("<H", raw))
        )
        letters.append(said)
        where.extend(range(at, at + len(said) * width, width))
    text = "".join(letters)
    start, size = places(_PLACE_OF_LETTERS)
    text, bold = _looked_at(text, where, _stretches(word, table[start : start + size], 1, _letters))
    start, size = places(_PLACE_OF_PARAGRAPHS)
    properties = _stretches(word, table[start : start + size], 13, _paragraph)
    parts: dict[str, list[str]] = {}
    at = 0
    for part, offset in _PARTS:
        length = struct.unpack_from("<i", word, _lengths_at(word) + offset)[0]
        length = max(0, min(length, len(text) - at))
        found = _paragraphs(
            text[at : at + length], where[at : at + length], bold[at : at + length], properties
        )
        parts.setdefault(part, []).extend(_blocks(found))
        at += length
    edges = [
        line
        for line in dict.fromkeys(parts["edges"])  # one head is there for each section
        if not may_be_page_number(line) and any(map(str.isalnum, line))
    ]
    said = [*edges, *parts["text"], *parts["notes"], *parts["boxes"]]
    return "\n\n".join(said).encode("utf-16", "surrogatepass").decode("utf-16", "replace").strip()


def _lengths_at(word: bytes) -> int:
    """Where the header's list of lengths begins."""
    return 34 + struct.unpack_from("<H", word, 32)[0] * 2 + 2


def _places(word: bytes) -> Optional[Callable[[int], Tuple[int, int]]]:
    """Where the header's list of places begins; ``None`` when it is too short to have ours."""
    lengths = _lengths_at(word)
    if len(word) < lengths + 48:
        return None
    first = lengths + struct.unpack_from("<H", word, lengths - 2)[0] * 4 + 2
    if len(word) < first or struct.unpack_from("<H", word, first - 2)[0] <= _PLACE_OF_PIECES:
        return None
    if len(word) < first + (_PLACE_OF_PIECES + 1) * 8:
        return None
    return lambda number: struct.unpack_from("<II", word, first + number * 8)


def _pieces(rules: bytes) -> list[Tuple[int, int, int]]:
    """The parts of the text in order: how many letters, where in the file, bytes for each."""
    at = 0
    while at + 3 <= len(rules) and rules[at] == 1:
        at += 3 + struct.unpack_from("<H", rules, at + 1)[0]
    if at + 5 > len(rules) or rules[at] != 2:
        return []
    size = min(struct.unpack_from("<I", rules, at + 1)[0], len(rules) - at - 5)
    count = (size - 4) // 12
    if count < 1:
        return []
    ends = struct.unpack_from(f"<{count + 1}I", rules, at + 5)
    pieces = []
    for number in range(count):
        place = struct.unpack_from("<I", rules, at + 5 + (count + 1) * 4 + number * 8 + 2)[0]
        length = ends[number + 1] - ends[number]
        if length < 0:
            return []
        is_narrow = bool(place & 0x40000000)
        place &= 0x3FFFFFFF
        pieces.append((length, place // 2 if is_narrow else place, 1 if is_narrow else 2))
    return pieces


def _stretches(
    word: bytes, pages: bytes, width: int, read: Callable[[bytes, int, int], Any]
) -> list[Tuple[int, Any]]:
    """What the file says of each stretch of itself, by where it begins (2.8.5, 2.8.6)."""
    count = (len(pages) - 4) // 8
    found: list[Tuple[int, Any]] = []
    for number in range(count):
        page = (struct.unpack_from("<I", pages, (count + 1) * 4 + number * 4)[0] & 0x3FFFFF) * 512
        if page + 512 > len(word):
            continue
        many = word[page + 511]
        if (many + 1) * 4 + many * width > 511:
            continue
        begins = struct.unpack_from(f"<{many + 1}I", word, page)
        for one in range(many):
            at = word[page + (many + 1) * 4 + one * width] * 2
            found.append((begins[one], read(word, page + at if at else 0, page + 511)))
    return sorted(found, key=lambda stretch: stretch[0])


def _rules(word: bytes, at: int, end: int) -> Iterator[Tuple[int, int, int]]:
    """The properties of a stretch: the name of each, and where its value begins and ends."""
    while at + 3 <= end:
        name = struct.unpack_from("<H", word, at)[0]
        at += 2
        size = _SIZES[name >> 13] or 1 + word[at]
        if name == _DEFINES_TABLE:
            size = struct.unpack_from("<H", word, at)[0] + 1
        yield name, at, min(at + size, len(word))
        at += size


def _letters(word: bytes, at: int, page_end: int) -> Tuple[bool, bool]:
    """Whether letters are to be read, and whether they are bold."""
    if not at:
        return True, False
    said = {
        name: word[value]
        for name, value, _ in _rules(word, at + 1, min(at + 1 + word[at], page_end))
    }
    # 0x81: the other way than the style; a style that hides its text is none that is seen.
    unread = said.get(_DELETED, 0) == 1 or said.get(_HIDDEN, 0) in (1, 0x81)
    return not unread, said.get(_BOLD, 0) in (1, 0x81)


def _paragraph(word: bytes, at: int, page_end: int) -> _Look:
    if not at:
        return _Look()
    size = word[at] * 2 - 1
    at += 1
    if size < 0:
        size = word[at] * 2
        at += 1
    end = min(at + size, page_end)
    if at + 2 > end:
        return _Look()
    style = struct.unpack_from("<H", word, at)[0]
    said = {name: (value, upto) for name, value, upto in _rules(word, at + 2, end)}
    cells = _cells(word[slice(*said[_DEFINES_TABLE])]) if _DEFINES_TABLE in said else None

    def is_on(name: int) -> bool:
        return name in said and bool(word[said[name][0]])

    return _Look(style, is_on(_IN_TABLE), is_on(_ENDS_ROW), cells)


def _cells(value: bytes) -> Optional[_Cells]:
    """[MS-DOC] 2.9.316: the count, the edges, and twenty bytes for each cell."""
    if len(value) < 3 or len(value) < 3 + (value[2] + 1) * 2:
        return None
    count = value[2]
    edges = struct.unpack_from(f"<{count + 1}h", value, 3)
    rules = value[3 + (count + 1) * 2 :].ljust(count * 20, b"\0")
    merged = tuple(struct.unpack_from("<H", rules, number * 20)[0] for number in range(count))
    return _Cells(edges, merged)


def _looked_at(
    text: str, where: Sequence[int], looks: list[Tuple[int, Tuple[bool, bool]]]
) -> Tuple[str, bytearray]:
    """The text with nothing where it is not to be read, and which of its letters are bold."""
    bold = bytearray(len(text))
    if not looks:
        return text, bold
    begins = [begin for begin, _ in looks]
    letters = list(text)
    begin, end, is_read, is_bold = 1, 0, True, False  # no stretch yet
    for number, place in enumerate(where):
        if not begin <= place < end:
            one = bisect_right(begins, place) - 1
            begin = begins[one] if one >= 0 else 0
            end = begins[one + 1] if one + 1 < len(begins) else 1 << 62
            is_read, is_bold = looks[one][1] if one >= 0 else (True, False)
        if not is_read and letters[number] not in _ENDS:
            letters[number] = "\0"
        bold[number] = is_bold
    return "".join(letters), bold


def _paragraphs(
    text: str, where: Sequence[int], bold: bytearray, looks: list[Tuple[int, _Look]]
) -> list[_Paragraph]:
    begins = [begin for begin, _ in looks]
    found, start = [], 0
    for end, letter in enumerate(text):
        if letter not in _ENDS and end + 1 < len(text):
            continue
        one = bisect_right(begins, where[end]) - 1
        look = looks[one][1] if one >= 0 else _Look()
        first_thin = bold.find(0, start, end)
        begun = text[start : end if first_thin < 0 else first_thin]
        said = _plain(text[start : end + 1])
        found.append(_Paragraph(said, _plain(begun), look, letter == "\x07"))
        start = end + 1
    return found


def _plain(text: str) -> str:
    """Without the instructions of fields (" HYPERLINK … ") and Word's own signs."""
    kept, inside = [], []
    for letter in text:
        if letter == "\x13":
            inside.append(True)
        elif letter == "\x14" and inside:
            inside[-1] = False
        elif letter == "\x15" and inside:
            inside.pop()
        elif not any(inside):
            kept.append(letter)
    said = "".join(kept).translate({0x0B: " ", 0x09: " ", 0x1E: "-", 0x1F: None, 0xA0: " "})
    return " ".join("".join(c for c in said if c >= " ").split())


def _blocks(paragraphs: list[_Paragraph]) -> list[str]:
    """The paragraphs, and the tables where they stand."""
    blocks: list[str] = []
    rows: list[Tuple[list[str], Optional[_Cells]]] = []
    row: list[str] = []
    cell: list[str] = []  # a cell may have several paragraphs

    def close() -> None:
        if cell:
            row.append(" ".join(cell))
            cell.clear()
        if row:  # a row that nothing ended
            rows.append((list(row), None))
            row.clear()
        if rows:
            blocks.append(_table(rows))
            rows.clear()

    for one in paragraphs:
        if one.look.ends_row:
            rows.append((list(row), one.look.cells))
            row.clear()
        elif one.look.in_table:
            cell.append(one.text)
            if one.ends_cell:
                row.append(" ".join(filter(None, cell)))
                cell.clear()
        else:
            close()
            blocks.append(_written(one))
    close()
    return [block for block in blocks if block]


def _written(one: _Paragraph) -> str:
    if one.text and 1 <= one.look.style <= 9:
        return f"{'#' * min(one.look.style, 6)} {one.text}"
    if one.bold and len(one.bold) <= HEADING and one.text.startswith(one.bold):
        return f"**{one.bold}**{one.text[len(one.bold) :]}"  # how a policy marks its clauses
    return one.text


def _table(rows: list[Tuple[list[str], Optional[_Cells]]]) -> str:
    """Each cell in the columns that its edges are over.

    🔴 A cell over two columns is written as one wide cell. By their count, the rate after it stood
    under the next column's name (review, 2026-12-27).
    """
    rows = [(_with_the_merged(texts, cells), cells) for texts, cells in rows]
    if any(cells is None or len(cells.merged) != len(texts) for texts, cells in rows):
        # the edges are not all known: by their count, as they come
        return to_markdown([texts for texts, _ in rows])
    tables: list[list[Tuple[list[str], _Cells]]] = []
    for texts, cells in rows:
        if tables and _is_of(cells, _finest(tables[-1])):
            tables[-1].append((texts, cells))
        else:  # a table directly after another, with other columns
            tables.append([(texts, cells)])
    return "\n\n".join(map(_by_edges, tables))


def _finest(rows: list[Tuple[list[str], _Cells]]) -> _Cells:
    """The row with the most cells: its edges are the table's columns."""
    return max((cells for _, cells in rows), key=lambda cells: len(cells.merged))


def _is_of(cells: _Cells, finest: _Cells) -> bool:
    """Whether a row is of a table: as many cells, or no edge where the other has none."""
    few, many = sorted((cells.edges, finest.edges), key=len)
    return len(few) == len(many) or all(
        min(abs(edge - other) for other in many) <= _NEAR for edge in few
    )


def _by_edges(rows: list[Tuple[list[str], _Cells]]) -> str:
    lines = _finest(rows).edges
    grid = [[""] * (len(lines) - 1) for _ in rows]
    merged: list[Merged] = []
    begun: dict[int, Merged] = {}  # by its column, a merged cell that may go on
    for at, (texts, cells) in enumerate(rows):
        places = range(len(lines))  # as many cells: one in each, however a hand moved the edges
        if len(cells.edges) != len(lines):
            places = [min(places, key=lambda n: abs(lines[n] - edge)) for edge in cells.edges]
        for text, (left, after), rule in zip(texts, pairwise(places), cells.merged, strict=True):
            if left + 1 >= len(lines):
                continue
            if rule & 2 and not text and (before := _beside(begun, at, left)) is not None:
                begun[before] = replace(begun[before], right=max(left, after - 1))
                continue  # it is one with the cell before it
            down = rule >> 5 & 3
            if down == 1 and left in begun:
                begun[left] = replace(begun[left], bottom=at)
                continue
            grid[at][left] = " ".join(filter(None, (grid[at][left], text)))
            if left in begun:
                merged.append(begun.pop(left))
            begun[left] = Merged(at, at, left, max(left, after - 1))
    merged += begun.values()
    return to_markdown(grid, [m for m in merged if m.bottom > m.top or m.right > m.left])


def _with_the_merged(texts: list[str], cells: Optional[_Cells]) -> list[str]:
    """Some programs write no text at all for a cell that is one with the cell before it."""
    if cells is None or len(texts) + sum(rule >> 1 & 1 for rule in cells.merged) != len(
        cells.merged
    ):
        return texts
    left = iter(texts)
    return ["" if rule & 2 else next(left) for rule in cells.merged]


def _beside(begun: dict[int, Merged], at: int, left: int) -> Optional[int]:
    """The column of the cell just before ``left`` in this row."""
    found = [column for column, one in begun.items() if one.bottom == at and one.right == left - 1]
    return found[0] if found else None


def _parse_fib(word_stream: bytes) -> Optional[Tuple[int, int, bool]]:
    """Parse the FIB header and return (text_start, ccp_text, f_encrypted).

    **Text-offset heuristic:** this function assumes text starts immediately
    after the FIB structure ends. Per the Word Binary Format spec ([MS-DOC]
    §2.5.1), text is located at the file offset given by ``fcClx`` in
    ``FibRgFcLcb97``, which points to the piece table. For simple (non-complex)
    documents created by standard Word versions the text does reside right
    after the FIB, so this heuristic works in practice.

    For complex documents, fast-saved files, or unusual structures, text may
    be at a different offset. In those cases extraction produces garbage or
    too few characters, and the caller returns ``None`` (triggering OCR
    fallback via the <50-character threshold).

    The FIB layout is:
      FibBase (32 bytes)
      + csw (2) + FibRgW (csw * 2)
      + clw (2) + FibRgLw (clw * 4)
      + cbRgFcLcb (2) + FibRgFcLcb (cbRgFcLcb * 8)
      + cswNew (2) + FibRgCswNew (cswNew * 2)  [optional]

    Returns None if the stream is not a valid Word document.
    """
    if len(word_stream) < 68:
        return None

    wIdent = struct.unpack_from("<H", word_stream, 0)[0]
    if wIdent not in (0xA5DC, 0xA5EC):
        logger.debug(f"DOC: unexpected FIB wIdent=0x{wIdent:04X}, not a valid Word document")
        return None

    flags_a = struct.unpack_from("<H", word_stream, 10)[0]
    f_encrypted = bool(flags_a & 0x0100)

    # Walk the FIB to find ccpText and compute the FIB end (= text start)
    csw = struct.unpack_from("<H", word_stream, 32)[0]
    fibrg_w_end = 34 + csw * 2

    if len(word_stream) < fibrg_w_end + 2:
        return None

    clw = struct.unpack_from("<H", word_stream, fibrg_w_end)[0]
    fibrg_lw_start = fibrg_w_end + 2
    fibrg_lw_end = fibrg_lw_start + clw * 4

    # ccpText is at offset 12 into FibRgLw97
    ccp_text_offset = fibrg_lw_start + 12
    if len(word_stream) < ccp_text_offset + 4:
        return None
    ccp_text = struct.unpack_from("<I", word_stream, ccp_text_offset)[0]

    if len(word_stream) < fibrg_lw_end + 2:
        return None

    # FibRgFcLcb — variable-length array of fc/lcb pairs
    cbRgFcLcb = struct.unpack_from("<H", word_stream, fibrg_lw_end)[0]
    fibrg_fclcb_end = fibrg_lw_end + 2 + cbRgFcLcb * 8

    # FibRgCswNew — optional trailing section
    fib_end = fibrg_fclcb_end
    if fibrg_fclcb_end + 2 <= len(word_stream):
        cswNew = struct.unpack_from("<H", word_stream, fibrg_fclcb_end)[0]
        fib_end = fibrg_fclcb_end + 2 + cswNew * 2

    text_start = fib_end

    return text_start, ccp_text, f_encrypted


def _try_decode_text(word_stream: bytes, text_start: int, ccp_text: int) -> Optional[str]:
    """Try to decode text from the WordDocument stream in cp1252, then UTF-16LE."""
    # Try single-byte (cp1252) first — most common for .doc
    text_end_1byte = text_start + ccp_text
    if text_end_1byte <= len(word_stream):
        try:
            raw = word_stream[text_start:text_end_1byte]
            text = _clean_text(raw.decode("cp1252", errors="replace"))
            if len(text.strip()) >= MIN_TOTAL_CHARS:
                return text
        except Exception:
            pass  # Decoding failed — fall through to try UTF-16LE

    # Try UTF-16LE (2 bytes per char)
    text_end_2byte = text_start + ccp_text * 2
    if text_end_2byte <= len(word_stream):
        try:
            raw = word_stream[text_start:text_end_2byte]
            text = _clean_text(raw.decode("utf-16-le", errors="replace"))
            if len(text.strip()) >= MIN_TOTAL_CHARS:
                return text
        except Exception:
            pass  # Both encodings failed — caller returns None

    return None


def _extract_text_from_word_stream(word_stream: bytes) -> Optional[str]:  # noqa: C901
    """Parse the FIB and extract the main document text from a WordDocument stream."""
    parsed = _parse_fib(word_stream)
    if parsed is None:
        return None

    text_start, ccp_text, f_encrypted = parsed

    if f_encrypted:
        logger.debug("DOC: document is encrypted, cannot extract text")
        return None

    if ccp_text == 0:
        logger.debug("DOC: ccpText is 0, empty document")
        return None

    return _try_decode_text(word_stream, text_start, ccp_text)


def _replace_char(ch: str) -> Optional[str]:
    """Map a single character through Word control code rules."""
    code = ord(ch)
    if ch in ("\n", "\t"):
        return ch
    if code in _CHAR_MAP:
        return _CHAR_MAP[code]
    if code < 0x20 and code not in (0x09, 0x0A):
        return None  # skip control characters
    if code == 0xFFFD:
        return None  # skip replacement characters from decode errors
    return ch


def _clean_text(text: str) -> str:
    """Clean extracted text by removing control characters and normalizing whitespace."""
    cleaned = [repl for ch in text if (repl := _replace_char(ch)) is not None]
    text = "".join(cleaned)

    lines = [line.rstrip() for line in text.splitlines()]
    result_lines: list[str] = []
    blank_count = 0
    for line in lines:
        if not line:
            blank_count += 1
            if blank_count <= 2:
                result_lines.append(line)
        else:
            blank_count = 0
            result_lines.append(line)

    return "\n".join(result_lines).strip()


async def extract_doc_text(path: str) -> Optional[str]:
    """Extract text from a legacy .doc file and return it as plain text.

    Returns None if extraction fails or yields fewer than MIN_TOTAL_CHARS
    characters, signalling the caller to fall back to OCR.
    """
    return await asyncio.to_thread(_extract_from_ole, path)


def _extract_from_ole(path: str) -> Optional[str]:
    """Synchronous OLE2 extraction logic, called via asyncio.to_thread."""
    name = os.path.basename(path)
    file_size = os.path.getsize(path)

    if file_size > MAX_FILE_SIZE_BYTES:
        logger.warning(
            "DOC %s: file size %.1f MB exceeds %d MB cap, skipping",
            name,
            file_size / 1024 / 1024,
            MAX_FILE_SIZE_BYTES // (1024 * 1024),
        )
        return None

    if file_size == 0:
        logger.debug("DOC %s: empty file", name)
        return None

    if not olefile.isOleFile(path):
        logger.debug("DOC %s: not a valid OLE2 file", name)
        return None

    try:
        with olefile.OleFileIO(path) as ole:
            if not ole.exists("WordDocument"):
                logger.debug("DOC %s: no WordDocument stream found", name)
                return None

            word_stream = ole.openstream("WordDocument").read()
            text = _by_the_piece_table(ole, word_stream)
            if text is None:
                text = _extract_text_from_word_stream(word_stream)

            if not text or len(text.strip()) < MIN_TOTAL_CHARS:
                chars = len(text.strip()) if text else 0
                logger.debug("DOC %s: extracted %d chars, insufficient", name, chars)
                return None

            logger.debug("DOC %s: extracted %d chars", name, len(text.strip()))
            return text

    except Exception as exc:
        logger.warning("DOC %s: extraction error: %s", name, exc)
        return None
