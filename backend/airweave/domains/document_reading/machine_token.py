"""Gooclaim: this service's own token for calls to other Gooclaim services.

What ``gooclaim_shared.auth.machine_token`` does, written out here because this fork does
not depend on that library.
"""

from __future__ import annotations

import asyncio
import time
from typing import Optional

import httpx

#: Who this service is to gooclaim-auth: ``ServiceLayer.DOCUMENT_LIBRARY``. It must be on
#: auth's list of machine callers and have a service account there.
SERVICE_ID = "document-library"
#: A machine token is the platform's; the tenant a call is for goes in ``X-Tenant-ID``.
_PLATFORM_TENANT = "system"
#: Auth's tokens live for an hour. A new one is asked for at half that.
_USED_FOR_SECONDS = 1800.0


class NoToken(Exception):
    """gooclaim-auth gave no token. Says the status or the kind of error, never its words."""


class TokenRefused(NoToken):
    """It does not know this service, or not with this secret: asking again changes nothing."""


class MachineToken:
    """One token, asked for when it is first needed and shared by every call."""

    def __init__(self, http: httpx.AsyncClient, auth_service_url: str, secret: str) -> None:
        """Hold what is needed to ask; nothing is asked for yet."""
        self._http = http
        self._url = f"{auth_service_url.rstrip('/')}/v1/auth/machine/token"
        self._secret = secret
        self._token: Optional[str] = None
        self._new_at = 0.0
        self._one_at_a_time = asyncio.Lock()

    async def get(self) -> str:
        """The token, a new one when half its life is over. Raises ``NoToken``."""
        async with self._one_at_a_time:
            if self._token is None or time.monotonic() >= self._new_at:
                self._token = await self._ask()
                self._new_at = time.monotonic() + _USED_FOR_SECONDS
            return self._token

    def forget(self, token: str) -> None:
        """It was refused: ask for a new one. Not one that somebody else has renewed since."""
        if self._token == token:
            self._token = None

    async def _ask(self) -> str:
        body = {"service_id": SERVICE_ID, "secret": self._secret, "tenant_id": _PLATFORM_TENANT}
        try:
            response = await self._http.post(self._url, json=body, timeout=10.0)
            token = response.json().get("access_token") if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            raise NoToken(type(exc).__name__) from None
        if response.status_code in (401, 403):
            raise TokenRefused(f"HTTP {response.status_code}")
        if not isinstance(token, str) or not token:
            raise NoToken(f"HTTP {response.status_code}")
        return token
