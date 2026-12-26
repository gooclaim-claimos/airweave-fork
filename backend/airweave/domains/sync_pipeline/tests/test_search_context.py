"""Gooclaim (T560): a piece is found by its document's name, its opening and an English line."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from airweave.domains.embedders.exceptions import EmbedderInputError
from airweave.domains.search.types.results import SearchResult, SearchSystemMetadata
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
        ("Policy No.1234", "Policy No.1234"),
        ("Circular 20.02.2013", "Circular 20.02.2013"),
        ("policies/2025/a_b.PDF", "policies 2025 a b"),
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
        (
            "![logo](a.png)\n<!-- image -->\n<table>\nwww.good.in\nhttps://x.y/z\n# योजना\nRules",
            "योजना · Rules",
        ),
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
        ((httpx.Response(400),), 1, ""),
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


async def test_no_more_is_asked_of_a_gateway_that_refuses_or_is_away() -> None:
    """🔴 A sync waited over 20 minutes for lines that did not come, and was killed (review)."""
    lines, seen = _gateway(httpx.Response(403))
    assert await lines.of([HINDI] * 800) == [""] * 800 and len(seen) == 1
    lines, seen = _gateway(httpx.ConnectError("x"))
    assert await lines.of([HINDI] * 800) == [""] * 800
    assert len(seen) <= (lines.FAILED + lines.AT_ONCE) * lines.TRIES


async def test_one_passage_that_is_refused_does_not_take_the_lines_of_the_others() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        said = json.loads(request.content)["messages"][1]["content"]
        return httpx.Response(400) if "BAD" in said else _said(said.count("["))

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    lines = sc.SearchLines("http://gw", "k", http_client=client, wait=0)
    assert await lines.of([HINDI, "BAD", HINDI]) == ["line 0", "", "line 0"]


async def test_a_passage_without_an_answer_keeps_its_place() -> None:
    """🔴 Every line after it went to its neighbour: a clause was found by the next one's words."""

    def answer(request: httpx.Request) -> httpx.Response:
        said = json.loads(request.content)["messages"][1]["content"]
        if "BAD" in said:
            return httpx.Response(400)
        name = said.split("]\n")[1]
        return httpx.Response(503) if name == "P0" else _said(0, **{"0": f"line of {name}"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    lines = sc.SearchLines("http://gw", "k", http_client=client, wait=0)
    passages = [*(f"P{n}" for n in range(7)), "BAD"]
    assert await lines.of(passages) == ["", *(f"line of P{n}" for n in range(1, 7)), ""]


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(400),
        httpx.Response(200, json={"choices": [{"message": {"content": "```json {} ```"}}]}),
    ],
)
async def test_a_model_that_cannot_do_the_task_is_not_asked_for_every_piece(reply: object) -> None:
    lines, seen = _gateway(reply)  # type: ignore[arg-type]
    assert await lines.of([HINDI] * 2_000) == [""] * 2_000
    assert len(seen) <= (lines.FAILED + lines.AT_ONCE) * (lines.TRIES + lines.IN_ONE)


async def test_the_lines_may_take_long_and_not_forever() -> None:
    async def slow(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return _said(1)

    client = httpx.AsyncClient(transport=httpx.MockTransport(slow))
    lines = sc.SearchLines("http://gw", "k", http_client=client, wait=0)
    lines.WITHIN = 0.05
    assert await lines.of([HINDI]) == [""]


@pytest.mark.parametrize("text", ["word of a sentence with no end " * 3_000, HINDI * 900])
async def test_no_piece_is_longer_than_an_embedder_takes(text: str) -> None:
    """🔴 The longest piece and a name before it: refused, and the whole library's sync with it."""
    piece = _upload(text)
    sc.add_to(piece)
    given = sc.embedded_by(piece)
    count = len(sc.get_tokenizer("cl100k_base").encoding.encode(given, allowed_special="all"))
    assert sc.EMBEDDED - 100 < count <= 8_192 and given.startswith("go digit\n")


async def test_a_text_the_embedder_refuses_leaves_out_that_piece_only() -> None:
    class Embedder:
        async def embed_many(self, texts: list[str]) -> list[str]:
            if any("BAD" in text for text in texts):
                raise EmbedderInputError("too long")
            return texts

    processor = ChunkEmbedProcessor(None, Embedder(), None)  # type: ignore[arg-type]
    log = SimpleNamespace(**{name: lambda *_a: None for name in ("info", "warning", "error")})
    pieces = [_upload("good"), _upload("BAD"), _upload("good too")]
    _, kept = await processor._dense_embed_with_fallback(pieces, SimpleNamespace(logger=log))  # type: ignore[arg-type]
    assert kept == [pieces[0], pieces[2]]


@pytest.mark.parametrize("text", ["\f \f", "12", ""])
async def test_a_file_of_which_nothing_was_read_is_still_there_by_its_name(text: str) -> None:
    pieces = await _pieces(text)
    assert pieces and "go-digit.pdf" in pieces[0].textual_representation


async def test_a_heading_that_says_content_is_the_documents_own() -> None:
    (piece,) = await _pieces("Rules\n\n# Content\n\nof the plan")
    assert piece.textual_representation == "Rules\n\n# Content\n\nof the plan"


async def test_the_lines_are_no_stalled_sync() -> None:
    runtime = SimpleNamespace(long_conversions=0)
    seen: list[int] = []

    class Lines(_Lines):
        async def of(self, passages: list[str]) -> list[str]:
            seen.append(runtime.long_conversions)
            return await super().of(passages)

    entity = _upload(HINDI)
    builder = SimpleNamespace(build_for_batch=lambda entities, *_a: asyncio.sleep(0, entities))
    embedder = SimpleNamespace(
        dimensions=1,
        embed_many=lambda texts: asyncio.sleep(0, [SimpleNamespace(vector=[0.1]) for _ in texts]),
    )
    processor = ChunkEmbedProcessor(None, embedder, embedder, search_lines=Lines())  # type: ignore[arg-type]
    processor._text_builder = builder  # type: ignore[assignment]
    log = SimpleNamespace(**{n: lambda *_a: None for n in ("debug", "info", "warning", "error")})
    try:
        await processor.process([entity], SimpleNamespace(logger=log), runtime)  # type: ignore[arg-type]
    except Exception:  # what the stand-in embedder lacks comes after the lines
        pass
    assert seen == [1] and runtime.long_conversions == 0


def test_the_grader_sees_whose_document_a_passage_is_from() -> None:
    metadata = SearchSystemMetadata(
        source_name="u",
        entity_type="f",
        chunk_index=0,
        original_entity_id="d",
        document_opening="Good Insurer",
    )
    result = SearchResult.model_construct(
        name="a.pdf", textual_representation="War, 19.", data_sources_system_metadata=metadata
    )
    assert result.under_its_document() == "[Document: a.pdf · Good Insurer]\n\nWar, 19."
    assert "Good Insurer" in metadata.to_md()
    metadata.document_opening = None
    assert result.under_its_document() == "War, 19."


def test_it_is_off_until_the_key_has_the_task(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_GATEWAY_URL", "http://gw")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "k")
    monkeypatch.delenv("DESCRIBE_GATEWAY_MODEL", raising=False)
    assert sc.SearchLines.from_environment() is None
    monkeypatch.setenv("DESCRIBE_GATEWAY_MODEL", sc.DESCRIBE_TASK)
    assert isinstance(sc.SearchLines.from_environment(), sc.SearchLines)
