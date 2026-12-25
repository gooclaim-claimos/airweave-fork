"""PDFs at gooclaim-common-data-extraction: against a stand-in for it and for gooclaim-auth."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from airweave.core.container.factory import _create_pdf_converter
from airweave.core.gateway_tenant import set_gateway_tenant
from airweave.domains.converters.pdf_at_reader import PdfAtReaderConverter
from airweave.domains.converters.registry import ConverterRegistry
from airweave.domains.document_reading import client as module
from airweave.domains.document_reading.client import DocumentReader
from airweave.domains.document_reading.machine_token import MachineToken
from airweave.domains.ocr.pages import PAGE_JOIN
from airweave.domains.sync_pipeline.exceptions import SyncFailureError

TENANT = "0e2b24f0-e6e3-4161-be0f-5a8164aa01a5"
ID = "a" * 32 + "-" + "b" * 12
READ = {
    "status": "read",
    "markdown": f"one{PAGE_JOIN}two",
    "pages": [{"page": 1, "parser": "pdf_inspector"}, {"page": 2, "parser": "mistral_ocr"}],
    "images": [],
}
READING = httpx.Response(200, json={"status": "reading"}, headers={"Retry-After": "7"})


def failed(reason: str) -> dict[str, str]:
    return {"status": "failed", "reason": reason}


class StandIn:
    """Answers each kind of call from its list, the last one for ever."""

    def __init__(self) -> None:
        self.tokens: list[Any] = [{"access_token": "token-1"}]
        self.sent: list[Any] = [(202, {"document_id": ID})]
        self.asked: list[Any] = [READ]
        self.calls: list[httpx.Request] = []
        self.waits: list[float] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if request.url.path == "/v1/auth/machine/token":
            answers = self.tokens
        else:
            answers = self.sent if request.method == "POST" else self.asked
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return httpx.Response(
                answer.status_code, content=answer.content, headers=answer.headers
            )
        status, body = answer if isinstance(answer, tuple) else (200, answer)
        return httpx.Response(status, json=body)

    def of(self, method: str, start: str = "/v1/documents") -> list[httpx.Request]:
        return [c for c in self.calls if c.method == method and c.url.path.startswith(start)]


@pytest.fixture
def service() -> StandIn:
    return StandIn()


@pytest.fixture
async def converter(service: StandIn) -> AsyncIterator[PdfAtReaderConverter]:
    async def sleep(seconds: float) -> None:
        service.waits.append(seconds)

    set_gateway_tenant(TENANT)
    async with httpx.AsyncClient(transport=httpx.MockTransport(service)) as http:
        token = MachineToken(http, "http://auth.test", "the-secret")
        yield PdfAtReaderConverter(DocumentReader(http, "http://reader.test/", token, sleep))
    set_gateway_tenant(None)


@pytest.fixture
def pdf(tmp_path: Path) -> Callable[..., str]:
    def write(content: bytes = b"%PDF-1.7 words", name: str = "Policy of a person.pdf") -> str:
        path = tmp_path / name
        path.write_bytes(content)
        return str(path)

    return write


async def test_a_file_is_sent_and_its_markdown_fetched(
    service: StandIn, converter: PdfAtReaderConverter, pdf: Callable[..., str]
) -> None:
    service.asked = [READING, READING, READ]
    path = pdf()
    assert await converter.convert_batch([path]) == {path: READ["markdown"]}

    (sent,) = service.of("POST")
    assert str(sent.url) == "http://reader.test/v1/documents"
    assert sent.content == b"%PDF-1.7 words"
    assert sent.headers["x-tenant-id"] == TENANT
    assert sent.headers["authorization"] == "Bearer token-1"
    assert sent.headers["content-type"] == "application/pdf"
    assert "person" not in str(sent.headers), "a file's name is not sent"
    assert service.waits == [7, 7], "as often as the service says"
    (asked_for_token,) = service.of("POST", "/v1/auth")
    assert b'"service_id":"document-library"' in asked_for_token.content.replace(b" ", b"")
    assert len(service.of("GET")) == 3


@pytest.mark.parametrize("reason", ["not_readable", "too_large", "stopped"])
async def test_a_document_that_cannot_be_read_is_skipped_and_the_others_are_not(
    reason: str, service: StandIn, converter: PdfAtReaderConverter, pdf: Callable[..., str]
) -> None:
    service.asked = [failed(reason), READ]
    paths = [pdf(name="1.pdf"), pdf(name="2.pdf"), str(Path(pdf()).parent / "gone.pdf")]
    read = await converter.convert_batch(paths)
    assert sorted(map(str, read.values())) == ["None", "None", READ["markdown"]]


async def test_one_too_large_at_the_door_is_skipped(
    service: StandIn, converter: PdfAtReaderConverter, pdf: Callable[..., str]
) -> None:
    service.sent = [(413, {"code": "file_too_large"})]
    path = pdf()
    assert await converter.convert_batch([path]) == {path: None}


async def test_plain_text_under_a_pdfs_name_is_still_read_as_text(
    service: StandIn, converter: PdfAtReaderConverter, pdf: Callable[..., str]
) -> None:
    service.sent = [(415, {"code": "not_a_pdf"})]
    path = pdf(b"These are plain words in a file.")
    assert await converter.convert_batch([path]) == {path: "These are plain words in a file."}


@pytest.mark.parametrize("answer", [(404, {}), failed("not_finished")])
async def test_an_answer_that_is_gone_or_went_wrong_is_asked_for_anew(
    answer: Any, service: StandIn, converter: PdfAtReaderConverter, pdf: Callable[..., str]
) -> None:
    service.asked = [answer, READ]
    path = pdf()
    assert await converter.convert_batch([path]) == {path: READ["markdown"]}
    assert len(service.of("POST")) == 2


async def test_a_reading_that_goes_wrong_every_time_fails_the_sync(
    service: StandIn, converter: PdfAtReaderConverter, pdf: Callable[..., str]
) -> None:
    service.asked = [failed("not_finished")]
    with pytest.raises(SyncFailureError):
        await converter.convert_batch([pdf()])
    assert len(service.of("POST")) == 3


async def test_a_service_away_for_a_moment_is_asked_again(
    service: StandIn, converter: PdfAtReaderConverter, pdf: Callable[..., str]
) -> None:
    busy = httpx.Response(503, json={"code": "busy"}, headers={"Retry-After": "30"})
    service.tokens = [httpx.ConnectError("down"), {"access_token": "token-1"}]
    service.sent = [busy, (409, {}), (202, {"document_id": ID})]
    service.asked = [httpx.ReadTimeout("slow"), (500, {}), READ]
    path = pdf()
    assert await converter.convert_batch([path]) == {path: READ["markdown"]}
    assert service.waits == [5, 30, 5, 5, 5]


async def test_a_service_that_stays_away_fails_the_sync_and_skips_nothing(
    service: StandIn,
    converter: PdfAtReaderConverter,
    pdf: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, "_AWAY_FOR", 0.0)
    service.sent = [httpx.ConnectError("down at reader.test for Policy")]
    with pytest.raises(SyncFailureError, match="ConnectError") as told:
        await converter.convert_batch([pdf()])
    assert "Policy" not in str(told.value)


async def test_an_old_token_is_renewed_once_and_a_refusal_ends_it(
    service: StandIn, converter: PdfAtReaderConverter, pdf: Callable[..., str]
) -> None:
    service.tokens = [{"access_token": "token-1"}, {"access_token": "token-2"}]
    service.sent = [(401, {}), (202, {"document_id": ID})]
    path = pdf()
    assert await converter.convert_batch([path]) == {path: READ["markdown"]}
    assert service.of("GET")[0].headers["authorization"] == "Bearer token-2"

    service.sent = [(403, {})]
    with pytest.raises(SyncFailureError, match="does not let this service in"):
        await converter.convert_batch([path])


async def test_pages_nobody_could_read(
    service: StandIn, converter: PdfAtReaderConverter, pdf: Callable[..., str]
) -> None:
    """Some missing: the rest is worth having. All missing: that is the service's trouble."""
    path, nobody = pdf(), {"page": 1, "parser": None}
    service.asked = [{**READ, "pages": [nobody, {"page": 2, "parser": "poppler"}]}]
    assert await converter.convert_batch([path]) == {path: READ["markdown"]}
    service.asked = [{**READ, "markdown": PAGE_JOIN, "pages": [nobody, nobody]}]
    with pytest.raises(SyncFailureError, match="no page"):
        await converter.convert_batch([path])


async def test_a_document_without_a_word_is_skipped(
    service: StandIn, converter: PdfAtReaderConverter, pdf: Callable[..., str]
) -> None:
    service.asked = [{**READ, "markdown": PAGE_JOIN}]
    path = pdf()
    assert await converter.convert_batch([path]) == {path: None}


async def test_without_a_tenant_nothing_is_sent(
    service: StandIn, converter: PdfAtReaderConverter, pdf: Callable[..., str]
) -> None:
    set_gateway_tenant(None)
    with pytest.raises(SyncFailureError, match="tenant"):
        await converter.convert_batch([pdf()])
    assert service.calls == []


def test_it_is_off_until_its_address_is_given() -> None:
    def settings(url: str, auth: str, secret: str) -> Any:
        return SimpleNamespace(
            DOCUMENT_READING_URL=url, AUTH_SERVICE_URL=auth, SERVICE_ACCOUNT_SECRET=secret
        )

    assert _create_pdf_converter(settings("", "", "")) is None
    with pytest.raises(ValueError, match="SERVICE_ACCOUNT_SECRET"):
        _create_pdf_converter(settings("http://reader.test", "http://auth.test", ""))
    made = _create_pdf_converter(settings("http://reader.test", "http://auth.test", "s"))
    registry = ConverterRegistry(pdf_converter=made)
    assert registry.for_extension(".pdf") is made
    assert registry.for_extension(".docx") is not made


async def test_a_wrong_secret_fails_at_once(
    service: StandIn, converter: PdfAtReaderConverter, pdf: Callable[..., str]
) -> None:
    service.tokens = [(401, {"detail": "Invalid service account"})]
    with pytest.raises(SyncFailureError, match="no token: HTTP 401"):
        await converter.convert_batch([pdf()])
    assert service.waits == []
