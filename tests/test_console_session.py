from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from autodl_research_pilot.console_session import (  # noqa: E402
    CONTRACT,
    SYSTEM_DISK_CHANGE_PATH,
    SYSTEM_DISK_PREVIEW_PATH,
    AutoDLConsoleSessionClient,
    ConsoleResponse,
    ConsoleSessionError,
)
from autodl_research_pilot.redaction import REDACTED  # noqa: E402


class RecordingTransport:
    def __init__(self, payloads: list[object] | None = None) -> None:
        self.payloads = list(payloads or [])
        self.calls: list[tuple[str, str, dict[str, str], object, float]] = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers), body, timeout))
        payload = self.payloads.pop(0) if self.payloads else {"code": "Success", "data": {}}
        if isinstance(payload, BaseException):
            raise payload
        if isinstance(payload, ConsoleResponse):
            return payload
        return ConsoleResponse(200, payload)


def success(data):
    return {"code": "Success", "msg": "", "data": data}


class ConsoleSessionTests(unittest.TestCase):
    def client(self, transport: RecordingTransport, **kwargs):
        return AutoDLConsoleSessionClient(
            authorization="BROWSER_SESSION_SECRET",
            app_version="APP_VERSION_VALUE",
            base_url="https://console.example",
            enabled=True,
            transport=transport,
            **kwargs,
        )

    def test_contract_is_opt_in_and_preview_does_not_resolve_credentials(self) -> None:
        calls = []

        def provider():
            calls.append(True)
            return "SECRET"

        client = AutoDLConsoleSessionClient(
            authorization_provider=provider,
            app_version_provider=lambda: "VERSION",
            base_url="https://console.example",
        )
        preview = client.pro_power_off("pro-one")
        self.assertEqual(preview["contract"], "undocumented_console_compatibility")
        self.assertEqual(preview["contract"], CONTRACT)
        self.assertTrue(preview["preview"])
        self.assertEqual(calls, [])
        with self.assertRaisesRegex(ConsoleSessionError, "disabled"):
            client.pro_list_instances()
        self.assertEqual(calls, [])

    def test_list_route_headers_and_safe_default(self) -> None:
        transport = RecordingTransport(
            [
                success(
                    {
                        "list": [
                            {
                                "uuid": "pro-one",
                                "proxy_host": "HOST",
                                "ssh_port": 1234,
                                "root_password": "REMOTE_PASSWORD",
                            }
                        ]
                    }
                )
            ]
        )
        client = self.client(transport)
        result = client.pro_list_instances()
        self.assertEqual(result["list"][0]["root_password"], REDACTED)
        method, url, headers, body, timeout = transport.calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://console.example/api/v1/instance/pro")
        self.assertEqual(headers["Authorization"], "BROWSER_SESSION_SECRET")
        self.assertEqual(headers["AppVersion"], "APP_VERSION_VALUE")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["size"], 100)
        self.assertEqual(timeout, 30.0)
        self.assertNotIn("BROWSER_SESSION_SECRET", repr(client))

    def test_instance_snapshot_reveals_only_on_explicit_request(self) -> None:
        row = {
            "uuid": "pro-one",
            "proxy_host": "HOST",
            "ssh_port": 1234,
            "root_password": "REMOTE_PASSWORD",
        }
        safe_client = self.client(RecordingTransport([success({"list": [row]})]))
        safe = safe_client.pro_instance_snapshot("pro-one")
        self.assertEqual(safe["root_password"], REDACTED)

        raw_client = self.client(RecordingTransport([success({"list": [row]})]))
        raw = raw_client.pro_instance_snapshot("pro-one", reveal_secrets=True)
        self.assertEqual(raw["root_password"], "REMOTE_PASSWORD")

    def test_hardware_snapshot_and_sub_user_routes(self) -> None:
        transport = RecordingTransport([success({"gpu": "RTX"}), success({"status": "ok"})])
        client = self.client(transport, sub_user=True)
        self.assertEqual(client.pro_hardware_snapshot("pro-one"), {"gpu": "RTX"})
        method, url, _headers, body, _timeout = transport.calls[0]
        self.assertEqual(method, "GET")
        self.assertIsNone(body)
        self.assertEqual(urlsplit(url).path, "/api/v1/sub_user/instance/pro/snapshot")
        self.assertEqual(parse_qs(urlsplit(url).query), {"instance_uuid": ["pro-one"]})
        client.pro_power_on("pro-one", confirm=True)
        self.assertEqual(
            transport.calls[1][1],
            "https://console.example/api/v1/sub_user/instance/pro/power_on",
        )
        self.assertEqual(transport.calls[1][3], {"instance_uuid": "pro-one", "payload": ""})

    def test_mutations_are_preview_first(self) -> None:
        transport = RecordingTransport([success({"status": "ok"})])
        client = self.client(transport)
        preview = client.pro_power_off("pro-one")
        self.assertTrue(preview["confirmation_required"])
        self.assertEqual(transport.calls, [])
        client.pro_power_off("pro-one", confirm=True)
        self.assertEqual(transport.calls[0][1], "https://console.example/api/v1/instance/pro/power_off")

    def test_disk_preview_and_confirmed_apply_use_observed_routes_and_bytes(self) -> None:
        transport = RecordingTransport(
            [success({"deal_daily_price": 123}), success({"status": "ok"})]
        )
        client = self.client(transport)
        quote = client.pro_system_disk_expand_preview("pro-one", change_size_gib=100)
        self.assertEqual(quote, {"deal_daily_price": 123})
        self.assertEqual(urlsplit(transport.calls[0][1]).path, SYSTEM_DISK_PREVIEW_PATH)
        self.assertEqual(transport.calls[0][3]["change_size"], 100 * 1024**3)

        local_preview = client.pro_system_disk_expand("pro-one", change_size_gib=100)
        self.assertTrue(local_preview["preview"])
        self.assertEqual(len(transport.calls), 1)
        client.pro_system_disk_expand("pro-one", change_size_gib=100, confirm=True)
        self.assertEqual(urlsplit(transport.calls[1][1]).path, SYSTEM_DISK_CHANGE_PATH)

        with self.assertRaisesRegex(ValueError, "between 1 and 500"):
            client.pro_system_disk_expand_preview("pro-one", change_size_gib=501)

    def test_transport_and_provider_errors_do_not_echo_credentials(self) -> None:
        secret = "BROWSER_SESSION_SECRET"
        transport = RecordingTransport([RuntimeError(f"failure {secret}")])
        client = self.client(transport)
        with self.assertRaises(ConsoleSessionError) as captured:
            client.pro_list_instances()
        self.assertNotIn(secret, str(captured.exception))

        rejected = RecordingTransport(
            [ConsoleResponse(200, {"code": "AuthorizeFailed", "msg": secret, "data": None})]
        )
        client = self.client(rejected)
        with self.assertRaisesRegex(ConsoleSessionError, "AuthorizeFailed") as captured:
            client.pro_list_instances()
        self.assertNotIn(secret, str(captured.exception))

    def test_environment_factory_is_disabled_by_default_and_resolves_lazily(self) -> None:
        transport = RecordingTransport([success({"list": []})])
        with patch.dict(
            os.environ,
            {
                "AUTODL_CONSOLE_AUTHORIZATION": "ENV_SECRET",
                "AUTODL_CONSOLE_APP_VERSION": "ENV_VERSION",
                "AUTODL_CONSOLE_BASE_URL": "https://console.example",
            },
            clear=True,
        ):
            client = AutoDLConsoleSessionClient.from_environment(transport=transport)
            self.assertFalse(client.enabled)
            with self.assertRaisesRegex(ConsoleSessionError, "disabled"):
                client.pro_list_instances()
            enabled = AutoDLConsoleSessionClient.from_environment(
                enabled=True,
                transport=transport,
            )
            enabled.pro_list_instances()
        self.assertEqual(transport.calls[0][2]["Authorization"], "ENV_SECRET")


if __name__ == "__main__":
    unittest.main()
