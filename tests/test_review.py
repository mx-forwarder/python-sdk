"""Behaviour added after the first review round."""

from __future__ import annotations

import re
from typing import Any

import httpx
import pytest

from mx_forwarder import (
    MxfError,
    UnexpectedEmailError,
    WaitTimeoutError,
    create_client,
    get_link,
    verify_webhook,
)
from tests.support import EMAIL, Reply, Script, advance, mail, ok, setup, timed_out

KEY = "mf_live_secret_key_123"
NONE_OK = Reply(200, {"emails": [], "next": "s1"})


# A: key validation


def test_explicit_empty_key_does_not_fall_back_to_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MXF_API_KEY", KEY)
    with pytest.raises(ValueError, match="missing"):
        create_client("")
    assert create_client().base_url  # an absent key still reads the environment


def test_empty_env_key_counts_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MXF_API_KEY", "")
    with pytest.raises(ValueError, match="missing"):
        create_client()


@pytest.mark.parametrize("bad", ["has space", "line\nbreak", "tab\tkey", "cafékey", "k\x00"])
def test_malformed_keys_fail_with_a_fixed_message_that_omits_the_key(bad: str) -> None:
    with pytest.raises(ValueError, match="API key contains") as exc:
        create_client(bad)
    assert str(exc.value) == (
        "The API key contains a space, line break, control or non-ASCII character. "
        "Check MXF_API_KEY."
    )


def test_malformed_env_key_fails_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MXF_API_KEY", "bad key")
    with pytest.raises(ValueError, match="Check MXF_API_KEY"):
        create_client()


# B: redaction, and the key out of frame locals


def _client(steps: list[Any]) -> tuple[Script, Any]:
    script = Script(steps)
    return script, create_client(KEY, transport=script.transport).inbox("inb_1", email=EMAIL)


def test_the_key_is_redacted_from_error_messages_and_bodies() -> None:
    echo = {"error": f"bad Authorization: Bearer {KEY}", "code": "x", "detail": [KEY]}
    _, inbox = _client([Reply(400, echo), Reply(502, f"upstream saw {KEY}")])
    with pytest.raises(MxfError) as exc:
        inbox.delete()
    assert KEY not in str(exc.value)
    assert KEY not in repr(exc.value.body)
    assert "[redacted]" in str(exc.value)
    with pytest.raises(MxfError) as exc2:
        inbox.delete()
    assert KEY not in str(exc2.value) + str(exc2.value.body)


def test_the_key_is_not_in_the_locals_of_the_raising_frames() -> None:
    _, inbox = _client([Reply(403, {"error": "no"})])
    with pytest.raises(MxfError) as exc:
        inbox.delete()
    tb = exc.value.__traceback__
    while tb is not None:
        assert KEY not in repr(tb.tb_frame.f_locals), tb.tb_frame.f_code.co_name
        tb = tb.tb_next


def test_requests_carry_the_bearer_key_and_user_agent() -> None:
    script, inbox = _client([Reply(200, {"success": True})])
    inbox.delete()
    assert script.calls[0].headers["authorization"] == f"Bearer {KEY}"
    assert script.calls[0].headers["user-agent"].startswith("mx-forwarder-python/")


# C: redirects


def test_redirects_are_never_followed_even_with_a_client_that_follows() -> None:
    script = Script([Reply(307, None, {"Location": "https://evil.example/x"})])
    client = httpx.Client(transport=script.transport, follow_redirects=True)
    inbox = create_client(KEY, http_client=client).inbox("inb_1", email=EMAIL)
    with pytest.raises(MxfError) as exc:
        inbox.ingest("From: a@b.example\r\n\r\nx")
    assert exc.value.status == 307
    assert len(script.calls) == 1


def test_a_redirect_on_a_wait_is_an_error_not_a_retry() -> None:
    clock, script, _, inbox = setup([Reply(302, None, {"Location": "/login"})])
    with pytest.raises(MxfError) as exc:
        inbox.wait_for_email()
    assert exc.value.status == 302
    assert len(script.calls) == 1
    assert clock.sleeps == []


# D: base URL


def test_base_url_keeps_a_path_prefix() -> None:
    script = Script([Reply(200, {"success": True})])
    mxf = create_client(KEY, base_url="https://gw.example/mxf/", transport=script.transport)
    mxf.inbox("inb_1", email=EMAIL).delete()
    assert script.calls[0].path == "/mxf/api/addresses/inb_1"


@pytest.mark.parametrize(
    "url", ["https://x.example/?a=1", "https://x.example/#f", "ftp://x.example", "x.example"]
)
def test_base_url_rejects_query_fragment_and_non_http(url: str) -> None:
    with pytest.raises(ValueError, match="Invalid base URL"):
        create_client(KEY, base_url=url)


# E: the wait loop


def test_a_409_is_not_a_valid_plain_wait_answer_and_a_408_not_an_expect_none_one() -> None:
    _, script, _, inbox = setup([Reply(409, {"emails": [mail("e1")], "next": "s"})])
    with pytest.raises(MxfError) as exc:
        inbox.wait_for_email()
    assert exc.value.status == 409
    _, script, _, inbox = setup([timed_out()])
    with pytest.raises(MxfError) as exc2:
        inbox.expect_no_email(tag="t")
    assert exc2.value.status == 408
    assert len(script.calls) == 1


@pytest.mark.parametrize("bad", [{}, {"emails": "x"}, {"emails": [1]}, {"emails": [{"nope": 1}]}])
def test_a_malformed_wait_answer_is_retried_then_succeeds(bad: Any) -> None:
    clock, _, _, inbox = setup([Reply(200, bad), ok([mail("e1")])])
    assert inbox.wait_for_email()["id"] == "e1"
    assert clock.sleeps == [1.0]


def test_a_malformed_answer_never_confirms_expect_none() -> None:
    clock, script, _, inbox = setup([])
    script.steps = [advance(clock, 5, Reply(200, {})), Reply(200, {})]
    with pytest.raises(MxfError, match="malformed"):
        inbox.expect_no_email(tag="t", within=5)


def test_a_gateway_408_does_not_confirm_expect_none() -> None:
    _, _, _, inbox = setup([Reply(408, {"error": "request timed out"})])
    with pytest.raises(MxfError) as exc:
        inbox.expect_no_email(tag="t", within=5)
    assert exc.value.status == 408


def test_500_is_transient() -> None:
    _, script, _, inbox = setup([Reply(500, "oops"), ok([mail("e1")])])
    assert inbox.wait_for_email()["id"] == "e1"
    assert len(script.calls) == 2


def test_configuration_errors_are_not_transient() -> None:
    def bad(_r: object) -> Reply:
        raise httpx.UnsupportedProtocol("no")

    _, script, _, inbox = setup([bad])
    with pytest.raises(httpx.UnsupportedProtocol):
        inbox.wait_for_email()
    assert len(script.calls) == 1


def test_the_pause_uses_the_time_left_after_the_request_and_never_passes_the_deadline() -> None:
    clock, script, _, inbox = setup([])
    # The request itself eats 4 s of a 5 s budget: pause min(1, 1) after it returns.
    script.steps = [
        advance(clock, 4, Reply(503, "x")),
        advance(clock, 1, ok([mail("e1")])),
    ]
    inbox.wait_for_email(timeout=5)
    assert clock.sleeps == [1.0]


def test_no_sleep_at_all_once_the_deadline_has_passed() -> None:
    clock, script, _, inbox = setup([])
    script.steps = [
        advance(clock, 5, Reply(429, {"error": "x"}, {"Retry-After": "3600"})),
        advance(clock, 0, Reply(429, {"error": "x"}, {"Retry-After": "3600"})),
    ]
    with pytest.raises(WaitTimeoutError):
        inbox.wait_for_email(timeout=5)
    assert clock.sleeps == []


@pytest.mark.parametrize("header", ["", "soon", "nan", "inf", "0", "-3", "1_0", "Wed, 21 Oct 2026"])
def test_unusable_retry_after_means_5s(header: str) -> None:
    clock, _, _, inbox = setup(
        [Reply(429, {"error": "x"}, {"Retry-After": header}), ok([mail("e")])]
    )
    inbox.wait_for_email()
    assert clock.sleeps == [5.0]


def test_an_early_408_with_nothing_new_pauses_250ms() -> None:
    clock, _, _, inbox = setup([timed_out(), ok([mail("e1")])])
    inbox.wait_for_email()
    assert clock.sleeps == [0.25]


def test_a_full_length_408_does_not_pause() -> None:
    clock, script, _, inbox = setup([])
    script.steps = [advance(clock, 25, timed_out()), ok([mail("e1")])]
    inbox.wait_for_email()
    assert clock.sleeps == []


def test_an_early_expect_none_200_pauses_but_never_past_the_deadline() -> None:
    clock, script, _, inbox = setup([NONE_OK, NONE_OK, NONE_OK])
    script.steps.extend([NONE_OK] * 40)
    inbox.expect_no_email(tag="t", within=1)
    assert clock.sleeps == [0.25] * 4


def test_regex_expect_no_email_checks_every_row_even_after_the_deadline() -> None:
    clock, script, _, inbox = setup([])
    old = mail("e1", subject="Welcome")
    reset = mail("e2", subject="Reset your password")
    script.steps = [
        advance(clock, 5, ok([old])),  # a full page at the deadline: more rows may exist
        ok([old, reset]),
    ]
    with pytest.raises(UnexpectedEmailError) as exc:
        inbox.expect_no_email(subject=re.compile("reset", re.I), within=5)
    assert exc.value.emails[0]["id"] == "e2"
    assert [c.query["count"] for c in script.calls] == ["1", "2"]
    assert script.calls[1].query["timeout"] == "0"


def test_regex_drain_stops_when_the_server_returns_fewer_rows_than_asked() -> None:
    clock, script, _, inbox = setup([])
    old = mail("e1", subject="Welcome")
    script.steps = [advance(clock, 5, ok([old])), ok([old])]
    inbox.expect_no_email(subject=re.compile("reset"), within=5)
    assert len(script.calls) == 2


# F: webhooks


def _signed(delivery: str = "dl_1", ts: int = 1_800_000_000) -> dict[str, str]:
    import hashlib
    import hmac

    mac = hmac.new(b"s3cret", f"{delivery}.{ts}.".encode() + b"{}", hashlib.sha256).hexdigest()
    return {
        "X-MailForwarder-Delivery-ID": delivery,
        "X-MailForwarder-Timestamp": str(ts),
        "X-MailForwarder-Signature-V2": f"v2={mac}",
    }


@pytest.mark.parametrize("tol", [float("nan"), float("inf"), -1])
def test_tolerance_must_be_finite_and_non_negative(tol: float) -> None:
    with pytest.raises(ValueError, match="tolerance_seconds"):
        verify_webhook(b"{}", _signed(), "s3cret", tolerance_seconds=tol, now=1_800_000_000)


def test_a_missing_or_empty_delivery_id_is_invalid_even_when_signed_over_nothing() -> None:
    headers = _signed(delivery="")
    assert not verify_webhook(b"{}", headers, "s3cret", now=1_800_000_000)
    del headers["X-MailForwarder-Delivery-ID"]
    assert not verify_webhook(b"{}", headers, "s3cret", now=1_800_000_000)


def test_the_age_is_compared_at_full_clock_precision() -> None:
    assert verify_webhook(b"{}", _signed(), "s3cret", now=1_800_000_300.0)
    assert not verify_webhook(b"{}", _signed(), "s3cret", now=1_800_000_300.5)


@pytest.mark.parametrize("body", ["{}", {"a": 1}, None, 5, ["x"]])
def test_only_bytes_like_bodies_are_accepted(body: Any) -> None:
    with pytest.raises(TypeError):
        verify_webhook(body, _signed(), "s3cret", now=1_800_000_000)


def test_bytearray_and_memoryview_bodies_work() -> None:
    assert verify_webhook(bytearray(b"{}"), _signed(), "s3cret", now=1_800_000_000)
    assert verify_webhook(memoryview(b"{}"), _signed(), "s3cret", now=1_800_000_000)


# G: link errors


def test_get_link_errors_never_print_query_strings_or_fragments() -> None:
    links = [
        {
            "url": "https://u:p@app.example.com/reset?token=SECRET#frag",
            "text": "Reset",
            "action": True,
            "kind": "reset",
        }
    ]
    with pytest.raises(LookupError) as exc:
        get_link(mail("e1", links=links), kind="invite")
    msg = str(exc.value)
    assert "SECRET" not in msg
    assert "frag" not in msg
    assert "u:p" not in msg
    assert "reset https://app.example.com" in msg
    assert "e1" in msg


def test_get_link_error_lists_at_most_ten_links() -> None:
    links = [
        {"url": f"https://a.example/p{i}", "text": "x", "action": False, "kind": "other"}
        for i in range(15)
    ]
    with pytest.raises(LookupError) as exc:
        get_link(mail("e1", links=links), "zzz")
    assert "/p9" in str(exc.value)
    assert "/p10" not in str(exc.value)


# H, I: create/get


def test_create_inbox_exposes_the_webhook_secret_once() -> None:
    script = Script(
        [
            Reply(
                201,
                {
                    "address": {"id": "i", "local_part": "qa", "email": "qa@mx-inbox.dev"},
                    "webhook_secret": "whsec_abc",
                },
            ),
            Reply(200, {"address": {"id": "i", "email": "qa@mx-inbox.dev", "kind": "test"}}),
        ]
    )
    mxf = create_client(KEY, transport=script.transport)
    assert mxf.create_inbox().webhook_secret == "whsec_abc"
    assert mxf.get_inbox("i").webhook_secret is None
    assert mxf.inbox("i").webhook_secret is None


@pytest.mark.parametrize("body", ["<html>login</html>", {}, {"address": "x"}, {"address": {}}])
def test_a_2xx_that_is_not_an_address_is_a_clear_error(body: Any) -> None:
    script = Script([Reply(200, body), Reply(201, body)])
    mxf = create_client(KEY, transport=script.transport)
    with pytest.raises(ValueError, match="not an address: check the base URL"):
        mxf.get_inbox("i")
    with pytest.raises(ValueError, match="not an address: check the base URL"):
        mxf.create_inbox()


# K, L, M


@pytest.mark.parametrize("bad", ["", ".", "..", "a/b", "../x"])
def test_bad_inbox_ids_fail_before_any_request(bad: str) -> None:
    script = Script([])
    mxf = create_client(KEY, transport=script.transport)
    with pytest.raises(ValueError, match="Invalid inbox id"):
        mxf.inbox(bad)
    with pytest.raises(ValueError, match="Invalid inbox id"):
        mxf.get_inbox(bad)
    assert script.calls == []


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1])
def test_timeout_and_within_must_be_finite_and_non_negative(bad: float) -> None:
    _, script, _, inbox = setup([])
    with pytest.raises(ValueError, match="timeout"):
        inbox.wait_for_email(timeout=bad)
    with pytest.raises(ValueError, match="within"):
        inbox.expect_no_email(within=bad)
    assert script.calls == []


def test_get_inbox_validates_the_tag_before_the_request() -> None:
    script = Script([])
    mxf = create_client(KEY, transport=script.transport)
    with pytest.raises(ValueError, match="Invalid tag"):
        mxf.get_inbox("inb_1", tag="Bad Tag")
    with pytest.raises(ValueError, match="Invalid tag"):
        mxf.inbox("inb_1", tag="Bad Tag")
    assert script.calls == []


def test_address_without_an_email_does_not_record_the_start_time() -> None:
    mxf = create_client(KEY, transport=Script([]).transport)
    inbox = mxf.inbox("inb_1")
    with pytest.raises(ValueError, match="no address"):
        inbox.address("t")
    assert inbox._since == {}


# P


def test_regex_from_falls_back_to_the_envelope_sender_when_from_addr_is_empty() -> None:
    _, _, _, inbox = setup([ok([mail("e1", from_addr="", envelope_from="bounce@acme.example")])])
    assert inbox.wait_for_email(from_=re.compile("bounce@"))["id"] == "e1"
