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

🔴 A wrong heading is worse than none: a cover under "EXCLUSIONS". So one is written over a piece
only on proof, which is the numbering: "7." after "6." stands where "6." does; "1." begins a list
under what is there. Where a number does not follow, a page had nothing on it, or a line looks like
a chapter that the parser did not mark, a heading may be missing: nothing is written over what
comes, up to the next heading that says where it is. And one guard over all of it: what is paid and
what is not paid never stand under each other, whatever the numbers say.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace

from airweave.platform.chunkers.pages import WORDS, Running
from airweave.platform.chunkers.paid import disagree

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
#: A short line with one of these may begin a chapter of its own, whatever stands over it.
_CHAPTER = re.compile(
    r"\b(?:exclu|excep|benefit|cover|condition|definition|claim|premium|schedule|grievance|general"
    r"|waiting|payable|limit|disallow|deduction|not\b|nahi|what we)|अपवर्जन|बहिष्करण|लाभ|कवर|दावा",
    re.IGNORECASE,
)
_FENCE = ("```", "~~~")
_BUILDER = frozenset({"# Metadata", "# Content"})  # written by the text builder over every document
_ROMAN = {"i": 1, "v": 5, "x": 10, "l": 50}


#: How a line is numbered, and its number: "1.1" and (7, 15).
type Number = tuple[str, tuple[int, ...]]


@dataclass(frozen=True)
class Heading:
    """A heading, where it stands, and what is known of the headings around it.

    ``title`` is empty where a heading may be missing. ``over``: those it surely stands under.
    ``open``: those a later number may go on from, whether or not this one stands under them.
    """

    start: int
    title: str
    level: int
    style: str = ""
    value: tuple[int, ...] = ()
    over: tuple[Heading, ...] = ()
    open: tuple[Heading, ...] = ()

    @property
    def chain(self) -> tuple[Heading, ...]:
        """Those over it, and itself."""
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
    after_a_gap: bool = False
    lines: list[Line] = field(default_factory=list)

    @property
    def size(self) -> int:
        return sum(len(line.text) + 1 for line in self.lines)

    @property
    def has_its_heading(self) -> bool:
        return bool(self.chain and self.lines) and self.chain[-1].start == self.lines[0].start


class _Lists:
    """The numbered points in the text: since the last heading, and those that headings cut."""

    def __init__(self) -> None:
        self.points: set[Number] = set()
        self._before: list[tuple[Heading, set[Number]]] = []

    def end(self) -> None:
        """No list goes on from here."""
        self.points, self._before = set(), []

    def cut_by_a_heading(self, last: Heading | None) -> None:
        """A heading comes, after the points under ``last``."""
        if last and self.points:
            self._before.append((last, self.points))
        self.points = set()

    def goes_on(self, numbered: Number, last: Heading | None) -> Heading | None:
        """The heading this line goes back to, when a list goes on that a heading had cut.

        "7.14 …", the heading "**(i)** Any sterilization", then "7.15 War": not under "(i)", but
        where 7.14 was. Only a heading that is over the last one too, so what is said stays true.
        """
        style, value = numbered
        if last is None or not value or value[-1] == 1:
            return None
        before = (style, (*value[:-1], value[-1] - 1))
        if before in self.points or (last.style, last.value) == before:
            return None
        for at in range(len(self._before) - 1, -1, -1):
            heading, points = self._before[at]
            if before in points:
                if not heading.title or heading not in last.chain[:-1]:
                    return None
                self.points = points
                del self._before[at:]
                return heading
        return None


class Outline:
    """The headings of a whole document, so that a part of it knows what it stands under."""

    def __init__(self, text: str) -> None:
        """Read the headings of ``text``."""
        self.running = Running(text)
        self._headings: list[Heading] = []
        #: Where each begins to hold. A heading holds again where the list it is over goes on.
        self._starts: list[int] = []
        self._kept: set[str] = set()
        self._read(text)

    @property
    def has_form(self) -> bool:
        """Whether there are headings to go by."""
        return len({heading.start for heading in self._headings if heading.title}) >= HEADINGS

    def at(self, place: int) -> tuple[Heading, ...]:
        """The headings the text at ``place`` stands under."""
        found = bisect_right(self._starts, place)
        return self._headings[found - 1].chain if found else ()

    def _hold(self, heading: Heading, start: int | None = None) -> None:
        """``heading`` is over the text from ``start``, which is where it stands if not said."""
        self._headings.append(heading)
        self._starts.append(heading.start if start is None else start)

    def _read(self, text: str) -> None:
        unread = _unread(text, self.running)
        seen: dict[str, tuple[int, ...]] = {}
        lists = _Lists()
        run: list[str] = []  # how the headings before are numbered, with no text between
        for line in _lines(text):
            said = line.text.strip()
            while unread and unread[0] <= line.start:
                self._hold(Heading(unread.pop(0), "", 0))
            if self.running.is_new(line.start + len(line.text) - len(line.text.lstrip())):
                self._hold(Heading(line.start, "", 0))
                lists.end()
            if self._is_no_text(line):
                continue
            last = self._headings[-1] if self._headings else None
            heading = _heading(line, last)
            if heading is None:
                # Three headings of a kind and no text: a table of contents, and it ends here.
                is_contents = len(run) >= HEADINGS and len(set(run[-HEADINGS:])) == 1
                self._read_text(line, last, lists, ends_contents=is_contents)
                run = []
                continue
            lists.cut_by_a_heading(last)
            run.append(heading.style)
            if run[-HEADINGS:] == [""] * HEADINGS:  # the names of a table's columns
                self._hold(Heading(line.start, "", 0))
                continue
            placed = _placed(heading, last, seen.get(heading.style), is_bare=len(run) > 1)
            if any(disagree(heading.title, over.title) for over in placed.over):
                # Nor does a later number go back to what this one does not belong to.
                placed = replace(placed, over=(), open=())
            self._hold(placed)
            seen[heading.style] = heading.value
            if _plain(said.lstrip("#")) != heading.title:  # "**1. Accident** means …": its text too
                run = []

    def _is_no_text(self, line: Line) -> bool:
        """Whether nothing is told of the headings by a line of what every page has."""
        return (
            not line.text.strip()
            or self.running.is_head_or_foot(line.text, line.start)
            or self.running.is_number(line.start)
            or self.running.is_said_always(line.text)
        )

    def _read_text(
        self, line: Line, last: Heading | None, lists: _Lists, *, ends_contents: bool
    ) -> None:
        """A line that is no heading: may a heading that nobody marked be missing here?"""
        numbered = _numbering(line.text, last)
        if again := lists.goes_on(numbered, last):
            last = again
            self._hold(last, line.start)
        if ends_contents or _may_be_a_chapter(line.text.strip(), numbered, lists.points, last):
            self._hold(Heading(line.start, "", 0))
            lists.end()
        lists.points.add(numbered)

    def cut(self, text: str, start: int, end: int) -> list[Piece]:
        """``text[start:end]`` in pieces, each under its headings."""
        sections = [_Section(self.at(start))]
        at = bisect_right(self._starts, start)
        for line in _lines(text, start, end):
            said = line.text.strip()
            if self.running.is_number(line.start):
                continue
            if self.running.is_head_or_foot(line.text, line.start):
                # Kept once: a running foot often holds the product and its number.
                if self.running.key(said) not in self._kept:
                    self._kept.add(self.running.key(said))
                    sections[-1].lines.append(line)
                continue
            if not said and not sections[-1].lines:
                continue
            now = bisect_right(self._starts, line.start)
            if now != at:
                gap = any(not heading.title for heading in self._headings[at:now])
                sections.append(_Section(self.at(line.start), after_a_gap=gap))
                at = now
            sections[-1].lines.append(line)
        kept = [section for section in sections if any(line.text.strip() for line in section.lines)]
        groups = list(_joined(list(_groups(kept, 0))))
        return [
            piece
            for group, after in zip(groups, [*groups, None][1:], strict=True)
            if not _is_said_by(group, after)
            for piece in _pieces(group)
            if any(char.isalnum() for char in piece.text)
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


def _unread(text: str, running: Running) -> list[int]:
    """Where the text goes on after each page that has none: before it a heading may be missing.

    🔴 A page of which only the insurer's name was read has none (2026-12-26).
    """
    places, at, was_empty = [], 0, False
    for number, page in enumerate(text.split("\f")):
        is_empty = running.says_nothing(page, at)
        if was_empty and not is_empty:
            places.append(at)
        was_empty = is_empty and number > 0
        at += len(page) + 1
    return places


def _heading(line: Line, last: Heading | None) -> Heading | None:
    """The heading this line is, if it is marked as one."""
    said = line.text.strip()
    if said in _BUILDER:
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
    style, value = _numbering(title, last)
    if level == 7 and not style:  # bold words that open a paragraph
        return None
    return Heading(line.start, title, level, style, value)


def _may_be_a_chapter(
    said: str,
    numbered: Number,
    points: set[Number],
    last: Heading | None,
) -> bool:
    """Whether a line the parser did not mark looks like a heading: what comes may be under it."""
    if said.startswith("|"):  # a title in a box
        cells = [cell for cell in said.strip("|").split("|") if cell.strip()]
        # A merged cell of a Word file comes once for each column it is over.
        said = cells[0].strip() if len({cell.strip() for cell in cells}) == 1 else ""
    title = _plain(said)
    if last is None or not title or said in _BUILDER or said.startswith((">", "```", "~~~")):
        return False
    is_short = len(title) <= HEADING and title[-1] not in ".;,"
    # Of any length when it opens a list: "The Company shall not be liable to pay for:".
    if (is_short or title[-1] == ":") and any(disagree(title, h.title) for h in last.chain):
        return True
    if is_short and title[0].isupper() and len(title.split()) <= WORDS and _CHAPTER.search(title):
        return True
    style, value = numbered
    before = (style, (*value[:-1], value[-1] - 1)) if value else None
    if before in points or said.startswith(("-", "•")):  # one more of a list
        return False
    is_bold = said.startswith("**") and said.endswith("**") and said.count("**") == 2
    is_capital = title.isupper() and sum(map(str.isalpha, title)) > 3
    if is_short and (
        style == "part"
        or is_capital
        or (is_bold and title[-1] != ":" and len(title.split()) <= 2 * WORDS)
    ):
        return True
    # "2. Structure of rates" after the heading "1. New rates", when no "1." of a list was here.
    return any((heading.style, heading.value) == before for heading in (*last.open, last))


def _numbering(title: str, last: Heading | None) -> Number:
    """How a heading is numbered, and its number: "A." and 1, "ii." and 2, "4.2" and (4, 2)."""
    title = _plain(title)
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
    around = (*last.open, last) if last else ()
    follows = any(h.style == letters and letter and h.value[0] + 1 == letter[0] for h in around)
    if (roman := _roman(said.lower())) and not follows:
        return romans, (roman,)
    return (letters, letter) if letter else ("", ())  # "To:" is a word


def _roman(said: str) -> int:
    values = [_ROMAN.get(char, 0) for char in said]
    if not all(values):
        return 0
    return sum(-v if v < max(values[i:]) else v for i, v in enumerate(values))


def _placed(
    new: Heading, last: Heading | None, before: tuple[int, ...] | None, is_bare: bool
) -> Heading:
    """``new`` with what it stands under.

    ``before`` is the number before it of its kind; ``is_bare``: nothing stands under ``last`` yet.
    """
    if last is None or not last.title or new.style == "part":
        return new
    around = (*last.open, last)
    if not new.style:
        if _CHAPTER.search(new.title):
            return new
        larger = _chain_of(around, lambda h: h.level < new.level or _is_part(h, new))
        return replace(new, over=larger, open=larger)
    if is_bare and new.value[-1] == 1 and new.level > last.level:
        # "## 6. Cancellation", and at once "**A. By you**": a heading is over something.
        return replace(new, over=last.chain, open=around)
    return _by_number(new, around, before)


def _by_number(
    new: Heading, around: tuple[Heading, ...], before: tuple[int, ...] | None
) -> Heading:
    parent = next(
        (h for h in around if (h.style, h.value) == (new.style[:-2], new.value[:-1])), None
    )
    if len(new.value) > 1 and parent:
        return replace(new, over=parent.chain, open=(*parent.open, parent))
    first = new.value[-1] == 1
    same = next((h for h in reversed(around) if h.style == new.style), None)
    if same and new.value == _next(same.value):
        return replace(new, over=same.over, open=same.open)
    if same:
        # "A." again under "6.", or a chapter whose heading was not read: nothing says which. What
        # was open stays so: "7." may still follow.
        return replace(new, open=around) if first and new.level > same.level else new
    if first:
        under = _chain_of(
            around, lambda h: h.level < new.level or (h.level == new.level and bool(h.style))
        )
        return replace(new, over=under, open=under)
    if before and new.value == _next(before):
        # Numbers that run on through the document: "19." under the next chapter, after "18.".
        larger = _chain_of(around, lambda h: h.level < new.level)
        if larger and larger[-1].style == "1" and new.style in ("A", "I", "1"):
            return new  # "A.", "1.", "B.": the "1." is a point of A, however large it is written
        return replace(new, over=larger, open=larger)
    return new


def _chain_of(around: Sequence[Heading], is_over: Callable[[Heading], bool]) -> tuple[Heading, ...]:
    """The chain of the nearest heading that may stand over another."""
    nearest = next((heading for heading in reversed(around) if is_over(heading)), None)
    return nearest.chain if nearest else ()


def _is_part(heading: Heading, new: Heading) -> bool:
    return heading.style == "part" and heading.level <= new.level


def _next(value: tuple[int, ...]) -> tuple[int, ...]:
    return (*value[:-1], value[-1] + 1)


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
    if len(sections) == 1 or _is_one(sections):
        yield list(sections)
        return
    group: list[_Section] = []
    for section in sections:
        same = bool(group) and group[0].chain[: depth + 1] == section.chain[: depth + 1]
        if group and (section.after_a_gap or not same or len(section.chain) <= depth):
            yield from _groups(group, depth + 1)
            group = []
        group.append(section)
    if len(group) == len(sections) and all(s.chain == sections[0].chain for s in sections):
        yield list(sections)
        return
    yield from _groups(group, depth + 1)


def _is_one(sections: Sequence[_Section]) -> bool:
    """Whether these fit one piece, and what is over the first is over all."""
    over = _parents(sections[:1])
    return sum(section.size for section in sections) <= WHOLE and all(
        section.chain[: len(over)] == over and (not section.after_a_gap or _is_free(sections))
        for section in sections[1:]
    )


def _is_free(sections: Sequence[_Section]) -> bool:
    """Whether none of these stands under a heading, nor is one: nothing can be told wrongly."""
    return not any(section.chain for section in sections)


def _parents(group: Sequence[_Section]) -> tuple[Heading, ...]:
    """The headings over a group that are not in it."""
    first = group[0]
    return first.chain[:-1] if first.has_its_heading else first.chain


def _joined(groups: list[list[_Section]]) -> Iterator[list[_Section]]:
    """Small neighbours under one heading together."""
    now: list[_Section] = []
    for group in groups:
        size = sum(section.size for section in (*now, *group))
        if now and (
            size > JOINED
            or _parents(now) != _parents(group)
            or (group[0].after_a_gap and not _is_free([*now, *group]))
        ):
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
