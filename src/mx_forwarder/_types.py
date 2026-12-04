from __future__ import annotations

from datetime import datetime
from typing import TypedDict, Union

LinkKind = str
"""One of verify, magic_link, reset, invite, token, unsubscribe, other (the API may add more)."""

LimitReached = str
"""The API's `limit_reached`: "daily", "monthly" or "storage"."""


class ExtractedLink(TypedDict):
    url: str
    text: str
    # A one-shot flow link (verify, sign in, reset, invite). Never unsubscribe or footer noise.
    action: bool
    kind: LinkKind


class Email(TypedDict):
    """An email as `GET /api/emails/wait` returns it: the decoded JSON object, unchanged.

    Fields the API adds later are still there at runtime (read them with `email.get(...)`).
    """

    id: str
    address_id: str
    tag: str | None
    message_id: str | None
    envelope_from: str
    envelope_to: str
    from_addr: str | None
    to_addr: str | None
    subject: str | None
    text_body: str | None
    html_body: str | None
    spf_result: str | None
    dkim_result: str | None
    dmarc_result: str | None
    size_bytes: int
    # UTC ISO-8601 with milliseconds: when the email worker accepted the mail.
    received_at: str
    stored_at: str | None
    # OTP-like codes, best first.
    codes: list[str]
    links: list[ExtractedLink]


class _PurgeBase(TypedDict):
    deleted: int
    before: str


class PurgeResult(_PurgeBase, total=False):
    # Set when the purge continues in the background (over 1,000 emails).
    job_id: str


class IngestResult(TypedDict):
    email_id: str


# A datetime (naive = local time), epoch seconds, an ISO-8601 string, or an API `next` cursor.
Since = Union[datetime, int, float, str]
