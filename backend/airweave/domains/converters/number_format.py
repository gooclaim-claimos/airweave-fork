"""Gooclaim (T560): a number as a sheet shows it, by its format ([ECMA-376] 18.8.31).

🔴 A format holds text as well as signs: `0"%"` shows 10 as 10%, not 1000%, and `0" hrs"` is no
currency (review, 2026-12-27). So it is parted into both first.

Two things are not as in Excel: no digit is rounded away, and thousands are not parted by commas (a
search for 120000 finds it). A negative number has its minus also where the format only makes it
red.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

_PART = re.compile(
    r'"(?P<quoted>[^"]*)"|\\(?P<escaped>.)|\[\$(?P<currency>[^\]-]*)[^\]]*\]|\[(?P<rule>[^\]]*)\]'
    r"|_.|\*.|(?P<general>General)|(?P<code>[0#?.,%])|(?P<power>[eE][+-]\d+|[eE][+-]0+)|(?P<other>.)",
    re.IGNORECASE | re.DOTALL,
)
_RULE = re.compile(r"(<=|>=|<>|<|>|=)\s*(-?[\d.]+)$")


@dataclass
class _Section:
    #: What stands before, between and after the digits, and the signs for them.
    before: str = ""
    after: str = ""
    digits: str = ""
    #: Text between digits, by how many signs for digits come after it: "0000 0000" has (4, " ").
    between: list[tuple[int, str]] = field(default_factory=list)
    is_percent: bool = False
    #: A fraction or a date: its signs would change what a plain number says.
    is_other: bool = False
    rule: tuple[str, Decimal] | None = None

    @property
    def has_number(self) -> bool:
        return any(sign in "0#?" for sign in self.digits)


def written(value: float, number_format: str) -> str:
    """``value`` with the text, the percent sign and the zeros of its format."""
    exact = Decimal(f"{value:.15g}")  # as Excel does, fifteen digits: 0.1 + 0.2 is 0.3
    sections = [_section(part) for part in _sections(number_format or "General")]
    one = _that_applies(sections, exact)
    if one.is_other:
        return _plain(exact)
    if not one.has_number:
        return (one.before + one.after).strip() or _plain(exact)
    number = abs(exact) * (100 if one.is_percent else 1)
    scale = len(one.digits) - len(one.digits.rstrip(","))  # "0.0,," shows millions
    text = _plain(number / Decimal(1000) ** scale)
    whole, _, rest = text.partition(".")
    codes, _, decimals = one.digits.partition(".")
    whole = whole.rjust(codes.count("0"), "0") if "," not in codes else whole
    rest = rest.ljust(decimals.count("0"), "0")
    if one.between and not rest:  # a mask: "00-00-00"
        whole = _masked(whole, one.between)
    if exact == 0 and "0" not in one.digits:  # '"-"??': an accountant's nought
        one.before = one.before.replace("-", "")
    minus = "-" if exact < 0 else ""
    before, after = one.before, one.after
    if minus:  # "(500.00)" in red: the minus says it
        before, after = before.strip("(- "), after.replace(")", "", 1).rstrip("- ")
    before = f"{before.strip()} " if before.strip() and _is_apart(before) else before.lstrip()
    return f"{minus}{before}{whole}{'.' + rest if rest else ''}{after}".strip()


def _is_apart(before: str) -> bool:
    """Whether a space parts it from the number: "₹ 500", "Rs. 500"; "HOSP012" is one word."""
    said = before.strip()
    return before != before.rstrip() or not said[-1].isalnum() or said.lower() in ("rs", "inr")


def _plain(number: Decimal) -> str:
    text = f"{number:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _masked(whole: str, between: list[tuple[int, str]]) -> str:
    for after, text in sorted(between):
        at = len(whole) - after - sum(len(t) for a, t in between if a < after)
        if at > 0:
            whole = whole[:at] + text + whole[at:]
    return whole


def _sections(number_format: str) -> list[str]:
    parts, now = [], ""
    for found in _PART.finditer(number_format):
        if found["other"] == ";":
            parts.append(now)
            now = ""
        else:
            now += found[0]
    return [*parts, now]


def _section(text: str) -> _Section:
    one = _Section()
    waiting: list[str] = []  # text after some digits: between, if more come
    for found in _PART.finditer(text):
        plain = found["other"] or ""
        said = found["quoted"] or found["escaped"] or found["currency"] or plain
        if rule := _RULE.match(found["rule"] or ""):
            one.rule = (rule[1], Decimal(rule[2]))
        elif found["general"] or plain == "@":
            one.digits += "0"
        elif (plain and plain in "ymdhsYMDHS") or (plain == "/" and one.digits):
            one.is_other = True
        elif found["code"] and found["code"] != "%":
            _add(one, found["code"], waiting)
        elif said or found["code"]:
            one.is_percent = one.is_percent or bool(found["code"])
            if one.digits:
                waiting.append(said or "%")
            else:
                one.before += said or "%"
    one.after = "".join(waiting)
    # From the right, and without the commas that a format writes as text ("##\\,##\\,##0").
    count = len(re.sub(r"[^0#?]", "", one.digits))
    one.between = [
        (count - len(re.sub(r"[^0#?]", "", one.digits[:at])), said)
        for at, said in one.between
        if said.strip(",")
    ]
    return one


def _add(one: _Section, code: str, waiting: list[str]) -> None:
    """One more sign for a digit, after the text that waits: "00-00". "# ##0" parts thousands."""
    if waiting and not (waiting == [" "] and "#" in one.digits):
        one.between.append((len(one.digits), "".join(waiting)))
    waiting.clear()
    one.digits += code


def _that_applies(sections: list[_Section], value: Decimal) -> _Section:
    """By their rules, "[>=100000]", or in Excel's order: positive, negative, zero, text."""
    if any(one.rule for one in sections):
        for one in sections:
            if one.rule is None or _holds(value, *one.rule):
                return one
        return sections[-1]
    if value < 0 and len(sections) > 1:
        return sections[1]
    return sections[2] if value == 0 and len(sections) > 2 else sections[0]


def _holds(value: Decimal, sign: str, other: Decimal) -> bool:
    return {
        "<": value < other,
        ">": value > other,
        "<=": value <= other,
        ">=": value >= other,
        "=": value == other,
        "<>": value != other,
    }[sign]
