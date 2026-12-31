"""The forms of secrets that ``redact_secrets`` finds in a log line (#573)."""

from __future__ import annotations

import time

import pytest

from styrmin_backend.redaction import redact_secrets


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("{'APP_ADMIN_PASSWORD': 'pw-1'}", "pw-1"),
        ("erlangCookie: cookie-2", "cookie-2"),
        ("ssh_passphrase=phrase-3", "phrase-3"),
        ('"secretAccessKey": "key-4"', "key-4"),
        ("Authorization: Bearer tok-5", "tok-5"),
        ("postgres://styrmin:pw-6@db:5432/styrmin", "pw-6"),
    ],
)
def test_redact_secrets_finds_the_known_forms(text: str, secret: str) -> None:
    assert secret not in redact_secrets(text)


def test_redact_secrets_keeps_a_value_in_another_form() -> None:
    # Why code must log ids and names, never values.
    assert redact_secrets("{'FOO': 'value-7'}") == "{'FOO': 'value-7'}"


@pytest.mark.parametrize(
    "text",
    [
        "{'APP_ADMIN_PASSWORD': 'correct horse, battery; staple'}",
        '{"password": "correct horse, battery; staple"}',
    ],
)
def test_redact_secrets_replaces_a_quoted_value_whole(text: str) -> None:
    redacted = redact_secrets(text)

    for word in ("correct", "horse", "battery", "staple"):
        assert word not in redacted


def test_redact_secrets_keeps_the_name_of_a_kubernetes_secret() -> None:
    # Log lines name a Secret without ``:`` or ``=`` after the word, so the
    # name stays readable (velero client).
    text = "Created BSL credential Secret velero-bsl-1234"

    assert redact_secrets(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "existingSecret:\n  password: hunter2",
            "existingSecret:\n  password: <redacted>",
        ),
        ("Bad credentials: password: hunter2", "Bad credentials: password: <redacted>"),
        ("Bad credentials: password=hunter2", "Bad credentials: password=<redacted>"),
        (
            "Bad credentials: password = hunter2",
            "Bad credentials: password = <redacted>",
        ),
        ("Bad credentials: {'password': 'hunter2'}", "Bad credentials: <redacted>"),
        ("Authorization: Bearer\nnext_line", "Authorization: Bearer\nnext_line"),
        ("token: YWJjZA==", "token: <redacted>"),
        ("password: foo:bar", "password: <redacted>"),
        ("password: my=secret", "password: <redacted>"),
        ("password=mySecretVal=", "password=<redacted>"),
        ("token: mySecretVal=", "token: <redacted>"),
        ("token=abcTokenXYZ==", "token=<redacted>"),
        ("password=my_secret_value=123", "password=<redacted>"),
        ("Invalid token: hunter2: expired", "Invalid token: <redacted> expired"),
        ("Invalid token: 'hunter2': expired", "Invalid token: '<redacted>': expired"),
        ("Invalid token: 'myToken': expired", "Invalid token: '<redacted>': expired"),
    ],
)
def test_redact_secrets_does_not_cross_lines_or_replace_the_next_key(
    text: str, expected: str
) -> None:
    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("{'password': b'hunter2'}", "{'password': b'<redacted>'}"),
        ('{\'password\': rb"hunter\\"2"}', "{'password': rb\"<redacted>\"}"),
        ('password="""hunter2"""', 'password="""<redacted>"""'),
        ("password='''line1\nhunter2'''", "password='''<redacted>'''"),
        ('password=b"""hunter2"""', 'password=b"""<redacted>"""'),
        ("{'DB_PASSWORDS': ['hunter2', 'b']}", "{'DB_PASSWORDS': <redacted>}"),
        ("{'APP_PASSWORD': {'value': 'hunter2'}}", "{'APP_PASSWORD': <redacted>}"),
        (
            "{'APP_PASSWORD': {'a': 'has } quote', 'b': ['hunter2']}, 'PORT': '8080'}",
            "{'APP_PASSWORD': <redacted>, 'PORT': '8080'}",
        ),
        ("{'DB_PASSWORDS': ('hunter2', 'b')}", "{'DB_PASSWORDS': <redacted>}"),
        (
            '{\n  "APP_PASSWORD": {\n    "value": "hunter2"\n  },\n  "PORT": "8080"\n}',
            '{\n  "APP_PASSWORD": <redacted>,\n  "PORT": "8080"\n}',
        ),
        (
            '{"url":"https://example.com","email":"alice@example.com"}',
            '{"url":"https://example.com","email":"alice@example.com"}',
        ),
        (
            repr("app:\n  name: \"foo\"\n  password: 'correct horse'\n"),
            repr("app:\n  name: \"foo\"\n  password: '<redacted>'\n"),
        ),
        (
            '{"body": "{\\"password\\": \\"hunter2\\"}"}',
            '{"body": "{\\"password\\": \\"<redacted>\\"}"}',
        ),
        (
            "Cookie: theme=dark; styrmin_session=sess-tok-123",
            "Cookie: <redacted>",
        ),
        (
            "Set-Cookie: styrmin_session=sess-tok-123; HttpOnly; Secure",
            "Set-Cookie: <redacted>",
        ),
        (
            "{'styrmin_session': 'sess-tok-123'}",
            "{'styrmin_session': '<redacted>'}",
        ),
    ],
)
def test_redact_secrets_handles_bytes_lists_tuples_and_dicts(
    text: str, expected: str
) -> None:
    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "GET /" + "-".join(["a"] * 8000),
        ".".join(["x"] * 8000),
        "a-a-" * 4000 + "://user:pw@host/",
        "GET /" + "token" * 6400,
        "password: " * 4000,
        "password=[" + "a" * 16000,
        "password=(\n" * 4000,
        'password="' + "a" * 16000,
    ],
    ids=[
        "hyphens",
        "dots",
        "url-scheme",
        "repeated-keyword",
        "repeated-keys",
        "unclosed-list",
        "unclosed-parens-lines",
        "unclosed-quote",
    ],
)
def test_redact_secrets_takes_linear_time_on_a_long_word(text: str) -> None:
    # Every log line goes through the redaction, including the server's access
    # log, whose request path a client chooses. A pattern that rescans a long
    # ``a-a-a-...`` word from each of its word boundaries took about 5 s here.
    started = time.perf_counter()

    redact_secrets(text)

    assert time.perf_counter() - started < 0.5
