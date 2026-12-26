"""Gooclaim (T560): a piece is found by its document's name, its opening and an English line."""

import json
from types import SimpleNamespace

import httpx
import pytest

from airweave.domains.sync_pipeline import search_context as sc
from airweave.domains.sync_pipeline.processors.chunk_embed import ChunkEmbedProcessor
from airweave.platform.destinations.vespa.transformer import EntityTransformer
from airweave.platform.entities._base import DataSourcesSystemMetadata
from airweave.platform.entities.gooclaim_upload import GooclaimUploadFileEntity

HINDI = "युद्ध से हुई हानि का भुगतान कंपनी नहीं करेगी। अधिकतम 45 दिन।"
LINE = "War losses are not paid by the company; at most 45 days."


@pytest.mark.parametrize(
    ("file_name", "words"),
    [
        ("arogya_policy-go-digit.pdf", "arogya policy go digit"),
        ("SOP v1.2.docx", "SOP v1.2"),
        ("आरोग्य नीति.pdf", "आरोग्य नीति"),
        ("a" * 400 + ".pdf", "a" * sc.NAME),
        ("circular", "circular"),
    ],
)
def test_the_words_of_a_file_name(file_name: str, words: str) -> None:
    assert sc.name_of(file_name) == words


@pytest.mark.parametrize(
    ("text", "opening"),
    [
        (
            "## Policy Wording\n\n**Arogya**, IFFCO-Tokio\n\nmore",
            "Policy Wording · Arogya , IFFCO-Tokio",
        ),
        ("Page 1 of 9\n\n20.02.2013\n\n| A | B |\n# <u>ANNEXURE IV</u>", "ANNEXURE IV"),
        ("[Good Insurer](https://x.y)\n\n---\n\n### आरोग्य नीति", "Good Insurer · आरोग्य नीति"),
        ("word " * 200, ("word " * 200)[: sc.OPENING].strip()),
        ("", ""),
    ],
)
def test_what_a_document_opens_with(text: str, opening: str) -> None:
    assert sc.opening_of(text) == opening


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        (HINDI, True),
        ("போர் காரணமாக ஏற்படும் இழப்பு", True),
        ("आरोग्य संजीवनी (Arogya Sanjeevani) UIN IFFHLIP20161V011920 में शामिल है", True),
        ("The scheme आयुष्मान is paid by the State, as the hospital is told in the letter.", False),
        ("Señor Müller, naïve", False),
        ("12 | 500 | 600", False),
    ],
)
def test_which_pieces_need_a_line(text: str, answer: bool) -> None:
    assert sc.is_not_latin(text) is answer


def _upload(text: str, **more: object) -> GooclaimUploadFileEntity:
    about = "# Metadata\n\n**Source**: gooclaim_upload\n**Name**: go-digit.pdf"
    return GooclaimUploadFileEntity(
        **{
            "entity_id": "d1",
            "breadcrumbs": [],
            "name": "go-digit.pdf",
            "upload_id": "d1",
            "file_name": "go-digit.pdf",
            "url": "gooclaim-upload://t/go-digit.pdf",
            "size": 1,
            "file_type": "pdf",
            "mime_type": "application/pdf",
            "local_path": None,
            "data_sources_system_metadata": DataSourcesSystemMetadata(),
            "textual_representation": f"{about}\n\n# Content\n\n{text}",
            **more,
        }
    )


POLICY = "# Good Insurer Policy\n\nIt opens.\n\n\f\n\n# D. EXCLUSIONS\n\n" + "\n\n".join(
    f"## {n}. Clause\n\n{'It is said here. ' * 60}" for n in range(1, 4)
)
CONTEXT = SimpleNamespace(logger=SimpleNamespace(debug=lambda *_a, **_k: None))


class _Lines:
    def __init__(self, line: str = LINE) -> None:
        self.asked: list[str] = []
        self.line = line

    async def of(self, passages: list[str]) -> list[str]:
        self.asked += passages
        return [self.line for _ in passages]


async def _pieces(text: str, lines: _Lines | None = None, **more: object) -> list:
    processor = ChunkEmbedProcessor(None, None, None, search_lines=lines)  # type: ignore[arg-type]
    pieces = await processor._chunk_textual_entities([_upload(text, **more)], CONTEXT)  # type: ignore[arg-type]
    await processor._add_english_lines(pieces)
    return pieces


async def test_every_piece_is_found_by_its_document_and_quotes_only_the_document() -> None:
    pieces = await _pieces(POLICY, description="For Pune")
    assert len(pieces) > 2
    for piece in pieces:
        text = piece.textual_representation
        assert "Metadata" not in text and "go digit" not in text
        assert sc.found_by(piece) == (
            f"go digit\nFor Pune\nGood Insurer Policy · It opens.\n\n{text}"
        )
        assert (
            piece.data_sources_system_metadata.document_opening == "Good Insurer Policy · It opens."
        )
    # and the page it is on is still the right one
    assert pieces[-1].data_sources_system_metadata.page_start == 2


async def test_only_a_piece_in_another_script_gets_an_english_line() -> None:
    lines = _Lines()
    text = f"# A. पॉलिसी\n\n{HINDI * 30}\n\n# B. Terms\n\n{'It is said here. ' * 60}\n\n# C. x\n\ny"
    pieces = await _pieces(text, lines)
    for piece in pieces:
        assert (LINE in sc.found_by(piece)) == sc.is_not_latin(piece.textual_representation)
        assert LINE not in piece.textual_representation  # an answer never quotes our words
    assert 0 < len(lines.asked) < len(pieces)


async def test_the_index_gets_both_the_text_and_what_it_is_found_by() -> None:
    piece = (await _pieces(POLICY))[0]
    fields = EntityTransformer(collection_id=None).transform(piece).fields
    assert fields["textual_representation"] == piece.textual_representation
    assert fields["search_text"] == sc.found_by(piece)
    assert fields["data_sources_system_metadata_document_opening"].startswith("Good Insurer")
    assert "data_sources_system_metadata_search_context" not in fields


def _gateway(*replies: httpx.Response | Exception) -> tuple[sc.SearchLines, list[dict]]:
    seen: list[dict] = []
    left = list(replies)

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append({"url": str(request.url), **body})
        reply = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return sc.SearchLines("http://gw/v1/", "k", http_client=client, wait=0), seen


def _said(count: int, **other: object) -> httpx.Response:
    lines = {str(n): f"line {n}" for n in range(count)} | other
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(lines)}}]})


async def test_lines_come_back_in_order_and_the_task_is_asked_for_by_name() -> None:
    lines, seen = _gateway(_said(8))
    assert await lines.of([HINDI] * 19) == [f"line {n}" for n in (*range(8), *range(8), *range(3))]
    assert [len(call["response_format"]["json_schema"]["schema"]["required"]) for call in seen] == [
        8,
        8,
        3,
    ]
    assert {(call["url"], call["model"]) for call in seen} == {
        ("http://gw/v1/chat/completions", "knowledge.describe")
    }
    assert await lines.of([]) == [] and len(seen) == 3


@pytest.mark.parametrize(
    ("replies", "calls", "wanted"),
    [
        ((httpx.Response(503), _said(1)), 2, "line 0"),
        ((httpx.ConnectError("x"), httpx.Response(429), _said(1)), 3, "line 0"),
        ((httpx.Response(200, json={"choices": []}), _said(1)), 2, "line 0"),
        ((httpx.Response(500),), 3, ""),
        ((httpx.Response(403),), 1, ""),  # the key has not the task: refused each time
        ((_said(0, **{"0": HINDI}),), 1, ""),  # no English: it would find nothing
        ((_said(0, **{"0": 7}),), 1, ""),
        ((_said(0, **{"0": "x" * 900}),), 1, "x" * sc.LINE),
    ],
)
async def test_a_document_is_kept_whatever_the_gateway_does(
    replies: tuple, calls: int, wanted: str
) -> None:
    lines, seen = _gateway(*replies)
    assert await lines.of([HINDI]) == [wanted]
    assert len(seen) == calls


def test_it_is_off_until_the_key_has_the_task(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_GATEWAY_URL", "http://gw")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "k")
    monkeypatch.delenv("DESCRIBE_GATEWAY_MODEL", raising=False)
    assert sc.SearchLines.from_environment() is None
    monkeypatch.setenv("DESCRIBE_GATEWAY_MODEL", sc.DESCRIBE_TASK)
    assert isinstance(sc.SearchLines.from_environment(), sc.SearchLines)
