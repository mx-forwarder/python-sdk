from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Union
from urllib.parse import urlsplit

from ._types import Email, ExtractedLink, LinkKind

Pattern = Union[str, "re.Pattern[str]"]


def _compile(p: Pattern) -> re.Pattern[str]:
    return re.compile(p) if isinstance(p, str) else p


def _describe(email: Email) -> str:
    return f"subject {email.get('subject')!r}"


def get_code(email: Email, pattern: Pattern | None = None) -> str:
    """The best OTP-like code of an email. Raises LookupError when there is none.

    With `pattern` (a regex string or compiled), takes the first extracted code it matches
    (`search`); if none does, searches the subject and text body with it and returns group 1
    if the pattern has one, else the whole match. For formats the extractor misses.
    """
    codes = email.get("codes") or []
    if pattern is None:
        if codes:
            return codes[0]
        raise LookupError(f"No code found in email {email.get('id')} ({_describe(email)})")
    rx = _compile(pattern)
    for code in codes:
        if rx.search(code):
            return code
    for text in (email.get("subject"), email.get("text_body")):
        m = rx.search(text) if text else None
        if m:
            return m.group(1) if rx.groups >= 1 and m.group(1) is not None else m.group(0)
    raise LookupError(
        f"No code matching {rx.pattern!r} in email {email.get('id')} ({_describe(email)})"
    )


_LINK_KEYS = ("kind", "url", "url_pattern", "text", "text_pattern", "action")


def get_link(
    email: Email,
    match: Pattern | Mapping[str, Any] | None = None,
    *,
    kind: LinkKind | None = None,
    url: Pattern | None = None,
    url_pattern: Pattern | None = None,
    text: Pattern | None = None,
    text_pattern: Pattern | None = None,
    action: bool | None = None,
) -> str:
    """A link of an email: by default the first action link (verify, magic link, reset, invite).

    `match` as a string is "URL contains", as a regex it is searched in the URL; a mapping holds
    the keyword criteria below. All given criteria must hold. Raises LookupError when nothing
    matches.

    - `kind`: exact link kind.
    - `url`: string = URL contains; compiled regex = searched in the URL.
    - `url_pattern`, `text_pattern`: regex searched in the URL / anchor text.
    - `text`: string = anchor text contains, case-insensitive; compiled regex = searched.
    - `action`: True or False.
    """
    want: dict[str, Any] = {}
    positional_url = isinstance(match, (str, re.Pattern))
    if isinstance(match, (str, re.Pattern)):
        want["url"] = match
    elif match is not None:
        unknown = set(match) - set(_LINK_KEYS)
        if unknown:
            raise TypeError(f"Unknown link criteria: {', '.join(sorted(unknown))}")
        want.update(match)
    given = {
        "kind": kind,
        "url": url,
        "url_pattern": url_pattern,
        "text": text,
        "text_pattern": text_pattern,
        "action": action,
    }
    want.update({k: v for k, v in given.items() if v is not None})
    if match is None and not want:
        want = {"action": True}
    links = email.get("links") or []
    for link in links:
        if _link_matches(link, want):
            return link["url"]
    shown = [f"{link['kind']} {_origin_path(link['url'])}" for link in links][:10]
    raise LookupError(
        f"No link matching {_label(want, positional_url)} in email {email.get('id')} "
        f"({_describe(email)}); "
        f"links: {', '.join(shown) if shown else 'none'}"
    )


def _link_matches(link: ExtractedLink, want: Mapping[str, Any]) -> bool:
    if want.get("kind") is not None and link["kind"] != want["kind"]:
        return False
    if want.get("action") is not None and link["action"] != want["action"]:
        return False
    u = want.get("url")
    if u is not None and not (u in link["url"] if isinstance(u, str) else u.search(link["url"])):
        return False
    up = want.get("url_pattern")
    if up is not None and not _compile(up).search(link["url"]):
        return False
    t = want.get("text")
    if t is not None:
        ok = t.lower() in link["text"].lower() if isinstance(t, str) else t.search(link["text"])
        if not ok:
            return False
    tp = want.get("text_pattern")
    return not (tp is not None and not _compile(tp).search(link["text"]))


def _origin_path(url: str) -> str:
    """Scheme, host and path only: query and fragment often carry one-shot tokens."""
    try:
        u = urlsplit(url)
        host = u.hostname or ""
        port = f":{u.port}" if u.port else ""
    except ValueError:
        return "<unparsable url>"
    return f"{u.scheme}://{host}{port}{u.path}" if u.scheme else u.path


def _label(want: Mapping[str, Any], positional_url: bool) -> str:
    """URL matchers are not printed: a full reset URL carries its token."""
    shown = {
        k: (v.pattern if isinstance(v, re.Pattern) else v)
        for k, v in want.items()
        if k not in ("url", "url_pattern")
    }
    if positional_url:
        return "the given URL" + (f" and {shown!r}" if shown else "")
    if "url" in want or "url_pattern" in want:
        shown["url"] = "<given>"
    return repr(shown)
