"""Small async client for the Enedis 'Clients Entreprises' APIs."""

from __future__ import annotations

import asyncio
from datetime import date
import json
import logging
import time
from typing import Any
import unicodedata

import aiohttp

from .const import API_CALL_PAUSE, MESURES_URL, TOKEN_URL

_LOGGER = logging.getLogger(__name__)

_TIMEOUT = aiohttp.ClientTimeout(total=60)


class EnedisError(Exception):
    """Generic Enedis API error.

    ``detail`` holds the message returned by Enedis (or "" when there is none),
    so it can be shown to the user as is.
    """

    def __init__(self, message: str, detail: str = "", status: int | None = None) -> None:
        super().__init__(message)
        self.detail = detail
        self.status = status


class EnedisAuthError(EnedisError):
    """The application credentials were refused."""


class EnedisForbiddenError(EnedisError):
    """The application may not read this meter (403)."""


class EnedisNoDataError(EnedisError):
    """No data for the requested period (404)."""


class EnedisConnectionError(EnedisError):
    """Network problem or Enedis unavailable."""


class EnedisUnknownPointError(EnedisError):
    """Enedis does not know this PRM for the application ("point inexistant").

    Seen when the meter's measurement data is not available to the company
    account yet: the portal's "Visualiser vos mesures" page is empty as well.
    """


def _is_unknown_point(detail: str) -> bool:
    text = unicodedata.normalize("NFKD", detail).encode("ascii", "ignore").decode().lower()
    return "point inexistant" in text


def _parse_json(text: str) -> Any:
    try:
        return json.loads(text) if text else {}
    except ValueError:
        return {"raw": text[:500]}


def _describe(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("error_description", "message", "error", "raw"):
            if payload.get(key):
                return str(payload[key])
    return str(payload)[:300]


class EnedisClient:
    """Client using the OAuth2 client_credentials flow."""

    def __init__(
        self, session: aiohttp.ClientSession, client_id: str, client_secret: str
    ) -> None:
        self._session = session
        self._client_id = client_id
        self._client_secret = client_secret
        self._token: str | None = None
        self._token_expiry = 0.0
        self._lock = asyncio.Lock()
        self._last_call = 0.0

    async def _throttle(self) -> None:
        wait = API_CALL_PAUSE - (time.monotonic() - self._last_call)
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_call = time.monotonic()

    async def async_get_token(self, force: bool = False) -> str:
        """Return a valid access token, requesting a new one if needed."""
        async with self._lock:
            if not force and self._token and time.monotonic() < self._token_expiry:
                return self._token
            payload = await self._request_token(use_basic=False)
            token = payload.get("access_token") if isinstance(payload, dict) else None
            if not token:
                raise EnedisAuthError("Enedis returned no access_token")
            expires_in = int(payload.get("expires_in") or 3600)
            self._token = token
            self._token_expiry = time.monotonic() + max(60, expires_in - 120)
            return token

    async def _request_token(self, use_basic: bool) -> Any:
        await self._throttle()
        data = {"grant_type": "client_credentials"}
        auth = None
        if use_basic:
            auth = aiohttp.BasicAuth(self._client_id, self._client_secret)
        else:
            data["client_id"] = self._client_id
            data["client_secret"] = self._client_secret
        try:
            async with self._session.post(
                TOKEN_URL,
                data=data,
                auth=auth,
                headers={"Accept": "application/json"},
                timeout=_TIMEOUT,
            ) as resp:
                text = await resp.text()
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as err:
            raise EnedisConnectionError(f"Token request failed: {err}") from err

        payload = _parse_json(text)
        if status == 200:
            return payload
        if status in (400, 401) and not use_basic:
            # Some gateways only accept HTTP Basic authentication.
            _LOGGER.debug("Token with form credentials refused (%s), trying Basic", status)
            return await self._request_token(use_basic=True)
        if status in (400, 401, 403):
            raise EnedisAuthError(f"Token refused ({status}): {_describe(payload)}")
        raise EnedisConnectionError(f"Token request error {status}: {_describe(payload)}")

    async def _get(self, path: str, params: dict[str, str]) -> Any:
        """GET a mesures endpoint, retrying once on 401 and 429."""
        for attempt in range(3):
            token = await self.async_get_token()
            await self._throttle()
            try:
                async with self._session.get(
                    f"{MESURES_URL}/{path}",
                    params=params,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                    },
                    timeout=_TIMEOUT,
                ) as resp:
                    text = await resp.text()
                    status = resp.status
                    retry_after = resp.headers.get("Retry-After")
            except (aiohttp.ClientError, TimeoutError) as err:
                raise EnedisConnectionError(f"{path}: {err}") from err

            payload = _parse_json(text)
            if status == 200:
                return payload
            if status == 401 and attempt == 0:
                self._token = None
                continue
            if status == 429 and attempt < 2:
                delay = float(retry_after) if retry_after and retry_after.isdigit() else 5.0
                await asyncio.sleep(min(delay, 60.0))
                continue
            detail = _describe(payload)
            if status == 401:
                raise EnedisAuthError(f"{path}: {detail}", detail, status)
            if status == 403:
                raise EnedisForbiddenError(f"{path}: {detail}", detail, status)
            if status == 404:
                raise EnedisNoDataError(f"{path}: {detail}", detail, status)
            if _is_unknown_point(detail):
                raise EnedisUnknownPointError(f"{path} error {status}: {detail}", detail, status)
            raise EnedisError(f"{path} error {status}: {detail}", detail, status)
        raise EnedisError(f"{path}: too many retries")

    async def async_get(self, path: str, prm: str, start: date, end: date, **extra: str) -> Any:
        """Call a mesures endpoint for [start, end)."""
        params = {
            "pointId": prm,
            "dateDebut": start.isoformat(),
            "dateFin": end.isoformat(),
            **extra,
        }
        return await self._get(path, params)
