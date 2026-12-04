from __future__ import annotations

from typing import Any

from ._types import Email, LimitReached


class MxfError(Exception):
    """A non-success API response."""

    def __init__(
        self,
        message: str,
        *,
        status: int,
        code: str | None = None,
        body: Any = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        # The API's `code` when it sent one (e.g. "too_many_waits", "storage_full").
        self.code = code
        self.body = body
        # Seconds, from the Retry-After header.
        self.retry_after = retry_after


class WaitTimeoutError(Exception):
    """A wait ran out of time.

    `received` holds the matches seen so far (fewer than asked for). `__cause__` is set when the
    last check got no answer (429, 5xx, network), so the window was not fully seen.
    """

    def __init__(
        self,
        message: str,
        received: list[Email],
        limit_reached: LimitReached | None = None,
        cause: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.received = received
        self.limit_reached = limit_reached
        if cause is not None:
            self.__cause__ = cause


class UnexpectedEmailError(Exception):
    """`expect_no_email` saw a matching email."""

    def __init__(self, message: str, emails: list[Email]) -> None:
        super().__init__(message)
        self.emails = emails
