from __future__ import annotations

import hashlib
import hmac
import math
import re
import time
from collections.abc import Mapping
from typing import Callable

DELIVERY_ID_HEADER = "X-MailForwarder-Delivery-ID"
TIMESTAMP_HEADER = "X-MailForwarder-Timestamp"
SIGNATURE_HEADER = "X-MailForwarder-Signature-V2"
DEFAULT_TOLERANCE_SECONDS = 300

_DIGITS = re.compile(r"[0-9]{1,20}")


def _header(headers: Mapping[str, str], name: str) -> str:
    """Every value of the header, comma-joined: a rotation's second signature may be a 2nd line."""
    for attr in ("getlist", "get_all"):  # Starlette, werkzeug, email.message
        getter = getattr(headers, attr, None)
        if callable(getter):
            try:
                values = [v for v in (getter(name) or []) if isinstance(v, str)]
            except TypeError:  # Tornado's get_all() takes no name
                continue
            if values:
                return ",".join(values)
    lower = name.lower()
    found = [v for k, v in headers.items() if k.lower() == lower and isinstance(v, str)]
    return ",".join(found)


def verify_webhook(
    body: bytes | bytearray | memoryview,
    headers: Mapping[str, str],
    secret: str,
    *,
    tolerance_seconds: float = DEFAULT_TOLERANCE_SECONDS,
    now: float | Callable[[], float] | None = None,
) -> bool:
    """Check a webhook delivery's signature. Pass the raw request body, not parsed JSON.

    Signed content is `{delivery_id}.{timestamp}.` + body, HMAC-SHA256 with the webhook secret.
    `X-MailForwarder-Signature-V2` holds one `v2=<hex>` entry per signing secret (two during a
    rotation). Header names are case-insensitive. Returns False on any failure, including an
    empty secret and a timestamp more than `tolerance_seconds` from `now` (default: the clock).
    """
    if not isinstance(body, (bytes, bytearray, memoryview)):
        raise TypeError("body must be the raw request bytes (bytes, bytearray or memoryview)")
    if (
        isinstance(tolerance_seconds, bool)
        or not isinstance(tolerance_seconds, (int, float))
        or not math.isfinite(tolerance_seconds)
        or tolerance_seconds < 0
    ):
        raise ValueError("tolerance_seconds must be a finite number >= 0")
    if not secret:
        return False
    delivery_id = _header(headers, DELIVERY_ID_HEADER)
    if not delivery_id:
        return False
    timestamp = _header(headers, TIMESTAMP_HEADER)
    if not _DIGITS.fullmatch(timestamp):
        return False
    current = now() if callable(now) else (time.time() if now is None else now)
    if not math.isfinite(current):
        raise ValueError("now must be a finite number of epoch seconds")
    if abs(current - int(timestamp)) > tolerance_seconds:
        return False
    signed = f"{delivery_id}.{timestamp}.".encode() + bytes(body)
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest().encode()
    return any(
        hmac.compare_digest(entry[3:].encode(), expected)
        for entry in (p.strip() for p in _header(headers, SIGNATURE_HEADER).split(","))
        if entry.startswith("v2=")
    )
