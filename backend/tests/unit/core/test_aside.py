"""A file is opened in a process of its own: it is stopped in time, and the backend goes on."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from airweave.core import aside
from airweave.domains.converters import first_pages


def slow_pdf(depth: int = 7, times: int = 9) -> bytes:
    """A PDF of 2 KB: a form that draws a form nine times, that draws a form nine times..."""
    parts = [
        "<</Type/Catalog/Pages 2 0 R>>",
        "<</Type/Pages/Kids[3 0 R]/Count 1>>",
        "<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]/Contents 4 0 R"
        "/Resources<</Font<</F 5 0 R>>/XObject<</X 6 0 R>>>>>>",
        _stream("BT /F 12 Tf 50 700 Td (A page) Tj ET " + "/X Do " * times),
        "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    for number in range(depth):
        inner = f"/Resources<</XObject<</X {7 + number} 0 R>>>>" if number < depth - 1 else ""
        body = "/X Do " * times if inner else "0 0 500 700 re f"
        parts.append(_stream(body, f"/Type/XObject/Subtype/Form/BBox[0 0 600 800]{inner}"))
    out, places = "%PDF-1.7\n", []
    for number, part in enumerate(parts, start=1):
        places.append(len(out))
        out += f"{number} 0 obj\n{part}\nendobj\n"
    table = "".join(f"{place:010d} 00000 n \n" for place in places)
    size = len(parts) + 1
    out_and_table = f"{out}xref\n0 {size}\n0000000000 65535 f \n{table}"
    end = f"trailer<</Size {size}/Root 1 0 R>>\nstartxref\n{len(out)}\n%%EOF"
    return (out_and_table + end).encode("ascii")


def _stream(body: str, about: str = "") -> str:
    return f"<<{about}/Length {len(body)}>>\nstream\n{body}\nendstream"


def _opening_files() -> set[int]:
    """The processes that open files and still run. Not from `ps`: the image has none."""
    left = set()
    for child in psutil.Process().children():
        try:
            if any("anyio.to_process" in part for part in child.cmdline()):
                left.add(child.pid)
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            continue  # it has ended
    return left


async def test_work_runs_in_another_process_that_is_kept() -> None:
    first = await aside.run(20, os.getpid)
    assert first != os.getpid()
    assert await aside.run(20, os.getpid) == first


async def test_what_takes_too_long_is_stopped_with_its_process() -> None:
    process = await aside.run(20, os.getpid)
    with pytest.raises(aside.NotOpened, match="TimeoutError"):
        await aside.run(0.5, time.sleep, 60)
    with pytest.raises(ProcessLookupError):
        os.kill(process, 0)
    assert await aside.run(20, len, "next") == 4


async def test_a_process_that_starts_slowly_is_not_held_against_the_file() -> None:
    """🔴 A start that was cut off left its process behind for good (review)."""
    before = _opening_files()  # those of the tests before this one: a loop that closed kept them
    for _ in range(3):
        with pytest.raises(aside.NotOpened):
            await aside.run(0.01, time.sleep, 60)
    assert not _opening_files() - before


async def test_a_file_whose_turn_does_not_come_is_left_unread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two slow files must not hold up everybody's uploads behind them."""
    monkeypatch.setattr(aside, "_TURN_WITHIN", 0.3)
    slow = [asyncio.create_task(aside.run(1.5, time.sleep, 60)) for _ in range(2)]
    await asyncio.sleep(0.1)
    with pytest.raises(aside.NotOpened, match="no turn"):
        await aside.run(20, len, "next")
    assert all(
        isinstance(e, aside.NotOpened) for e in await asyncio.gather(*slow, return_exceptions=True)
    )
    assert await aside.run(20, len, "next") == 4


async def test_a_crash_ends_the_other_process_only() -> None:
    with pytest.raises(aside.NotOpened, match="BrokenWorkerProcess"):
        await aside.run(20, os._exit, 1)  # os.abort: macOS shows a crash report
    assert await aside.run(20, len, "next") == 4


async def test_an_error_of_the_work_comes_back_as_it_is() -> None:
    with pytest.raises(ValueError):
        await aside.run(20, int, "no number")


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux holds a process to its memory")
async def test_a_file_that_wants_all_memory_does_not_get_it() -> None:
    with pytest.raises(aside.NotOpened):
        await aside.run(20, bytes, 2 * 1024**3)


async def test_a_slow_pdf_is_left_unread_and_the_backend_answers_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """🔴 One upload stopped every answer for a minute (dev, 2026-12-27)."""
    monkeypatch.setattr(first_pages, "_WITHIN", 2.0)
    path = tmp_path / "slow.pdf"
    path.write_bytes(slow_pdf(depth=9))
    await aside.run(20, os.getpid)  # its start is not what is measured
    reading = asyncio.create_task(first_pages.first_pages_text(path))
    longest = 0.0
    began = time.monotonic()
    while not reading.done():
        before = time.monotonic()
        await asyncio.sleep(0.01)
        longest = max(longest, time.monotonic() - before)
    assert reading.result() == ""
    assert time.monotonic() - began < 4
    assert longest < 0.5


@pytest.mark.parametrize("name", ["damaged.pdf", "gone.pdf", "policy.docx"])
async def test_what_cannot_be_read_has_no_first_pages(tmp_path: Path, name: str) -> None:
    if name != "gone.pdf":
        (tmp_path / name).write_bytes(b"%PDF-1.7 and no more")
    assert await first_pages.first_pages_text(tmp_path / name) == ""


async def test_no_more_than_the_first_pages_of_a_text_are_read(tmp_path: Path) -> None:
    (tmp_path / "long.md").write_text("क" * 50_000, encoding="utf-8")
    assert await first_pages.first_pages_text(tmp_path / "long.md") == "क" * 20_000


def test_the_other_process_starts_with_little() -> None:
    """It imports the module that holds the work: with the whole backend in it, a start is slow."""
    code = (
        "import sys, airweave.domains.converters.first_pages;"
        "print(sum(m.startswith('airweave') for m in sys.modules))"
    )

    said = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert int(said.stdout) < 10
