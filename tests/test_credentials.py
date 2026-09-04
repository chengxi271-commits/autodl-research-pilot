from __future__ import annotations

import sys
import base64
import json
import unittest
from pathlib import Path
from unittest.mock import patch


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from autodl_research_pilot import credentials  # noqa: E402


class FakeKeyring:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}
        self.calls: list[tuple[object, ...]] = []

    def get_password(self, service: str, username: str) -> str | None:
        self.calls.append(("get", service, username))
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, token: str) -> None:
        self.calls.append(("set", service, username, token))
        self.values[(service, username)] = token

    def delete_password(self, service: str, username: str) -> None:
        self.calls.append(("delete", service, username))
        self.values.pop((service, username), None)


class CredentialTests(unittest.TestCase):
    def test_fixed_keyring_slot_round_trip_returns_no_secret_from_mutations(self) -> None:
        backend = FakeKeyring()
        with patch.object(credentials, "_keyring", return_value=backend):
            self.assertIsNone(credentials.store_keyring_token("secret-token"))
            self.assertEqual(credentials.keyring_token_provider(), "secret-token")
            self.assertIsNone(credentials.delete_keyring_token())
            self.assertIsNone(credentials.load_keyring_token())

        expected_slot = (
            credentials.AUTODL_KEYRING_SERVICE,
            credentials.AUTODL_KEYRING_USERNAME,
        )
        self.assertEqual(backend.calls[0], ("set", *expected_slot, "secret-token"))
        self.assertEqual(backend.calls[1], ("get", *expected_slot))
        self.assertEqual(backend.calls[2], ("delete", *expected_slot))
        self.assertEqual(backend.calls[3], ("get", *expected_slot))

    def test_keyring_storage_rejects_empty_token_before_backend_access(self) -> None:
        backend = FakeKeyring()
        with patch.object(credentials, "_keyring", return_value=backend):
            with self.assertRaises(ValueError):
                credentials.store_keyring_token("  ")
        self.assertEqual(backend.calls, [])

    def test_console_slots_round_trip_without_returning_mutation_secrets(self) -> None:
        backend = FakeKeyring()
        with patch.object(credentials, "_keyring", return_value=backend):
            self.assertIsNone(
                credentials.store_console_credentials("console-secret", "v6.50.0")
            )
            self.assertEqual(credentials.load_console_authorization(), "console-secret")
            self.assertEqual(credentials.load_console_app_version(), "v6.50.0")
            self.assertIsNone(credentials.delete_console_credentials())
            self.assertIsNone(credentials.load_console_authorization())

    def test_missing_optional_keyring_has_actionable_non_secret_error(self) -> None:
        with patch.dict(sys.modules, {"keyring": None}):
            with self.assertRaises(RuntimeError) as caught:
                credentials.load_keyring_token()
        self.assertIn("optional 'keyring' package", str(caught.exception))

    def test_token_metadata_keeps_only_routing_and_expiry_hints(self) -> None:
        payload = base64.urlsafe_b64encode(
            json.dumps(
                {
                    "uid": 123,
                    "uuid": "private-account-id",
                    "aud": "develop_api",
                    "tenant": "autodl",
                }
            ).encode()
        ).decode().rstrip("=")
        result = credentials.inspect_token_metadata(f"e30.{payload}.signature")

        self.assertEqual(result["claims"]["aud"], "develop_api")
        self.assertEqual(result["claims"]["tenant"], "autodl")
        self.assertNotIn("private-account-id", json.dumps(result))
        self.assertFalse(result["verified"])


if __name__ == "__main__":
    unittest.main()
