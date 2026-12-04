from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from types import TracebackType
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from ._http import Http
from ._inbox import Inbox
from ._tags import assert_tag

DEFAULT_BASE_URL = "https://mx-forwarder.com"

_BAD_URL = re.compile(r"[?#\s\x00-\x1f\x7f]")
_KEY = re.compile(r"[\x21-\x7e]+")


class MxForwarder:
    """Client for the MX Forwarder API (sync).

    `api_key` defaults to `MXF_API_KEY`, `base_url` to `MXF_BASE_URL`, else
    https://mx-forwarder.com. Pass `http_client` (an `httpx.Client`, which you close yourself)
    or `transport` (e.g. `httpx.MockTransport`) to control HTTP; `now` (epoch seconds) and
    `sleep` are for tests of the SDK itself.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        http_client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
        now: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        # Only an absent key falls back to the environment: an explicit "" is an error.
        key = os.environ.get("MXF_API_KEY") if api_key is None else api_key
        if not key:
            raise ValueError("MX Forwarder API key missing: pass api_key= or set MXF_API_KEY")
        if _KEY.fullmatch(key) is None:
            raise ValueError(
                "The API key contains a space, line break, control or non-ASCII character. "
                "Check MXF_API_KEY."
            )
        url = (base_url or os.environ.get("MXF_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        parsed = urlparse(url)
        if (
            _BAD_URL.search(url)
            or parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            # Not echoed: a URL may carry credentials.
            raise ValueError(
                "Invalid base URL: it must be an http(s) URL without credentials, query or fragment"
            )
        if http_client is not None and transport is not None:
            raise ValueError("Pass http_client or transport, not both")
        self.base_url = url
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(transport=transport)
        self._http = Http(url, key, self._client)
        self._now = now or time.time
        self._sleep = sleep or time.sleep

    def close(self) -> None:
        """Close the HTTP client, unless you passed your own."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> MxForwarder:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def create_inbox(
        self,
        *,
        label: str | None = None,
        tag: str | None = None,
        webhook_url: str | None = None,
    ) -> Inbox:
        """Create a test inbox (needs a key with write access).

        `tag` becomes the handle's default tag: address(), waits, purge and ingest use it unless
        told otherwise. `webhook_url` also delivers each email to that URL.
        """
        if tag is not None:
            assert_tag(tag)
        body: dict[str, Any] = {"kind": "test"}
        if label is not None:
            body["label"] = label
        if webhook_url:
            body["webhook_url"] = webhook_url
        res = self._http.request("POST", "/api/addresses", body=body)
        secret = res.body.get("webhook_secret") if isinstance(res.body, dict) else None
        return self._handle(res.body, tag, secret if isinstance(secret, str) else None)

    def get_inbox(self, id: str, *, tag: str | None = None) -> Inbox:
        """Load an existing test inbox by id."""
        _check_id(id)
        if tag is not None:
            assert_tag(tag)
        res = self._http.request("GET", f"/api/addresses/{quote(id, safe='')}")
        row = _address_row(res.body)
        if row["id"] != id:
            raise ValueError("Unexpected response: the response is for another address")
        if row.get("kind") is not None and row["kind"] != "test":
            raise ValueError(f"Address {id} is a forwarding address, not a test inbox")
        return self._handle(res.body, tag)

    def inbox(self, id: str, *, email: str | None = None, tag: str | None = None) -> Inbox:
        """A handle without a request. `address()` needs `email`; the rest only needs the id."""
        return Inbox(self._http, id=id, email=email, tag=tag, now=self._now, sleep=self._sleep)

    def _handle(self, body: Any, tag: str | None, webhook_secret: str | None = None) -> Inbox:
        row = _address_row(body)
        email = row.get("email")
        if not email and row.get("domain"):
            email = f"{row['local_part']}@{row['domain']}"
        return Inbox(
            self._http,
            id=row["id"],
            email=email,
            label=row.get("label"),
            tag=tag,
            webhook_secret=webhook_secret,
            now=self._now,
            sleep=self._sleep,
        )


def _check_id(id: str) -> None:
    if not id or id in (".", "..") or "/" in id:
        raise ValueError(f"Invalid inbox id {id!r}")


def _address_row(body: Any) -> dict[str, Any]:
    row = body.get("address") if isinstance(body, dict) else None
    if not isinstance(row, dict) or not isinstance(row.get("id"), str):
        raise ValueError("Unexpected response, not an address: check the base URL")
    return row


def create_client(
    api_key: str | None = None,
    *,
    base_url: str | None = None,
    http_client: httpx.Client | None = None,
    transport: httpx.BaseTransport | None = None,
    now: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> MxForwarder:
    """Same as `MxForwarder(...)`."""
    return MxForwarder(
        api_key,
        base_url=base_url,
        http_client=http_client,
        transport=transport,
        now=now,
        sleep=sleep,
    )
