"""Runs testdata/conformance.json, shared by all MX Forwarder SDKs. Do not edit the data."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mx_forwarder import (
    TAG_PATTERN,
    get_code,
    get_link,
    is_valid_tag,
    tag_of_address,
    verify_webhook,
)

DATA: dict[str, Any] = json.loads(
    (Path(__file__).parent.parent / "testdata" / "conformance.json").read_text(encoding="utf-8")
)
H = DATA["webhook"]["headers"]


def _ids(cases: list[dict[str, Any]]) -> list[str]:
    return [c["name"] for c in cases]


@pytest.mark.parametrize("case", DATA["webhook"]["cases"], ids=_ids(DATA["webhook"]["cases"]))
def test_webhook(case: dict[str, Any]) -> None:
    headers = {
        H["delivery_id"]: case["delivery_id"],
        H["timestamp"]: case["timestamp"],
        H["signature"]: case["signature"],
    }
    body = base64.b64decode(case["body_base64"])
    got = verify_webhook(
        body,
        headers,
        case["secret"],
        tolerance_seconds=DATA["webhook"]["tolerance_seconds"],
        now=case["now"],
    )
    assert got is case["valid"]


def test_tag_pattern_matches_the_shared_rule() -> None:
    assert TAG_PATTERN.pattern == DATA["tags"]["pattern"]


@pytest.mark.parametrize("tag", DATA["tags"]["valid"])
def test_valid_tags(tag: str) -> None:
    assert is_valid_tag(tag)


@pytest.mark.parametrize("tag", DATA["tags"]["invalid"])
def test_invalid_tags(tag: str) -> None:
    assert not is_valid_tag(tag)


@pytest.mark.parametrize("case", DATA["tag_of_address"], ids=lambda c: c["address"])
def test_tag_of_address(case: dict[str, Any]) -> None:
    assert tag_of_address(case["address"]) == case["tag"]


@pytest.mark.parametrize("case", DATA["get_code"], ids=_ids(DATA["get_code"]))
def test_get_code(case: dict[str, Any]) -> None:
    pattern = case.get("pattern")
    if case.get("error"):
        with pytest.raises(LookupError):
            get_code(case["email"], pattern)
        return
    assert get_code(case["email"], pattern) == case["expected"]
    # A compiled pattern behaves the same.
    if pattern is not None:
        assert get_code(case["email"], re.compile(pattern)) == case["expected"]


@pytest.mark.parametrize("case", DATA["get_link"], ids=_ids(DATA["get_link"]))
def test_get_link(case: dict[str, Any]) -> None:
    match = case.get("match")
    calls: list[Callable[[], str]] = [lambda: get_link(case["email"], **(match or {}))]
    if match is not None:
        calls.append(lambda: get_link(case["email"], match))  # the mapping form
    for call in calls:
        if case.get("error"):
            with pytest.raises(LookupError):
                call()
        else:
            assert call() == case["expected"]
