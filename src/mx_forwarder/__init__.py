"""MX Forwarder: email testing for end-to-end tests, and webhook verification."""

from ._client import DEFAULT_BASE_URL, MxForwarder, create_client
from ._errors import MxfError, UnexpectedEmailError, WaitTimeoutError
from ._helpers import get_code, get_link
from ._inbox import CLOCK_SKEW_SECONDS, MAX_SERVER_WAIT_SECONDS, Inbox
from ._tags import TAG_PATTERN, assert_tag, is_valid_tag, tag_of_address, unique_tag
from ._types import (
    Email,
    ExtractedLink,
    IngestResult,
    LimitReached,
    LinkKind,
    PurgeResult,
    Since,
)
from ._version import __version__
from ._webhook import verify_webhook

__all__ = [
    "CLOCK_SKEW_SECONDS",
    "DEFAULT_BASE_URL",
    "MAX_SERVER_WAIT_SECONDS",
    "TAG_PATTERN",
    "Email",
    "ExtractedLink",
    "Inbox",
    "IngestResult",
    "LimitReached",
    "LinkKind",
    "MxForwarder",
    "MxfError",
    "PurgeResult",
    "Since",
    "UnexpectedEmailError",
    "WaitTimeoutError",
    "__version__",
    "assert_tag",
    "create_client",
    "get_code",
    "get_link",
    "is_valid_tag",
    "tag_of_address",
    "unique_tag",
    "verify_webhook",
]
