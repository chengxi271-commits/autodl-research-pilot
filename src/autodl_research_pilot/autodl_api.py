"""Minimal AutoDL Developer API client for human-confirmed research rentals.

Only Python's standard library is used.  State-changing calls are confirmation
gated: their default result is a request preview, and they do not resolve a
token or invoke the transport until ``confirm=True``.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .credentials import TokenProvider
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
ENTERPRISE_CONTAINER_STOP_PATH = "/api/v1/dev/deployment/container/stop"
ENTERPRISE_DEPLOYMENT_OPERATE_PATH = "/api/v1/dev/deployment/operate"

GetPayloadMode = Literal["json", "query", "auto"]
ErrorCategory = Literal[
    "auth",
    "permission",
    "transient",
    "request-shape",
    "contract",
    "configuration",
]
Transport = Callable[[Request, float], Any]
Sleep = Callable[[float], None]
Backoff = Callable[[int], float]


_AUTH_CODES = {
    "authenticationerror",
    "authenticationfailed",
    "authorizefailed",
    "invalidtoken",
    "tokenexpired",
    "unauthenticated",
    "unauthorized",
}
_PERMISSION_CODES = {
    "accessdenied",
    "forbidden",
    "permissiondenied",
    "permissionerror",
}
_REQUEST_SHAPE_CODES = {
    "badrequest",
    "invalidargument",
    "invalidparameter",
    "methodnotallowed",
    "requestshapeerror",
    "unprocessableentity",
    "validationerror",
}


def _normalise_code(code: str) -> str:
    return "".join(character for character in code.lower() if character.isalnum())


def _classify_error(
    *, code: str, msg: str, http_status: int | None
) -> ErrorCategory:
    normalized = _normalise_code(code)
    message = msg.lower()

    if normalized == "configurationerror":
        return "configuration"
    if http_status == 401 or normalized in _AUTH_CODES or any(
        marker in message
        for marker in (
            "invalid token",
            "token expired",
            "unauthenticated",
            "unauthorized",
            "鉴权失败",
            "认证失败",
            "token无效",
            "token 无效",
        )
    ):
        return "auth"
    if http_status == 403 or normalized in _PERMISSION_CODES or any(
        marker in message
        for marker in (
            "access denied",
            "forbidden",
            "permission denied",
            "无当前资源访问权限",
            "无权限",
            "没有权限",
            "企业认证",
            "实名认证",
        )
    ):
        return "permission"
    if normalized == "transporterror" or http_status in {408, 429} or (
        http_status is not None and 500 <= http_status <= 599
    ):
        return "transient"
    if http_status in {400, 405, 422} or normalized in _REQUEST_SHAPE_CODES or any(
        marker in message
        for marker in (
            "request body",
            "request shape",
            "invalid argument",
            "invalid parameter",
            "method not allowed",
            "missing instance_uuid",
            "参数错误",
            "请求参数",
            "请求格式",
        )
    ):
        return "request-shape"
    return "contract"


def _suggested_action(category: ErrorCategory) -> str:
    return {
        "auth": (
            "Reload AUTODL_TOKEN or have a human replace the developer token "
            "from AutoDL account settings."
        ),
        "permission": (
            "Check AutoDL verification, product eligibility, and account or "
            "subaccount permission for this endpoint."
        ),
        "transient": (
            "Retry a read-only operation later; reconcile remote state before "
            "retrying a mutation."
        ),
        "request-shape": (
            "Check the documented HTTP method and request fields; Pro GET "
            "endpoints may use get_payload_mode='auto'."
        ),
        "contract": (
            "Check the current official AutoDL API contract and retain the "
            "request_id when contacting support."
        ),
        "configuration": (
            "Set AUTODL_TOKEN or provide token/token_provider before executing "
            "the request."
        ),
    }[category]


def _default_backoff(failed_attempt: int) -> float:
    return min(0.25 * (2 ** max(failed_attempt - 1, 0)), 2.0)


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
        category: ErrorCategory | None = None,
        retryable: bool | None = None,
        suggested_action: str | None = None,
        attempts: int = 1,
    ) -> None:
        self.code = code
        self.msg = msg
        self.request_id = request_id
        self.http_status = http_status
        self.status = http_status
        self.response = redact_secrets(response)
        self.category: ErrorCategory = category or _classify_error(
            code=code,
            msg=msg,
            http_status=http_status,
        )
        self.retryable = self.category == "transient" if retryable is None else retryable
        self.suggested_action = suggested_action or _suggested_action(self.category)
        self.attempts = attempts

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
            "category": self.category,
            "retryable": self.retryable,
            "suggested_action": self.suggested_action,
            "attempts": self.attempts,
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
            ``"query"`` supports transports that require query parameters;
            ``"auto"`` falls back to query parameters only after an explicit
            request-shape response.
        token_provider: Optional zero-argument provider resolved for every
            executed request.  An explicit ``token`` remains highest priority,
            followed by ``AUTODL_TOKEN``, then this provider.
        read_max_attempts: Maximum attempts for read-only endpoints.  Mutations
            always make exactly one transport attempt.
        sleep: Injectable delay function for retry tests.
        backoff: Injectable function mapping the failed attempt number to a
            delay in seconds.
    """

    def __init__(
        self,
        token: str | None = None,
        *,
        base_url: str | None = None,
        timeout: float | None = None,
        transport: Transport | None = None,
        get_payload_mode: GetPayloadMode | None = None,
        token_provider: TokenProvider | None = None,
        read_max_attempts: int = 3,
        sleep: Sleep | None = None,
        backoff: Backoff | None = None,
    ) -> None:
        if timeout is None:
            timeout = float(os.getenv("AUTODL_REQUEST_TIMEOUT_SECONDS", DEFAULT_TIMEOUT))
        if get_payload_mode is None:
            get_payload_mode = os.getenv("AUTODL_GET_PAYLOAD_MODE", "auto")  # type: ignore[assignment]
        if get_payload_mode not in {"json", "query", "auto"}:
            raise ValueError("get_payload_mode must be 'json', 'query', or 'auto'")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if read_max_attempts < 1:
            raise ValueError("read_max_attempts must be at least 1")

        self._token_override = token
        self.base_url = (base_url or os.getenv("AUTODL_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = float(timeout)
        self.get_payload_mode: GetPayloadMode = get_payload_mode
        self._transport = transport or _stdlib_transport
        self._token_provider = token_provider
        self.read_max_attempts = int(read_max_attempts)
        self._sleep = sleep or time.sleep
        self._backoff = backoff or _default_backoff

    def __repr__(self) -> str:
        configured = (
            self._token_override is not None
            or bool(os.getenv("AUTODL_TOKEN"))
            or self._token_provider is not None
        )
        return (
            f"{type(self).__name__}(base_url={self.base_url!r}, timeout={self.timeout!r}, "
            f"get_payload_mode={self.get_payload_mode!r}, token={'[configured]' if configured else '[missing]'})"
        )

    def _token(self) -> str:
        if self._token_override is not None:
            token = self._token_override
        else:
            token = os.getenv("AUTODL_TOKEN", "")
            if not token and self._token_provider is not None:
                try:
                    token = self._token_provider() or ""
                except AutoDLError:
                    raise
                except Exception:
                    raise AutoDLError(
                        code="ConfigurationError",
                        msg="The AutoDL token provider failed.",
                        attempts=0,
                    ) from None
        if not token:
            raise AutoDLError(
                code="ConfigurationError",
                msg="AUTODL_TOKEN is required for an executed AutoDL request.",
                attempts=0,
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
        read_only: bool = True,
    ) -> Any:
        max_attempts = self.read_max_attempts if read_only else 1
        for attempt in range(1, max_attempts + 1):
            try:
                token = self._token()
            except AutoDLError as error:
                error.attempts = max(error.attempts, attempt - 1)
                raise
            payload = self._json_bytes(body)
            headers = {
                "Accept": "application/json",
                "Authorization": token,  # AutoDL expects the raw token, without Bearer.
                "User-Agent": "autodl-research-pilot/0.3",
            }
            if payload is not None:
                headers["Content-Type"] = "application/json"

            request = Request(
                self._url(path, query),
                data=payload,
                headers=headers,
                method=method.upper(),
            )

            error: AutoDLError | None = None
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
                error = AutoDLError(
                    code="TransportError",
                    msg=redact_text(reason, secrets=(token,)),
                    category="transient",
                    retryable=read_only,
                    attempts=attempt,
                )
            except AutoDLError as exc:
                error = exc
                error.attempts = attempt
                if not read_only:
                    error.retryable = False
            except Exception as exc:
                # An injected transport can fail with arbitrary exception types.
                error = AutoDLError(
                    code="TransportError",
                    msg=redact_text(exc, secrets=(token,)),
                    category="transient",
                    retryable=read_only,
                    attempts=attempt,
                )
            if error is None:
                try:
                    return self._decode(
                        raw,
                        http_status=int(status),
                        token=token,
                        redact_response=redact_response,
                        retryable_transient=read_only,
                        attempts=attempt,
                    )
                except AutoDLError as exc:
                    error = exc

            assert error is not None
            if read_only and error.retryable and attempt < max_attempts:
                self._sleep(max(0.0, float(self._backoff(attempt))))
                continue
            raise error

        raise AssertionError("unreachable")

    @staticmethod
    def _decode(
        raw: bytes | str,
        *,
        http_status: int,
        token: str,
        redact_response: bool,
        retryable_transient: bool,
        attempts: int,
    ) -> Any:
        try:
            text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            envelope = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise AutoDLError(
                code="InvalidResponse",
                msg="AutoDL returned a non-JSON response.",
                http_status=http_status,
                retryable=(
                    retryable_transient
                    if http_status in {408, 429} or 500 <= http_status <= 599
                    else False
                ),
                attempts=attempts,
            ) from None

        if not isinstance(envelope, Mapping):
            raise AutoDLError(
                code="InvalidResponse",
                msg="AutoDL returned a JSON value without an API envelope.",
                http_status=http_status,
                response=redact_known_values(envelope, secrets=(token,)),
                retryable=(
                    retryable_transient
                    if http_status in {408, 429} or 500 <= http_status <= 599
                    else False
                ),
                attempts=attempts,
            )

        code_value = envelope.get("code")
        code = str(code_value) if code_value is not None else "InvalidResponse"
        request_id_value = envelope.get("request_id")
        request_id = str(request_id_value) if request_id_value is not None else None
        msg_value = envelope.get("msg")
        msg = redact_text(msg_value or "AutoDL API request failed.", secrets=(token,))

        # Business success is determined by the envelope, not merely HTTP 2xx.
        if code_value != "Success":
            category = _classify_error(
                code=code,
                msg=msg,
                http_status=http_status,
            )
            raise AutoDLError(
                code=code,
                msg=msg,
                request_id=request_id,
                http_status=http_status,
                response=redact_known_values(envelope, secrets=(token,)),
                category=category,
                retryable=retryable_transient and category == "transient",
                attempts=attempts,
            )
        if not 200 <= http_status < 300:
            raise AutoDLError(
                code="HTTPError",
                msg=f"AutoDL returned HTTP {http_status}.",
                request_id=request_id,
                http_status=http_status,
                response=redact_known_values(envelope, secrets=(token,)),
                retryable=(
                    retryable_transient
                    if http_status in {408, 429} or 500 <= http_status <= 599
                    else False
                ),
                attempts=attempts,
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
        return self._request(method, path, body=body, read_only=False)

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
        if self.get_payload_mode == "json":
            return self._request("GET", path, body=params, redact_response=redact_response)
        try:
            return self._request("GET", path, body=params, redact_response=redact_response)
        except AutoDLError as first_error:
            if first_error.category != "request-shape":
                raise
            try:
                return self._request("GET", path, query=params, redact_response=redact_response)
            except AutoDLError as second_error:
                second_error.attempts += first_error.attempts
                raise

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

    def enterprise_list_containers(
        self,
        payload: Mapping[str, Any],
        *,
        reveal_secrets: bool = False,
    ) -> Any:
        value = self._request(
            "POST",
            ENTERPRISE_CONTAINER_LIST_PATH,
            body=dict(payload),
            redact_response=not reveal_secrets,
        )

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

    def enterprise_stop_container(
        self,
        deployment_container_uuid: str,
        *,
        decrease_one_replica_num: bool | None = None,
        no_cache: bool | None = None,
        cmd_before_shutdown: str | None = None,
        confirm: bool = False,
    ) -> Any:
        body: dict[str, Any] = {
            "deployment_container_uuid": deployment_container_uuid,
        }
        if decrease_one_replica_num is not None:
            body["decrease_one_replica_num"] = decrease_one_replica_num
        if no_cache is not None:
            body["no_cache"] = no_cache
        if cmd_before_shutdown is not None:
            body["cmd_before_shutdown"] = cmd_before_shutdown
        return self._mutation(
            "stop enterprise container",
            ENTERPRISE_CONTAINER_STOP_PATH,
            body,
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
    "ENTERPRISE_CONTAINER_STOP_PATH",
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
