"""Each spelling of a private value the matcher recognises, in a response's URL, a header and the
body; text is told from binary by its bytes, whatever the content type says.

The list is the one in `kittum.core.private`; these tests take it one spelling at a time. The text
spellings match in any letter case, as servers echo hex tokens and mail addresses in upper or lower
case; the base64 forms match exactly, and for the value in lower and in upper case too.
"""

import base64
import json
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import quote

import httpx2
import pytest

from kittum.core import FixedClock, PrivateValues, sha256_hex
from kittum.gateway import (
    CONTACT_PLACEHOLDER,
    REDACTED,
    Credentials,
    HttpRequest,
    HttpResponse,
    PrivateValueInResponse,
    SourceGateway,
    default_policies,
)
from kittum.storage import MemoryStore
from tests.gateway.test_redirects import Server

if TYPE_CHECKING:
    from kittum.db import Database

SECRET = 'pass word"/@x-1234'
ADDRESS = "librarian@example.org"
CREDENTIALS = Credentials.of((SECRET,), contact_email=ADDRESS)


def _percent(value: str, upper: bool) -> str:
    return "".join(f"%{b:02X}" if upper else f"%{b:02x}" for b in value.encode())


def _spellings(value: str) -> dict[str, str]:
    data = value.encode()
    found = {
        "literal": value,
        "percent on every byte, lower case": _percent(value, upper=False),
        "percent on every byte, upper case": _percent(value, upper=True),
        "percent on one character only": value.replace("@", "%40", 1),
        "json unicode escape": json.dumps(value, ensure_ascii=False)[1:-1].replace("@", "\\u0040"),
        "json unicode escape, upper case": "".join(f"\\u{ord(c):04X}" for c in value),
        "json backslash escape": json.dumps(value)[1:-1].replace("/", "\\/"),
        "plus for a space": value.replace(" ", "+"),
        "upper case": value.upper(),
        "mixed case": "".join(c.upper() if i % 2 else c for i, c in enumerate(value)),
        "upper case, percent on every byte": _percent(value.upper(), upper=False),
        "upper case, json unicode escape": "".join(f"\\u{ord(c):04x}" for c in value.upper()),
        "upper case, plus for a space": value.upper().replace(" ", "+"),
    }
    for case, data in (
        ("", value),
        ("lower case, ", value.lower()),
        ("upper case, ", value.upper()),
    ):
        for offset in range(3):
            encoded = base64.b64encode(b"\x00" * offset + data.encode() + b"\x00").decode()
            found[f"{case}base64 at alignment {offset}"] = encoded
            url = encoded.replace("+", "-").replace("/", "_")
            found[f"{case}base64url at alignment {offset}"] = url
    return found


SPELLINGS = [
    pytest.param(value, spelled, id=f"{name}: {how}")
    for name, value in (("secret", SECRET), ("address", ADDRESS))
    for how, spelled in _spellings(value).items()
]


def _response(url: str, headers: tuple[tuple[str, str], ...], body: bytes) -> HttpResponse:
    return HttpResponse(status=200, url=url, headers=headers, body=body, body_hash=sha256_hex(body))


@pytest.mark.parametrize(("value", "spelled"), SPELLINGS)
def test_each_spelling_is_found(value: str, spelled: str) -> None:
    matcher = PrivateValues([SECRET, ADDRESS])
    assert matcher.find(f"seen: {spelled}.") == value
    assert matcher.find(f"seen: {spelled}.".encode()) == value


@pytest.mark.parametrize(("value", "spelled"), SPELLINGS)
def test_each_spelling_is_scrubbed_from_the_url_a_header_and_the_body(
    value: str, spelled: str
) -> None:
    stand_in = CONTACT_PLACEHOLDER if value == ADDRESS else REDACTED
    got = CREDENTIALS.scrub(
        _response(
            f"https://api.example.org/v1?echo={spelled}",
            (("Content-Type", "application/json"), ("X-Echo", f"a {spelled} b")),
            f'{{"echo": "{spelled}"}}'.encode(),
        )
    )
    for part in (got.url or "", dict(got.headers)["X-Echo"], got.body.decode()):
        assert not CREDENTIALS.holds(part), part
        assert stand_in in part or quote(stand_in, safe="") in part, part
    assert got.body_hash == sha256_hex(got.body)


def test_what_is_not_on_the_list_is_not_recognised() -> None:
    matcher = PrivateValues([ADDRESS])
    assert not matcher.holds(ADDRESS[:10] + "\n" + ADDRESS[10:])
    assert not matcher.holds(base64.b32encode(ADDRESS.encode()).decode())
    # The case of a base64 character carries data: base64 of the value in mixed case, or base64
    # with its own case changed, is another text.
    mixed = "".join(c.upper() if i % 2 else c for i, c in enumerate(ADDRESS))
    assert not matcher.holds(base64.b64encode(mixed.encode()).decode())
    assert not matcher.holds(base64.b64encode(ADDRESS.encode()).decode().swapcase())


def test_a_value_in_another_case_is_scrubbed_over_its_whole_span() -> None:
    token = "9f8e7d6c5b4a3f2e1d0c"
    hexed = Credentials.of((token,), contact_email=ADDRESS)
    body = json.dumps(
        {"token": token.upper(), "mail": "Librarian@Example.ORG", "q": quote(ADDRESS.upper())}
    )
    got = hexed.scrub(_response("", (("Content-Type", "application/json"),), body.encode()))
    assert json.loads(got.body) == {
        "token": REDACTED,
        "mail": CONTACT_PLACEHOLDER,
        "q": quote(CONTACT_PLACEHOLDER, safe=""),
    }


def _steps(matcher: PrivateValues, body: str) -> float:
    """The least CPU time of a few searches of `body`, as a count of the matcher's work."""
    best = float("inf")
    for _ in range(5):
        start = time.process_time()
        assert not matcher.holds(body)
        best = min(best, time.process_time() - start)
    return best


def test_the_matchers_work_grows_linearly_with_the_body() -> None:
    # Near misses in every spelling and case: each start position matches far, then fails.
    matcher = PrivateValues([SECRET, ADDRESS])
    near = "".join(
        f"{s[:-1]}~"
        for v in (SECRET, ADDRESS)
        for s in (v, v.upper(), _percent(v, upper=True), json.dumps(v)[1:-1])
    )
    small = _steps(matcher, near * 400)
    large = _steps(matcher, near * 6400)
    # Sixteen times the body: linear work takes about 16 times as long, quadratic 256 times.
    assert large < small * 64, (small, large)


def test_backslash_near_misses_stay_fast_and_mixed_escapes_match() -> None:
    for size in (64, 256, 1024):
        matcher = PrivateValues(["\\" * size + "X"])
        start = time.perf_counter()
        assert not matcher.holds("\\" * (size * 2) + "Y")
        assert time.perf_counter() - start < 1.0
        assert PrivateValues(["\\" * size]).holds("\\" * (size * 2 - 1))

    # Ambiguous backslash-quote pairs also stay linear on near misses.
    pair_matcher = PrivateValues(['\\"' * 64 + "X"])
    start = time.perf_counter()
    assert not pair_matcher.holds('\\\\"' * 64 + "Y")
    assert time.perf_counter() - start < 1.0

    # Mixed literal/JSON/percent spellings with backslashes replace the exact span.
    mixed = PrivateValues(['a\\b"c\\d"e1234'])
    payload = 'BEFORE[A\\\\b\\"C%5cD\\"e1234]AFTER'
    assert mixed.replace(payload, lambda *_: REDACTED) == f"BEFORE[{REDACTED}]AFTER"


def test_multi_character_case_expansions_are_recognised() -> None:
    matcher = PrivateValues(["Straße-key123"])
    assert matcher.holds("STRASSE-KEY123")
    assert matcher.holds("Strasse-key123")
    assert matcher.holds("Stra%53%53e-key123")
    assert matcher.holds(b"STRASSE-KEY123")
    assert matcher.replace("x STRASSE-KEY123 y", lambda _, plain: f"plain={plain}") == (
        "x plain=True y"
    )
    assert matcher.replace("x Stra%53%53e-key123 y", lambda _, plain: f"plain={plain}") == (
        "x plain=False y"
    )


def test_text_labelled_as_binary_is_scrubbed() -> None:
    body = f"plain text: {SECRET} and {ADDRESS}".encode()
    got = CREDENTIALS.scrub(_response("", (("Content-Type", "application/octet-stream"),), body))
    assert got.body == f"plain text: {REDACTED} and {CONTACT_PLACEHOLDER}".encode()


def test_text_is_scrubbed_in_its_declared_charset() -> None:
    body = f"café {SECRET}".encode("latin-1")
    got = CREDENTIALS.scrub(_response("", (("Content-Type", "text/plain; charset=latin-1"),), body))
    assert got.body == f"café {REDACTED}".encode("latin-1")


def test_a_binary_body_is_kept_as_it_came_unless_it_holds_a_value() -> None:
    binary = b"\x89PNG\r\n\x1a\n\xff\xfe\x00\x01"
    kept = _response("", (("Content-Type", "text/plain"),), binary)
    assert CREDENTIALS.scrub(kept).body == binary
    with pytest.raises(PrivateValueInResponse):
        CREDENTIALS.scrub(_response("", (), binary + ADDRESS.encode()))
    with pytest.raises(PrivateValueInResponse):
        CREDENTIALS.scrub(_response("", (), binary + base64.b64encode(SECRET.encode())))


@pytest.mark.postgres
def test_a_binary_response_that_holds_a_value_is_an_error_and_nothing_is_kept(
    database: Database,
) -> None:
    def answer(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"\xff\xd8\xff\xe0" + ADDRESS.encode() + b"\xff")

    clock = FixedClock(datetime(2026, 11, 18, 9, 0, tzinfo=UTC))
    store = MemoryStore()
    gateway = SourceGateway(
        database=database,
        transport=Server(answer).transport,
        artifacts=store,
        policies=default_policies(CREDENTIALS),
        credentials=CREDENTIALS,
        clock=clock,
        buckets="memory",
        max_attempts=1,
        sleep=lambda seconds: clock.advance(timedelta(seconds=seconds)),
    )
    request = HttpRequest(url="https://files.example.org/figure.jpg")
    for _ in range(2):  # and not served from a cache the second time
        with pytest.raises(PrivateValueInResponse):
            gateway.fetch("openalex", request)
    with database.transaction() as tx:
        assert tx.execute("select count(*) as n from gateway_cache").fetchone()["n"] == 0
        errors = [r["error"] for r in tx.execute("select error from gateway_attempt")]
    assert len(errors) == 2 and all("PrivateValueInResponse" in e for e in errors)
    assert not store.exists(sha256_hex(b"\xff\xd8\xff\xe0" + ADDRESS.encode() + b"\xff"))


def test_multibyte_case_expansions_match_bytes_and_report_plain() -> None:
    """Multi-byte UTF-8 case expansions (U+0130 -> i+U+0307 and U+0390 -> U+0399+marks) match in
    both str and bytes (including the backslash NFA path), and literal case variants like
    U+0131 -> I report plain=True."""
    for value, variant in [
        ("\\\u0130-private-key123", "\\\u0130-private-key123".lower()),
        ("\\\u0390-private-key123", "\\\u0390-private-key123".upper()),
        ("\u0130-private-key123", "\u0130-private-key123".lower()),
    ]:
        matcher = PrivateValues([value])
        assert matcher.holds(variant)
        assert matcher.holds(variant.encode())
        assert matcher.replace(f"<{variant}>", lambda _, plain: f"P:{plain}") == "<P:True>"

    for value, variant in [("\u0131-key123", "I-key123"), ("\\\u0131-key123", "\\I-key123")]:
        matcher = PrivateValues([value])
        assert matcher.holds(variant)
        assert matcher.holds(variant.encode())
        assert matcher.replace(variant, lambda _, plain: f"P:{plain}") == "P:True"
        escaped = variant.replace("\\", "\\\\").replace("I", "%49")
        assert matcher.replace(escaped, lambda _, plain: f"P:{plain}") == "P:False"
