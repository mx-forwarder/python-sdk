from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping

import httpx

from mx_forwarder import verify_webhook

BODY = b'{"id":"em_1"}'
SECRET = "whsec_test"
NOW = 1_800_000_000


def sign(
    body: bytes = BODY, secret: str = SECRET, ts: int = NOW, delivery: str = "dl_1"
) -> dict[str, str]:
    mac = hmac.new(secret.encode(), f"{delivery}.{ts}.".encode() + body, hashlib.sha256)
    return {
        "x-mailforwarder-delivery-id": delivery,
        "x-mailforwarder-timestamp": str(ts),
        "x-mailforwarder-signature-v2": f"v2={mac.hexdigest()}",
    }


def test_header_names_are_case_insensitive_in_plain_dicts() -> None:
    lower = sign()
    mixed = {
        "X-MailForwarder-Delivery-ID": lower["x-mailforwarder-delivery-id"],
        "X-MAILFORWARDER-TIMESTAMP": lower["x-mailforwarder-timestamp"],
        "X-MailForwarder-Signature-V2": lower["x-mailforwarder-signature-v2"],
    }
    assert verify_webhook(BODY, lower, SECRET, now=NOW)
    assert verify_webhook(BODY, mixed, SECRET, now=NOW)


def test_works_with_a_framework_style_header_mapping() -> None:
    headers: Mapping[str, str] = httpx.Headers(sign())
    assert verify_webhook(BODY, headers, SECRET, now=NOW)


def test_now_defaults_to_the_clock_and_may_be_a_callable() -> None:
    assert not verify_webhook(BODY, sign(), SECRET)  # 2027 timestamp is outside the real tolerance
    assert verify_webhook(BODY, sign(), SECRET, now=lambda: NOW + 10)


def test_tolerance_is_configurable() -> None:
    assert not verify_webhook(BODY, sign(), SECRET, now=NOW + 60, tolerance_seconds=30)
    assert verify_webhook(BODY, sign(), SECRET, now=NOW + 60, tolerance_seconds=60)


def test_missing_headers_and_huge_timestamps_are_false_not_errors() -> None:
    assert not verify_webhook(BODY, {}, SECRET, now=NOW)
    assert not verify_webhook(
        BODY, {**sign(), "x-mailforwarder-timestamp": "9" * 5000}, SECRET, now=NOW
    )
    assert not verify_webhook(BODY, {**sign(), "x-mailforwarder-timestamp": "١٢٣"}, SECRET, now=NOW)


def test_a_str_body_is_a_programming_error() -> None:
    import pytest

    with pytest.raises(TypeError):
        verify_webhook("{}", sign(), SECRET, now=NOW)  # type: ignore[arg-type]
