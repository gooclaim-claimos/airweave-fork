"""Gooclaim: a PDF sent to gooclaim-common-data-extraction, and its Markdown fetched.

``POST /v1/documents`` gives an id at once; ``GET /v1/documents/{id}`` says how the document
stands. The same file sent again gets the same id while it is read or its answer is there,
so sending again is always safe: after a lost answer, a restart, or in the next sync.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

import httpx

from airweave.core.logging import logger
from airweave.domains.document_reading.machine_token import MachineToken, NoToken, TokenRefused

#: How long one document may take from sending to answer, in seconds. Long, for many may wait
#: before it; the service ends every reading itself, so this is only for one that does not.
_READ_WITHIN = 24 * 3600.0
#: How long the service may be away in one stretch before a sync is failed for it.
_AWAY_FOR = 600.0
#: The wait between two asks when the service names none, and the longest it may name.
_WAIT, _LONGEST_WAIT = 5.0, 60.0
#: Files sent at the same time by this process; each is held in memory until it is sent.
_SENT_AT_ONCE = 2
#: How often one file is sent when its reading went wrong on the service's side.
_SENDINGS = 3
#: Statuses that pass: it is busy, starting, or an earlier reading of the file is being stopped.
_PASSES = frozenset({400, 408, 409, 429})


class DocumentRefused(Exception):
    """This document cannot be read, whoever asks and however often. ``reason``: the word."""

    def __init__(self, reason: str) -> None:
        """Keep the word, for the caller to act on."""
        super().__init__(reason)
        self.reason = reason


class DocumentNotFinished(Exception):
    """This document could not be read now, and may be the next time."""


class ReaderUnavailable(Exception):
    """The service is away or refuses us: no document can be read."""


@dataclass(frozen=True)
class DocumentText:
    """What was read of a document."""

    #: the pages in order, a form feed between two
    markdown: str
    #: how many pages nobody could read; they are empty in the Markdown
    pages_missing: int


class DocumentReader:
    """Reads a document at the service. One for the process."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        base_url: str,
        token: MachineToken,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Hold the address and the token. ``sleep`` is replaced in tests."""
        self._http = http
        self._url = f"{base_url.rstrip('/')}/v1/documents"
        self._token = token
        self._sleep = sleep
        self._sending = asyncio.Semaphore(_SENT_AT_ONCE)

    async def read(self, load: Callable[[], Awaitable[bytes]], tenant_id: str) -> DocumentText:
        """Return the document's text.

        ``load`` gives the file's bytes; it is asked each time the file is sent, so that the
        file is not held in memory while it is read. Raises ``DocumentRefused``,
        ``DocumentNotFinished`` and ``ReaderUnavailable``.
        """
        try:
            async with asyncio.timeout(_READ_WITHIN):
                for _ in range(_SENDINGS):
                    async with self._sending:
                        document_id = await self._send(await load(), tenant_id)
                    answer = await self._ask_until_it_is_there(document_id, tenant_id)
                    if answer is not None:
                        return self._text_of(answer, document_id)
        except TimeoutError:
            raise DocumentNotFinished("it was not read in time") from None
        raise DocumentNotFinished("it could not be read to its end")

    async def _send(self, data: bytes, tenant_id: str) -> str:
        response = await self._call("POST", self._url, tenant_id, data)
        if response.status_code in (413, 415):
            raise DocumentRefused("too_large" if response.status_code == 413 else "not_a_pdf")
        document_id = self._json(response).get("document_id")
        if response.status_code != 202 or not isinstance(document_id, str):
            raise ReaderUnavailable(f"sending was answered with {response.status_code}")
        return document_id

    async def _ask_until_it_is_there(
        self, document_id: str, tenant_id: str
    ) -> Optional[dict[str, Any]]:
        """The answer; None when the file is to be sent again."""
        while True:
            response = await self._call("GET", f"{self._url}/{document_id}", tenant_id)
            if response.status_code == 404:  # its time is over, or it was sent anew since
                return None
            body = self._json(response)
            status, reason = body.get("status"), body.get("reason")
            if status == "read":
                return body
            if status == "failed":
                logger.warning(f"[DocumentReading] {document_id} was not read: {reason}")
                if reason == "not_finished":  # of the service's own making: it may go well now
                    return None
                raise DocumentRefused(str(reason))
            if status != "reading":
                raise ReaderUnavailable(f"asking was answered with {response.status_code}")
            await self._sleep(self._wait(response))

    @staticmethod
    def _text_of(answer: dict[str, Any], document_id: str) -> DocumentText:
        markdown, pages = answer.get("markdown"), answer.get("pages")
        if not isinstance(markdown, str) or not isinstance(pages, list):
            raise ReaderUnavailable("the answer has another shape than agreed")
        missing = sum(1 for page in pages if page.get("parser") is None)
        if pages and missing == len(pages):
            raise DocumentNotFinished("no page could be read")
        if missing:
            logger.error(
                f"[DocumentReading] {document_id}: {missing} of {len(pages)} pages missing"
            )
        return DocumentText(markdown=markdown, pages_missing=missing)

    async def _call(
        self, method: str, url: str, tenant_id: str, data: Optional[bytes] = None
    ) -> httpx.Response:
        """One call, made again while the service is away. Any answer it returns is final."""
        away_since: Optional[float] = None
        refused_before = False
        while True:
            response: Optional[httpx.Response] = None
            try:
                token = await self._token.get()
                headers = {"Authorization": f"Bearer {token}", "X-Tenant-ID": tenant_id}
                if data is not None:
                    # the bare type: a file's name never goes with it
                    headers["Content-Type"] = "application/pdf"
                response = await self._http.request(
                    method, url, content=data, headers=headers, timeout=180.0
                )
                why = f"HTTP {response.status_code}"
            except TokenRefused as exc:
                raise ReaderUnavailable(
                    f"gooclaim-auth gives this service no token: {exc}"
                ) from None
            except (httpx.HTTPError, NoToken) as exc:
                why = type(exc).__name__ if isinstance(exc, httpx.HTTPError) else f"no token: {exc}"
            if response is not None:
                if response.status_code == 401 and not refused_before:
                    refused_before = True
                    self._token.forget(token)
                    continue
                if response.status_code in (401, 403):
                    raise ReaderUnavailable(f"it does not let this service in: {why}")
                if response.status_code < 500 and response.status_code not in _PASSES:
                    return response
            away_since = away_since or time.monotonic()
            if time.monotonic() - away_since > _AWAY_FOR:
                minutes = round(_AWAY_FOR / 60)
                raise ReaderUnavailable(f"it did not answer for {minutes} minutes: {why}")
            logger.warning(f"[DocumentReading] trying again: {why}")
            await self._sleep(self._wait(response))

    @staticmethod
    def _wait(response: Optional[httpx.Response]) -> float:
        named = response.headers.get("retry-after", "") if response is not None else ""
        return min(max(float(named), 1.0), _LONGEST_WAIT) if named.isdigit() else _WAIT

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}
