"""Direct text extraction from legacy .doc (Word Binary Format) files using olefile.

🔴 Gooclaim (T560). Upstream took the text to stand right after the file's header, in one byte a
letter: real files gave nothing, or the first half of a text of two bytes a letter, and nothing said
so. Now the text is read as Word reads it, by [MS-DOC] 2.4.1: the piece table says where each part
stands and how it is written. From the paragraphs' properties: which are headings, and which are
cells of a table (`grid.py` writes it where it stands).

Not read: the numbers that Word counts itself ("4.1"), and pictures. A file with no piece table is
read as before; none that Word 97 or later wrote is without one.

A 50 MB file-size cap is enforced to keep memory bounded (~1.5x file size).
"""

from __future__ import annotations

import asyncio
import os
import struct
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass
from typing import Optional, Tuple

import olefile  # type: ignore[import-untyped]

from airweave.core.logging import logger
from airweave.domains.converters.grid import to_markdown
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
_PLACE_OF_PIECES, _PLACE_OF_PARAGRAPHS = 33, 13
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


@dataclass(frozen=True)
class _Paragraph:
    text: str
    #: 1 to 9: "Heading 1" to "Heading 9", which every Word file has under these numbers
    style: int
    in_table: bool
    ends_row: bool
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
    letters, where = [], []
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
        where += range(at, at + len(said) * width, width)
    text = "".join(letters)
    start, size = places(_PLACE_OF_PARAGRAPHS)
    properties = _properties(word, table[start : start + size])
    parts: dict[str, list[str]] = {}
    at = 0
    for part, offset in _PARTS:
        length = struct.unpack_from("<i", word, _lengths_at(word) + offset)[0]
        length = max(0, min(length, len(text) - at))
        found = _paragraphs(text[at : at + length], where[at : at + length], properties)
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


def _properties(word: bytes, pages: bytes) -> list[Tuple[int, int, bool, bool]]:
    """For each stretch of the file, by where it begins: style, in a table, ends a row."""
    count = (len(pages) - 4) // 8
    found = []
    for number in range(count):
        page = (struct.unpack_from("<I", pages, (count + 1) * 4 + number * 4)[0] & 0x3FFFFF) * 512
        if page + 512 > len(word):
            continue
        many = word[page + 511]
        if (many + 1) * 4 + many * 13 > 511:
            continue
        begins = struct.unpack_from(f"<{many + 1}I", word, page)
        for one in range(many):
            at = page + word[page + (many + 1) * 4 + one * 13] * 2
            found.append(
                (begins[one], *(_said_of(word, at, page + 511) if at > page else (0, False, False)))
            )
    return sorted(found)


def _said_of(word: bytes, at: int, end: int) -> Tuple[int, bool, bool]:
    size = word[at] * 2 - 1
    at += 1
    if size < 0:
        size = word[at] * 2
        at += 1
    end = min(at + size, end)
    if at + 2 > end:
        return 0, False, False
    style = struct.unpack_from("<H", word, at)[0]
    at += 2
    in_table = ends_row = False
    while at + 3 <= end:
        name = struct.unpack_from("<H", word, at)[0]
        at += 2
        if name == _IN_TABLE:
            in_table = bool(word[at])
        elif name == _ENDS_ROW:
            ends_row = bool(word[at])
        if name == _DEFINES_TABLE:
            at += struct.unpack_from("<H", word, at)[0] + 1
        else:
            at += _SIZES[name >> 13] or 1 + word[at]
    return style, in_table, ends_row


def _paragraphs(
    text: str, where: list[int], properties: list[Tuple[int, int, bool, bool]]
) -> list[_Paragraph]:
    begins = [one[0] for one in properties]
    found, start = [], 0
    for end, letter in enumerate(text):
        if letter not in "\r\x07\x0c" and end + 1 < len(text):
            continue
        one = bisect_right(begins, where[end]) - 1
        style, in_table, ends_row = properties[one][1:] if one >= 0 else (0, False, False)
        said = _plain(text[start : end + 1])
        found.append(_Paragraph(said, style, in_table, ends_row, letter == "\x07"))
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
    rows: list[list[str]] = []
    row: list[str] = []
    cell: list[str] = []  # a cell may have several paragraphs

    def close() -> None:
        if cell:
            row.append(" ".join(cell))
            cell.clear()
        if row:  # a row that nothing ended
            rows.append(list(row))
            row.clear()
        if rows:
            blocks.append(to_markdown(rows))
            rows.clear()

    for one in paragraphs:
        if one.ends_row:
            rows.append(list(row))
            row.clear()
        elif one.in_table:
            cell.append(one.text)
            if one.ends_cell:
                row.append(" ".join(filter(None, cell)))
                cell.clear()
        else:
            close()
            if one.text:
                blocks.append(
                    f"{'#' * min(one.style, 6)} {one.text}" if 1 <= one.style <= 9 else one.text
                )
    close()
    return [block for block in blocks if block]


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
