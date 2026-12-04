from __future__ import annotations

import httpx
import pytest

from mx_forwarder import MxfError, create_client
from tests.support import Reply, Script, mail, ok, setup


def test_needs_an_api_key_from_args_or_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MXF_API_KEY", raising=False)
    with pytest.raises(ValueError, match="MXF_API_KEY"):
        create_client()
    monkeypatch.setenv("MXF_API_KEY", "from-env")
    assert create_client().base_url == "https://mx-forwarder.com"


def test_base_url_from_env_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MXF_BASE_URL", "https://staging.example/")
    assert create_client("mf_live_test_key").base_url == "https://staging.example"
    with pytest.raises(ValueError, match="Invalid base URL"):
        create_client("mf_live_test_key", base_url="not a url")


def test_http_client_and_transport_are_exclusive() -> None:
    with pytest.raises(ValueError, match="not both"):
        create_client(
            "k",
            http_client=httpx.Client(),
            transport=httpx.MockTransport(lambda r: httpx.Response(200)),
        )


def test_sends_the_key_as_a_bearer_token_to_base_url() -> None:
    _, script, _, inbox = setup([ok([mail("e1")])])
    inbox.wait_for_email()
    assert script.calls[0].headers["authorization"] == "Bearer mxf_test"
    assert script.calls[0].headers["user-agent"].startswith("mx-forwarder-python/")
    assert script.calls[0].path == "/api/emails/wait"


def test_injected_http_client_is_not_closed() -> None:
    script = Script([])
    client = httpx.Client(transport=script.transport)
    with create_client("mf_live_test_key", http_client=client):
        pass
    assert not client.is_closed
    client.close()


def test_create_inbox_posts_kind_test_and_returns_a_handle() -> None:
    script = Script(
        [
            Reply(
                201,
                {
                    "address": {
                        "id": "inb_9",
                        "local_part": "qa-1",
                        "email": "qa-1@mx-inbox.dev",
                        "kind": "test",
                        "label": "signup",
                    },
                    "webhook_secret": "s",
                },
            )
        ]
    )
    mxf = create_client("mf_live_test_key", transport=script.transport)
    inbox = mxf.create_inbox(label="signup", tag="run-1", webhook_url="https://hooks.example/x")
    assert (script.calls[0].method, script.calls[0].path) == ("POST", "/api/addresses")
    assert script.calls[0].json == {
        "kind": "test",
        "label": "signup",
        "webhook_url": "https://hooks.example/x",
    }
    assert (inbox.id, inbox.label, inbox.tag, inbox.email) == (
        "inb_9",
        "signup",
        "run-1",
        "qa-1@mx-inbox.dev",
    )
    assert inbox.address() == "qa-1+run-1@mx-inbox.dev"


def test_create_inbox_refuses_an_invalid_default_tag_before_any_request() -> None:
    script = Script([])
    with pytest.raises(ValueError, match="Invalid tag"):
        create_client("mf_live_test_key", transport=script.transport).create_inbox(tag="Run 1")
    assert script.calls == []


def test_get_inbox_builds_the_address_and_refuses_a_forwarding_address() -> None:
    script = Script(
        [
            Reply(
                200,
                {
                    "address": {
                        "id": "inb_2",
                        "local_part": "qa-2",
                        "domain": "mx-inbox.dev",
                        "kind": "test",
                    }
                },
            ),
            Reply(
                200,
                {
                    "address": {
                        "id": "fwd_1",
                        "local_part": "inv",
                        "domain": "mx-forwarder.com",
                        "kind": "forward",
                    }
                },
            ),
        ]
    )
    mxf = create_client("mf_live_test_key", transport=script.transport)
    assert mxf.get_inbox("inb_2").email == "qa-2@mx-inbox.dev"
    with pytest.raises(ValueError, match="not a test inbox"):
        mxf.get_inbox("fwd_1")
    assert script.calls[0].path == "/api/addresses/inb_2"


def test_api_errors_become_mxf_error() -> None:
    _, _, _, inbox = setup([Reply(403, {"error": "Insufficient permissions", "code": "forbidden"})])
    with pytest.raises(MxfError, match="Insufficient permissions") as exc:
        inbox.purge()
    assert (exc.value.status, exc.value.code) == (403, "forbidden")
    assert exc.value.body == {"error": "Insufficient permissions", "code": "forbidden"}


def test_error_with_a_text_body_and_retry_after() -> None:
    _, _, _, inbox = setup([Reply(429, "slow down", {"Retry-After": "7"})])
    with pytest.raises(MxfError) as exc:
        inbox.delete()
    assert exc.value.retry_after == 7.0
    assert "slow down" in str(exc.value)
