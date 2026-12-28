"""Remove secrets from the log records of every Styrmin process.

ADR-016: "Logging credentials is a forbidden operation enforced at the
serializer layer, not at each call site." :func:`install_log_redaction` makes
every record of the standard ``logging`` module and of loguru go through
:func:`redact_secrets` before a handler writes it. Prefect's handlers write
the flow-run logs to the process output and to Prefect's log table, so both
receive the redacted text.

The package's ``__init__`` calls :func:`install_log_redaction`. The server,
the agent, the flow runs that the task worker and the agent start, and the
flow runs of driver actions all import ``styrmin_backend``, so it runs in each
of them.

The patterns find a secret by its form. A secret written in another form,
such as the value of an environment variable named ``FOO``, is kept, so code
must log ids and names, never values. This module imports only the standard
library and loguru, because the package's ``__init__`` imports it.
"""

from __future__ import annotations

import logging
import re
import traceback
from collections.abc import Iterable
from typing import Any

#: What replaces a secret.
REDACTED = "<redacted>"

#: Keys of loguru's ``extra`` whose value is always replaced, at any depth.
SENSITIVE_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "password",
        "password_hash",
        "passwordHash",
        "token",
        "raw_token",
        "token_hash",
        "session_token",
        "styrmin_session",
    }
)

# The patterns run on every log line, so each one must take a time linear in
# the length of the line: a request path of the server's access log can be
# 16 KB that a client chose. A pattern that starts at each word boundary of a
# long ``a-a-a-...`` word and scans to its end takes seconds on such a line.

# The user info after the ``://`` of a URL, such as ``https://user:token@host``.
_USER_INFO = re.compile(r"(?<=[A-Za-z0-9+.-])(://)[^/\s\"'<>]*@")
# ``Bearer <credential>`` or ``Basic <credential>``, as in an Authorization header.
_AUTHORIZATION = re.compile(r"(?i)\b(bearer|basic)([ \t]+)[^\s\"',;]+")
# Key name containing a secret word, followed by ``=`` or ``:`` on the same
# line. The key is a whole run of ``[\w.-]`` characters matched possessively,
# so a run such as ``tokentoken...`` is scanned a fixed number of times.
_SECRET_KEYWORDS = (
    r"password|passwd|passphrase|secret|token|api[_-]?key"
    r"|private[_-]?key|credential|cookie|styrmin[_-]?session"
)
_SECRET_KEYWORD = re.compile(rf"(?i){_SECRET_KEYWORDS}")
_SECRET_KEY = re.compile(
    rf"(?i)(?<![\w.-])(?=[\w.-]*?(?:{_SECRET_KEYWORDS}))"
    r"([\w.-]++)((?:\\?[\"'])?[ \t]*[:=][ \t]*)"
)
_KEY_WORD = re.compile(r"[\w.-]+")
_STRING_PREFIXES = frozenset({"b", "r", "u", "f", "rb", "br", "rf", "fr"})
_CLOSING_BRACKET = {"[": "]", "{": "}", "(": ")"}
_UNQUOTED_STOP = frozenset(" \t\r\n\"',;}")
_COOKIE_HEADER_STOP = frozenset("\r\n\"'}")
_COOKIE_HEADERS = frozenset({"cookie", "set-cookie"})


def _is_secret_key(word: str) -> bool:
    return bool(_KEY_WORD.fullmatch(word) and _SECRET_KEYWORD.search(word))


def _string_prefix_end(text: str, start: int) -> int | None:
    """Return the index of the opening quote at ``start`` (after any Python prefix)."""
    n = len(text)
    if text[start] in "\"'":
        return start
    for length in (1, 2):
        quote_pos = start + length
        if (
            quote_pos < n
            and text[quote_pos] in "\"'"
            and text[start:quote_pos].lower() in _STRING_PREFIXES
        ):
            return quote_pos
    return None


def _scan_quoted(text: str, quote_pos: int) -> tuple[int, str, bool]:
    """Scan a single- or triple-quoted string; return ``(end, delimiter, closed)``."""
    quote = text[quote_pos]
    n = len(text)
    if text[quote_pos : quote_pos + 3] == quote * 3:
        delimiter = quote * 3
        i = quote_pos + 3
        while i < n:
            ch = text[i]
            if ch == "\\":
                i += 2
                continue
            if text[i : i + 3] == delimiter:
                return i + 3, delimiter, True
            i += 1
        return n, delimiter, False

    i = quote_pos + 1
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            return i + 1, quote, True
        if ch in "\r\n":
            return i, quote, False
        i += 1
    return n, quote, False


def _is_followed_by_separator(text: str, pos: int) -> bool:
    n = len(text)
    while pos < n and text[pos] in " \t":
        pos += 1
    return pos < n and text[pos] in ":="


def _scan_container(text: str, start: int) -> int:
    """Scan a ``[...]``, ``{...}`` or single-line ``(...)`` value to its closing bracket."""
    single_line = text[start] == "("
    stack = [_CLOSING_BRACKET[text[start]]]
    i = start + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if single_line and ch in "\r\n":
            return i
        if ch in "\"'":
            i, _, _ = _scan_quoted(text, i)
            continue
        closing = _CLOSING_BRACKET.get(ch)
        if closing is not None:
            stack.append(closing)
        elif ch == stack[-1]:
            stack.pop()
            if not stack:
                return i + 1
        i += 1
    return n


def _scan_escaped_quoted(text: str, start: int) -> tuple[int, str, bool]:
    """Scan a backslash-escaped quote (``\\'`` or ``\\"``) on one line."""
    delimiter = text[start : start + 2]
    i = start + 2
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in "\r\n":
            return i, delimiter, False
        if ch == "\\":
            if text[i : i + 2] == delimiter:
                return i + 2, delimiter, True
            i += 2
            continue
        i += 1
    return n, delimiter, False


def _scan_secret_value(
    text: str, start: int, *, key_name: str, colon_separator: bool
) -> tuple[int, str] | None:
    """Scan the value starting at ``start``, or return ``None`` if it is not a value.

    Stops at a line break and, after a ``:`` separator, rejects an unquoted
    token that is itself the next secret key followed by ``:`` or ``=``, so
    ``existingSecret:\\n  password: hunter2`` and
    ``Bad credentials: password: hunter2`` redact ``hunter2`` instead of the
    following key.
    """
    n = len(text)
    if start >= n or text[start] in "\r\n":
        return None

    if text[start] == "\\" and start + 1 < n and text[start + 1] in "\"'":
        end, delimiter, closed = _scan_escaped_quoted(text, start)
        closing = delimiter if closed else ""
        return end, f"{delimiter}{REDACTED}{closing}"

    quote_pos = _string_prefix_end(text, start)
    if quote_pos is not None:
        end, delimiter, closed = _scan_quoted(text, quote_pos)
        prefix = text[start:quote_pos]
        closing = delimiter if closed else ""
        return end, f"{prefix}{delimiter}{REDACTED}{closing}"

    if text[start] in _CLOSING_BRACKET:
        return _scan_container(text, start), REDACTED

    if colon_separator and key_name.lower() in _COOKIE_HEADERS:
        end = start
        while end < n and text[end] not in _COOKIE_HEADER_STOP:
            end += 1
        return (end, REDACTED) if end > start else None

    end = start
    while end < n and text[end] not in _UNQUOTED_STOP:
        end += 1
    if end == start:
        return None

    if colon_separator:
        token = text[start:end]
        if token.endswith(":") and _is_secret_key(token[:-1]):
            return None
        if _is_secret_key(token) and _is_followed_by_separator(text, end):
            return None
        if "=" in token:
            left, _, right = token.partition("=")
            if right.strip("=") and _is_secret_key(left):
                return None

    return end, REDACTED


def _redact_secret_fields(text: str) -> str:
    match = _SECRET_KEY.search(text)
    if match is None:
        return text

    parts: list[str] = []
    copied = 0
    while match is not None:
        val_start = match.end()
        scanned = _scan_secret_value(
            text,
            val_start,
            key_name=match.group(1),
            colon_separator=":" in match.group(2),
        )
        if scanned is None:
            pos = val_start
        else:
            val_end, replacement = scanned
            parts.append(text[copied:val_start])
            parts.append(replacement)
            copied = val_end
            pos = val_end
        match = _SECRET_KEY.search(text, pos)

    if copied == 0:
        return text
    parts.append(text[copied:])
    return "".join(parts)


#: The logger and the format string of uvicorn's access log records. The format
#: string holds no secret, and each argument is redacted on its own.
_ACCESS_LOGGER = "uvicorn.access"
_ACCESS_FORMAT = '%s - "%s %s HTTP/%s" %d'

_installed = False


def redact_user_info(text: str) -> str:
    """Return ``text`` with the user info of every ``scheme://`` URL in it removed.

    For messages and logs: a clone error can repeat the repository URL with
    its user info. An scp-style address such as ``git@host:o/r.git`` has no
    scheme and is kept.

    >>> redact_user_info("https://user:token@host/x.git")
    'https://host/x.git'
    >>> redact_user_info("git@github.com:o/r.git")
    'git@github.com:o/r.git'
    >>> redact_user_info("https://user:token@[bad/x.git")
    'https://[bad/x.git'
    >>> redact_user_info("cannot reach https://u:t@h/x.git or ssh://git@h/y.git")
    'cannot reach https://h/x.git or ssh://h/y.git'
    >>> redact_user_info("file:///srv/a@b")
    'file:///srv/a@b'
    """
    return _USER_INFO.sub(r"\1", text)


def redact_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    """Return ``text`` with the secrets that it may hold replaced by ``REDACTED``.

    Replaces each value of ``secrets``, such as the action token; the user
    info of every ``scheme://`` URL; the credential after ``Bearer`` or
    ``Basic``; and the value after ``=`` or ``:`` on the same line of a key
    whose name contains ``password``, ``passwd``, ``passphrase``, ``secret``,
    ``token``, ``api_key``, ``private_key``, ``credential`` or ``cookie``. A
    quoted string (with an optional Python prefix such as ``b'...'``) and a
    list, dict or single-line tuple are replaced whole; an unquoted value up
    to the first space, quote, comma, semicolon or ``}``. A secret written in
    any other form is kept.

    >>> redact_secrets("login failed: password=hunter2 for https://u:p@db/x", ["t0k"])
    'login failed: password=<redacted> for https://db/x'
    >>> redact_secrets("STYRMIN_TOKEN is t0k", ["t0k"])
    'STYRMIN_TOKEN is <redacted>'
    >>> redact_secrets('{"api_key": "abc"} Authorization: Bearer xyz')
    '{"api_key": "<redacted>"} Authorization: Bearer <redacted>'
    >>> redact_secrets("{'APP_ADMIN_PASSWORD': 'pw', 'PORT': '8080'} erlangCookie: c")
    "{'APP_ADMIN_PASSWORD': '<redacted>', 'PORT': '8080'} erlangCookie: <redacted>"
    >>> redact_secrets("{'password': 'correct horse, battery'}")
    "{'password': '<redacted>'}"
    """
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    text = redact_user_info(text)
    text = _AUTHORIZATION.sub(rf"\1\2{REDACTED}", text)
    return _redact_secret_fields(text)


def _redact_value(payload: Any) -> Any:  # noqa: ANN401 - any JSON-like value
    """A copy of ``payload`` with its secrets replaced.

    Replaces the value of every key in ``SENSITIVE_FIELD_NAMES`` and passes
    every string through :func:`redact_secrets`. Copies the containers, so the
    dicts that the caller passed to loguru keep their values.
    """
    if isinstance(payload, dict):
        return {
            key: REDACTED
            if key in SENSITIVE_FIELD_NAMES
            or (isinstance(key, str) and _SECRET_KEYWORD.search(key))
            else _redact_value(value)
            for key, value in payload.items()
        }
    if isinstance(payload, list):
        return [_redact_value(item) for item in payload]
    if isinstance(payload, tuple):
        return tuple(_redact_value(item) for item in payload)
    if isinstance(payload, str):
        return redact_secrets(payload)
    return payload


def _redact_loguru_exception(record: dict[str, Any]) -> None:
    """Move the traceback of ``record`` into its message when the traceback holds a secret.

    A loguru sink formats ``record["exception"]`` itself, after the patcher,
    so the traceback is formatted here, and replaces the exception only when
    :func:`redact_secrets` changes it.
    """
    exception = record.get("exception")
    if exception is None or exception.value is None:
        return
    text = "".join(
        traceback.format_exception(exception.type, exception.value, exception.traceback)
    )
    redacted = redact_secrets(text)
    if redacted != text:
        record["message"] = f"{record['message']}\n{redacted.rstrip()}"
        record["exception"] = None


def redact_loguru_record(record: dict[str, Any]) -> None:
    """Loguru ``patcher`` that removes secrets from a record before any sink writes it.

    Redacts the message text, the traceback and each string of
    ``record["extra"]`` with :func:`redact_secrets`, and replaces the value of
    every key of ``record["extra"]`` named in ``SENSITIVE_FIELD_NAMES``, at any
    depth.
    """
    record["message"] = redact_secrets(record["message"])
    _redact_loguru_exception(record)
    if record.get("extra") is not None:
        record["extra"] = _redact_value(record["extra"])


def _redacted_argument(argument: object) -> object:
    if isinstance(argument, str):
        return redact_secrets(argument)
    text = str(argument)
    redacted = redact_secrets(text)
    return argument if redacted == text else redacted


def _replace_message(record: logging.LogRecord, redacted: str) -> None:
    """Put the redacted message in ``record``, keeping its arguments when possible.

    Some formatters read ``record.args`` themselves: uvicorn's access log
    formatter unpacks five of them. The arguments are redacted one by one,
    and kept when the message that they make holds nothing left to redact.
    Otherwise, such as when a secret is split between the format string and an
    argument, the record gets the redacted message and no arguments.

    The arguments of uvicorn's access log records are always kept. A match
    that is left there crosses from one argument into the format string or
    the next argument, and holds no secret: ``basic HTTP/1.1`` and
    ``?password= HTTP/1.1`` end in the HTTP version, and a method such as
    ``BEARER``, which only the h11 parser accepts, is followed by the request
    path, which every access log line shows.
    """
    args = record.args
    if isinstance(record.msg, str) and args and isinstance(args, (tuple, dict)):
        new_args = (
            tuple(_redacted_argument(argument) for argument in args)
            if isinstance(args, tuple)
            else {key: _redacted_argument(value) for key, value in args.items()}
        )
        try:
            message = record.msg % new_args
        except Exception:  # noqa: BLE001 - fall back to the flat message below
            message = None
        if message is not None and (
            (record.name == _ACCESS_LOGGER and record.msg == _ACCESS_FORMAT)
            or redact_secrets(message) == message
        ):
            record.args = new_args
            return
    record.msg = redacted
    record.args = None


def redact_log_record(record: logging.LogRecord) -> None:
    """Remove secrets from the message and the traceback of a ``logging`` record.

    Leaves the record as it is when nothing is redacted, so the handlers that
    read ``record.args`` keep working.
    """
    try:
        message = record.getMessage()
    except Exception:  # noqa: BLE001 - the handler reports a bad format itself
        message = None
    if message is not None:
        redacted = redact_secrets(message)
        if redacted != message:
            _replace_message(record, redacted)
    if record.exc_info and not record.exc_text:
        # ``logging.Formatter.format`` uses ``exc_text`` when it is set.
        record.exc_text = redact_secrets(
            logging.Formatter().formatException(record.exc_info)
        )


def install_log_redaction() -> None:
    """Redact every ``logging`` and loguru record of this process. Runs once.

    For ``logging``, wraps the record factory, so the records of every
    logger are redacted whatever the handlers, including the handlers that
    Prefect sets up later. For loguru, sets :func:`redact_loguru_record` as
    the patcher.
    """
    global _installed
    if _installed:
        return
    _installed = True

    make_record = logging.getLogRecordFactory()

    def _redacting_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:  # noqa: ANN401
        record = make_record(*args, **kwargs)
        redact_log_record(record)
        return record

    logging.setLogRecordFactory(_redacting_factory)

    from loguru import logger

    logger.configure(patcher=redact_loguru_record)
