"""Gooclaim (T560): a policy is cut at its clauses, a guide at its sections, a FAQ at its questions.

The semantic chunker fills a piece to a size: five clauses in one, a sixth cut in two, and "19. War,
invasion …" with nothing that says it is an EXCLUSION: an AI could read it as a cover. What the
field does, and so do we (Docling's hybrid chunker; StrucChunk for legal provisions):

- a piece begins at a heading and holds whole clauses; what belongs together (a clause and the
  points under it) stays together while it fits;
- small neighbours under one heading are joined;
- the headings a piece stands under are written over it: "D. EXCLUSIONS › II. SPECIFIC EXCLUSIONS";
- a clause too long for a piece is cut between its lines, its heading on every part.

Known by its FORM: Markdown headings, bold numbered clauses, and their numbering. A document without
them (a letter, a page of plain text) is left to the semantic chunker, as all were.

🔴 A wrong heading is worse than none: a cover under "EXCLUSIONS". What a heading stands under is
read from its numbering: "7." closes what was under "6."; "1." begins a list under what is there.
A number that does not follow (a "b." with no "a.", a "1." right after an "18." of the same size)
means that a heading between was not read; a page with nothing on it may have held one. Then nothing
is written over what comes, up to the next heading that says where it is.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace

from airweave.platform.chunkers.pages import Running, is_page_number

#: The longest piece, in characters, with the headings over it; as `tables.PIECE`.
PIECE = 2_000
#: What belongs together stays in one piece up to this long.
WHOLE = 1_500
#: Neighbours under one heading are joined up to this long: a definition of two lines finds little.
JOINED = 800
#: A longer line is a sentence that a parser took for a heading.
HEADING = 160
#: Fewer headings than this, and the document has no form to go by.
HEADINGS = 3
#: The headings written over a piece: the nearest ones, in all no longer than this.
OVER = 300

_MARKDOWN = re.compile(r"(#{1,6})[ \t]+(.+)$")
_BOLD = re.compile(r"\*\*[ \t]*(?=[^*]{0,12}[.):])(.+?)\*\*")
_MARKS = re.compile(r"</?u>|\*\*|__")
_PART = re.compile(r"(?:section|annexure|annex|chapter|part|schedule|appendix)\b", re.IGNORECASE)
_NUMBER = re.compile(
    r"\(?(?:(\d{1,3}(?:\.\d{1,3})+)[.):]?(?=\s)|(\d{1,3}|[ivxl]{1,6}|[a-z])[.):](?!\d))",
    re.IGNORECASE,
)
_FENCE = ("```", "~~~")
_BUILDER = frozenset({"# Metadata", "# Content"})  # written by the text builder over every document
_ROMAN = {"i": 1, "v": 5, "x": 10, "l": 50}


@dataclass(frozen=True)
class Heading:
    """A heading, where it stands, and the headings it stands under."""

    start: int
    title: str
    level: int
    style: str
    value: tuple[int, ...]
    over: tuple[Heading, ...] = ()

    @property
    def chain(self) -> tuple[Heading, ...]:
        """Those over it, and itself; nothing after a page that was not read."""
        return (*self.over, self) if self.title else ()


@dataclass(frozen=True)
class Line:
    """A line of the document that is kept."""

    text: str
    start: int
    end: int


@dataclass(frozen=True)
class Piece:
    """What is kept of ``text[start:end]``."""

    text: str
    start: int
    end: int


@dataclass
class _Section:
    """A heading and the lines up to the next one."""

    chain: tuple[Heading, ...]
    lines: list[Line] = field(default_factory=list)

    @property
    def size(self) -> int:
        return sum(len(line.text) + 1 for line in self.lines)

    @property
    def has_its_heading(self) -> bool:
        return bool(self.chain and self.lines) and self.chain[-1].start == self.lines[0].start


class Outline:
    """The headings of a whole document, so that a part of it knows what it stands under."""

    def __init__(self, text: str) -> None:
        """Read the headings of ``text``."""
        self.running = Running(text)
        self._headings: list[Heading] = []
        self._kept: set[str] = set()
        seen: dict[str, tuple[int, ...]] = {}
        unread = _unread(text)
        for line in _lines(text):
            while unread and unread[0] <= line.start:
                self._headings.append(Heading(unread.pop(0), "", 0, "", ()))
            chain = self._headings[-1].chain if self._headings else ()
            if heading := self._heading(line, chain):
                over = _over(chain, heading, seen.get(heading.style))
                self._headings.append(replace(heading, over=over))
                seen[heading.style] = heading.value
        self._starts = [heading.start for heading in self._headings]

    @property
    def has_form(self) -> bool:
        """Whether there are headings to go by."""
        return sum(bool(heading.title) for heading in self._headings) >= HEADINGS

    def at(self, place: int) -> tuple[Heading, ...]:
        """The headings the text at ``place`` stands under."""
        found = bisect_right(self._starts, place)
        return self._headings[found - 1].chain if found else ()

    def _is_new(self, start: int, end: int) -> bool:
        """Whether a heading, or a page that was not read, stands between."""
        return bisect_right(self._starts, start) != bisect_right(self._starts, end)

    def _heading(self, line: Line, chain: tuple[Heading, ...]) -> Heading | None:
        said = line.text.strip()
        if said in _BUILDER or said in self.running:
            return None
        if found := _MARKDOWN.match(said):
            level, title = len(found[1]), found[2]
        elif found := _BOLD.match(said):
            level, title = 7, found[1]
        else:
            return None
        title = _plain(title)
        if not any(char.isalpha() for char in title[2:]):  # "**19.** War, invasion": a bold number
            title = _plain(said)[:80]
        if not title or len(title) > HEADING:
            return None
        style, value = _numbering(title, chain)
        if level == 7 and not style:  # bold words that open a paragraph
            return None
        return Heading(line.start, title, level, style, value)

    def cut(self, text: str, start: int, end: int) -> list[Piece]:
        """``text[start:end]`` in pieces, each under its headings."""
        sections, at = [_Section(self.at(start))], start
        for line in _lines(text, start, end):
            said = line.text.strip()
            if said in self.running:
                # Kept once: a running foot often holds the product and its number.
                key = self.running.key(said)
                if any(char.isalpha() for char in said) and key not in self._kept:
                    self._kept.add(key)
                    sections[-1].lines.append(line)
                continue
            if not said and not sections[-1].lines:
                continue
            if self._is_new(at, line.start):
                sections.append(_Section(self.at(line.start)))
            at = line.start
            sections[-1].lines.append(line)
        kept = [section for section in sections if any(line.text.strip() for line in section.lines)]
        groups = list(_joined(list(_groups(kept, 0))))
        return [
            piece
            for group, after in zip(groups, [*groups, None][1:], strict=True)
            if not _is_said_by(group, after)
            for piece in _pieces(group)
        ]


def _lines(text: str, start: int = 0, end: int | None = None) -> Iterator[Line]:
    """The lines, without those of tables' code fences; a form feed is a line's end."""
    at = start
    fenced = False
    for raw in re.split(r"[\n\f]", text[start:end]):
        if raw.lstrip().startswith(_FENCE):
            fenced = not fenced
        said = raw.rstrip("\r")
        yield Line(f" {said}" if fenced and said.startswith("#") else said, at, at + len(raw))
        at += len(raw) + 1


def _plain(text: str) -> str:
    """Without the marks of Markdown."""
    return " ".join(_MARKS.sub("", text).split())


def _unread(text: str) -> list[int]:
    """Where the text goes on after each page that has none: before it a heading may be missing."""
    places, at, was_empty = [], 0, False
    for number, page in enumerate(text.split("\f")):
        is_empty = all(not line.strip() or is_page_number(line) for line in page.splitlines())
        if was_empty and not is_empty:
            places.append(at)
        was_empty = is_empty and number > 0
        at += len(page) + 1
    return places


def _numbering(title: str, chain: tuple[Heading, ...]) -> tuple[str, tuple[int, ...]]:
    """How a heading is numbered, and its number: "A." and 1, "ii." and 2, "4.2" and (4, 2)."""
    if _PART.match(title):
        return "part", ()
    found = _NUMBER.match(title)
    if not found:
        return "", ()
    said = found[1] or found[2]
    if said[0].isdigit():
        value = tuple(map(int, said.split(".")))
        return "1" + ".1" * (len(value) - 1), value
    letters, romans = ("A", "I") if said.isupper() else ("a", "i")
    letter = (ord(said.lower()) - 96,) if len(said) == 1 else ()
    follows = any(h.style == letters and letter and h.value[0] + 1 == letter[0] for h in chain)
    if (roman := _roman(said.lower())) and not follows:
        return romans, (roman,)
    return (letters, letter) if letter else ("", ())  # "To:" is a word


def _roman(said: str) -> int:
    values = [_ROMAN.get(char, 0) for char in said]
    if not all(values):
        return 0
    return sum(-v if v < max(values[i:]) else v for i, v in enumerate(values))


def _over(
    chain: tuple[Heading, ...], new: Heading, last: tuple[int, ...] | None
) -> tuple[Heading, ...]:
    """What ``new`` stands under, of ``chain``; ``last`` is the number before it of its kind."""
    if new.style == "part":
        return ()
    larger = tuple(h for h in chain if h.level < new.level or h.style == "part")
    if not new.style:
        return larger
    if len(new.value) > 1:
        for at, heading in enumerate(chain):
            if heading.value == new.value[:-1] and heading.style == new.style[:-2]:
                return chain[: at + 1]
    first = new.value[-1] == 1
    for at in reversed(range(len(chain))):
        if chain[at].style != new.style:
            continue
        if first and new.level > chain[at].level:
            return chain  # "A." again and written smaller, under "6.": a list of its own
        return chain[:at] if new.value > chain[at].value and not first else ()
    if first:
        return tuple(h for h in chain if h.level < new.level or h.style)
    # Numbers that run on through the document: "19." under the next chapter, after "18.".
    return larger if last and new.value == (*last[:-1], last[-1] + 1) else ()


def _is_said_by(group: Sequence[_Section], after: Sequence[_Section] | None) -> bool:
    """Whether this is a heading alone, and the next piece has it written over it."""
    if after is None or len(group) != 1 or not group[0].has_its_heading:
        return False
    said = [line.text.strip() for line in group[0].lines if line.text.strip()]
    title = group[0].chain[-1].title
    return len(said) == 1 and _plain(said[0].lstrip("#")) == title == _last(_parents(after))


def _last(headings: Sequence[Heading]) -> str:
    return headings[-1].title if headings else ""


def _groups(sections: Sequence[_Section], depth: int) -> Iterator[list[_Section]]:
    """What belongs together, whole while it fits, else what is under it."""
    if not sections:
        return
    if len(sections) == 1 or sum(section.size for section in sections) <= WHOLE:
        yield list(sections)
        return
    group: list[_Section] = []
    for section in sections:
        same = bool(group) and group[0].chain[: depth + 1] == section.chain[: depth + 1]
        if group and not (same and len(section.chain) > depth):
            yield from _groups(group, depth + 1)
            group = []
        group.append(section)
    if len(group) == len(sections) and all(s.chain == sections[0].chain for s in sections):
        yield list(sections)
        return
    yield from _groups(group, depth + 1)


def _parents(group: Sequence[_Section]) -> tuple[Heading, ...]:
    """The headings over a group that are not in it."""
    first = group[0]
    return first.chain[:-1] if first.has_its_heading else first.chain


def _joined(groups: list[list[_Section]]) -> Iterator[list[_Section]]:
    """Small neighbours under one heading together."""
    now: list[_Section] = []
    for group in groups:
        size = sum(section.size for section in (*now, *group))
        if now and (size > JOINED or _parents(now) != _parents(group)):
            yield now
            now = []
        now = [*now, *group]
    if now:
        yield now


def _path(headings: Sequence[Heading]) -> str:
    """The nearest headings, the outermost first."""
    said: list[str] = []
    for heading in reversed(headings):
        if sum(map(len, said)) + len(heading.title) > OVER:
            break
        said.insert(0, heading.title)
    return " › ".join(said)


def _pieces(group: Sequence[_Section]) -> list[Piece]:
    """One group in as few pieces as hold it, the headings over it on each."""
    parents = _parents(group)
    lines = [line for section in group for line in section.lines]
    head = _path(parents)
    # Cut in parts, the clause's own heading goes on each part after the first.
    own = _path((*parents, group[0].chain[-1])) if group[0].has_its_heading else head
    pieces: list[Piece] = []
    now: list[Line] = []

    def close() -> None:
        while now and not now[-1].text.strip():
            now.pop()
        if any(line.text.strip() for line in now):
            over = own if pieces else head
            body = "\n".join(line.text for line in now).strip("\n")
            pieces.append(Piece(f"{over}\n\n{body}" if over else body, now[0].start, now[-1].end))
        now.clear()

    room = PIECE - max(len(head), len(own)) - 2
    if sum(len(line.text) + 1 for line in lines) > room:
        room = min(room, WHOLE)
    for line in lines:
        for part in _parts(line, room):
            if now and sum(len(kept.text) + 1 for kept in now) + len(part.text) > room:
                close()
            if now or part.text.strip():
                now.append(part)
    close()
    return pieces


def _parts(line: Line, room: int) -> Iterator[Line]:
    """A line longer than a piece in parts: at the end of a sentence, else between words."""
    start, text = line.start, line.text
    while len(text) > room:
        ends = [found.end() for found in re.finditer(r"[.;:।](?=\s)", text[:room])]
        at = ends[-1] if ends and ends[-1] > room // 3 else text.rfind(" ", 1, room)
        at = at if at > 0 else room
        yield Line(text[:at], start, start + at)
        start, text = start + at, text[at:]
    yield Line(text, start, line.end)
