"""Opt-in compatibility client for the logged-in AutoDL Pro console.

This is deliberately separate from :mod:`autodl_api`: the routes below are
frontend routes observed in the AutoDL web console, not the documented
Developer API.  They are useful as a human-supplied fallback when the
Developer API rejects an otherwise valid account session, but are never
enabled automatically.

Credentials are resolved only for executed requests.  Mutation methods return
a local preview unless ``confirm=True`` and no response or exception exposes a
browser-session Authorization value.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .redaction import redact_known_values, redact_secrets, redact_text


CONTRACT = "undocumented_console_compatibility"
DEFAULT_BASE_URL = "https://www.autodl.com"
DEFAULT_TIMEOUT_SECONDS = 30.0

AUTHORIZATION_ENV = "AUTODL_CONSOLE_AUTHORIZATION"
APP_VERSION_ENV = "AUTODL_CONSOLE_APP_VERSION"
BASE_URL_ENV = "AUTODL_CONSOLE_BASE_URL"
SUB_USER_ENV = "AUTODL_CONSOLE_SUB_USER"

SYSTEM_DISK_PREVIEW_PATH = "/api/v1/order/instance/pro/system_disk/change/preview"
SYSTEM_DISK_CHANGE_PATH = "/api/v1/order/instance/pro/system_disk/change"

GIB = 1024**3


class ConsoleSessionError(RuntimeError):
    """Credential-safe console compatibility error."""


@dataclass(frozen=True, slots=True)
class ConsoleResponse:
    """Small transport-neutral response used by injected test transports."""

    status_code: int
    payload: Any


CredentialProvider = Callable[[], str | None]
Transport = Callable[
    [str, str, Mapping[str, str], Mapping[str, Any] | None, float],
    ConsoleResponse,
]


def _decode_payload(raw: bytes) -> Any:
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _urllib_transport(
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: Mapping[str, Any] | None,
    timeout_seconds: float,
) -> ConsoleResponse:
    encoded = None
    if body is not None:
        encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request = Request(url, data=encoded, headers=dict(headers), method=method)
    try:
        with urlopen(request, timeout=timeout_seconds) as response:  # nosec B310 - HTTPS is enforced
            return ConsoleResponse(int(response.status), _decode_payload(response.read()))
    except HTTPError as exc:
        try:
            return ConsoleResponse(int(exc.code), _decode_payload(exc.read()))
        finally:
            exc.close()
    except (URLError, OSError, TimeoutError) as exc:
        # URL, headers and body are intentionally omitted.
        raise ConsoleSessionError(
            f"console compatibility transport failed ({type(exc).__name__})"
        ) from None


class AutoDLConsoleSessionClient:
    """Bounded, explicitly enabled client for observed AutoDL console routes."""

    contract = CONTRACT

    def __init__(
        self,
        authorization: str | None = None,
        app_version: str | None = None,
        *,
        authorization_provider: CredentialProvider | None = None,
        app_version_provider: CredentialProvider | None = None,
        base_url: str = DEFAULT_BASE_URL,
        sub_user: bool = False,
        enabled: bool = False,
        transport: Transport = _urllib_transport,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if authorization is not None and (not isinstance(authorization, str) or not authorization.strip()):
            raise ValueError("authorization must be a non-empty string when supplied")
        if app_version is not None and (not isinstance(app_version, str) or not app_version.strip()):
            raise ValueError("app_version must be a non-empty string when supplied")
        if not isinstance(base_url, str) or not base_url.startswith("https://"):
            raise ValueError("console compatibility base URL must use HTTPS")
        if not isinstance(sub_user, bool):
            raise ValueError("sub_user must be boolean")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be boolean")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")

        self._authorization_override = authorization
        self._app_version_override = app_version
        self._authorization_provider = authorization_provider
        self._app_version_provider = app_version_provider
        self._base_url = base_url.rstrip("/")
        self._sub_user = sub_user
        self._enabled = enabled
        self._transport = transport
        self._timeout_seconds = float(timeout_seconds)

    def __repr__(self) -> str:
        authorization_configured = (
            self._authorization_override is not None
            or self._authorization_provider is not None
        )
        app_version_configured = (
            self._app_version_override is not None
            or self._app_version_provider is not None
        )
        return (
            f"{type(self).__name__}(contract={CONTRACT!r}, enabled={self._enabled!r}, "
            f"base_url={self._base_url!r}, sub_user={self._sub_user!r}, "
            f"authorization={'[configured]' if authorization_configured else '[missing]'}, "
            f"app_version={'[configured]' if app_version_configured else '[missing]'})"
        )

    @classmethod
    def from_environment(
        cls,
        *,
        enabled: bool = False,
        transport: Transport = _urllib_transport,
    ) -> "AutoDLConsoleSessionClient":
        raw_sub_user = os.getenv(SUB_USER_ENV, "0")
        if raw_sub_user not in {"0", "1"}:
            raise ConsoleSessionError(f"{SUB_USER_ENV} must be 0 or 1")
        return cls(
            authorization_provider=lambda: os.getenv(AUTHORIZATION_ENV),
            app_version_provider=lambda: os.getenv(APP_VERSION_ENV),
            base_url=os.getenv(BASE_URL_ENV, DEFAULT_BASE_URL),
            sub_user=raw_sub_user == "1",
            enabled=enabled,
            transport=transport,
        )

    @property
    def enabled(self) -> bool:
        return self._enabled

    def _require_enabled(self) -> None:
        if not self._enabled:
            raise ConsoleSessionError(
                "console compatibility is disabled; opt in explicitly before using frontend routes"
            )

    @staticmethod
    def _resolve_value(
        override: str | None,
        provider: CredentialProvider | None,
        *,
        label: str,
    ) -> str:
        if override is not None:
            value = override
        elif provider is not None:
            try:
                value = provider() or ""
            except Exception:
                raise ConsoleSessionError(
                    f"console compatibility {label} provider failed"
                ) from None
        else:
            value = ""
        if not isinstance(value, str) or not value.strip():
            raise ConsoleSessionError(f"console compatibility {label} is missing")
        return value.strip()

    def _credentials(self) -> tuple[str, str]:
        authorization = self._resolve_value(
            self._authorization_override,
            self._authorization_provider,
            label="Authorization",
        )
        app_version = self._resolve_value(
            self._app_version_override,
            self._app_version_provider,
            label="AppVersion",
        )
        return authorization, app_version

    def _pro_route(self, suffix: str = "") -> str:
        prefix = "/api/v1/sub_user/instance/pro" if self._sub_user else "/api/v1/instance/pro"
        return prefix + suffix

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, Any] | None = None,
        query: Mapping[str, Any] | None = None,
        reveal_secrets: bool = False,
    ) -> Any:
        self._require_enabled()
        authorization, app_version = self._credentials()
        url = self._base_url + path
        if query:
            url += "?" + urlencode(
                [(key, item) for key, value in query.items() for item in (value if isinstance(value, (list, tuple)) else [value])]
            )
        headers = {
            "Accept": "application/json",
            "Authorization": authorization,
            "AppVersion": app_version,
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = self._transport(method.upper(), url, headers, body, self._timeout_seconds)
        except ConsoleSessionError:
            raise
        except Exception as exc:
            safe = redact_text(exc, secrets=(authorization, app_version))
            raise ConsoleSessionError(
                f"console compatibility transport failed ({type(exc).__name__}): {safe}"
            ) from None

        payload = response.payload
        if not isinstance(payload, Mapping):
            raise ConsoleSessionError(
                f"console compatibility returned an invalid response (HTTP {response.status_code})"
            )
        provider_code = payload.get("code")
        if not 200 <= response.status_code < 300 or (
            provider_code is not None and provider_code != "Success"
        ):
            code = str(provider_code or f"HTTP_{response.status_code}")
            code = redact_text(code, secrets=(authorization, app_version))
            raise ConsoleSessionError(
                f"console compatibility request was rejected (code={code})"
            )
        if "data" not in payload:
            raise ConsoleSessionError("console compatibility response lacks data")

        data = redact_known_values(payload["data"], secrets=(authorization, app_version))
        return data if reveal_secrets else redact_secrets(data)

    @staticmethod
    def _preview(operation: str, method: str, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        safe_body = redact_secrets(dict(body))
        return {
            "ok": True,
            "contract": CONTRACT,
            "preview": True,
            "executed": False,
            "confirmation_required": True,
            "operation": operation,
            "request_preview": {
                "method": method,
                "path": path,
                "body": safe_body,
            },
        }

    @staticmethod
    def _instance_body(
        *,
        page: int,
        size: int,
        status: list[str] | None,
        charge_type: list[str] | None,
        name: str,
        sub_name: str,
        unbind_sub_user: bool,
    ) -> dict[str, Any]:
        if page < 1 or size < 1:
            raise ValueError("page and size must be positive")
        return {
            "date_from": "",
            "date_to": "",
            "page": page,
            "size": size,
            "status": list(status or []),
            "charge_type": list(charge_type or []),
            "name": name,
            "sub_name": sub_name,
            "unbind_sub_user": bool(unbind_sub_user),
        }

    def pro_list_instances(
        self,
        *,
        page: int = 1,
        size: int = 100,
        status: list[str] | None = None,
        charge_type: list[str] | None = None,
        name: str = "",
        sub_name: str = "",
        unbind_sub_user: bool = False,
        reveal_secrets: bool = False,
    ) -> Any:
        return self._request(
            "POST",
            self._pro_route(),
            body=self._instance_body(
                page=page,
                size=size,
                status=status,
                charge_type=charge_type,
                name=name,
                sub_name=sub_name,
                unbind_sub_user=unbind_sub_user,
            ),
            reveal_secrets=reveal_secrets,
        )

    @staticmethod
    def _matching_rows(value: Any, instance_uuid: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        if isinstance(value, Mapping):
            if value.get("uuid") == instance_uuid or value.get("instance_uuid") == instance_uuid:
                rows.append(dict(value))
            else:
                for child in value.values():
                    rows.extend(AutoDLConsoleSessionClient._matching_rows(child, instance_uuid))
        elif isinstance(value, (list, tuple)):
            for child in value:
                rows.extend(AutoDLConsoleSessionClient._matching_rows(child, instance_uuid))
        return rows

    def pro_instance_snapshot(
        self,
        instance_uuid: str,
        *,
        reveal_secrets: bool = False,
        include_credentials: bool | None = None,
    ) -> dict[str, Any]:
        """Return the one matching Pro list row used as an in-memory SSH snapshot."""

        if not isinstance(instance_uuid, str) or not instance_uuid.strip():
            raise ValueError("instance_uuid must be a non-empty string")
        if include_credentials is not None:
            reveal_secrets = include_credentials
        data = self.pro_list_instances(reveal_secrets=True)
        rows = self._matching_rows(data, instance_uuid.strip())
        if len(rows) != 1:
            raise ConsoleSessionError(
                "console compatibility Pro list did not yield exactly one matching instance"
            )
        row = rows[0]
        return row if reveal_secrets else redact_secrets(row)

    def pro_hardware_snapshot(self, instance_uuid: str) -> Any:
        """Read the console's hardware snapshot; this is not SSH admission."""

        if not isinstance(instance_uuid, str) or not instance_uuid.strip():
            raise ValueError("instance_uuid must be a non-empty string")
        return self._request(
            "GET",
            self._pro_route("/snapshot"),
            query={"instance_uuid": instance_uuid.strip()},
        )

    @staticmethod
    def _clean_instance_uuid(instance_uuid: str) -> str:
        if not isinstance(instance_uuid, str) or not instance_uuid.strip():
            raise ValueError("instance_uuid must be a non-empty string")
        return instance_uuid.strip()

    def pro_power_off(self, instance_uuid: str, *, confirm: bool = False) -> Any:
        body = {"instance_uuid": self._clean_instance_uuid(instance_uuid)}
        path = self._pro_route("/power_off")
        if not confirm:
            return self._preview("power off Pro instance", "POST", path, body)
        return self._request("POST", path, body=body)

    def pro_power_on(self, instance_uuid: str, *, confirm: bool = False) -> Any:
        body = {"instance_uuid": self._clean_instance_uuid(instance_uuid), "payload": ""}
        path = self._pro_route("/power_on")
        if not confirm:
            return self._preview("power on Pro instance", "POST", path, body)
        return self._request("POST", path, body=body)

    @staticmethod
    def _system_disk_body(instance_uuid: str, change_size_gib: int) -> dict[str, Any]:
        if not isinstance(instance_uuid, str) or not instance_uuid.strip():
            raise ValueError("instance_uuid must be a non-empty string")
        if isinstance(change_size_gib, bool) or not isinstance(change_size_gib, int):
            raise ValueError("change_size_gib must be an integer")
        if not 1 <= change_size_gib <= 500:
            raise ValueError("change_size_gib must be between 1 and 500")
        return {
            "instance_uuid": instance_uuid.strip(),
            "change_size": change_size_gib * GIB,
            "opt_type": "system_disk_expand",
        }

    def pro_system_disk_expand_preview(
        self,
        instance_uuid: str,
        *,
        change_size_gib: int,
    ) -> Any:
        """Execute the console's non-mutating price/eligibility preview."""

        return self._request(
            "POST",
            SYSTEM_DISK_PREVIEW_PATH,
            body=self._system_disk_body(instance_uuid, change_size_gib),
        )

    def pro_system_disk_expand(
        self,
        instance_uuid: str,
        *,
        change_size_gib: int,
        confirm: bool = False,
    ) -> Any:
        body = self._system_disk_body(instance_uuid, change_size_gib)
        if not confirm:
            return self._preview(
                "expand Pro system disk",
                "POST",
                SYSTEM_DISK_CHANGE_PATH,
                body,
            )
        return self._request("POST", SYSTEM_DISK_CHANGE_PATH, body=body)


ConsoleSessionClient = AutoDLConsoleSessionClient


__all__ = [
    "APP_VERSION_ENV",
    "AUTHORIZATION_ENV",
    "AutoDLConsoleSessionClient",
    "BASE_URL_ENV",
    "CONTRACT",
    "ConsoleResponse",
    "ConsoleSessionClient",
    "ConsoleSessionError",
    "CredentialProvider",
    "SUB_USER_ENV",
    "SYSTEM_DISK_CHANGE_PATH",
    "SYSTEM_DISK_PREVIEW_PATH",
    "Transport",
]
