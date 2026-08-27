"""Minimal AutoDL Developer API client for human-confirmed research rentals.

Only Python's standard library is used.  State-changing calls are confirmation
gated: their default result is a request preview, and they do not resolve a
token or invoke the transport until ``confirm=True``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .redaction import REDACTED, redact_known_values, redact_secrets, redact_text


DEFAULT_BASE_URL = "https://api.autodl.com"
DEFAULT_TIMEOUT = 20.0

WALLET_BALANCE_PATH = "/api/v1/dev/wallet/balance"
PRO_CREATE_PATH = "/api/v1/dev/instance/pro/create"
PRO_LIST_PATH = "/api/v1/dev/instance/pro/list"
PRO_SNAPSHOT_PATH = "/api/v1/dev/instance/pro/snapshot"
PRO_STATUS_PATH = "/api/v1/dev/instance/pro/status"
PRO_POWER_ON_PATH = "/api/v1/dev/instance/pro/power_on"
PRO_POWER_OFF_PATH = "/api/v1/dev/instance/pro/power_off"
PRO_RELEASE_PATH = "/api/v1/dev/instance/pro/release"
PRO_PRIVATE_IMAGE_LIST_PATH = "/api/v1/dev/instance/pro/image/private/list"
PRO_IMAGE_SAVE_PATH = "/api/v1/dev/instance/pro/image/save"
ENTERPRISE_GPU_STOCK_PATH = "/api/v1/dev/machine/region/gpu_stock"
ENTERPRISE_PRIVATE_IMAGE_LIST_PATH = "/api/v1/dev/image/private/list"
ENTERPRISE_DEPLOYMENT_PATH = "/api/v1/dev/deployment"
ENTERPRISE_DEPLOYMENT_LIST_PATH = "/api/v1/dev/deployment/list"
ENTERPRISE_CONTAINER_LIST_PATH = "/api/v1/dev/deployment/container/list"
ENTERPRISE_CONTAINER_EVENT_LIST_PATH = "/api/v1/dev/deployment/container/event/list"
ENTERPRISE_DEPLOYMENT_OPERATE_PATH = "/api/v1/dev/deployment/operate"

GetPayloadMode = Literal["json", "query"]
Transport = Callable[[Request, float], Any]


class AutoDLError(RuntimeError):
    """A structured AutoDL, HTTP, response, configuration or transport error."""

    def __init__(
        self,
        *,
        code: str,
        msg: str,
        request_id: str | None = None,
        http_status: int | None = None,
        response: Any = None,
    ) -> None:
        self.code = code
        self.msg = msg
        self.request_id = request_id
        self.http_status = http_status
        self.status = http_status
        self.response = redact_secrets(response)

        details = [msg, f"code={code}"]
        if request_id:
            details.append(f"request_id={request_id}")
        if http_status is not None:
            details.append(f"http_status={http_status}")
        super().__init__("; ".join(details))

    def as_dict(self) -> dict[str, Any]:
        """Return a presentation-safe structured error."""

        return {
            "code": self.code,
            "msg": self.msg,
            "request_id": self.request_id,
            "http_status": self.http_status,
            "response": self.response,
        }


def _stdlib_transport(request: Request, timeout: float) -> Any:
    return urlopen(request, timeout=timeout)


class AutoDLClient:
    """Synchronous client for the AutoDL endpoints used by the scheduler.

    Args:
        token: Raw developer token.  When omitted it is read lazily from
            ``AUTODL_TOKEN`` when a real request is made.
        base_url: Injectable API root; defaults to ``AUTODL_BASE_URL`` and then
            ``https://api.autodl.com``.
        timeout: Transport timeout in seconds.
        transport: Test seam accepting ``(urllib.request.Request, timeout)``.
        get_payload_mode: AutoDL documents Pro snapshot/status as GET requests
            with a JSON body.  ``"json"`` keeps that official default;
            ``"query"`` supports transports that require query parameters.
    """

    def __init__(
        self,
        token: str | None = None,
        *,
        base_url: str | None = None,
        timeout: float | None = None,
        transport: Transport | None = None,
        get_payload_mode: GetPayloadMode | None = None,
    ) -> None:
        if timeout is None:
            timeout = float(os.getenv("AUTODL_REQUEST_TIMEOUT_SECONDS", DEFAULT_TIMEOUT))
        if get_payload_mode is None:
            get_payload_mode = os.getenv("AUTODL_GET_PAYLOAD_MODE", "json")  # type: ignore[assignment]
        if get_payload_mode not in {"json", "query"}:
            raise ValueError("get_payload_mode must be 'json' or 'query'")
        if timeout <= 0:
            raise ValueError("timeout must be positive")

        self._token_override = token
        self.base_url = (base_url or os.getenv("AUTODL_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = float(timeout)
        self.get_payload_mode: GetPayloadMode = get_payload_mode
        self._transport = transport or _stdlib_transport

    def __repr__(self) -> str:
        configured = self._token_override is not None or bool(os.getenv("AUTODL_TOKEN"))
        return (
            f"{type(self).__name__}(base_url={self.base_url!r}, timeout={self.timeout!r}, "
            f"get_payload_mode={self.get_payload_mode!r}, token={'[configured]' if configured else '[missing]'})"
        )

    def _token(self) -> str:
        token = self._token_override if self._token_override is not None else os.getenv("AUTODL_TOKEN", "")
        if not token:
            raise AutoDLError(
                code="ConfigurationError",
                msg="AUTODL_TOKEN is required for an executed AutoDL request.",
            )
        return token

    @staticmethod
    def _json_bytes(body: Mapping[str, Any] | None) -> bytes | None:
        if body is None:
            return None
        return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def _url(self, path: str, query: Mapping[str, Any] | None = None) -> str:
        if not path.startswith("/"):
            raise ValueError("API path must begin with '/'")
        url = f"{self.base_url}{path}"
        if query:
            encoded = urlencode(
                [(key, item) for key, value in query.items() for item in (value if isinstance(value, (list, tuple)) else [value]) if item is not None],
                doseq=False,
            )
            if encoded:
                url = f"{url}?{encoded}"
        return url

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, Any] | None = None,
        query: Mapping[str, Any] | None = None,
        redact_response: bool = True,
    ) -> Any:
        token = self._token()
        payload = self._json_bytes(body)
        headers = {
            "Accept": "application/json",
            "Authorization": token,  # AutoDL expects the raw token, without Bearer.
            "User-Agent": "autodl-research-pilot/0.2",
        }
        if payload is not None:
            headers["Content-Type"] = "application/json"

        request = Request(
            self._url(path, query),
            data=payload,
            headers=headers,
            method=method.upper(),
        )

        try:
            response = self._transport(request, self.timeout)
            try:
                status = getattr(response, "status", getattr(response, "code", 200))
                raw = response.read()
            finally:
                close = getattr(response, "close", None)
                if close is not None:
                    close()
        except HTTPError as exc:
            try:
                status = exc.code
                raw = exc.read()
            finally:
                exc.close()
        except (URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise AutoDLError(
                code="TransportError",
                msg=redact_text(reason, secrets=(token,)),
            ) from None
        except AutoDLError:
            raise
        except Exception as exc:
            # An injected transport can fail with arbitrary exception types.
            raise AutoDLError(
                code="TransportError",
                msg=redact_text(exc, secrets=(token,)),
            ) from None

        return self._decode(raw, http_status=int(status), token=token, redact_response=redact_response)

    @staticmethod
    def _decode(raw: bytes | str, *, http_status: int, token: str, redact_response: bool) -> Any:
        try:
            text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            envelope = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise AutoDLError(
                code="InvalidResponse",
                msg="AutoDL returned a non-JSON response.",
                http_status=http_status,
            ) from None

        if not isinstance(envelope, Mapping):
            raise AutoDLError(
                code="InvalidResponse",
                msg="AutoDL returned a JSON value without an API envelope.",
                http_status=http_status,
                response=redact_known_values(envelope, secrets=(token,)),
            )

        code_value = envelope.get("code")
        code = str(code_value) if code_value is not None else "InvalidResponse"
        request_id_value = envelope.get("request_id")
        request_id = str(request_id_value) if request_id_value is not None else None
        msg_value = envelope.get("msg")
        msg = redact_text(msg_value or "AutoDL API request failed.", secrets=(token,))

        # Business success is determined by the envelope, not merely HTTP 2xx.
        if code_value != "Success":
            raise AutoDLError(
                code=code,
                msg=msg,
                request_id=request_id,
                http_status=http_status,
                response=redact_known_values(envelope, secrets=(token,)),
            )
        if not 200 <= http_status < 300:
            raise AutoDLError(
                code="HTTPError",
                msg=f"AutoDL returned HTTP {http_status}.",
                request_id=request_id,
                http_status=http_status,
                response=redact_known_values(envelope, secrets=(token,)),
            )

        data = redact_known_values(envelope.get("data"), secrets=(token,))
        return redact_secrets(data) if redact_response else data

    def _preview(self, operation: str, method: str, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        token = self._token_override if self._token_override is not None else os.getenv("AUTODL_TOKEN", "")
        safe_body = redact_secrets(redact_known_values(dict(body), secrets=(token,)))
        request_preview = {"method": method, "path": path, "body": safe_body}
        return {
            "ok": True,
            "preview": True,
            "executed": False,
            "confirmation_required": True,
            "operation": operation,
            # Flat fields keep CLI rendering simple; request_preview is useful
            # to MCP callers that want one structured request object.
            **request_preview,
            "request_preview": request_preview,
        }

    def _mutation(
        self,
        operation: str,
        path: str,
        body: Mapping[str, Any],
        *,
        confirm: bool,
        method: str = "POST",
    ) -> Any:
        method = method.upper()
        if confirm is not True:
            return self._preview(operation, method, path, body)
        return self._request(method, path, body=body)

    # Read-only endpoints -------------------------------------------------

    def wallet_balance(self) -> Any:
        value = self._request("POST", WALLET_BALANCE_PATH)
        if not isinstance(value, Mapping):
            return value
        result = dict(value)
        result["amount_unit"] = "milli-CNY"
        for field in ("assets", "accumulate", "voucher_balance"):
            amount = value.get(field)
            if isinstance(amount, (int, float)) and not isinstance(amount, bool):
                result[f"{field}_cny"] = amount / 1000
        return result

    def pro_list_instances(self, page_index: int = 1, page_size: int = 10) -> Any:
        return self._request(
            "POST",
            PRO_LIST_PATH,
            body={"page_index": page_index, "page_size": page_size},
        )

    def _pro_instance_get(self, path: str, instance_uuid: str, *, redact_response: bool = True) -> Any:
        params = {"instance_uuid": instance_uuid}
        if self.get_payload_mode == "query":
            return self._request("GET", path, query=params, redact_response=redact_response)
        return self._request("GET", path, body=params, redact_response=redact_response)

    def pro_instance_snapshot(
        self,
        instance_uuid: str,
        *,
        reveal_secrets: bool = False,
        include_credentials: bool | None = None,
    ) -> Any:
        if include_credentials is not None:
            reveal_secrets = include_credentials
        value = self._pro_instance_get(
            PRO_SNAPSHOT_PATH,
            instance_uuid,
            redact_response=not reveal_secrets,
        )
        if not isinstance(value, Mapping):
            return value
        # The current Pro snapshot documentation shows these raw price fields
        # but does not declare their unit.  Preserve the API values rather than
        # inventing a CNY conversion.
        return dict(value)

    def pro_instance_status(self, instance_uuid: str) -> Any:
        return self._pro_instance_get(PRO_STATUS_PATH, instance_uuid)

    def pro_list_private_images(self, page_index: int = 1, page_size: int = 10) -> Any:
        return self._request(
            "POST",
            PRO_PRIVATE_IMAGE_LIST_PATH,
            body={"page_index": page_index, "page_size": page_size},
        )

    def enterprise_gpu_stock(self, payload: Mapping[str, Any]) -> Any:
        return self._request("POST", ENTERPRISE_GPU_STOCK_PATH, body=dict(payload))

    def enterprise_list_private_images(
        self,
        page_index: int = 1,
        page_size: int = 10,
        *,
        offset: int | None = None,
    ) -> Any:
        body: dict[str, Any] = {"page_index": page_index, "page_size": page_size}
        if offset is not None:
            body["offset"] = offset
        return self._request("POST", ENTERPRISE_PRIVATE_IMAGE_LIST_PATH, body=body)

    def enterprise_list_deployments(
        self,
        page_index: int = 1,
        page_size: int = 10,
        *,
        name: str | None = None,
        status: str | None = None,
        deployment_uuid: str | None = None,
    ) -> Any:
        body: dict[str, Any] = {"page_index": page_index, "page_size": page_size}
        for key, value in (
            ("name", name),
            ("status", status),
            ("deployment_uuid", deployment_uuid),
        ):
            if value is not None:
                body[key] = value
        return self._request("POST", ENTERPRISE_DEPLOYMENT_LIST_PATH, body=body)

    def enterprise_list_containers(self, payload: Mapping[str, Any]) -> Any:
        value = self._request("POST", ENTERPRISE_CONTAINER_LIST_PATH, body=dict(payload))

        def annotate(item: Any) -> Any:
            if not isinstance(item, Mapping):
                return item
            result = dict(item)
            price = item.get("price")
            if isinstance(price, (int, float)) and not isinstance(price, bool):
                result["price_cny"] = price / 1000
                result["price_unit"] = "milli-CNY per hour"
            return result

        if isinstance(value, list):
            return [annotate(item) for item in value]
        if isinstance(value, Mapping):
            result = dict(value)
            if isinstance(value.get("list"), list):
                result["list"] = [annotate(item) for item in value["list"]]
            return result
        return value

    def enterprise_list_container_events(self, payload: Mapping[str, Any]) -> Any:
        return self._request(
            "POST",
            ENTERPRISE_CONTAINER_EVENT_LIST_PATH,
            body=dict(payload),
        )

    # Confirmation-gated endpoints --------------------------------------

    def pro_create_instance(
        self,
        payload: Mapping[str, Any] | None = None,
        *,
        confirm: bool = False,
        **fields: Any,
    ) -> Any:
        body = dict(payload or {})
        body.update(fields)
        return self._mutation("create Pro instance", PRO_CREATE_PATH, body, confirm=confirm)

    def pro_power_on(
        self,
        instance_uuid: str,
        *,
        start_command: str | None = None,
        confirm: bool = False,
    ) -> Any:
        body: dict[str, Any] = {"instance_uuid": instance_uuid, "payload": "gpu"}
        if start_command is not None:
            body["start_command"] = start_command
        return self._mutation("power on Pro instance", PRO_POWER_ON_PATH, body, confirm=confirm)

    def pro_power_off(self, instance_uuid: str, *, confirm: bool = False) -> Any:
        return self._mutation(
            "power off Pro instance",
            PRO_POWER_OFF_PATH,
            {"instance_uuid": instance_uuid},
            confirm=confirm,
        )

    def pro_release_instance(self, instance_uuid: str, *, confirm: bool = False) -> Any:
        return self._mutation(
            "release Pro instance",
            PRO_RELEASE_PATH,
            {"instance_uuid": instance_uuid},
            confirm=confirm,
        )

    def pro_save_image(
        self,
        instance_uuid: str,
        image_name: str,
        *,
        confirm: bool = False,
    ) -> Any:
        return self._mutation(
            "save Pro system disk as image",
            PRO_IMAGE_SAVE_PATH,
            {"instance_uuid": instance_uuid, "image_name": image_name},
            confirm=confirm,
        )

    def enterprise_create_deployment(
        self,
        payload: Mapping[str, Any],
        *,
        confirm: bool = False,
    ) -> Any:
        return self._mutation(
            "create enterprise deployment",
            ENTERPRISE_DEPLOYMENT_PATH,
            dict(payload),
            confirm=confirm,
            method="POST",
        )

    def enterprise_stop_deployment(
        self,
        deployment_uuid: str,
        *,
        confirm: bool = False,
    ) -> Any:
        return self._mutation(
            "stop enterprise deployment",
            ENTERPRISE_DEPLOYMENT_OPERATE_PATH,
            {"deployment_uuid": deployment_uuid, "operate": "stop"},
            confirm=confirm,
            method="PUT",
        )

    def enterprise_delete_deployment(
        self,
        deployment_uuid: str,
        *,
        confirm: bool = False,
    ) -> Any:
        return self._mutation(
            "delete enterprise deployment",
            ENTERPRISE_DEPLOYMENT_PATH,
            {"deployment_uuid": deployment_uuid},
            confirm=confirm,
            method="DELETE",
        )

    # Short aliases for CLI and MCP adapters -----------------------------

    list_instances = pro_list_instances
    create_instance = pro_create_instance
    instance_snapshot = pro_instance_snapshot
    get_snapshot = pro_instance_snapshot
    instance_status = pro_instance_status
    get_status = pro_instance_status
    power_on = pro_power_on
    power_off = pro_power_off
    release_instance = pro_release_instance
    release = pro_release_instance
    list_private_images = pro_list_private_images
    save_image = pro_save_image
    gpu_stock = enterprise_gpu_stock


# Compatibility with the capitalization used in some integrations.
AutodlClient = AutoDLClient
AutodlError = AutoDLError


__all__ = [
    "AutoDLClient",
    "AutoDLError",
    "AutodlClient",
    "AutodlError",
    "DEFAULT_BASE_URL",
    "ENTERPRISE_CONTAINER_EVENT_LIST_PATH",
    "ENTERPRISE_CONTAINER_LIST_PATH",
    "ENTERPRISE_DEPLOYMENT_LIST_PATH",
    "ENTERPRISE_DEPLOYMENT_OPERATE_PATH",
    "ENTERPRISE_DEPLOYMENT_PATH",
    "ENTERPRISE_GPU_STOCK_PATH",
    "ENTERPRISE_PRIVATE_IMAGE_LIST_PATH",
    "PRO_CREATE_PATH",
    "PRO_IMAGE_SAVE_PATH",
    "PRO_LIST_PATH",
    "PRO_POWER_OFF_PATH",
    "PRO_POWER_ON_PATH",
    "PRO_PRIVATE_IMAGE_LIST_PATH",
    "PRO_RELEASE_PATH",
    "PRO_SNAPSHOT_PATH",
    "PRO_STATUS_PATH",
    "REDACTED",
    "WALLET_BALANCE_PATH",
]
