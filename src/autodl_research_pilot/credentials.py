"""Optional local credential helpers for the AutoDL developer token.

The package does not require ``keyring``.  These helpers import it only when
called, so callers can opt into OS-backed storage without making it a runtime
dependency for everyone else.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any


AUTODL_KEYRING_SERVICE = "autodl-research-pilot"
AUTODL_KEYRING_USERNAME = "developer-token"
AUTODL_CONSOLE_AUTHORIZATION_USERNAME = "console-authorization"
AUTODL_CONSOLE_APP_VERSION_USERNAME = "console-app-version"


def _keyring() -> Any:
    try:
        import keyring  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "The optional 'keyring' package is required for OS-backed AutoDL credentials."
        ) from exc
    return keyring


def load_keyring_token() -> str | None:
    """Read the token from the fixed application slot, without displaying it."""

    value = _keyring().get_password(AUTODL_KEYRING_SERVICE, AUTODL_KEYRING_USERNAME)
    return value if isinstance(value, str) and value.strip() else None


def store_keyring_token(token: str) -> None:
    """Store a non-empty token in the fixed application slot."""

    if not isinstance(token, str) or not token.strip():
        raise ValueError("token must be a non-empty string")
    _keyring().set_password(AUTODL_KEYRING_SERVICE, AUTODL_KEYRING_USERNAME, token)


def delete_keyring_token() -> None:
    """Delete the token from the fixed application slot."""

    _keyring().delete_password(AUTODL_KEYRING_SERVICE, AUTODL_KEYRING_USERNAME)


def keyring_token_provider() -> str | None:
    """Zero-argument provider suitable for ``AutoDLClient(token_provider=...)``."""

    return load_keyring_token()


def _load_slot(username: str) -> str | None:
    value = _keyring().get_password(AUTODL_KEYRING_SERVICE, username)
    return value if isinstance(value, str) and value.strip() else None


def _store_slot(username: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("credential value must be a non-empty string")
    _keyring().set_password(AUTODL_KEYRING_SERVICE, username, value)


def load_console_authorization() -> str | None:
    return _load_slot(AUTODL_CONSOLE_AUTHORIZATION_USERNAME)


def load_console_app_version() -> str | None:
    return _load_slot(AUTODL_CONSOLE_APP_VERSION_USERNAME)


def store_console_credentials(authorization: str, app_version: str) -> None:
    """Store the two opt-in console compatibility values without returning them."""

    _store_slot(AUTODL_CONSOLE_AUTHORIZATION_USERNAME, authorization)
    _store_slot(AUTODL_CONSOLE_APP_VERSION_USERNAME, app_version)


def delete_console_credentials() -> None:
    keyring = _keyring()
    for username in (
        AUTODL_CONSOLE_AUTHORIZATION_USERNAME,
        AUTODL_CONSOLE_APP_VERSION_USERNAME,
    ):
        try:
            keyring.delete_password(AUTODL_KEYRING_SERVICE, username)
        except Exception as exc:
            # Keyring backends differ when a slot is absent; suppress only the
            # conventional missing-credential case.
            if type(exc).__name__ not in {"PasswordDeleteError", "KeyError"}:
                raise


TokenProvider = Callable[[], str | None]


def inspect_token_metadata(token: str | None) -> dict[str, Any]:
    """Decode non-identifying JWT routing/expiry claims without trusting them."""

    if not isinstance(token, str) or not token:
        return {"jwt_shaped": False, "claims": None}
    parts = token.split(".")
    if len(parts) != 3:
        return {"jwt_shaped": False, "claims": None}
    try:
        padding = "=" * (-len(parts[1]) % 4)
        raw = base64.urlsafe_b64decode((parts[1] + padding).encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError, json.JSONDecodeError):
        return {"jwt_shaped": True, "claims": None, "parse_error": True}
    if not isinstance(payload, dict):
        return {"jwt_shaped": True, "claims": None, "parse_error": True}
    exp = payload.get("exp")
    expired = None
    if isinstance(exp, (int, float)) and not isinstance(exp, bool):
        expired = datetime.now(timezone.utc).timestamp() >= float(exp)
    return {
        "jwt_shaped": True,
        "claims": {
            "aud": payload.get("aud"),
            "tenant": payload.get("tenant"),
            "exp": exp,
            "expired_by_unverified_claim": expired,
        },
        "verified": False,
        "note": "routing and expiry hints only; AutoDL does not document these claims as an authorization contract",
    }


__all__ = [
    "AUTODL_KEYRING_SERVICE",
    "AUTODL_KEYRING_USERNAME",
    "AUTODL_CONSOLE_APP_VERSION_USERNAME",
    "AUTODL_CONSOLE_AUTHORIZATION_USERNAME",
    "TokenProvider",
    "delete_keyring_token",
    "delete_console_credentials",
    "keyring_token_provider",
    "inspect_token_metadata",
    "load_console_app_version",
    "load_console_authorization",
    "load_keyring_token",
    "store_console_credentials",
    "store_keyring_token",
]
