# mx-forwarder

Email testing for end-to-end tests, on [MX Forwarder](https://mx-forwarder.com) test inboxes. Trigger a flow that sends email, wait for it, read the OTP code or magic link, or assert that nothing was sent. Also verifies MX Forwarder webhook signatures.

- Sync client on `httpx`, the only runtime dependency. Fully typed (`py.typed`).
- Python 3.10+.
- Full guide: https://mx-forwarder.com/docs/testing

```sh
pip install mx-forwarder
```

**Times are in seconds** (`timeout`, `within`, numeric `since` and `before`), not milliseconds.

## Quick start

Create an API key in Dashboard > API keys (a `member` key can create inboxes, wait, ingest and purge) and set `MXF_API_KEY`.

```python
import os
import re

from mx_forwarder import create_client, get_code, unique_tag

mxf = create_client()  # reads MXF_API_KEY
inbox = mxf.get_inbox(os.environ["MXF_INBOX_ID"])  # or: mxf.create_inbox(label="signup e2e")

to = inbox.address(unique_tag("signup"))  # qa-7f3k2+signup-...@mx-inbox.dev; the test starts now
sign_up(to)  # your app sends the email
email = inbox.wait_for_email(to=to, subject=re.compile("verify", re.I), timeout=60)
code = get_code(email)  # "482913"
```

With pytest and Playwright for Python (`pytest-playwright`):

```python
import os
import re
from collections.abc import Iterator

import pytest
from playwright.sync_api import Page, expect

from mx_forwarder import Inbox, create_client, get_code, unique_tag


@pytest.fixture(scope="session")
def inbox() -> Iterator[Inbox]:
    with create_client() as mxf:  # closes the HTTP client after the session
        yield mxf.get_inbox(os.environ["MXF_INBOX_ID"])


def test_signup(page: Page, inbox: Inbox) -> None:
    to = inbox.address(unique_tag("signup"))
    page.goto("https://app.example.com/signup")
    page.get_by_label("Email").fill(to)
    page.get_by_role("button", name="Sign up").click()

    email = inbox.wait_for_email(to=to, subject=re.compile("verify", re.I), timeout=60)
    page.get_by_label("Code").fill(get_code(email))
    page.get_by_role("button", name="Confirm").click()
    expect(page.get_by_text("Welcome")).to_be_visible()
```

Call `inbox.address(...)` before the app sends the mail: that is when the test starts (see [Since](#since-and-clock-skew)).

## Tags

`inbox+tag@mx-inbox.dev` is delivered to `inbox` with tag `tag`. Tags are free and unlimited, so give each test (or each parallel CI run) its own tag instead of its own inbox. A tag is 1-64 characters of `a-z 0-9 . _ -`. The SDK raises `ValueError` on anything else, as the server rejects it: a tag is never "cleaned up", so two test ids can't collide. `unique_tag(prefix)` makes a valid, unique one.

```python
from mx_forwarder import TAG_PATTERN, assert_tag, is_valid_tag, tag_of_address

is_valid_tag("ci.run_42")  # True
assert_tag("Signup")  # ValueError
tag_of_address("qa-7f3k2+signup-1@mx-inbox.dev")  # "signup-1"
TAG_PATTERN.fullmatch("signup-1")  # use fullmatch(): `$` also matches before a trailing newline
```

### Simulate a bounce

Mail to `inbox+reject@mx-inbox.dev`, or a tag starting with `reject-` (e.g. `inbox.address(unique_tag("reject"))`), is refused at SMTP with a permanent error, like a hard bounce. Nothing is stored or counted. Over HTTP ingest the same tag raises `MxfError` with status 422 and code `simulated_rejection`. A forwarding address never simulates it, and an unknown inbox answers as usual.

## API

### `create_client(api_key=None, *, base_url=None, http_client=None, transport=None)`

`MxForwarder(...)` takes the same arguments. See [Configuration](#configuration).

- `mxf.create_inbox(label=, tag=, webhook_url=)`: creates a test inbox. `tag` becomes the handle's default tag. The returned handle has `inbox.webhook_secret` (the API returns it on every create, once), so store it (see [Verifying webhooks](#verifying-webhooks)). It is `None` on handles from `get_inbox` and `inbox`.
- `mxf.get_inbox(id, tag=)`: loads an existing test inbox.
- `mxf.inbox(id, email=, tag=)`: a handle without a request. `address()` needs `email`.
- `mxf.close()`, or `with create_client() as mxf:`: closes the HTTP client (unless you passed your own).

### Inbox

- `inbox.address(tag=None)`: `local+tag@domain`. It records when the test started (see [Since](#since-and-clock-skew)).
- `inbox.wait_for_email(**filters, timeout=60, since=None)`: the first matching email. Raises `WaitTimeoutError` on timeout.
- `inbox.wait_for_emails(**filters, count=1, timeout=60, since=None)`: `count` emails (1 to 100), oldest first.
- `inbox.expect_no_email(**filters, within=5, since=None)`: returns if nothing matching arrives within `within` seconds. Otherwise it raises `UnexpectedEmailError`. It only passes once the server has answered for the whole window: if the last check before the deadline got a 429, 5xx or network error, it raises that error. On an account at its daily, monthly or storage cap it raises `WaitTimeoutError` (`limit_reached` set): mail is being refused, so "none arrived" proves nothing.
- `inbox.send_test_email(from_=, subject=, text=, html=, to=, cc=, tag=)`: HTTP ingest. The email goes through the same pipeline as MX mail.
- `inbox.ingest(raw, tag=)`: HTTP ingest of a raw RFC 822 message (`str` or `bytes`).
- `inbox.purge(tag=, before=)`: deletes the handle's tag (or `tag`; `tag=None` for the whole inbox). `before` is a `datetime` (naive = local time) or epoch seconds.
- `inbox.delete()`: deletes the inbox (admin key).

Filters (keyword arguments, all combine):

| Filter | Matches |
|---|---|
| `tag`, `tag_prefix` | the tag. The default is the handle's tag. |
| `to` | the envelope recipient or any To/Cc address, case-insensitive |
| `from_` | `str`: the exact From or envelope sender. Compiled regex: searched in From. |
| `subject` | `str`: "subject contains". Compiled regex: searched in the subject. |
| `q` | full-text search |
| `has_attachments` | `bool` |
| `match` | `Callable[[Email], bool]` |

Strings filter on the server. Regexes and `match` are checked in the SDK, which skips non-matching emails and keeps waiting.

```python
inbox.wait_for_email(subject="Verify your email", timeout=30)
inbox.wait_for_emails(tag="run-1", count=2)
inbox.wait_for_email(match=lambda e: len(e["codes"]) > 0)
inbox.expect_no_email(tag="reset-1", within=10)  # no password-reset mail was sent
inbox.send_test_email(from_="app@acme.example", subject="Your code", text="Code: 482913")
inbox.purge(tag=None)  # the whole inbox
```

### Emails

Emails are the API's JSON objects as plain dicts (`Email`, a `TypedDict`): `email["subject"]`, `email["text_body"]`, `email["received_at"]`. A dict keeps fields the API adds later, which a fixed class would drop; read them with `email.get("new_field")`.

### Helpers

- `get_code(email, pattern=None)`: the best extracted OTP code. With `pattern` (a regex string or compiled), it takes the first extracted code matching it, else searches the subject and text with it (group 1 if it has one). Raises `LookupError` when there is none.
- `get_link(email, match=None, *, kind=, url=, url_pattern=, text=, text_pattern=, action=)`: the first action link (verify, magic link, reset, invite). A string `match` is "URL contains", a compiled regex is searched in the URL. Keywords combine: `url` (string = contains), `url_pattern` (regex), `text` (string = contains, case-insensitive), `text_pattern` (regex), `kind`, `action`. `match` may also be a dict of these. Raises `LookupError` when nothing matches.
- `email["codes"]`, `email["links"]`: everything extracted.

```python
get_code(email, pattern=r"code: ([A-Z0-9-]+)")
get_link(email)  # first action link
get_link(email, "/reset")  # URL contains
get_link(email, kind="magic_link")
get_link(email, text="confirm", action=True)
```

## How waiting works

Each server wait lasts at most 25 s. `wait_for_email` repeats them until its own timeout. Every call starts again from the original `since`, and emails already seen are skipped by id, so nothing between two calls is lost. A `408` from the server (its wait timed out) is not an error: the SDK just continues. When the account hit its daily, monthly or storage cap, the timeout error says so (`err.limit_reached`), so refused mail isn't read as "no email". A `429` (too many concurrent waits) is retried after `Retry-After` (5 s if absent), and a 500/502/503/504, a malformed answer or a network error after 1 s (never past the deadline). When the server answers early with nothing new, the SDK pauses 250 ms before the next check. With a regex or `match` filter it keeps checking until it has seen every email in the window. When the deadline passes on such a failure, the SDK checks once more; if that fails too, the timeout error carries it as `err.__cause__`.

Waits block the thread. If you use pytest-timeout or similar, set its limit above your `timeout`.

## Since and clock skew

A wait only sees mail received after `since`. By default, `since` is the first time `inbox.address(tag)` was called for that tag on this handle, or when the handle was made. Pass `since=` (a `datetime`, epoch seconds, an ISO string or a `next` cursor) to override it. A naive `datetime` is read as local time (as `datetime.astimezone()` does); pass an aware one to be exact. The SDK subtracts 5 s from your clock, because the server compares `since` with its own receive time. The overlap is harmless: emails are deduplicated by id, and a unique tag per test keeps older mail out.

## Verifying webhooks

`verify_webhook(body, headers, secret, *, tolerance_seconds=300, now=None)` checks the `X-MailForwarder-Signature-V2` header of a delivery. Pass the **raw request body** as `bytes`: parsed and re-serialised JSON no longer matches. `headers` is any mapping, looked up case-insensitively (a dict, or Flask, Django and Starlette headers). It returns `False` for a bad signature, a missing or empty delivery id, timestamp or signature header, an empty secret, or a timestamp more than 300 s from now (compared at full clock precision). `tolerance_seconds` must be finite and >= 0, else `ValueError`; a `body` that is not `bytes`, `bytearray` or `memoryview` raises `TypeError`. The secret is `inbox.webhook_secret` from `create_inbox()`, or the one the dashboard shows. During a secret rotation the header holds two signatures and either one passes.

Flask:

```python
import os

from flask import Flask, abort, request

from mx_forwarder import verify_webhook

app = Flask(__name__)


@app.post("/webhooks/mx-forwarder")
def webhook() -> tuple[str, int]:
    if not verify_webhook(request.get_data(), request.headers, os.environ["WEBHOOK_SECRET"]):
        abort(401)
    event = request.get_json()
    print(event["id"])
    return "", 204
```

FastAPI:

```python
import os

from fastapi import FastAPI, HTTPException, Request

from mx_forwarder import verify_webhook

app = FastAPI()


@app.post("/webhooks/mx-forwarder", status_code=204)
async def webhook(request: Request) -> None:
    body = await request.body()
    if not verify_webhook(body, request.headers, os.environ["WEBHOOK_SECRET"]):
        raise HTTPException(status_code=401)
```

## Errors

| Error | When |
|---|---|
| `MxfError` | A non-success API response. `status`, `code` (the API's, e.g. `too_many_waits`, `storage_full`), `body`, `retry_after` (seconds). |
| `WaitTimeoutError` | A wait ran out of time. `received` (matches so far), `limit_reached` (`"daily"`, `"monthly"`, `"storage"` or `None`). |
| `UnexpectedEmailError` | `expect_no_email` saw a matching email. `emails`. |
| `ValueError` | An invalid tag, inbox id, `count`, `timeout`, `within` or `base_url`; a missing or malformed API key; an inbox used without its address; a response that is not an address (wrong base URL). |
| `LookupError` | `get_code` or `get_link` found nothing. |

```python
from mx_forwarder import MxfError, WaitTimeoutError

try:
    email = inbox.wait_for_email(timeout=20)
except WaitTimeoutError as err:
    print(err.received, err.limit_reached)
except MxfError as err:
    print(err.status, err.code)
```

## Configuration

| Argument | Default |
|---|---|
| `api_key` | `MXF_API_KEY` |
| `base_url` | `MXF_BASE_URL`, else `https://mx-forwarder.com` |
| `http_client` | a new `httpx.Client`. The SDK never closes yours. |
| `transport` | an `httpx` transport for the default client, e.g. `httpx.MockTransport` |
| `now`, `sleep` | `time.time`, `time.sleep`. For tests of code built on the SDK. |

```python
import httpx

from mx_forwarder import create_client

client = httpx.Client(proxy="http://proxy.example:3128")
mxf = create_client("mf_live_...", base_url="https://staging.example.com", http_client=client)
```

The key must be visible ASCII (no spaces or line breaks) and is redacted as `[redacted]` from error messages and bodies. API requests never follow redirects, even with your own `http_client`: a 3xx raises `MxfError`. `base_url` may carry a path prefix (`https://gw.example/mxf`) but no query or fragment.

## License

MIT. Docs: https://mx-forwarder.com/docs
