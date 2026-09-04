from __future__ import annotations

import unittest

from autodl_research_pilot.autodl_api import AutoDLError
from autodl_research_pilot.control import ProControlPlane


class Developer:
    def __init__(self, error=None):
        self.error = error
        self.power_calls = []

    def pro_list_instances(self, page_index=1, page_size=10):
        if self.error:
            raise self.error
        return {"list": [{"uuid": "pro-dev"}]}

    def pro_instance_snapshot(self, instance_uuid, reveal_secrets=False):
        if self.error:
            raise self.error
        return {"uuid": instance_uuid, "root_password": "dev-secret"}

    def pro_instance_status(self, instance_uuid):
        if self.error:
            raise self.error
        return "running"

    def pro_power_on(self, instance_uuid, *, start_command=None, confirm=False):
        if self.error:
            raise self.error
        self.power_calls.append((instance_uuid, start_command, confirm))
        return {"ok": True}

    def pro_power_off(self, instance_uuid, *, confirm=False):
        if self.error:
            raise self.error
        return {"ok": True}


class Console:
    enabled = True
    contract = "undocumented_console_compatibility"

    def pro_list_instances(self, page=1, size=10):
        return {"list": [{"uuid": "pro-console"}]}

    def pro_instance_snapshot(self, instance_uuid, reveal_secrets=False):
        return {"uuid": instance_uuid, "status": "running"}


class ControlPlaneTests(unittest.TestCase):
    def test_developer_mode_never_falls_back(self):
        error = AutoDLError(code="AuthorizeFailed", msg="rejected", category="auth")
        control = ProControlPlane(Developer(error), console=Console(), mode="developer")
        with self.assertRaises(AutoDLError):
            control.pro_list_instances()

    def test_auto_mode_falls_back_once_for_auth(self):
        error = AutoDLError(code="AuthorizeFailed", msg="rejected", category="auth")
        control = ProControlPlane(Developer(error), console=Console(), mode="auto")
        result = control.pro_list_instances()
        self.assertEqual(result["list"][0]["uuid"], "pro-console")
        self.assertEqual(control.health()["last_backend"], "console_compatibility")
        self.assertEqual(control.health()["last_fallback_reason"]["category"], "auth")

    def test_auto_mode_does_not_hide_transient_failure(self):
        error = AutoDLError(code="TransportError", msg="timeout", category="transient")
        control = ProControlPlane(Developer(error), console=Console(), mode="auto")
        with self.assertRaises(AutoDLError):
            control.pro_list_instances()

    def test_console_mode_status_comes_from_snapshot(self):
        control = ProControlPlane(Developer(), console=Console(), mode="console")
        self.assertEqual(control.pro_instance_status("pro-1"), "running")

    def test_auto_mode_requires_explicit_console_enablement(self):
        class Disabled(Console):
            enabled = False

        with self.assertRaisesRegex(ValueError, "explicitly enabled"):
            ProControlPlane(Developer(), console=Disabled(), mode="auto")

    def test_auto_mode_keeps_developer_start_command_when_api_is_healthy(self):
        developer = Developer()
        control = ProControlPlane(developer, console=Console(), mode="auto")

        result = control.pro_power_on(
            "pro-1", start_command="python train.py", confirm=True
        )

        self.assertTrue(result["ok"])
        self.assertEqual(
            developer.power_calls, [("pro-1", "python train.py", True)]
        )
        self.assertEqual(control.last_backend, "developer_api")

    def test_auto_mode_never_resends_confirmed_lifecycle_mutation_to_console(self):
        error = AutoDLError(code="AuthorizeFailed", msg="rejected", category="auth")
        control = ProControlPlane(Developer(error), console=Console(), mode="auto")

        with self.assertRaises(AutoDLError):
            control.pro_power_off("pro-1", confirm=True)
        self.assertEqual(control.last_backend, "developer_api")


if __name__ == "__main__":
    unittest.main()
