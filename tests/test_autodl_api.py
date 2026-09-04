from __future__ import annotations

import json
import os
import sys
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from autodl_research_pilot.autodl_api import (  # noqa: E402
    AutoDLClient,
    AutoDLError,
    ENTERPRISE_CONTAINER_EVENT_LIST_PATH,
    ENTERPRISE_CONTAINER_LIST_PATH,
    ENTERPRISE_CONTAINER_STOP_PATH,
    ENTERPRISE_DEPLOYMENT_LIST_PATH,
    ENTERPRISE_DEPLOYMENT_OPERATE_PATH,
    ENTERPRISE_DEPLOYMENT_PATH,
    ENTERPRISE_GPU_STOCK_PATH,
    ENTERPRISE_PRIVATE_IMAGE_LIST_PATH,
    PRO_CREATE_PATH,
    PRO_IMAGE_SAVE_PATH,
    PRO_LIST_PATH,
    PRO_POWER_OFF_PATH,
    PRO_POWER_ON_PATH,
    PRO_PRIVATE_IMAGE_LIST_PATH,
    PRO_RELEASE_PATH,
    PRO_SNAPSHOT_PATH,
    PRO_STATUS_PATH,
    WALLET_BALANCE_PATH,
)
from autodl_research_pilot.redaction import REDACTED  # noqa: E402


class FakeResponse:
    def __init__(self, payload: object, status: int = 200) -> None:
        self.status = status
        self.payload = payload
        self.closed = False

    def read(self) -> bytes:
        if isinstance(self.payload, bytes):
            return self.payload
        return json.dumps(self.payload).encode("utf-8")

    def close(self) -> None:
        self.closed = True


class RecordingTransport:
    def __init__(self, payloads: list[object] | None = None) -> None:
        self.payloads = list(payloads or [])
        self.calls: list[tuple[object, float]] = []

    def __call__(self, request: object, timeout: float) -> FakeResponse:
        self.calls.append((request, timeout))
        payload = self.payloads.pop(0) if self.payloads else success(None)
        if isinstance(payload, BaseException):
            raise payload
        if isinstance(payload, FakeResponse):
            return payload
        return FakeResponse(payload)


def success(data: object) -> dict[str, object]:
    return {"code": "Success", "msg": "", "request_id": "req-ok", "data": data}


def request_body(request: object) -> object:
    data = getattr(request, "data")
    return None if data is None else json.loads(data.decode("utf-8"))


class AutoDLClientTests(unittest.TestCase):
    def test_wallet_uses_injected_base_url_and_raw_authorization(self) -> None:
        transport = RecordingTransport(
            [success({"assets": 1234, "accumulate": 2000, "voucher_balance": 500})]
        )
        with patch.dict(os.environ, {"AUTODL_TOKEN": "raw-token"}, clear=True):
            client = AutoDLClient(base_url="https://example.invalid/root", transport=transport)
            self.assertEqual(
                client.wallet_balance(),
                {
                    "assets": 1234,
                    "accumulate": 2000,
                    "voucher_balance": 500,
                    "amount_unit": "milli-CNY",
                    "assets_cny": 1.234,
                    "accumulate_cny": 2.0,
                    "voucher_balance_cny": 0.5,
                },
            )

        request, timeout = transport.calls[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(urlsplit(request.full_url).path, "/root" + WALLET_BALANCE_PATH)
        self.assertIsNone(request_body(request))
        self.assertEqual(request.get_header("Authorization"), "raw-token")
        self.assertEqual(request.get_header("User-agent"), "autodl-research-pilot/0.3")
        self.assertNotIn("Bearer", request.get_header("Authorization"))
        self.assertEqual(timeout, 20.0)
        self.assertNotIn("raw-token", repr(client))

    def test_timeout_and_get_payload_mode_can_come_from_environment(self) -> None:
        with patch.dict(
            os.environ,
            {
                "AUTODL_REQUEST_TIMEOUT_SECONDS": "3.5",
                "AUTODL_GET_PAYLOAD_MODE": "query",
            },
            clear=True,
        ):
            client = AutoDLClient(token="TOKEN", transport=RecordingTransport())

        self.assertEqual(client.timeout, 3.5)
        self.assertEqual(client.get_payload_mode, "query")

    def test_endpoint_methods_paths_and_bodies(self) -> None:
        transport = RecordingTransport([success(None) for _ in range(18)])
        client = AutoDLClient("TOKEN", base_url="https://api.test", transport=transport)

        client.pro_list_instances(2, 25)
        client.pro_create_instance({"gpu_spec_uuid": "5090-p", "req_gpu_amount": 1}, confirm=True)
        client.pro_instance_snapshot("pro-one")
        client.pro_instance_status("pro-one")
        client.pro_power_on("pro-one", start_command="python train.py", confirm=True)
        client.pro_power_off("pro-one", confirm=True)
        client.pro_release_instance("pro-one", confirm=True)
        client.pro_list_private_images(3, 5)
        client.pro_save_image("pro-one", "research-env", confirm=True)
        client.enterprise_gpu_stock({"region_sign": "westDC2", "gpu_name_set": ["RTX 5090"]})
        client.enterprise_list_private_images(4, 20, offset=60)
        client.enterprise_list_deployments(
            2,
            30,
            name="research-job",
            status="running",
            deployment_uuid="deployment-one",
        )
        client.enterprise_list_containers(
            {
                "deployment_uuid": "deployment-one",
                "status": ["running"],
                "page_index": 1,
                "page_size": 10,
            }
        )
        client.enterprise_list_container_events(
            {
                "deployment_uuid": "deployment-one",
                "page_index": 1,
                "page_size": 10,
                "offset": 0,
            }
        )
        client.enterprise_create_deployment(
            {"name": "research-job", "deployment_type": "Container"},
            confirm=True,
        )
        client.enterprise_stop_deployment("deployment-one", confirm=True)
        client.enterprise_stop_container(
            "container-one",
            decrease_one_replica_num=True,
            no_cache=True,
            cmd_before_shutdown="touch /root/autodl-fs/stopped",
            confirm=True,
        )
        client.enterprise_delete_deployment("deployment-one", confirm=True)

        expected = [
            ("POST", PRO_LIST_PATH, {"page_index": 2, "page_size": 25}),
            ("POST", PRO_CREATE_PATH, {"gpu_spec_uuid": "5090-p", "req_gpu_amount": 1}),
            ("GET", PRO_SNAPSHOT_PATH, {"instance_uuid": "pro-one"}),
            ("GET", PRO_STATUS_PATH, {"instance_uuid": "pro-one"}),
            (
                "POST",
                PRO_POWER_ON_PATH,
                {"instance_uuid": "pro-one", "payload": "gpu", "start_command": "python train.py"},
            ),
            ("POST", PRO_POWER_OFF_PATH, {"instance_uuid": "pro-one"}),
            ("POST", PRO_RELEASE_PATH, {"instance_uuid": "pro-one"}),
            ("POST", PRO_PRIVATE_IMAGE_LIST_PATH, {"page_index": 3, "page_size": 5}),
            (
                "POST",
                PRO_IMAGE_SAVE_PATH,
                {"instance_uuid": "pro-one", "image_name": "research-env"},
            ),
            (
                "POST",
                ENTERPRISE_GPU_STOCK_PATH,
                {"region_sign": "westDC2", "gpu_name_set": ["RTX 5090"]},
            ),
            (
                "POST",
                ENTERPRISE_PRIVATE_IMAGE_LIST_PATH,
                {"page_index": 4, "page_size": 20, "offset": 60},
            ),
            (
                "POST",
                ENTERPRISE_DEPLOYMENT_LIST_PATH,
                {
                    "page_index": 2,
                    "page_size": 30,
                    "name": "research-job",
                    "status": "running",
                    "deployment_uuid": "deployment-one",
                },
            ),
            (
                "POST",
                ENTERPRISE_CONTAINER_LIST_PATH,
                {
                    "deployment_uuid": "deployment-one",
                    "status": ["running"],
                    "page_index": 1,
                    "page_size": 10,
                },
            ),
            (
                "POST",
                ENTERPRISE_CONTAINER_EVENT_LIST_PATH,
                {
                    "deployment_uuid": "deployment-one",
                    "page_index": 1,
                    "page_size": 10,
                    "offset": 0,
                },
            ),
            (
                "POST",
                ENTERPRISE_DEPLOYMENT_PATH,
                {"name": "research-job", "deployment_type": "Container"},
            ),
            (
                "PUT",
                ENTERPRISE_DEPLOYMENT_OPERATE_PATH,
                {"deployment_uuid": "deployment-one", "operate": "stop"},
            ),
            (
                "PUT",
                ENTERPRISE_CONTAINER_STOP_PATH,
                {
                    "deployment_container_uuid": "container-one",
                    "decrease_one_replica_num": True,
                    "no_cache": True,
                    "cmd_before_shutdown": "touch /root/autodl-fs/stopped",
                },
            ),
            (
                "DELETE",
                ENTERPRISE_DEPLOYMENT_PATH,
                {"deployment_uuid": "deployment-one"},
            ),
        ]
        observed = [
            (request.get_method(), urlsplit(request.full_url).path, request_body(request))
            for request, _ in transport.calls
        ]
        self.assertEqual(observed, expected)

    def test_each_mutation_previews_by_default_with_zero_network_calls(self) -> None:
        transport = RecordingTransport()
        with patch.dict(os.environ, {}, clear=True):
            client = AutoDLClient(transport=transport)
            previews = [
                client.pro_create_instance({"image_uuid": "image-a", "token": "body-secret"}),
                client.pro_power_on("pro-one"),
                client.pro_power_off("pro-one"),
                client.pro_release_instance("pro-one"),
                client.pro_save_image("pro-one", "research-env"),
                client.enterprise_create_deployment(
                    {"name": "research-job", "deployment_type": "Container"}
                ),
                client.enterprise_stop_deployment("deployment-one"),
                client.enterprise_stop_container("container-one", no_cache=True),
                client.enterprise_delete_deployment("deployment-one"),
            ]

        self.assertEqual(transport.calls, [])
        expected_methods = [
            "POST",
            "POST",
            "POST",
            "POST",
            "POST",
            "POST",
            "PUT",
            "PUT",
            "DELETE",
        ]
        for preview, expected_method in zip(previews, expected_methods, strict=True):
            self.assertTrue(preview["preview"])
            self.assertFalse(preview["executed"])
            self.assertTrue(preview["confirmation_required"])
            self.assertEqual(preview["method"], expected_method)
            self.assertNotIn("Authorization", preview)
        self.assertEqual(previews[0]["body"]["token"], REDACTED)
        self.assertEqual(previews[-3]["path"], ENTERPRISE_DEPLOYMENT_OPERATE_PATH)
        self.assertEqual(
            previews[-3]["body"],
            {"deployment_uuid": "deployment-one", "operate": "stop"},
        )
        self.assertEqual(previews[-2]["path"], ENTERPRISE_CONTAINER_STOP_PATH)
        self.assertEqual(
            previews[-2]["body"],
            {"deployment_container_uuid": "container-one", "no_cache": True},
        )

    def test_query_mode_is_available_but_json_body_is_default(self) -> None:
        transport = RecordingTransport([success({"status": "running"}), success({"uuid": "pro-one"})])
        client = AutoDLClient(
            "TOKEN",
            base_url="https://api.test",
            transport=transport,
            get_payload_mode="query",
        )
        client.pro_instance_status("pro one")
        client.pro_instance_snapshot("pro/two")

        for request, _ in transport.calls:
            self.assertIsNone(request_body(request))
        first_query = parse_qs(urlsplit(transport.calls[0][0].full_url).query)
        second_query = parse_qs(urlsplit(transport.calls[1][0].full_url).query)
        self.assertEqual(first_query, {"instance_uuid": ["pro one"]})
        self.assertEqual(second_query, {"instance_uuid": ["pro/two"]})

    def test_container_price_uses_its_documented_milli_cny_unit(self) -> None:
        transport = RecordingTransport(
            [success({"list": [{"uuid": "container-1", "price": 2350}]})]
        )
        client = AutoDLClient("TOKEN", transport=transport)

        result = client.enterprise_list_containers(
            {"deployment_uuid": "deployment-one", "page_index": 1, "page_size": 10}
        )

        self.assertEqual(result["list"][0]["price"], 2350)
        self.assertEqual(result["list"][0]["price_cny"], 2.35)
        self.assertEqual(result["list"][0]["price_unit"], "milli-CNY per hour")

    def test_container_credentials_are_redacted_unless_explicitly_revealed(self) -> None:
        containers = {
            "list": [
                {
                    "uuid": "container-1",
                    "price": 2350,
                    "info": {"root_password": "remote-secret", "ssh_command": "ssh HOST"},
                }
            ]
        }
        transport = RecordingTransport([success(containers), success(containers)])
        client = AutoDLClient("TOKEN", transport=transport)

        safe = client.enterprise_list_containers({"deployment_uuid": "deployment-one"})
        revealed = client.enterprise_list_containers(
            {"deployment_uuid": "deployment-one"}, reveal_secrets=True
        )

        self.assertEqual(safe["list"][0]["info"]["root_password"], REDACTED)
        self.assertEqual(revealed["list"][0]["info"]["root_password"], "remote-secret")
        self.assertEqual(revealed["list"][0]["price_cny"], 2.35)

    def test_api_error_keeps_code_message_and_request_id_without_token(self) -> None:
        token = "developer-secret"
        transport = RecordingTransport(
            [
                {
                    "code": "PermissionDenied",
                    "msg": f"invalid credential {token}",
                    "request_id": "req-denied",
                    "data": {"token": token, "detail": f"echo {token}"},
                }
            ]
        )
        client = AutoDLClient(token, transport=transport)

        with self.assertRaises(AutoDLError) as caught:
            client.wallet_balance()
        error = caught.exception
        self.assertEqual(error.code, "PermissionDenied")
        self.assertEqual(error.category, "permission")
        self.assertFalse(error.retryable)
        self.assertEqual(error.attempts, 1)
        self.assertIn("subaccount", error.suggested_action)
        self.assertEqual(error.request_id, "req-denied")
        self.assertIn(REDACTED, error.msg)
        self.assertNotIn(token, str(error))
        self.assertNotIn(token, json.dumps(error.as_dict()))

    def test_snapshot_credentials_are_recursively_redacted_by_default(self) -> None:
        snapshot = {
            "uuid": "pro-one",
            "payg_price": 1250,
            "origin_pay_price": 2000,
            "root_password": "root-secret",
            "connection": {
                "jupyter_token": "jupyter-secret",
                "nodes": [{"ssh_password": "ssh-secret", "host": "example"}],
            },
            "API-TOKEN": "api-secret",
        }
        transport = RecordingTransport([success(snapshot), success(snapshot)])
        client = AutoDLClient("developer-token", transport=transport)

        safe = client.pro_instance_snapshot("pro-one")
        revealed = client.pro_instance_snapshot("pro-one", reveal_secrets=True)

        self.assertEqual(safe["root_password"], REDACTED)
        self.assertEqual(safe["connection"]["jupyter_token"], REDACTED)
        self.assertEqual(safe["connection"]["nodes"][0]["ssh_password"], REDACTED)
        self.assertEqual(safe["API-TOKEN"], REDACTED)
        self.assertEqual(safe["connection"]["nodes"][0]["host"], "example")
        self.assertEqual(safe["payg_price"], 1250)
        self.assertEqual(safe["origin_pay_price"], 2000)
        self.assertNotIn("payg_price_cny", safe)
        self.assertNotIn("price_unit", safe)
        self.assertEqual(revealed["root_password"], "root-secret")
        self.assertEqual(revealed["connection"]["jupyter_token"], "jupyter-secret")

    def test_transport_exception_cannot_echo_developer_token(self) -> None:
        token = "transport-secret"

        def failing_transport(request: object, timeout: float) -> object:
            raise RuntimeError(f"failed with header {request.get_header('Authorization')}")

        client = AutoDLClient(
            token,
            transport=failing_transport,
            read_max_attempts=1,
            sleep=lambda _: None,
        )
        with self.assertRaises(AutoDLError) as caught:
            client.wallet_balance()
        self.assertEqual(caught.exception.code, "TransportError")
        self.assertEqual(caught.exception.category, "transient")
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(caught.exception.attempts, 1)
        self.assertNotIn(token, str(caught.exception))
        self.assertIn(REDACTED, str(caught.exception))

    def test_missing_token_is_deferred_until_execution(self) -> None:
        transport = RecordingTransport()
        with patch.dict(os.environ, {}, clear=True):
            client = AutoDLClient(transport=transport)
            client.pro_power_off("pro-one")  # preview succeeds without credentials
            with self.assertRaises(AutoDLError) as caught:
                client.wallet_balance()
        self.assertEqual(caught.exception.code, "ConfigurationError")
        self.assertEqual(caught.exception.category, "configuration")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.attempts, 0)
        self.assertEqual(transport.calls, [])

    def test_read_only_requests_retry_transport_and_retryable_http_statuses(self) -> None:
        sleeps: list[float] = []
        transport = RecordingTransport(
            [
                URLError("temporary DNS failure"),
                FakeResponse({"code": "Busy", "msg": "try later", "data": None}, 503),
                success({"list": []}),
            ]
        )
        tokens = iter(["token-1", "token-2", "token-3"])
        client = AutoDLClient(
            token_provider=lambda: next(tokens),
            transport=transport,
            read_max_attempts=3,
            sleep=sleeps.append,
            backoff=lambda failed_attempt: failed_attempt / 10,
        )

        with patch.dict(os.environ, {}, clear=True):
            result = client.pro_list_instances()

        self.assertEqual(result, {"list": []})
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(sleeps, [0.1, 0.2])
        self.assertEqual(
            [call[0].get_header("Authorization") for call in transport.calls],
            ["token-1", "token-2", "token-3"],
        )

    def test_read_only_retry_exhaustion_reports_attempt_count(self) -> None:
        for status in (408, 429, 500):
            with self.subTest(status=status):
                transport = RecordingTransport(
                    [
                        FakeResponse({"code": "Busy", "msg": "later", "data": None}, status),
                        FakeResponse({"code": "Busy", "msg": "later", "data": None}, status),
                    ]
                )
                client = AutoDLClient(
                    "TOKEN",
                    transport=transport,
                    read_max_attempts=2,
                    sleep=lambda _: None,
                    backoff=lambda _: 0,
                )
                with self.assertRaises(AutoDLError) as caught:
                    client.wallet_balance()
                self.assertEqual(caught.exception.category, "transient")
                self.assertTrue(caught.exception.retryable)
                self.assertEqual(caught.exception.attempts, 2)
                self.assertEqual(len(transport.calls), 2)

    def test_http_error_response_is_decoded_and_retried(self) -> None:
        payload = json.dumps(
            {"code": "ServiceUnavailable", "msg": "temporary", "data": None}
        ).encode("utf-8")
        http_error = HTTPError(
            "https://api.autodl.com/test",
            503,
            "Service Unavailable",
            {},
            BytesIO(payload),
        )
        transport = RecordingTransport([http_error, success({"assets": 0})])
        client = AutoDLClient(
            "TOKEN",
            transport=transport,
            sleep=lambda _: None,
            backoff=lambda _: 0,
        )

        result = client.wallet_balance()

        self.assertEqual(result["assets"], 0)
        self.assertEqual(len(transport.calls), 2)

    def test_mutation_transport_failure_is_never_automatically_retried(self) -> None:
        transport = RecordingTransport([URLError("connection reset"), success(None)])
        client = AutoDLClient(
            "TOKEN",
            transport=transport,
            read_max_attempts=5,
            sleep=lambda _: self.fail("mutation must not sleep for retry"),
        )

        with self.assertRaises(AutoDLError) as caught:
            client.enterprise_stop_container("container-one", confirm=True)

        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(caught.exception.category, "transient")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.attempts, 1)

    def test_mutation_non_envelope_503_is_not_marked_safe_to_retry(self) -> None:
        transport = RecordingTransport([FakeResponse(["upstream unavailable"], 503)])
        client = AutoDLClient("TOKEN", transport=transport, sleep=lambda _: None)

        with self.assertRaises(AutoDLError) as caught:
            client.enterprise_create_deployment({"name": "run"}, confirm=True)

        self.assertEqual(caught.exception.category, "transient")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(len(transport.calls), 1)

    def test_auto_get_mode_falls_back_from_json_body_only_on_request_shape(self) -> None:
        transport = RecordingTransport(
            [
                FakeResponse(
                    {"code": "BadRequest", "msg": "request body not supported", "data": None},
                    400,
                ),
                success("running"),
            ]
        )
        client = AutoDLClient(
            "TOKEN",
            transport=transport,
            get_payload_mode="auto",
            sleep=lambda _: None,
        )

        self.assertEqual(client.pro_instance_status("pro one"), "running")
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(request_body(transport.calls[0][0]), {"instance_uuid": "pro one"})
        self.assertIsNone(request_body(transport.calls[1][0]))
        self.assertEqual(
            parse_qs(urlsplit(transport.calls[1][0].full_url).query),
            {"instance_uuid": ["pro one"]},
        )

    def test_auto_get_mode_does_not_fallback_for_auth_or_permission(self) -> None:
        failures = [
            FakeResponse(
                {"code": "AuthorizeFailed", "msg": "", "data": None}, 200
            ),
            FakeResponse({"code": "Unauthorized", "msg": "invalid token", "data": None}, 401),
            FakeResponse(
                {"code": "PermissionDenied", "msg": "无当前资源访问权限", "data": None},
                403,
            ),
            FakeResponse(
                {"code": "BadRequest", "msg": "无当前资源访问权限", "data": None},
                400,
            ),
        ]
        for response, expected_category in zip(
            failures, ("auth", "auth", "permission", "permission"), strict=True
        ):
            with self.subTest(category=expected_category):
                transport = RecordingTransport([response, success("running")])
                client = AutoDLClient(
                    "TOKEN",
                    transport=transport,
                    get_payload_mode="auto",
                    sleep=lambda _: None,
                )
                with self.assertRaises(AutoDLError) as caught:
                    client.pro_instance_status("pro-one")
                self.assertEqual(caught.exception.category, expected_category)
                self.assertEqual(len(transport.calls), 1)

    def test_authorize_failed_business_code_beats_generic_http_500_retry(self) -> None:
        transport = RecordingTransport(
            [
                FakeResponse(
                    {"code": "AuthorizeFailed", "msg": "authorization rejected", "data": None},
                    500,
                ),
                success({"assets": 0}),
            ]
        )
        client = AutoDLClient("TOKEN", transport=transport, sleep=lambda _: None)

        with self.assertRaises(AutoDLError) as caught:
            client.wallet_balance()

        self.assertEqual(caught.exception.category, "auth")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(len(transport.calls), 1)

    def test_default_auto_mode_uses_documented_json_body_first(self) -> None:
        transport = RecordingTransport([success("running")])
        client = AutoDLClient("TOKEN", transport=transport)

        self.assertEqual(client.get_payload_mode, "auto")
        self.assertEqual(client.pro_instance_status("pro-one"), "running")
        self.assertEqual(
            request_body(transport.calls[0][0]), {"instance_uuid": "pro-one"}
        )

    def test_token_provider_is_lazy_and_environment_precedes_provider(self) -> None:
        provided = iter(["provider-one", "provider-two"])
        provider_calls: list[None] = []

        def provider() -> str:
            provider_calls.append(None)
            return next(provided)

        transport = RecordingTransport([success(None), success(None), success(None)])
        client = AutoDLClient(token_provider=provider, transport=transport)
        self.assertEqual(provider_calls, [])

        with patch.dict(os.environ, {}, clear=True):
            client.wallet_balance()
            client.wallet_balance()
        with patch.dict(os.environ, {"AUTODL_TOKEN": "environment-token"}, clear=True):
            client.wallet_balance()

        self.assertEqual(len(provider_calls), 2)
        self.assertEqual(
            [call[0].get_header("Authorization") for call in transport.calls],
            ["provider-one", "provider-two", "environment-token"],
        )

    def test_non_json_response_is_contract_error(self) -> None:
        transport = RecordingTransport([FakeResponse(b"not json", 200)])
        client = AutoDLClient("TOKEN", transport=transport, sleep=lambda _: None)
        with self.assertRaises(AutoDLError) as caught:
            client.wallet_balance()
        self.assertEqual(caught.exception.category, "contract")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.attempts, 1)


if __name__ == "__main__":
    unittest.main()
