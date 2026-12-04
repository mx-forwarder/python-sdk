from __future__ import annotations

import enum
import json
import math
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Union
from urllib.parse import quote

import httpx

from ._errors import MxfError, UnexpectedEmailError, WaitTimeoutError
from ._http import Http, fmt_number
from ._tags import assert_tag, tag_of_address
from ._types import Email, IngestResult, LimitReached, PurgeResult, Since

# `since` is taken this far before the local clock. Dedupe by id makes the overlap harmless.
CLOCK_SKEW_SECONDS = 5.0
# The server's cap on one wait.
MAX_SERVER_WAIT_SECONDS = 25.0
MAX_COUNT = 100
DEFAULT_TIMEOUT = 60.0
DEFAULT_WITHIN = 5.0
# Slack over the server-side wait before the request itself is abandoned.
REQUEST_GRACE_SECONDS = 15.0
TRANSIENT = frozenset({500, 502, 503, 504})
TRANSIENT_PAUSE = 1.0
NO_PROGRESS_PAUSE = 0.25
# An answer this much sooner than the wait asked for (at most a tenth of it) counts as early.
EARLY_SLACK = 1.0
DEFAULT_RETRY_AFTER = 5.0

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

StrOrRegex = Union[str, "re.Pattern[str]"]


class _Default(enum.Enum):
    TAG = 0


_DEFAULT_TAG = _Default.TAG


@dataclass
class _Filters:
    tag: str | None = None
    tag_prefix: str | None = None
    to: str | None = None
    from_: StrOrRegex | None = None
    subject: StrOrRegex | None = None
    q: str | None = None
    has_attachments: bool | None = None
    match: Callable[[Email], bool] | None = None


@dataclass
class _Failed:
    error: Exception


@dataclass
class _Reply:
    status: int
    emails: list[Email]
    limit_reached: str | None
    # The server answered clearly before the wait it was asked for.
    early: bool
    answered_at: float


def _iso(ms: int) -> str:
    d = _EPOCH + timedelta(milliseconds=ms)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def _to_time(value: Since) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.astimezone()  # naive means local time
        delta = value - _EPOCH
        return _iso(delta // timedelta(milliseconds=1))
    if not math.isfinite(value):
        raise ValueError("Invalid time")
    return _iso(round(value * 1000))


def _client_filter(f: _Filters) -> Callable[[Email], bool] | None:
    checks: list[Callable[[Email], bool]] = []
    if isinstance(f.from_, re.Pattern):
        from_rx = f.from_

        def _from(e: Email) -> bool:
            addr = e.get("from_addr") or e.get("envelope_from")
            return from_rx.search(addr or "") is not None

        checks.append(_from)
    if isinstance(f.subject, re.Pattern):
        subj_rx = f.subject
        checks.append(lambda e: subj_rx.search(e.get("subject") or "") is not None)
    if f.match is not None:
        checks.append(f.match)
    if not checks:
        return None
    return lambda e: all(c(e) for c in checks)


def _describe_filters(f: _Filters, tag: str | None) -> str:
    shown: dict[str, Any] = {}
    for k, v in (
        ("tag", tag),
        ("tag_prefix", f.tag_prefix),
        ("to", f.to),
        ("from", f.from_),
        ("subject", f.subject),
        ("q", f.q),
        ("has_attachments", f.has_attachments),
        ("match", "<function>" if f.match is not None else None),
    ):
        if v is not None:
            shown[k] = f"/{v.pattern}/" if isinstance(v, re.Pattern) else v
    return json.dumps(shown)


def _check_duration(value: float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number of seconds")
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite and >= 0 seconds")


def _capped(limit: LimitReached) -> str:
    return f"; the account hit its {limit} cap, so mail is being refused"


def _retry_after(err: MxfError) -> float:
    ra = err.retry_after
    return ra if ra is not None and ra > 0 else DEFAULT_RETRY_AFTER


class Inbox:
    """A test inbox. Make one with `MxForwarder.create_inbox`, `get_inbox` or `inbox`.

    All times are in seconds (floats): `timeout`, `within`, and numeric `since` / `before`
    (epoch seconds).
    """

    def __init__(
        self,
        http: Http,
        *,
        id: str,
        email: str | None = None,
        label: str | None = None,
        tag: str | None = None,
        webhook_secret: str | None = None,
        now: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not id or id in (".", "..") or "/" in id:
            raise ValueError(f"Invalid inbox id {id!r}")
        self._http = http
        self._now = now
        self._sleep = sleep
        self.id = id
        self._email = email.lower() if email else None
        self.label = label
        # Signs webhook deliveries; only set by create_inbox (the API shows it once).
        self.webhook_secret = webhook_secret
        # Default tag for address(), waits, purge and ingest on this handle.
        self.tag = None if tag is None else assert_tag(tag)
        self._created = self._now_ms() - round(CLOCK_SKEW_SECONDS * 1000)
        # First address() call per tag ("" = untagged), in epoch ms.
        self._since: dict[str, int] = {}

    def __repr__(self) -> str:
        return f"Inbox(id={self.id!r}, email={self._email!r}, tag={self.tag!r})"

    def _now_ms(self) -> int:
        return round(self._now() * 1000)

    @property
    def email(self) -> str:
        """The inbox address, `local@domain`."""
        if not self._email:
            raise ValueError(
                f"Inbox {self.id} has no address yet: use client.get_inbox(id), "
                "or client.inbox(id, email=...)"
            )
        return self._email

    def address(self, tag: str | None = None) -> str:
        """`local+tag@domain`, or the bare address with no tag and no handle tag.

        Raises ValueError on an invalid tag. Records when the test started: waits on this tag
        only see mail from then on (minus 5 s).
        """
        if tag is None:
            tag = self.tag
        if tag is not None:
            assert_tag(tag)
        email = self.email  # raises before the start time is recorded
        self._since.setdefault(tag or "", self._now_ms() - round(CLOCK_SKEW_SECONDS * 1000))
        if tag is None:
            return email
        local, _, domain = email.partition("@")
        return f"{local}+{tag}@{domain}"

    def wait_for_email(
        self,
        *,
        tag: str | None = None,
        tag_prefix: str | None = None,
        to: str | None = None,
        from_: StrOrRegex | None = None,
        subject: StrOrRegex | None = None,
        q: str | None = None,
        has_attachments: bool | None = None,
        match: Callable[[Email], bool] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        since: Since | None = None,
    ) -> Email:
        """The first email matching the filters received since the test started.

        Raises WaitTimeoutError after `timeout` seconds (default 60).
        """
        return self.wait_for_emails(
            tag=tag,
            tag_prefix=tag_prefix,
            to=to,
            from_=from_,
            subject=subject,
            q=q,
            has_attachments=has_attachments,
            match=match,
            timeout=timeout,
            since=since,
            count=1,
        )[0]

    def wait_for_emails(
        self,
        *,
        count: int = 1,
        tag: str | None = None,
        tag_prefix: str | None = None,
        to: str | None = None,
        from_: StrOrRegex | None = None,
        subject: StrOrRegex | None = None,
        q: str | None = None,
        has_attachments: bool | None = None,
        match: Callable[[Email], bool] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        since: Since | None = None,
    ) -> list[Email]:
        """`count` matching emails, oldest first. WaitTimeoutError carries the partial list."""
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_COUNT:
            raise ValueError(f"count must be 1 to {MAX_COUNT}")
        _check_duration(timeout, "timeout")
        filters = _Filters(tag, tag_prefix, to, from_, subject, q, has_attachments, match)
        query = self._query(filters)
        since_s = self._since_for(filters, query["tag"], since)
        keep = _client_filter(filters)
        deadline = self._now() + timeout

        seen: set[str] = set()
        found: list[Email] = []
        limit_reached: LimitReached | None = None
        failed: Exception | None = None
        last_chance = False
        first = True
        # When the last valid answer arrived: one from before the deadline doesn't cover it all.
        answered_at = -math.inf
        # A full page under a client-side filter: more candidates may be waiting.
        drain = False
        while True:
            remaining = deadline - self._now()
            if not first and remaining <= 0 and not drain:
                if failed is None and answered_at >= deadline:
                    break
                # Unanswered, or answered early: one immediate check, then give up.
                if last_chance:
                    break
                last_chance = True
            first = False
            drain = False
            # Every call restarts from the original since, so the server returns what we saw.
            want = len(seen) + (count - len(found))
            if want > MAX_COUNT:
                raise RuntimeError(
                    f"Over {MAX_COUNT - count} emails matched the server-side filters but not "
                    "the client-side ones (regex or match): narrow them with tag, to or a "
                    "subject string"
                )
            res = self._wait(since_s, query, count=want, deadline=deadline)
            if isinstance(res, _Failed):
                failed = res.error
                continue
            failed = None
            answered_at = res.answered_at
            before = len(seen)
            for email in res.emails:
                if email["id"] in seen:
                    continue
                seen.add(email["id"])
                if keep is None or keep(email):
                    found.append(email)
            if len(found) >= count:
                return found[:count]
            if res.status == 408:
                limit_reached = res.limit_reached or limit_reached
            # Only while pages bring new ids: a page of duplicates must not keep the loop alive.
            drain = (
                keep is not None
                and res.status == 200
                and len(res.emails) >= want
                and len(seen) > before
            )
            if not drain and len(seen) == before and (res.status == 200 or res.early):
                # Nothing new from an early answer (rows purged meanwhile, a proxy): don't spin.
                self._floor_pause(deadline)
        why = _capped(limit_reached) if limit_reached else ""
        unanswered = (
            "" if failed is None else f"; the server did not answer the last check ({failed})"
        )
        raise WaitTimeoutError(
            f"Timed out after {fmt_number(timeout)} s waiting for {count} email(s) in {self.id} "
            f"matching {_describe_filters(filters, query['tag'])}: got {len(found)}{why}"
            f"{unanswered}",
            found,
            limit_reached,
            failed,
        )

    def expect_no_email(
        self,
        *,
        tag: str | None = None,
        tag_prefix: str | None = None,
        to: str | None = None,
        from_: StrOrRegex | None = None,
        subject: StrOrRegex | None = None,
        q: str | None = None,
        has_attachments: bool | None = None,
        match: Callable[[Email], bool] | None = None,
        within: float = DEFAULT_WITHIN,
        since: Since | None = None,
    ) -> None:
        """Return when no matching email arrives (since the test started) within `within` seconds.

        Raises UnexpectedEmailError otherwise. It only passes once the server has answered for
        the whole window: if the last check before the deadline got a 429, 5xx or network error,
        that error is raised (MxfError or httpx.TransportError). On an account at its daily,
        monthly or storage cap it raises WaitTimeoutError (`limit_reached` set): mail is being
        refused, so "none arrived" proves nothing.
        """
        _check_duration(within, "within")
        filters = _Filters(tag, tag_prefix, to, from_, subject, q, has_attachments, match)
        query = self._query(filters)
        since_s = self._since_for(filters, query["tag"], since)

        def fail(emails: list[Email]) -> UnexpectedEmailError:
            subjects = ", ".join(json.dumps(e.get("subject")) for e in emails)
            return UnexpectedEmailError(
                f"Expected no email in {self.id} matching "
                f"{_describe_filters(filters, query['tag'])}, got {len(emails)}: {subjects}",
                emails,
            )

        if _client_filter(filters) is not None:
            # Regex or match filters: the server can't say "none", so look for one and invert.
            try:
                emails = self.wait_for_emails(
                    count=1,
                    tag=tag,
                    tag_prefix=tag_prefix,
                    to=to,
                    from_=from_,
                    subject=subject,
                    q=q,
                    has_attachments=has_attachments,
                    match=match,
                    timeout=within,
                    since=since_s,
                )
            except WaitTimeoutError as err:
                timed_out = err
            else:
                raise fail(emails)
            if timed_out.__cause__ is not None:
                raise timed_out.__cause__
            if timed_out.limit_reached:
                raise timed_out
            return

        # Passes only on a 200 at or after the deadline; since is fixed, so that answer covers
        # the whole window.
        deadline = self._now() + within
        failed: Exception | None = None
        last_chance = False
        first = True
        answered_at = -math.inf
        while True:
            remaining = deadline - self._now()
            if not first and remaining <= 0:
                if failed is None and answered_at >= deadline:
                    return
                if last_chance:
                    raise failed or RuntimeError(
                        f"expect_no_email: no answer from the server at the deadline for {self.id}"
                    )
                last_chance = True
            first = False
            res = self._wait(since_s, query, count=1, deadline=deadline, expect_none=True)
            if isinstance(res, _Failed):
                failed = res.error
                continue
            failed = None
            answered_at = res.answered_at
            if res.status == 409 or res.emails:
                raise fail(res.emails)
            # Mail is being refused, so "none arrived" proves nothing.
            if res.limit_reached:
                raise WaitTimeoutError(
                    f"Can't confirm no email in {self.id} matching "
                    f"{_describe_filters(filters, query['tag'])}{_capped(res.limit_reached)}",
                    [],
                    res.limit_reached,
                )
            if res.early:
                self._floor_pause(deadline)

    def purge(
        self,
        *,
        tag: str | _Default | None = _DEFAULT_TAG,
        before: Since | None = None,
    ) -> PurgeResult:
        """Delete this inbox's mail.

        By default only the handle's tag (or the whole inbox if it has none); `tag=` picks
        another tag and `tag=None` the whole inbox. `before` limits it to mail received at or
        before that time.
        """
        eff = self.tag if isinstance(tag, _Default) else tag
        res = self._http.request(
            "DELETE",
            f"/api/addresses/{quote(self.id, safe='')}/emails",
            query={
                "tag": None if eff is None else assert_tag(eff),
                "before": None if before is None else _to_time(before),
            },
        )
        result: PurgeResult = res.body
        return result

    def send_test_email(
        self,
        *,
        from_: str,
        to: str | Sequence[str] | None = None,
        cc: str | Sequence[str] | None = None,
        subject: str | None = None,
        text: str | None = None,
        html: str | None = None,
        tag: str | None = None,
    ) -> IngestResult:
        """Send a message through HTTP ingest (no SMTP needed), into the same pipeline as MX mail.

        `to` defaults to the inbox address; the message is delivered as `inbox+tag@...` with
        `tag` (default: the handle's tag).
        """
        fields: dict[str, Any] = {
            "from": from_,
            "to": _addresses(to),
            "cc": _addresses(cc),
            "subject": subject,
            "text": text,
            "html": html,
        }
        res = self._http.request(
            "POST",
            f"/api/addresses/{quote(self.id, safe='')}/messages",
            query={"tag": self._tag_option(tag)},
            body={k: v for k, v in fields.items() if v is not None},
        )
        result: IngestResult = res.body
        return result

    def ingest(self, raw: str | bytes, *, tag: str | None = None) -> IngestResult:
        """Ingest a raw RFC 822 message."""
        res = self._http.request(
            "POST",
            f"/api/addresses/{quote(self.id, safe='')}/messages",
            query={"tag": self._tag_option(tag)},
            body=raw,
            content_type="message/rfc822",
        )
        result: IngestResult = res.body
        return result

    def delete(self) -> None:
        """Delete the inbox and its mail (needs an admin key)."""
        self._http.request("DELETE", f"/api/addresses/{quote(self.id, safe='')}")

    def _tag_option(self, tag: str | None) -> str | None:
        eff = tag if tag is not None else self.tag
        return None if eff is None else assert_tag(eff)

    def _query(self, f: _Filters) -> dict[str, str | None]:
        """Server-side query parameters; validates tags as the server does."""
        to_tag = tag_of_address(f.to) if f.to else None
        if to_tag is not None:
            assert_tag(to_tag, "tag in to")
        if f.tag is not None:
            tag: str | None = assert_tag(f.tag)
        else:
            tag = None if (f.to or f.tag_prefix) else self.tag
        return {
            "address_id": self.id,
            "tag": tag,
            "tag_prefix": None if f.tag_prefix is None else assert_tag(f.tag_prefix, "tag_prefix"),
            "to": f.to,
            "from": f.from_ if isinstance(f.from_, str) else None,
            "subject": f.subject if isinstance(f.subject, str) else None,
            "q": f.q,
            "has_attachments": None
            if f.has_attachments is None
            else ("true" if f.has_attachments else "false"),
        }

    def _since_for(self, f: _Filters, tag: str | None, explicit: Since | None) -> str:
        if explicit is not None:
            return _to_time(explicit)
        key = tag
        if key is None and f.to:
            key = tag_of_address(f.to)
        return _iso(self._since.get(key or "", self._created))

    def _floor_pause(self, deadline: float) -> None:
        """Between checks the server answered early: never spin, never sleep past the deadline."""
        left = deadline - self._now()
        if left > 0:
            self._sleep(min(NO_PROGRESS_PAUSE, left))

    def _wait(
        self,
        since: str,
        query: dict[str, str | None],
        *,
        count: int,
        deadline: float,
        expect_none: bool = False,
    ) -> _Reply | _Failed:
        """One server wait. A 429, transient or malformed answer comes back as `_Failed`."""
        started = self._now()
        wait = min(MAX_SERVER_WAIT_SECONDS, max(0.0, deadline - started))
        failure: Exception
        try:
            res = self._http.request(
                "GET",
                "/api/emails/wait",
                query={
                    **query,
                    "since": since,
                    "count": None if expect_none else count,
                    "expect": "none" if expect_none else None,
                    "timeout": round(wait * 1000) / 1000,
                },
                # The server answers 408 only to a plain wait, and 409 only to expect=none.
                accept=(200, 409) if expect_none else (200, 408),
                exact=True,
                timeout=wait + REQUEST_GRACE_SECONDS,
            )
        except MxfError as err:
            if err.status == 429:
                pause = _retry_after(err)
            elif err.status in TRANSIENT:
                pause = TRANSIENT_PAUSE
            else:
                raise
            failure = err
        except (httpx.UnsupportedProtocol, httpx.LocalProtocolError):
            raise  # a configuration error, not a network one
        except httpx.TransportError as err:
            pause = TRANSIENT_PAUSE
            failure = err
        else:
            emails = _emails(res.body)
            if emails is not None:
                limit = res.body.get("limit_reached")
                answered = self._now()
                return _Reply(
                    res.status,
                    emails,
                    limit if isinstance(limit, str) and limit else None,
                    answered - started < wait - min(EARLY_SLACK, wait / 10),
                    answered,
                )
            pause = TRANSIENT_PAUSE
            failure = MxfError(
                f"GET /api/emails/wait -> {res.status}: malformed response",
                status=res.status,
                body=res.body,
            )
        left = deadline - self._now()
        if left > 0:
            self._sleep(min(pause, left))
        return _Failed(failure)


def _addresses(value: str | Sequence[str] | None) -> str | list[str] | None:
    return list(value) if value is not None and not isinstance(value, str) else value


def _emails(body: Any) -> list[Email] | None:
    """The `emails` list of a wait answer, or None when it is not a list of objects with ids."""
    emails = body.get("emails") if isinstance(body, dict) else None
    if not isinstance(emails, list):
        return None
    if not all(isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"] for e in emails):
        return None
    return emails
