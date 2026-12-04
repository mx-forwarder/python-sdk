from __future__ import annotations

import re
import secrets
import string
import time
from typing import Any

# The server's tag rule. Use fullmatch(): `$` also matches before a trailing newline.
TAG_PATTERN = re.compile(r"^[a-z0-9._-]{1,64}$")

_ALPHABET = string.digits + string.ascii_lowercase


def is_valid_tag(tag: Any) -> bool:
    return isinstance(tag, str) and TAG_PATTERN.fullmatch(tag) is not None


def assert_tag(tag: Any, what: str = "tag") -> str:
    """Return `tag`, or raise ValueError (never cleaned up: the server rejects bad tags too)."""
    if not isinstance(tag, str) or TAG_PATTERN.fullmatch(tag) is None:
        raise ValueError(f"Invalid {what} {tag!r}: 1-64 characters of a-z, 0-9, '.', '_' and '-'")
    return tag


def _base36(n: int) -> str:
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = _ALPHABET[r] + out
    return out or "0"


def unique_tag(prefix: str = "t") -> str:
    """A fresh valid tag, e.g. `signup-lq2x9k8z-4f7a1c`. The prefix is lowercased and cleaned."""
    rand = "".join(secrets.choice(_ALPHABET) for _ in range(6))
    suffix = f"{_base36(int(time.time() * 1000))}-{rand}"
    clean = re.sub(r"[^a-z0-9._-]+", "-", prefix.lower()).strip("-")[: 64 - len(suffix) - 1]
    return f"{clean}-{suffix}" if clean else suffix


def tag_of_address(address: str) -> str | None:
    """The tag of `local+tag@domain`, or None."""
    at = address.rfind("@")
    local = address if at == -1 else address[:at]
    plus = local.find("+")
    return None if plus == -1 else local[plus + 1 :].lower()
