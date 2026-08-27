"""Small, JSON-oriented secret redaction helpers.

The AutoDL instance snapshot contains credentials in otherwise ordinary nested
objects.  Keeping redaction here (rather than teaching every caller about every
response shape) makes the safe default deterministic and easy to test.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


REDACTED = "[REDACTED]"

_SECRET_KEYS = {
    "authorization",
    "autodl_token",
    "jupyter_token",
    "password",
    "root_password",
    "token",
}


def is_secret_key(key: object) -> bool:
    """Return whether *key* conventionally names a password or token value."""

    if not isinstance(key, str):
        return False
    normalized = key.casefold().replace("-", "_")
    return (
        normalized in _SECRET_KEYS
        or normalized.endswith("_password")
        or normalized.endswith("_token")
    )


def redact_secrets(value: Any, *, replacement: str = REDACTED) -> Any:
    """Return a recursively redacted copy of a JSON-like value.

    Dictionaries, lists and tuples are copied.  Scalar values and unknown
    object types are returned unchanged.  The input is never modified.
    """

    if isinstance(value, Mapping):
        return {
            key: replacement if is_secret_key(key) else redact_secrets(child, replacement=replacement)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [redact_secrets(child, replacement=replacement) for child in value]
    if isinstance(value, tuple):
        return tuple(redact_secrets(child, replacement=replacement) for child in value)
    return value


def redact_text(value: object, *, secrets: tuple[str, ...] = ()) -> str:
    """Render an error string while removing explicitly known secret values."""

    text = str(value)
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    return text


def redact_known_values(value: Any, *, secrets: tuple[str, ...]) -> Any:
    """Recursively remove known secret substrings, regardless of field name."""

    if isinstance(value, Mapping):
        return {
            key: redact_known_values(child, secrets=secrets)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [redact_known_values(child, secrets=secrets) for child in value]
    if isinstance(value, tuple):
        return tuple(redact_known_values(child, secrets=secrets) for child in value)
    if isinstance(value, str):
        return redact_text(value, secrets=secrets)
    return value


# A concise alias is convenient at presentation boundaries.
redact = redact_secrets


__all__ = [
    "REDACTED",
    "is_secret_key",
    "redact",
    "redact_known_values",
    "redact_secrets",
    "redact_text",
]
