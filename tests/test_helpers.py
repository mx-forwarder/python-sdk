from __future__ import annotations

import re

import pytest

from mx_forwarder import assert_tag, get_code, get_link, is_valid_tag, tag_of_address, unique_tag
from tests.support import mail

LINKS = [
    {
        "url": "https://a.example/unsub",
        "text": "Unsubscribe",
        "action": False,
        "kind": "unsubscribe",
    },
    {"url": "https://a.example/verify?t=1", "text": "Verify", "action": True, "kind": "verify"},
]


def test_get_code_with_a_pattern_and_no_group_returns_the_whole_match() -> None:
    assert get_code(mail("e", subject="PIN 12-34"), r"\d\d-\d\d") == "12-34"


def test_get_code_ignores_an_unmatched_group() -> None:
    assert get_code(mail("e", subject="code X"), r"code (Y)?X") == "code X"


def test_get_link_string_regex_and_mapping() -> None:
    e = mail("e", links=LINKS)
    assert get_link(e) == "https://a.example/verify?t=1"
    assert get_link(e, "unsub") == "https://a.example/unsub"
    assert get_link(e, re.compile(r"verify\?t=\d")) == "https://a.example/verify?t=1"
    assert get_link(e, {"kind": "unsubscribe"}) == "https://a.example/unsub"
    assert get_link(e, {"action": True}, text="verify") == "https://a.example/verify?t=1"


def test_get_link_error_lists_the_links() -> None:
    with pytest.raises(
        LookupError,
        match=r"links: unsubscribe https://a.example/unsub, verify https://a.example/verify",
    ):
        get_link(mail("e", links=LINKS), "nope")


def test_get_link_rejects_unknown_criteria() -> None:
    with pytest.raises(TypeError, match="colour"):
        get_link(mail("e", links=LINKS), {"colour": "red"})


def test_tags() -> None:
    assert not is_valid_tag("a\n")  # `$` alone would let a trailing newline through
    assert not is_valid_tag(None)
    assert assert_tag("ok-1") == "ok-1"
    with pytest.raises(ValueError, match="Invalid tag"):
        assert_tag(3)


def test_unique_tag_is_valid_unique_and_cleaned() -> None:
    tags = {unique_tag("Sign Up!") for _ in range(50)}
    assert len(tags) == 50
    assert all(is_valid_tag(t) and t.startswith("sign-up-") for t in tags)
    assert is_valid_tag(unique_tag())
    assert is_valid_tag(unique_tag("???"))
    assert is_valid_tag(unique_tag("x" * 200))
    assert len(unique_tag("x" * 200)) <= 64


def test_tag_of_address_edge_cases() -> None:
    assert tag_of_address("qa+t@x.dev") == "t"
    assert tag_of_address("") is None
