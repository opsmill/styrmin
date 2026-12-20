"""The one redaction function for everything the agent writes (FR-019, research R9).

Every operation error, step error, step output line and log record that the
agent writes about an operation passes through :func:`redact`. It removes the
known credential values of the running operation, such as the storage location
keys of a ``sync_bsl`` operation or the environment values of a
``run_job_command`` operation, and the patterns that look like a credential.

The server applies the same function again to what it stores, without the
known values, which it does not hold at that point.

This module imports nothing from Prefect, so the agent can use it once Prefect
is gone (T091).
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from styrmin_backend.services.driver.driver_directory import redact_user_info

#: What replaces a credential.
REDACTED = "<redacted>"
# ``Bearer <credential>`` or ``Basic <credential>``, as in an Authorization header.
_AUTHORIZATION = re.compile(r"(?i)\b(bearer|basic)(\s+)[^\s\"',;]+")
# A key whose name says it holds a secret, then ``=`` or ``:``, then its value.
_SECRET_FIELD = re.compile(
    r"(?i)\b([\w.-]*(?:password|passwd|secret|token|api[_-]?key|private[_-]?key"
    r"|credential)[\w.-]*)([\"']?\s*[:=]\s*[\"']?)([^\s\"',;}]+)"
)


def _replace(text: str, value: str) -> str:
    return text.replace(value, REDACTED)


def redact(text: str, known_values: Iterable[str] = ()) -> str:
    """Return ``text`` with the credentials that it may hold replaced by ``REDACTED``.

    Replaces each value of ``known_values``, longest first so that a value
    which contains another is replaced whole; the user info of every
    ``scheme://`` URL; the credential after ``Bearer`` or ``Basic``; and the
    value after ``=`` or ``:`` of a key whose name contains ``password``,
    ``passwd``, ``secret``, ``token``, ``api_key``, ``private_key`` or
    ``credential``. A credential written in any other form, and not among the
    known values, is kept.

    >>> redact("login failed: password=hunter2 for https://u:p@db/x", ["t0k"])
    'login failed: password=<redacted> for https://db/x'
    >>> redact("STYRMIN_TOKEN is t0k", ["t0k"])
    'STYRMIN_TOKEN is <redacted>'
    >>> redact('{"api_key": "abc"} Authorization: Bearer xyz')
    '{"api_key": "<redacted>"} Authorization: Bearer <redacted>'
    """
    for value in sorted(filter(None, set(known_values)), key=len, reverse=True):
        text = _replace(text, value)
    text = redact_user_info(text)
    text = _AUTHORIZATION.sub(rf"\1\2{REDACTED}", text)
    return _SECRET_FIELD.sub(rf"\1\2{REDACTED}", text)
