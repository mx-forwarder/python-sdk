"""Test doubles: a scripted httpx transport and a clock the test moves by hand."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx

from mx_forwarder import Email, MxForwarder, create_client

EMAIL = "qa-7f3k2@mx-inbox.dev"
START = datetime(2026, 11, 21, 10, 0, 0, tzinfo=timezone.utc).timestamp()


@dataclass
class Req:
    method: str
    path: str
    query: dict[str, str]
    headers: httpx.Headers
    content: bytes

    @property
    def json(self) -> Any:
        return json.loads(self.content)


@dataclass
class Reply:
    status: int
    body: Any = None
    headers: dict[str, str] = field(default_factory=dict)


Step = Reply | Callable[[Req], Reply]


class Clock:
    def __init__(self, start: float = START) -> None:
        self.t = start
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds

    def iso(self, offset: float = 0) -> str:
        d = datetime.fromtimestamp(self.t + offset, tz=timezone.utc)
        return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def advance(clock: Clock, seconds: float, reply: Reply) -> Step:
    """A step that moves the clock before answering, like a server wait that took that long."""

    def step(_req: Req) -> Reply:
        clock.advance(seconds)
        return reply

    return step


class Script:
    """Answers requests from a list, in order, and records every request."""

    def __init__(self, steps: list[Step]) -> None:
        self.steps = list(steps)
        self.calls: list[Req] = []
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        req = Req(
            request.method,
            request.url.path,
            dict(request.url.params),
            request.headers,
            request.content,
        )
        self.calls.append(req)
        if not self.steps:
            raise AssertionError(f"unexpected request {req.method} {req.path}")
        step = self.steps.pop(0)
        r = step(req) if callable(step) else step
        if r.body is None:
            return httpx.Response(r.status, headers=r.headers)
        if isinstance(r.body, str):
            return httpx.Response(r.status, text=r.body, headers=r.headers)
        return httpx.Response(r.status, json=r.body, headers=r.headers)

    @property
    def pending(self) -> int:
        return len(self.steps)


def mail(id: str, **fields: Any) -> Email:
    email: Any = {
        "id": id,
        "address_id": "inb_1",
        "tag": None,
        "message_id": None,
        "envelope_from": "app@acme.example",
        "envelope_to": "qa@mx-inbox.dev",
        "from_addr": "app@acme.example",
        "to_addr": "qa@mx-inbox.dev",
        "subject": "Hello",
        "text_body": None,
        "html_body": None,
        "spf_result": None,
        "dkim_result": None,
        "dmarc_result": None,
        "size_bytes": 100,
        "received_at": "2026-11-21T10:00:00.000Z",
        "stored_at": "2026-11-21T10:00:01.000Z",
        "codes": [],
        "links": [],
    }
    email.update(fields)
    return email  # type: ignore[no-any-return]


def ok(emails: list[Email], next_: str = "s9") -> Reply:
    return Reply(200, {"emails": emails, "next": next_})


def timed_out(emails: list[Email] | None = None, **extra: Any) -> Reply:
    return Reply(408, {"emails": emails or [], "next": "s9", "waited_ms": 25000, **extra})


def setup(steps: list[Step], tag: str | None = None) -> tuple[Clock, Script, MxForwarder, Any]:
    clock = Clock()
    script = Script(steps)
    mxf = create_client(
        "mxf_test",
        base_url="https://api.example/",
        transport=script.transport,
        now=clock.now,
        sleep=clock.sleep,
    )
    return clock, script, mxf, mxf.inbox("inb_1", email=EMAIL, tag=tag)
