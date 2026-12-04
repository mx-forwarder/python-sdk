from __future__ import annotations

import json
import math
import re
from collections.abc import Collection, Generator, Mapping
from dataclasses import dataclass
from typing import Any, Union

import httpx

from ._errors import MxfError
from ._version import __version__

DEFAULT_TIMEOUT = 30.0

Query = Mapping[str, Union[str, int, float, bool, None]]


@dataclass
class Response:
    status: int
    body: Any
    headers: httpx.Headers


class _BearerAuth(httpx.Auth):
    """Adds the key at send time, so it is in no request-building frame's locals."""

    def __init__(self, key: str) -> None:
        self._key = key

    def __repr__(self) -> str:
        return "_BearerAuth(...)"

    def redact(self, value: Any) -> Any:
        """Replace the key with [redacted] in strings, lists and dicts."""
        if isinstance(value, str):
            return value.replace(self._key, "[redacted]")
        if isinstance(value, list):
            return [self.redact(v) for v in value]
        if isinstance(value, dict):
            return {self.redact(k): self.redact(v) for k, v in value.items()}
        return value

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        request.headers["Authorization"] = f"Bearer {self._key}"
        yield request


class Http:
    def __init__(self, base_url: str, api_key: str, client: httpx.Client) -> None:
        self._base_url = base_url
        self._auth = _BearerAuth(api_key)
        self._client = client

    def __repr__(self) -> str:
        return f"Http({self._base_url!r})"

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Query | None = None,
        body: str | bytes | Mapping[str, Any] | None = None,
        content_type: str | None = None,
        accept: Collection[int] = (),
        exact: bool = False,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Response:
        """Non-2xx raises MxfError, except statuses in `accept`. With `exact`, only those pass."""
        headers = {
            "Accept": "application/json",
            "User-Agent": f"mx-forwarder-python/{__version__}",
        }
        content: bytes | None = None
        if isinstance(body, (str, bytes)):
            content = body.encode("utf-8") if isinstance(body, str) else body
            headers["Content-Type"] = content_type or "message/rfc822"
        elif body is not None:
            content = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        params = {k: _param(v) for k, v in (query or {}).items() if v is not None}

        res = self._client.request(
            method,
            self._base_url + path,
            params=params,
            headers=headers,
            content=content,
            auth=self._auth,
            timeout=timeout,
            follow_redirects=False,  # a redirect would replay the key or the message elsewhere
        )
        ok = res.status_code in accept if exact else res.is_success or res.status_code in accept
        if ok:
            return Response(res.status_code, _decode(res), res.headers)
        raise self._error(method, res)

    def _error(self, method: str, res: httpx.Response) -> MxfError:
        """Built here so the raising frame never holds the unredacted body."""
        redact = self._auth.redact
        parsed = _decode(res)
        obj = parsed if isinstance(parsed, dict) else {}
        err = obj.get("error")
        if isinstance(err, str):
            message = err
        elif isinstance(parsed, str) and parsed:
            message = redact(parsed)[:200]  # redact first: truncation could split the key
        else:
            message = res.reason_phrase
        code = obj.get("code")
        return MxfError(
            redact(f"{method} {res.request.url.path} -> {res.status_code}: {message}"),
            status=res.status_code,
            code=redact(code) if isinstance(code, str) else None,
            body=redact(parsed),
            retry_after=_retry_after(res.headers.get("retry-after")),
        )


def _decode(res: httpx.Response) -> Any:
    text = res.text
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


def _param(v: str | int | float | bool) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return fmt_number(v) if isinstance(v, float) else str(v)


def fmt_number(n: float) -> str:
    """5.0 -> "5", 2.5 -> "2.5"."""
    return str(int(n)) if n == int(n) else repr(n)


def _retry_after(value: str | None) -> float | None:
    if value is None or re.fullmatch(r"[0-9]+(\.[0-9]+)?", value.strip()) is None:
        return None  # absent, empty, an HTTP-date, nan, inf
    seconds = float(value)
    return seconds if math.isfinite(seconds) and seconds > 0 else None
