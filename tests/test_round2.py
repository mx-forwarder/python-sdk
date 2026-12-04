"""Behaviour added in review round 2."""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable
from email.message import Message
from typing import Any

import pytest

from mx_forwarder import (
    MxfError,
    UnexpectedEmailError,
    create_client,
    get_link,
    verify_webhook,
)
from tests.support import EMAIL, Reply, Script, advance, mail, ok, setup, timed_out

KEY = "mf_live_secret_key_123"
NONE_OK = Reply(200, {"emails": [], "next": "s1"})


# R1: an answer from before the deadline does not cover the window


def test_expect_none_answered_early_then_floor_pause_needs_one_more_check() -> None:
    clock, script, _, inbox = setup([])
    # Early answers with floor pauses walk the clock to the deadline: none covers the window.
    script.steps = [
        advance(clock, 4.4, NONE_OK),
        NONE_OK,
        NONE_OK,
        Reply(409, {"emails": [mail("e1", subject="Reset")], "next": "s2"}),
    ]
    with pytest.raises(UnexpectedEmailError):
        inbox.expect_no_email(tag="t", within=5)
    assert [c.query["timeout"] for c in script.calls] == ["5", "0.35", "0.1", "0"]


def test_expect_none_passes_when_the_extra_check_is_clean() -> None:
    clock, script, _, inbox = setup([])
    script.steps = [advance(clock, 4.4, NONE_OK), NONE_OK, NONE_OK, NONE_OK]
    inbox.expect_no_email(tag="t", within=5)
    assert len(script.calls) == 4


def test_wait_for_emails_rechecks_once_after_an_early_answer_at_the_deadline() -> None:
    clock, script, _, inbox = setup([])
    script.steps = [advance(clock, 4.4, timed_out()), timed_out(), timed_out(), ok([mail("e1")])]
    assert inbox.wait_for_email(timeout=5)["id"] == "e1"
    assert [c.query["timeout"] for c in script.calls] == ["5", "0.35", "0.1", "0"]


def test_a_failed_last_check_after_the_extra_one_raises_its_error() -> None:
    clock, script, _, inbox = setup([])
    script.steps = [advance(clock, 4.4, NONE_OK), NONE_OK, NONE_OK, Reply(503, "x")]
    with pytest.raises(MxfError) as exc:
        inbox.expect_no_email(tag="t", within=5)
    assert exc.value.status == 503


# R2, R3


def test_expect_none_200_with_emails_is_a_failure() -> None:
    *_, inbox = setup([ok([mail("e1")])])
    with pytest.raises(UnexpectedEmailError):
        inbox.expect_no_email(tag="t")


@pytest.mark.parametrize("status", [201, 202, 204, 206])
def test_other_2xx_statuses_are_api_errors_at_once(status: int) -> None:
    _, script, _, inbox = setup([Reply(status, {"emails": [], "next": "s"})])
    with pytest.raises(MxfError) as exc:
        inbox.wait_for_email()
    assert exc.value.status == status
    _, script2, _, inbox2 = setup([Reply(status, {"emails": [], "next": "s"})])
    with pytest.raises(MxfError):
        inbox2.expect_no_email(tag="t")
    assert len(script.calls) == len(script2.calls) == 1


@pytest.mark.parametrize("row", [None, 5, "x", {"id": ""}, {"id": 3}])
def test_every_row_needs_a_non_empty_string_id(row: Any) -> None:
    clock, _, _, inbox = setup([Reply(200, {"emails": [row]}), ok([mail("e1")])])
    assert inbox.wait_for_email()["id"] == "e1"
    assert clock.sleeps == [1.0]


# R4: a page of duplicates does not keep the loop alive


def test_drain_stops_on_a_page_of_duplicates() -> None:
    clock, script, _, inbox = setup([])
    old = mail("e1", subject="Welcome")
    script.steps = [advance(clock, 5, ok([old])), ok([old])]
    inbox.expect_no_email(subject=re.compile("reset"), within=5)
    assert len(script.calls) == 2


# R5: early boundary


def test_early_is_judged_against_the_wait_asked_for() -> None:
    clock, script, _, inbox = setup([])
    script.steps = [
        advance(clock, 24.5, timed_out()),
        advance(clock, 23.0, timed_out()),
        ok([mail("e")]),
    ]
    inbox.wait_for_email(timeout=60)
    # 24.5 s of a 25 s wait is not early; 23 s of the next 25 s is.
    assert clock.sleeps == [0.25]


# R6: redaction is for diagnostics only


def test_successful_bodies_are_returned_verbatim() -> None:
    script = Script([Reply(200, {"deleted": 0, "before": f"echo {KEY}"})])
    inbox = create_client(KEY, transport=script.transport).inbox("inb_1", email=EMAIL)
    assert inbox.purge()["before"] == f"echo {KEY}"


def test_a_text_body_is_redacted_before_truncation() -> None:
    script = Script([Reply(502, "x" * 195 + KEY)])
    inbox = create_client(KEY, transport=script.transport).inbox("inb_1", email=EMAIL)
    with pytest.raises(MxfError) as exc:
        inbox.delete()
    assert "mf_live" not in str(exc.value)


def test_a_key_in_nested_error_bodies_never_survives_or_sits_in_frame_locals() -> None:
    body = {"error": f"bad {KEY}", "code": KEY, "items": [KEY, {KEY: KEY}]}
    script = Script([Reply(400, body), Reply(400, f"echo {KEY}")])
    inbox = create_client(KEY, transport=script.transport).inbox("inb_1", email=EMAIL)
    for _ in range(2):
        with pytest.raises(MxfError) as exc:
            inbox.delete()
        assert KEY not in repr((str(exc.value), exc.value.code, exc.value.body))
        tb = exc.value.__traceback__
        tb = tb.tb_next if tb else None  # the first frame is this test
        while tb is not None:
            assert KEY not in repr(tb.tb_frame.f_locals), tb.tb_frame.f_code.co_name
            tb = tb.tb_next


# R7


def test_get_link_errors_do_not_print_the_url_matcher() -> None:
    url = "https://app.example.com/reset?token=SECRET"
    calls: list[Callable[[], str]] = [
        lambda: get_link(mail("e1"), url),
        lambda: get_link(mail("e1"), re.compile("SECRET")),
        lambda: get_link(mail("e1"), {"url": url, "kind": "invite"}),
        lambda: get_link(mail("e1"), url_pattern="SECRET", text="Reset"),
    ]
    for call in calls:
        with pytest.raises(LookupError) as exc:
            call()
        assert "SECRET" not in str(exc.value)
    with pytest.raises(LookupError, match="the given URL"):
        get_link(mail("e1"), url)
    with pytest.raises(LookupError, match=r"<given>.*invite|invite.*<given>"):
        get_link(mail("e1"), {"url": url, "kind": "invite"})


# R8


@pytest.mark.parametrize(
    "url",
    [
        "https://u:mf_live_k@x.example/?a=1",
        "https://x.example/ a",
        "https://x.example/\n",
        "https://x.example/#f",
        "https://x.example\t/",
        "file:///etc",
        "https:///nohost",
    ],
)
def test_bad_base_urls_are_rejected_without_echoing_them(url: str) -> None:
    with pytest.raises(ValueError, match="Invalid base URL") as exc:
        create_client(KEY, base_url=url)
    assert "mf_live" not in str(exc.value)
    assert "x.example" not in str(exc.value)


# R9


def test_get_inbox_checks_the_id_before_and_after_the_request() -> None:
    script = Script([Reply(200, {"address": {"id": "other", "kind": "test", "email": "a@b.dev"}})])
    mxf = create_client(KEY, transport=script.transport)
    for bad in ("", ".", "..", "a/b"):
        with pytest.raises(ValueError, match="Invalid inbox id"):
            mxf.get_inbox(bad)
    assert script.calls == []
    with pytest.raises(ValueError, match="for another address"):
        mxf.get_inbox("inb_1")


@pytest.mark.parametrize("body", [[], {}, "<html>x</html>", None, {"address": []}])
def test_get_inbox_non_address_bodies_get_the_base_url_hint(body: Any) -> None:
    script = Script([Reply(200, body if body is not None else "")])
    mxf = create_client(KEY, transport=script.transport)
    with pytest.raises(ValueError, match="not an address: check the base URL"):
        mxf.get_inbox("inb_1")


# R10


def _sig(delivery: str, ts: int, body: bytes, secret: str) -> str:
    mac = hmac.new(secret.encode(), f"{delivery}.{ts}.".encode() + body, hashlib.sha256)
    return f"v2={mac.hexdigest()}"


NOW = 1_800_000_000
BODY = b"{}"
GOOD = _sig("dl_1", NOW, BODY, "s3cret")
OTHER = _sig("dl_1", NOW, BODY, "old-secret")


def test_signatures_under_two_spellings_in_a_dict_are_all_checked() -> None:
    headers = {
        "X-MailForwarder-Delivery-ID": "dl_1",
        "X-MailForwarder-Timestamp": str(NOW),
        "x-mailforwarder-signature-v2": OTHER,
        "X-MailForwarder-Signature-V2": GOOD,
    }
    assert verify_webhook(BODY, headers, "s3cret", now=NOW)


class _MultiHeaders(dict[str, str]):
    """Like Starlette/werkzeug headers: one value per `get`, all of them via `getlist`."""

    def __init__(self, pairs: list[tuple[str, str]]) -> None:
        super().__init__(pairs)
        self._pairs = pairs

    def getlist(self, name: str) -> list[str]:
        return [v for k, v in self._pairs if k.lower() == name.lower()]


def test_getlist_objects_keep_a_second_physical_signature_line() -> None:
    headers = _MultiHeaders(
        [
            ("x-mailforwarder-delivery-id", "dl_1"),
            ("x-mailforwarder-timestamp", str(NOW)),
            ("x-mailforwarder-signature-v2", OTHER),
            ("x-mailforwarder-signature-v2", GOOD),
        ]
    )
    assert verify_webhook(BODY, headers, "s3cret", now=NOW)


def test_email_message_headers_use_get_all() -> None:
    msg = Message()
    msg["X-MailForwarder-Delivery-ID"] = "dl_1"
    msg["X-MailForwarder-Timestamp"] = str(NOW)
    msg["X-MailForwarder-Signature-V2"] = OTHER
    msg["X-MailForwarder-Signature-V2"] = GOOD
    assert verify_webhook(BODY, msg, "s3cret", now=NOW)  # type: ignore[arg-type]


# R12


@pytest.mark.parametrize("value", ["9" * 400, "0", "0.0", "", "-1", "nan", "1_0"])
def test_unusable_retry_after_is_absent_and_pauses_5s(value: str) -> None:
    clock, _, _, inbox = setup(
        [Reply(429, {"error": "x"}, {"Retry-After": value}), ok([mail("e")])]
    )
    inbox.wait_for_email()
    assert clock.sleeps == [5.0]
    script = Script([Reply(429, {"error": "x"}, {"Retry-After": value})])
    with pytest.raises(MxfError) as exc:
        create_client(KEY, transport=script.transport).inbox("i", email=EMAIL).delete()
    assert exc.value.retry_after is None


# Python only


@pytest.mark.parametrize("tol", [True, False])
def test_bool_tolerance_is_rejected(tol: bool) -> None:
    with pytest.raises(ValueError, match="tolerance_seconds"):
        verify_webhook(BODY, {}, "s3cret", tolerance_seconds=tol, now=NOW)


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_non_finite_clock_never_lets_an_old_delivery_pass(bad: float) -> None:
    headers = {
        "X-MailForwarder-Delivery-ID": "dl_1",
        "X-MailForwarder-Timestamp": "1",
        "X-MailForwarder-Signature-V2": _sig("dl_1", 1, BODY, "s3cret"),
    }
    with pytest.raises(ValueError, match="now"):
        verify_webhook(BODY, headers, "s3cret", now=bad)


def test_base_url_with_credentials_is_refused_without_echo() -> None:
    with pytest.raises(ValueError, match="without credentials") as info:
        create_client("mf_live_key123", base_url="https://user:hunter2@gw.example")
    assert "hunter2" not in str(info.value)


def test_header_object_whose_get_all_takes_no_name() -> None:
    """Tornado's HTTPHeaders.get_all() lists every (name, value) pair and takes no argument."""
    import base64
    import json
    from pathlib import Path

    cases = json.loads((Path(__file__).parent.parent / "testdata" / "conformance.json").read_text())
    case = next(c for c in cases["webhook"]["cases"] if c["name"] == "valid")
    pairs = {
        "X-MailForwarder-Delivery-ID": case["delivery_id"],
        "X-MailForwarder-Timestamp": case["timestamp"],
        "X-MailForwarder-Signature-V2": case["signature"],
    }

    class TornadoLike(dict):  # type: ignore[type-arg]
        def get_all(self) -> list[tuple[str, str]]:
            return list(self.items())

    body = base64.b64decode(case["body_base64"])
    assert verify_webhook(body, TornadoLike(pairs), case["secret"], now=case["now"])
