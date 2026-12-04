from __future__ import annotations

import httpx
import pytest

from mx_forwarder import (
    Email,
    MxfError,
    UnexpectedEmailError,
    WaitTimeoutError,
    create_client,
)
from tests.support import EMAIL, Reply, Script, mail, ok, setup, timed_out
from tests.support import advance as _advance


class TestAddress:
    def test_adds_the_tag_and_no_tag_gives_the_bare_address(self) -> None:
        *_, inbox = setup([])
        assert inbox.address("signup-42") == "qa-7f3k2+signup-42@mx-inbox.dev"
        assert inbox.address() == EMAIL

    @pytest.mark.parametrize("tag", ["", "Upper", "has space", "a+b", "x" * 65, "ü"])
    def test_invalid_tags_raise_like_the_server(self, tag: str) -> None:
        *_, inbox = setup([])
        with pytest.raises(ValueError, match="Invalid tag"):
            inbox.address(tag)

    def test_needs_the_email_for_a_handle_made_from_an_id_alone(self) -> None:
        mxf = create_client("k", transport=Script([]).transport)
        with pytest.raises(ValueError, match="get_inbox"):
            mxf.inbox("inb_1").address("t")

    def test_the_handles_tag_is_the_default(self) -> None:
        *_, inbox = setup([], tag="ci-7")
        assert inbox.address() == "qa-7f3k2+ci-7@mx-inbox.dev"


class TestSince:
    def test_is_the_first_address_call_minus_5s_per_tag(self) -> None:
        clock, script, _, inbox = setup([ok([mail("e1")]), ok([mail("e2")])])
        t0 = clock.iso(-5)
        inbox.address("a")
        clock.advance(60)
        inbox.address("a")  # a later call keeps the first start
        t1 = clock.iso(-5)
        inbox.address("b")
        inbox.wait_for_email(tag="a")
        inbox.wait_for_email(to=inbox.address("b"))
        assert script.calls[0].query["since"] == t0
        assert script.calls[1].query["since"] == t1

    def test_without_address_it_is_when_the_handle_was_made_minus_5s(self) -> None:
        clock, script, _, inbox = setup([ok([mail("e1")])])
        made = clock.iso(-5)
        clock.advance(10)
        inbox.wait_for_email(subject="Verify")
        assert script.calls[0].query["since"] == made

    def test_an_explicit_since_wins(self) -> None:
        from datetime import datetime, timezone

        _, script, _, inbox = setup([ok([mail(f"e{i}")]) for i in range(4)])
        inbox.wait_for_email(since=datetime(2026, 1, 1, tzinfo=timezone.utc))
        inbox.wait_for_email(since=datetime(2026, 1, 2))  # naive means local time
        inbox.wait_for_email(since=datetime(2026, 1, 3, tzinfo=timezone.utc).timestamp())
        inbox.wait_for_email(since="s42")
        assert [c.query["since"] for c in script.calls] == [
            "2026-01-01T00:00:00.000Z",
            datetime(2026, 1, 2)
            .astimezone()
            .astimezone(timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "2026-01-03T00:00:00.000Z",
            "s42",
        ]


class TestWaitForEmail:
    def test_maps_filters_to_server_parameters_scoped_to_the_inbox(self) -> None:
        _, script, _, inbox = setup([ok([mail("e1")])])
        inbox.wait_for_email(
            tag="run-1",
            from_="app@acme.example",
            subject="Verify",
            q="code",
            has_attachments=False,
            timeout=10,
        )
        assert script.calls[0].query == {
            "address_id": "inb_1",
            "tag": "run-1",
            "from": "app@acme.example",
            "subject": "Verify",
            "q": "code",
            "has_attachments": "false",
            "count": "1",
            "timeout": "10",
            "since": script.calls[0].query["since"],
        }

    def test_returns_the_email_with_codes(self) -> None:
        *_, inbox = setup([ok([mail("e1", codes=["482913"])])])
        assert inbox.wait_for_email()["codes"] == ["482913"]

    def test_splits_a_long_timeout_into_server_waits_of_at_most_25s(self) -> None:
        clock, script, _, inbox = setup([])
        script.steps = [
            _advance(clock, 25, timed_out()),
            _advance(clock, 25, timed_out()),
            ok([mail("e1")]),
        ]
        inbox.wait_for_email(timeout=60)
        assert [c.query["timeout"] for c in script.calls] == ["25", "25", "10"]

    def test_408_continues_from_the_original_since_and_dedupes_by_id(self) -> None:
        clock, script, _, inbox = setup([])
        script.steps = [_advance(clock, 25, timed_out([mail("e1")])), ok([mail("e1"), mail("e2")])]
        inbox.address("t")
        emails = inbox.wait_for_emails(tag="t", count=2)
        assert [e["id"] for e in emails] == ["e1", "e2"]
        assert script.calls[0].query["since"] == script.calls[1].query["since"]
        assert [c.query["count"] for c in script.calls] == ["2", "2"]

    def test_regex_filters_run_client_side_and_skipped_emails_widen_the_next_wait(self) -> None:
        import re

        welcome = mail("e1", subject="Welcome")
        _, script, _, inbox = setup(
            [ok([welcome]), ok([welcome, mail("e2", subject="Verify your email")])]
        )
        email = inbox.wait_for_email(
            subject=re.compile("verify", re.I), from_=re.compile(r"acme\.example$")
        )
        assert email["id"] == "e2"
        assert "subject" not in script.calls[0].query
        assert "from" not in script.calls[0].query
        assert [c.query["count"] for c in script.calls] == ["1", "2"]

    def test_from_regex_falls_back_to_the_envelope_sender(self) -> None:
        import re

        *_, inbox = setup([ok([mail("e1", from_addr=None, envelope_from="bounce@acme.example")])])
        assert inbox.wait_for_email(from_=re.compile("bounce@"))["id"] == "e1"

    def test_a_match_function_filters_too(self) -> None:
        *_, inbox = setup([ok([mail("e1")]), ok([mail("e1"), mail("e2", codes=["1234"])])])
        assert inbox.wait_for_email(match=lambda e: bool(e["codes"]))["id"] == "e2"

    def test_errors_when_too_many_emails_matched_server_side_but_not_client_side(self) -> None:
        many = [mail(f"e{i}", subject="x") for i in range(100)]
        *_, inbox = setup([ok(many), ok(many)])
        with pytest.raises(RuntimeError, match="Over 99 emails matched"):
            inbox.wait_for_email(match=lambda e: False)

    def test_times_out_with_the_partial_list_and_limit_reached(self) -> None:
        clock, script, _, inbox = setup([])
        script.steps = [_advance(clock, 5, timed_out([mail("e1")], limit_reached="daily"))]
        with pytest.raises(WaitTimeoutError, match="daily cap") as exc:
            inbox.wait_for_emails(count=2, timeout=5)
        assert [e["id"] for e in exc.value.received] == ["e1"]
        assert exc.value.limit_reached == "daily"
        assert exc.value.__cause__ is None

    def test_timeout_zero_still_asks_once(self) -> None:
        _, script, _, inbox = setup([timed_out()])
        with pytest.raises(WaitTimeoutError):
            inbox.wait_for_email(timeout=0)
        assert len(script.calls) == 1
        assert script.calls[0].query["timeout"] == "0"

    def test_retries_429_after_retry_after_and_transient_503(self) -> None:
        clock, script, _, inbox = setup(
            [
                Reply(
                    429,
                    {"error": "Too many concurrent waits", "code": "too_many_waits"},
                    {"Retry-After": "2"},
                ),
                Reply(503, "upstream"),
                ok([mail("e1")]),
            ]
        )
        assert inbox.wait_for_email()["id"] == "e1"
        assert len(script.calls) == 3
        assert clock.sleeps == [2.0, 1.0]

    def test_429_without_retry_after_pauses_5s(self) -> None:
        clock, _, _, inbox = setup([Reply(429, {"error": "x"}), ok([mail("e1")])])
        inbox.wait_for_email()
        assert clock.sleeps == [5.0]

    def test_a_timeout_whose_last_check_went_unanswered_carries_that_error_as_cause(self) -> None:
        clock, script, _, inbox = setup([])
        script.steps = [_advance(clock, 5, Reply(503, "upstream")), Reply(503, "upstream")]
        with pytest.raises(WaitTimeoutError, match="did not answer the last check") as exc:
            inbox.wait_for_email(timeout=5)
        assert isinstance(exc.value.__cause__, MxfError)
        assert exc.value.__cause__.status == 503

    def test_past_the_deadline_after_a_failure_checks_once_more(self) -> None:
        clock, script, _, inbox = setup([])
        script.steps = [_advance(clock, 5, Reply(503, "upstream")), ok([mail("e1")])]
        assert inbox.wait_for_email(timeout=5)["id"] == "e1"
        assert [c.query["timeout"] for c in script.calls] == ["5", "0"]

    def test_retries_a_network_error_but_raises_any_other_exception_at_once(self) -> None:
        def net_fail(_r: object) -> Reply:
            raise httpx.ConnectError("ECONNRESET")

        def bug(_r: object) -> Reply:
            raise TypeError("x is not a function")

        a = setup([])
        a[1].steps = [net_fail, ok([mail("e1")])]
        assert a[3].wait_for_email()["id"] == "e1"
        b = setup([])
        b[1].steps = [bug]
        with pytest.raises(TypeError, match="not a function"):
            b[3].wait_for_email()
        assert len(b[1].calls) == 1

    def test_a_read_timeout_is_retried(self) -> None:
        def slow(_r: object) -> Reply:
            raise httpx.ReadTimeout("slow")

        _, script, _, inbox = setup([])
        script.steps = [slow, ok([mail("e1")])]
        assert inbox.wait_for_email()["id"] == "e1"

    def test_other_api_errors_raise_at_once(self) -> None:
        _, script, _, inbox = setup([Reply(400, {"error": "Invalid tag"})])
        with pytest.raises(MxfError) as exc:
            inbox.wait_for_email()
        assert exc.value.status == 400
        assert len(script.calls) == 1

    def test_a_200_with_nothing_new_pauses_instead_of_spinning(self) -> None:
        clock, _, _, inbox = setup([ok([mail("e1", subject="x")])] * 4)
        with pytest.raises(WaitTimeoutError):
            inbox.wait_for_email(match=lambda e: False, timeout=0.5)
        assert clock.sleeps[0] == 0.25

    def test_validates_tags_in_filters_before_any_request(self) -> None:
        _, script, _, inbox = setup([])
        with pytest.raises(ValueError, match="Invalid tag"):
            inbox.wait_for_email(tag="Bad Tag")
        with pytest.raises(ValueError, match="tag_prefix"):
            inbox.wait_for_email(tag_prefix="a/b")
        with pytest.raises(ValueError, match="tag in to"):
            inbox.wait_for_email(to="qa+BAD TAG@mx-inbox.dev")
        assert script.calls == []

    def test_uses_the_handles_tag_unless_the_filter_names_a_tag_prefix_or_recipient(self) -> None:
        _, script, _, inbox = setup([ok([mail(f"e{i}")]) for i in range(4)], tag="ci-7")
        inbox.wait_for_email()
        inbox.wait_for_email(tag_prefix="ci")
        inbox.wait_for_email(tag="other")
        inbox.wait_for_email(to="qa-7f3k2+x@mx-inbox.dev")
        assert [c.query.get("tag") for c in script.calls] == ["ci-7", None, "other", None]
        assert script.calls[3].query["to"] == "qa-7f3k2+x@mx-inbox.dev"

    @pytest.mark.parametrize("count", [0, 101, -1, True])
    def test_refuses_a_bad_count(self, count: int) -> None:
        *_, inbox = setup([])
        with pytest.raises(ValueError, match="count must be 1 to 100"):
            inbox.wait_for_emails(count=count)


class TestExpectNoEmail:
    def test_resolves_on_a_200_with_nothing(self) -> None:
        clock, script, _, inbox = setup([])
        script.steps = [
            _advance(clock, 3, Reply(200, {"emails": [], "next": "s1", "waited_ms": 3000}))
        ]
        inbox.expect_no_email(tag="t", within=3)
        q = script.calls[0].query
        assert (q["expect"], q["timeout"], q["tag"]) == ("none", "3", "t")
        assert "count" not in q

    def test_raises_unexpected_email_error_on_409(self) -> None:
        *_, inbox = setup([Reply(409, {"emails": [mail("e1", subject="Reset")], "next": "s2"})])
        with pytest.raises(UnexpectedEmailError, match="Reset") as exc:
            inbox.expect_no_email()
        assert exc.value.emails[0]["id"] == "e1"

    def test_with_a_regex_filter_an_email_that_does_not_match_is_not_a_failure(self) -> None:
        import re

        clock, script, _, inbox = setup([ok([mail("e1", subject="Welcome")])])
        script.steps.append(_advance(clock, 5, timed_out([mail("e1", subject="Welcome")])))
        inbox.expect_no_email(subject=re.compile("reset", re.I))

    def test_with_a_regex_filter_a_matching_email_fails(self) -> None:
        import re

        *_, inbox = setup([ok([mail("e1", subject="Reset your password")])])
        with pytest.raises(UnexpectedEmailError):
            inbox.expect_no_email(subject=re.compile("reset", re.I))

    @pytest.mark.parametrize(
        ("status", "body"), [(429, {"error": "x", "code": "too_many_waits"}), (503, "upstream")]
    )
    def test_rejects_when_every_check_until_the_deadline_failed(
        self, status: int, body: object
    ) -> None:
        clock, script, _, inbox = setup([])
        step = _advance(
            clock, 2.5, Reply(status, body, {"Retry-After": "0.01"} if status == 429 else {})
        )
        script.steps = [step, step, step]
        with pytest.raises(MxfError) as exc:
            inbox.expect_no_email(tag="t", within=5)
        assert exc.value.status == status
        assert len(script.calls) == 3
        assert script.calls[2].query["timeout"] == "0"

    @pytest.mark.parametrize(("status", "body"), [(429, {"error": "x"}), (503, "upstream")])
    def test_with_a_regex_filter_rejects_when_every_check_failed(
        self, status: int, body: object
    ) -> None:
        import re

        clock, script, _, inbox = setup([])
        step = _advance(
            clock, 2.5, Reply(status, body, {"Retry-After": "0.01"} if status == 429 else {})
        )
        script.steps = [step, step, step]
        with pytest.raises(MxfError) as exc:
            inbox.expect_no_email(subject=re.compile("reset"), within=5)
        assert exc.value.status == status

    def test_a_failure_followed_by_a_200_at_the_deadline_passes(self) -> None:
        clock, script, _, inbox = setup([])
        script.steps = [
            _advance(clock, 5, Reply(503, "upstream")),
            Reply(200, {"emails": [], "next": "s1", "waited_ms": 0}),
        ]
        inbox.expect_no_email(tag="t", within=5)
        assert len(script.calls) == 2

    def test_a_200_before_the_deadline_keeps_checking(self) -> None:
        clock, script, _, inbox = setup([])
        script.steps = [
            _advance(clock, 2, Reply(200, {"emails": [], "next": "s1"})),
            _advance(clock, 3, Reply(200, {"emails": [], "next": "s1"})),
        ]
        inbox.expect_no_email(tag="t", within=5)
        assert [c.query["timeout"] for c in script.calls] == ["5", "2.75"]

    def test_with_a_regex_filter_a_capped_account_is_not_no_email(self) -> None:
        import re

        clock, script, _, inbox = setup([])
        script.steps = [_advance(clock, 5, timed_out(limit_reached="monthly"))]
        with pytest.raises(WaitTimeoutError) as exc:
            inbox.expect_no_email(subject=re.compile("reset"))
        assert exc.value.limit_reached == "monthly"

    def test_server_filtered_a_200_with_limit_reached_is_not_no_email(self) -> None:
        clock, script, _, inbox = setup([])
        body = {"emails": [], "next": "s1", "waited_ms": 5000, "limit_reached": "monthly"}
        script.steps = [_advance(clock, 5, Reply(200, body))]
        with pytest.raises(WaitTimeoutError, match="monthly cap") as exc:
            inbox.expect_no_email(tag="t")
        assert exc.value.limit_reached == "monthly"
        assert script.calls[0].query["expect"] == "none"


class TestPurgeIngestDelete:
    def test_purge_sends_the_handles_tag_by_default_and_none_purges_everything(self) -> None:
        from datetime import datetime, timezone

        _, script, _, inbox = setup(
            [
                Reply(200, {"deleted": 3, "before": "x"}),
                Reply(202, {"deleted": 1000, "job_id": "j1", "before": "x"}),
                Reply(200, {"deleted": 0, "before": "x"}),
            ],
            tag="ci-7",
        )
        assert inbox.purge() == {"deleted": 3, "before": "x"}
        assert (
            inbox.purge(tag=None, before=datetime(2026, 11, 21, tzinfo=timezone.utc))["job_id"]
            == "j1"
        )
        inbox.purge(tag="other")
        assert (script.calls[0].method, script.calls[0].path) == (
            "DELETE",
            "/api/addresses/inb_1/emails",
        )
        assert script.calls[0].query == {"tag": "ci-7"}
        assert script.calls[1].query == {"before": "2026-11-21T00:00:00.000Z"}
        assert script.calls[2].query == {"tag": "other"}

    def test_purge_without_a_handle_tag_purges_the_whole_inbox(self) -> None:
        _, script, _, inbox = setup([Reply(200, {"deleted": 0, "before": "x"})])
        inbox.purge()
        assert script.calls[0].query == {}

    def test_send_test_email_posts_json_with_the_tag(self) -> None:
        _, script, _, inbox = setup([Reply(202, {"email_id": "e1"})])
        out = inbox.send_test_email(
            from_="app@acme.example",
            subject="Verify",
            text="code 482913",
            cc=["a@x.example"],
            tag="run-1",
        )
        assert out == {"email_id": "e1"}
        call = script.calls[0]
        assert (call.method, call.path, call.query) == (
            "POST",
            "/api/addresses/inb_1/messages",
            {"tag": "run-1"},
        )
        assert call.headers["content-type"] == "application/json"
        assert call.json == {
            "from": "app@acme.example",
            "cc": ["a@x.example"],
            "subject": "Verify",
            "text": "code 482913",
        }

    def test_ingest_posts_raw_rfc822(self) -> None:
        _, script, _, inbox = setup(
            [Reply(202, {"email_id": "e1"}), Reply(202, {"email_id": "e2"})]
        )
        inbox.ingest("From: a@b.example\r\nSubject: x\r\n\r\nhi\r\n")
        inbox.ingest(b"From: a@b.example\r\n\r\nhi", tag="t1")
        assert script.calls[0].headers["content-type"] == "message/rfc822"
        assert script.calls[0].content.startswith(b"From: a@b.example")
        assert script.calls[0].query == {}
        assert script.calls[1].query == {"tag": "t1"}

    def test_ingest_refusals_surface_the_api_code(self) -> None:
        *_, inbox = setup([Reply(403, {"error": "Daily limit reached", "code": "daily_limit"})])
        with pytest.raises(MxfError) as exc:
            inbox.ingest("From: a@b.example\r\n\r\nx")
        assert (exc.value.status, exc.value.code) == (403, "daily_limit")

    def test_delete_removes_the_inbox(self) -> None:
        _, script, _, inbox = setup([Reply(200, {"success": True})])
        inbox.delete()
        assert (script.calls[0].method, script.calls[0].path) == ("DELETE", "/api/addresses/inb_1")


def test_email_type_is_a_plain_dict() -> None:
    e: Email = mail("e1", extra_field=1)
    assert e["id"] == "e1"
    assert e.get("extra_field") == 1
