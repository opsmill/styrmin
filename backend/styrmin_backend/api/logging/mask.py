"""Masking of GraphQL variables for the request log.

The request log keeps the structure of the variables and the values that
cannot be secrets: the string value of a key that names an id (``id``,
``deploymentId``, ``userIds``, ...) or a name (``name``), booleans and
``null``. Every other value, string or number, becomes ``"***"``.

A mask by variable name misses secrets: a password sent in a variable named
``p``, the value of an env var, the ``secretAccessKey`` of a backup storage
location (#573). Keeping only the values that are known to be safe covers
the fields that the schema adds later too.

See ``specs/011-admin-user-group-mgmt/research.md`` §D13 and FR-029.
"""

from __future__ import annotations

import re
from typing import Any

# Sentinel string substituted in place of any masked value. Tests assert
# the literal ``"***"`` is present and the cleartext is not, so keep this
# in sync with those assertions if it ever changes.
MASK_PLACEHOLDER = "***"

# A key whose string value is kept: a camelCase GraphQL id (``id``,
# ``deploymentId``, ``userIds``) or ``name``, such as an env var name or a
# deployment name. Snake-case ``*_id`` keys are intentionally excluded so
# free-form JSON maps such as ``{"vault_role_id": "..."}`` are masked even
# when passed under a client-chosen top-level GraphQL variable name.
_KEPT_STRING_KEY = re.compile(r"^(?:ids?|.*Ids?|name)$")
# An id of a credential, such as the ``accessKeyId`` of a backup storage location,
# which the API never returns: masked although its key ends in ``Id``.
_CREDENTIAL_KEY = re.compile(r"(?i)key|secret|token|password|passwd|credential")
# Keys whose dict value is a user-chosen map (not schema fields), so every
# value inside it (including ``name`` or ``*Id``) is masked. A client-chosen
# top-level variable name for a ``JSON`` scalar outside these keys still only
# exposes camelCase ``*Id`` / ``name`` strings, never arbitrary keys.
_USER_MAP_KEYS: frozenset[str] = frozenset(
    {
        "env_vars",
        "envVars",
        "parameters",
        "value",
        "annotations",
        "match_labels",
        "matchLabels",
        "extended",
    }
)


def _mask(value: Any, key: str | None, *, mask_all: bool = False) -> Any:  # noqa: ANN401 - any JSON value
    if isinstance(value, dict):
        child_mask_all = mask_all or key in _USER_MAP_KEYS
        return {k: _mask(v, k, mask_all=child_mask_all) for k, v in value.items()}
    if isinstance(value, list):
        child_mask_all = mask_all or key == "value"
        return [
            _mask(
                item,
                None if isinstance(item, (dict, list)) else key,
                mask_all=child_mask_all,
            )
            for item in value
        ]
    if value is None or isinstance(value, bool):
        return value
    if (
        not mask_all
        and isinstance(value, str)
        and key is not None
        and _KEPT_STRING_KEY.match(key)
        and not _CREDENTIAL_KEY.search(key)
    ):
        return value
    return MASK_PLACEHOLDER


def mask_variables(variables: dict[str, Any] | None) -> dict[str, Any]:
    """Return a copy of ``variables`` with every value that can be a secret masked.

    The original ``variables`` mapping is **not** mutated — callers
    typically log the masked copy while still passing the original to
    the executor. ``None`` (no variables) maps to ``{}`` so call sites do
    not need to special-case it.
    """
    if variables is None:
        return {}
    return {key: _mask(value, key) for key, value in variables.items()}
