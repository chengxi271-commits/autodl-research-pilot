"""CLI contract tests.  Every AutoDL call is mocked; the suite uses no network."""

from __future__ import annotations

import io
import inspect
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from autodl_research_pilot import cli
from autodl_research_pilot import mcp_server
from autodl_research_pilot.autodl_api import AutoDLError
from autodl_research_pilot.plans import apply_plan, resolve_create_payload
from autodl_research_pilot.workload import inspect_workload


class CliTests(unittest.TestCase):
    @patch("autodl_research_pilot.cli.apply_workload_runtime_gate")
    @patch("autodl_research_pilot.cli.inspect_resource")
    @patch("autodl_research_pilot.cli._client")
    def test_runtime_preflight_probes_all_sources_with_explicit_override(
        self, client_factory, inspect_resource, apply_gate
    ):
        inspect_resource.return_value = {"runtime": {"blockers": []}}
        project = Path(__file__).resolve().parents[1] / "examples" / "elastic.project.toml"
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(
                [
                    "runtime-preflight",
                    "elastic",
                    "deployment-1",
                    "--container-uuid",
                    "container-1",
                    "--project",
                    str(project),
                    "--network",
                    "--network-source-url",
                    "pypi=https://files.example.test/pip.whl",
                ]
            )

        self.assertEqual(exit_code, 0)
        kwargs = inspect_resource.call_args.kwargs
        self.assertEqual(
            kwargs["network_probe_urls"],
            {
                "huggingface": "https://huggingface.co/robots.txt",
                "pypi": "https://files.example.test/pip.whl",
            },
        )
        self.assertEqual(
            kwargs["required_network_sources"], ("huggingface", "pypi")
        )
        apply_gate.assert_called_once()

    @patch("autodl_research_pilot.cli.inspect_resource")
    def test_runtime_preflight_rejects_mismatched_plan_before_remote_access(
        self, inspect_resource
    ):
        project = Path(__file__).resolve().parents[1] / "examples" / "elastic.project.toml"
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / "wrong-plan.json"
            plan.write_text(
                json.dumps(
                    {
                        "status": "selected",
                        "workload_admission": {
                            "workload": {"runtime": {"mode": "interactive"}}
                        },
                        "selected": {
                            "kind": "rent",
                            "provider": "autodl_elastic",
                            "execution_backend": "autodl_elastic",
                            "execution_ready": True,
                        },
                    }
                ),
                encoding="utf-8",
            )
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                exit_code = cli.main(
                    [
                        "runtime-preflight",
                        "elastic",
                        "deployment-1",
                        "--project",
                        str(project),
                        "--plan",
                        str(plan),
                    ]
                )

        self.assertEqual(exit_code, 1)
        self.assertIn("workload contract", stderr.getvalue())
        inspect_resource.assert_not_called()

    @patch("autodl_research_pilot.cli.inspect_workload")
    @patch("autodl_research_pilot.cli.schedule_plan")
    @patch("autodl_research_pilot.cli.load_offers")
    @patch("autodl_research_pilot.cli.load_policy")
    @patch("autodl_research_pilot.cli.load_project")
    def test_plan_prints_stable_json(
        self, load_project, load_policy, load_offers, schedule_plan, inspect_workload
    ):
        load_project.return_value = object()
        load_policy.return_value = object()
        load_offers.return_value = (object(),)
        schedule_plan.return_value = {
            "status": "selected",
            "selected": {"offer_id": "fast", "cost": 12.5},
        }
        inspect_workload.return_value = {"complete": False, "missing_fields": ["x"]}
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(
                ["plan", "--project", "project.toml", "--offers", "offers.toml"]
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(stdout.getvalue()), schedule_plan.return_value)
        self.assertLess(stdout.getvalue().index('"selected"'), stdout.getvalue().index('"status"'))
        schedule_plan.assert_called_once_with(
            load_project.return_value,
            load_offers.return_value,
            load_policy.return_value,
            profile=None,
        )

    def test_cli_applies_policy_from_project_toml(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project_path = Path(temp_dir) / "project.toml"
            offers_path = Path(temp_dir) / "offers.toml"
            project_path.write_text(
                """
[project]
reference_runtime_hours = 10
min_vram_gb = 16
deadline_hours = 10.5

[project.admission]
scientific_go = true
smoke_passed = true
data_ready = true
environment_ready = true
checkpoint_ready = true

[policy]
conservative_base_multiplier = 1.0
low_confidence_max_multiplier = 1.0
""",
                encoding="utf-8",
            )
            offers_path.write_text(
                """
[[offers]]
id = "gpu"
kind = "rent"
provider = "autodl"
gpu_model = "GPU"
vram_gb = 24
available_gpus = 1
price_per_gpu_hour = 1
performance_factor = 1
performance_confidence = 1
""",
                encoding="utf-8",
            )
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = cli.main(
                    [
                        "plan",
                        "--project",
                        str(project_path),
                        "--offers",
                        str(offers_path),
                    ]
                )

        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["status"], "selected")

    @patch("autodl_research_pilot.cli.AutoDLClient")
    @patch("autodl_research_pilot.cli.discover_live_context")
    def test_discover_is_api_first_and_can_write_context(self, discover, client_type):
        discover.return_value = {"observed_at": "now", "stock_checks": []}
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "context.json"
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = cli.main(
                    ["discover", "--catalog", "catalog.toml", "--output", str(output)]
                )

            self.assertEqual(
                json.loads(output.read_text(encoding="utf-8")), discover.return_value
            )
        self.assertEqual(exit_code, 0)
        discover.assert_called_once_with(client_type.return_value, "catalog.toml")

    @patch("autodl_research_pilot.cli.AutoDLClient")
    @patch("autodl_research_pilot.cli.plan_live")
    def test_live_plan_uses_api_client_and_catalog(self, plan_live, client_type):
        plan_live.return_value = {"status": "selected", "selected": {"offer_id": "fast"}}
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(
                [
                    "live-plan",
                    "--project",
                    "project.toml",
                    "--catalog",
                    "catalog.toml",
                    "--profile",
                    "time",
                ]
            )

        self.assertEqual(exit_code, 0)
        plan_live.assert_called_once_with(
            client_type.return_value,
            "project.toml",
            "catalog.toml",
            profile="time",
            context=None,
        )

    @patch("autodl_research_pilot.cli.AutoDLClient")
    @patch("autodl_research_pilot.cli.apply_live_plan")
    def test_apply_live_plan_is_preview_by_default(self, apply_live, client_type):
        apply_live.return_value = {"preview": True, "executed": False}
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(["apply-live-plan", "--plan", "plan.json"])

        self.assertEqual(exit_code, 0)
        apply_live.assert_called_once_with(
            client_type.return_value, "plan.json", confirm=False
        )
        self.assertTrue(json.loads(stdout.getvalue())["preview"])

    @patch("autodl_research_pilot.cli.AutoDLClient")
    @patch("autodl_research_pilot.cli.apply_live_plan")
    def test_confirmed_create_writes_non_secret_receipt(self, apply_live, client_type):
        apply_live.return_value = {
            "executed": True,
            "result": {"deployment_uuid": "dep-1", "root_password": "secret"},
            "selected": {
                "gpu_model": "GPU",
                "gpu_count": 1,
                "live_region": "westDC2",
                "autodl_elastic_payload": {"name": "run-1"},
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / "receipt.json"
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = cli.main(
                    [
                        "apply-live-plan",
                        "--plan",
                        "plan.json",
                        "--receipt",
                        str(receipt),
                        "--confirm",
                    ]
                )
            saved = receipt.read_text(encoding="utf-8")

        self.assertEqual(exit_code, 0)
        self.assertIn('"provider_id": "dep-1"', saved)
        self.assertNotIn("secret", saved)
        self.assertEqual(json.loads(stdout.getvalue())["receipt_path"], str(receipt))

    @patch("autodl_research_pilot.cli.AutoDLClient")
    def test_power_off_is_preview_by_default(self, client_type):
        client = client_type.return_value
        client.power_off.return_value = {
            "preview": True,
            "method": "POST",
            "path": "/instance/power_off",
        }
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(["power-off", "instance-1"])

        self.assertEqual(exit_code, 0)
        client.power_off.assert_called_once_with("instance-1", confirm=False)
        value = json.loads(stdout.getvalue())
        self.assertFalse(value["confirmed"])
        self.assertTrue(value["result"]["preview"])

    @patch("autodl_research_pilot.cli.AutoDLClient")
    def test_release_executes_only_with_confirm(self, client_type):
        client = client_type.return_value
        client.release_instance.return_value = {"instance_uuid": "instance-2"}
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(["release", "instance-2", "--confirm"])

        self.assertEqual(exit_code, 0)
        client.release_instance.assert_called_once_with("instance-2", confirm=True)
        self.assertTrue(json.loads(stdout.getvalue())["confirmed"])

    @patch("autodl_research_pilot.cli.AutoDLClient")
    def test_power_on_executes_only_with_confirm(self, client_type):
        client_type.return_value.power_on.return_value = {"status": "powering_on"}
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(["power-on", "instance-2", "--confirm"])

        self.assertEqual(exit_code, 0)
        self.assertTrue(json.loads(stdout.getvalue())["confirmed"])
        client_type.return_value.power_on.assert_called_once_with(
            "instance-2", start_command=None, confirm=True
        )

    @patch("autodl_research_pilot.cli.AutoDLClient")
    def test_api_status_is_read_only(self, client_type):
        client_type.return_value.instance_status.return_value = {"status": "running"}
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(["api", "status", "instance-3"])

        self.assertEqual(exit_code, 0)
        client_type.return_value.instance_status.assert_called_once_with("instance-3")
        self.assertEqual(json.loads(stdout.getvalue()), {"status": "running"})

    @patch("autodl_research_pilot.cli.AutoDLClient")
    def test_api_deployments_uses_enterprise_endpoint(self, client_type):
        client_type.return_value.enterprise_list_deployments.return_value = {"list": []}
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(
                [
                    "api",
                    "deployments",
                    "--status",
                    "running",
                    "--deployment-uuid",
                    "deployment-1",
                ]
            )

        self.assertEqual(exit_code, 0)
        client_type.return_value.enterprise_list_deployments.assert_called_once_with(
            page_index=1,
            page_size=10,
            name=None,
            status="running",
            deployment_uuid="deployment-1",
        )

    @patch("autodl_research_pilot.cli.AutoDLClient")
    def test_deployment_stop_is_preview_by_default(self, client_type):
        client_type.return_value.enterprise_stop_deployment.return_value = {
            "preview": True
        }
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(["deployment-stop", "deployment-1"])

        self.assertEqual(exit_code, 0)
        client_type.return_value.enterprise_stop_deployment.assert_called_once_with(
            "deployment-1", confirm=False
        )
        self.assertTrue(json.loads(stdout.getvalue())["result"]["preview"])

    @patch("autodl_research_pilot.cli.AutoDLClient")
    def test_container_stop_is_preview_by_default(self, client_type):
        client_type.return_value.enterprise_stop_container.return_value = {
            "preview": True
        }
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(["container-stop", "container-1", "--no-cache"])

        self.assertEqual(exit_code, 0)
        client_type.return_value.enterprise_stop_container.assert_called_once_with(
            "container-1",
            decrease_one_replica_num=None,
            no_cache=True,
            cmd_before_shutdown=None,
            confirm=False,
        )
        self.assertTrue(json.loads(stdout.getvalue())["result"]["preview"])

    @patch("autodl_research_pilot.cli.store_keyring_token")
    @patch("autodl_research_pilot.cli.getpass.getpass", return_value="SECRET_TOKEN")
    def test_auth_login_uses_hidden_input_and_never_renders_secret(self, getpass_call, store):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(["auth", "login"])

        self.assertEqual(exit_code, 0)
        store.assert_called_once_with("SECRET_TOKEN")
        getpass_call.assert_called_once()
        self.assertNotIn("SECRET_TOKEN", stdout.getvalue())

    @patch("autodl_research_pilot.cli.store_keyring_token")
    @patch("autodl_research_pilot.cli.getpass.getpass", return_value="NEW_SECRET_TOKEN")
    def test_auth_login_reports_when_environment_shadows_saved_token(self, _getpass, _store):
        stdout = io.StringIO()
        with patch.dict(os.environ, {"AUTODL_TOKEN": "STALE_SECRET_TOKEN"}, clear=False):
            with redirect_stdout(stdout):
                exit_code = cli.main(["auth", "login"])

        self.assertEqual(exit_code, 0)
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["active_source"], "environment")
        self.assertIn("unset AUTODL_TOKEN", result["next_action"])
        self.assertNotIn("STALE_SECRET_TOKEN", stdout.getvalue())
        self.assertNotIn("NEW_SECRET_TOKEN", stdout.getvalue())

    @patch(
        "autodl_research_pilot.cli._keyring_status",
        side_effect=((True, True), (True, False), (True, False)),
    )
    def test_auth_status_names_environment_as_active_source(self, _keyring_status):
        stdout = io.StringIO()
        with patch.dict(os.environ, {"AUTODL_TOKEN": "SECRET_TOKEN"}, clear=False):
            with redirect_stdout(stdout):
                exit_code = cli.main(["auth", "status"])

        self.assertEqual(exit_code, 0)
        developer = json.loads(stdout.getvalue())["developer"]
        self.assertEqual(developer["active_source"], "environment")
        self.assertTrue(developer["keyring_shadowed_by_environment"])
        self.assertNotIn("SECRET_TOKEN", stdout.getvalue())

    @patch("autodl_research_pilot.cli.list_resources")
    @patch("autodl_research_pilot.cli.AutoDLClient")
    def test_resources_command_uses_unified_inventory(self, client_type, list_call):
        list_call.return_value = {"resources": [], "counts": {}}
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(["resources"])

        self.assertEqual(exit_code, 0)
        list_call.assert_called_once_with(client_type.return_value)
        self.assertEqual(json.loads(stdout.getvalue())["resources"], [])

    @patch("autodl_research_pilot.cli.AutoDLClient")
    def test_image_save_is_preview_by_default(self, client_type):
        client_type.return_value.save_image.return_value = {"preview": True}
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(
                ["image-save", "instance-1", "--name", "research-env"]
            )

        self.assertEqual(exit_code, 0)
        client_type.return_value.save_image.assert_called_once_with(
            "instance-1", "research-env", confirm=False
        )
        self.assertTrue(json.loads(stdout.getvalue())["result"]["preview"])

    @patch("autodl_research_pilot.cli._client")
    def test_pro_disk_expand_previews_price_and_mutation(self, client_factory):
        client = client_factory.return_value
        client.pro_instance_snapshot.return_value = {
            "usage_info": {
                "root_fs_used_size": 20 * 1024**3,
                "root_fs_total_size": 30 * 1024**3,
            }
        }
        client.pro_system_disk_expand_preview.return_value = {"price": 12}
        client.pro_system_disk_expand.return_value = {"preview": True}
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli.main(
                [
                    "--pro-control-plane",
                    "auto",
                    "pro-disk-expand",
                    "pro-1",
                    "--required-free-gib",
                    "100",
                ]
            )

        self.assertEqual(exit_code, 0)
        client.pro_system_disk_expand_preview.assert_called_once_with(
            "pro-1", change_size_gib=90
        )
        client.pro_system_disk_expand.assert_called_once_with(
            "pro-1", change_size_gib=90, confirm=False
        )
        self.assertEqual(
            json.loads(stdout.getvalue())["contract"],
            "undocumented_console_compatibility",
        )

    @patch("autodl_research_pilot.cli.AutoDLClient")
    def test_client_error_is_stable_json_on_stderr(self, client_type):
        client_type.return_value.wallet_balance.side_effect = RuntimeError("offline")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            exit_code = cli.main(["api", "wallet"])

        self.assertEqual(exit_code, 1)
        self.assertEqual(
            json.loads(stderr.getvalue()),
            {
                "error": {"message": "offline", "type": "RuntimeError"},
                "ok": False,
            },
        )

    @patch("autodl_research_pilot.cli.AutoDLClient")
    def test_api_error_json_keeps_actionable_category(self, client_type):
        client_type.return_value.wallet_balance.side_effect = AutoDLError(
            code="AuthorizeFailed",
            msg="authorization rejected",
            request_id="request-1",
            category="auth",
        )
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            exit_code = cli.main(["api", "wallet"])

        self.assertEqual(exit_code, 1)
        error = json.loads(stderr.getvalue())["error"]
        self.assertEqual(error["category"], "auth")
        self.assertFalse(error["retryable"])
        self.assertIn("replace", error["suggested_action"].lower())

    def test_usage_error_is_json(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            exit_code = cli.main(["api"])

        self.assertEqual(exit_code, 2)
        value = json.loads(stderr.getvalue())
        self.assertEqual(value["error"]["type"], "CliUsageError")
        self.assertIn("api_command", value["error"]["message"])


class PlanApplicationTests(unittest.TestCase):
    def test_pro_confirm_blocks_unmeasured_network_early_start_and_unprepared_region(self):
        workload = inspect_workload(
            {
                "project": {
                    "reference_runtime_hours": 10,
                    "min_vram_gb": 24,
                    "max_gpus": 1,
                    "runtime": {
                        "mode": "interactive",
                        "phase": "full",
                        "launch_policy": "product_default",
                        "requires_jupyter": True,
                        "requires_restart": True,
                    },
                    "capacity": {
                        "system_required_gb": 10,
                        "local_hot_required_gb": 5,
                        "cache_required_gb": 2,
                        "persistent_required_gb": 1,
                        "headroom_gb": 5,
                        "workspace_expected_inodes": 100,
                        "persistent_expected_inodes": 10,
                        "min_cpu_cores": 4,
                        "min_ram_gb": 16,
                        "ram_working_set_gb": 8,
                        "min_gpu_count": 1,
                    },
                    "storage": {
                        "workspace": "/root/work",
                        "cache": "/root/autodl-tmp/cache",
                        "persistent_output": "/root/autodl-fs/results",
                        "prepared_regions": ["westDC3"],
                        "file_storage_ready": True,
                    },
                    "network": {
                        "download_gb": 10,
                        "sources": ["huggingface"],
                        "primary_download_source": "huggingface",
                        "cache_ready": False,
                    },
                }
            }
        )
        document = {
            "status": "selected",
            "admission": {"rent_admitted": True},
            "project": {"stop_policy": "power_off_after_results"},
            "workload_admission": workload,
            "selected": {
                "kind": "rent",
                "provider": "autodl",
                "quote_is_current": True,
                "execution_ready": True,
                "autodl_create_payload": {
                    "req_gpu_amount": 1,
                    "expand_system_disk_by_gb": workload["pro"]["expand_system_disk_by_gb"],
                    "gpu_spec_uuid": "spec",
                    "image_uuid": "image",
                    "cuda_v_from": 118,
                    "data_center_list": ["westDC2"],
                    "instance_name": "unique-run",
                    "start_command": "python train.py",
                },
            },
        }
        result = apply_plan(Mock(), document, confirm=True)
        self.assertEqual(
            set(result["blockers"])
            & {
                "network_audition_required",
                "pro_start_command_before_preflight",
                "pro_region_storage_not_prepared",
            },
            {
                "network_audition_required",
                "pro_start_command_before_preflight",
                "pro_region_storage_not_prepared",
            },
        )

    def test_rental_without_create_parameters_requests_human_input(self):
        client = Mock()
        result = apply_plan(
            client,
            {
                "status": "selected",
                "selected": {
                    "kind": "rent",
                    "provider": "autodl",
                    "gpu_count": 1,
                },
            },
        )

        self.assertTrue(result["needs_input"])
        client.create_instance.assert_not_called()

    def test_complete_fields_are_assembled_without_defaults(self):
        document = {
            "selected": {
                "kind": "rent",
                "gpu_count": 2,
                "gpu_spec_uuid": "spec-1",
            },
            "project": {
                "image_uuid": "image-1",
                "cuda_v_from": "118",
                "expand_system_disk_by_gb": 20,
                "data_center_list": ["dc-a"],
            },
        }
        self.assertEqual(
            resolve_create_payload(document),
            {
                "req_gpu_amount": 2,
                "expand_system_disk_by_gb": 20,
                "gpu_spec_uuid": "spec-1",
                "image_uuid": "image-1",
                "cuda_v_from": "118",
                "data_center_list": ["dc-a"],
            },
        )

    def test_workload_capacity_derives_missing_pro_system_disk_expansion(self):
        document = {
            "selected": {
                "kind": "rent",
                "gpu_count": 1,
                "gpu_spec_uuid": "spec-1",
            },
            "project": {
                "image_uuid": "image-1",
                "cuda_v_from": 118,
                "data_center_list": ["dc-a"],
            },
            "workload_admission": {
                "complete": True,
                "pro": {"compatible": True, "expand_system_disk_by_gb": 25},
            },
        }

        self.assertEqual(resolve_create_payload(document)["expand_system_disk_by_gb"], 25)

    def test_apply_plan_passes_confirm_through(self):
        client = Mock()
        client.create_instance.return_value = {"uuid": "created"}
        client.pro_list_instances.return_value = {"list": [], "max_page": 1}
        document = {
            "status": "selected",
            "admission": {"rent_admitted": True},
            "project": {"stop_policy": "manual_power_off_after_results"},
            "workload_admission": {
                "complete": True,
                "pro": {"compatible": True, "expand_system_disk_by_gb": 20},
            },
            "selected": {
                "kind": "rent",
                "provider": "autodl",
                "quote_is_current": True,
                "execution_ready": True,
                "offer_id": "offer-1",
                "autodl_create_payload": {
                    "req_gpu_amount": 1,
                    "expand_system_disk_by_gb": 20,
                    "gpu_spec_uuid": "spec-1",
                    "image_uuid": "image-1",
                    "cuda_v_from": 118,
                    "data_center_list": ["dc-a"],
                    "instance_name": "unit-run-1",
                },
            },
        }

        result = apply_plan(client, document, confirm=True)

        client.create_instance.assert_called_once_with(
            {
                "req_gpu_amount": 1,
                "expand_system_disk_by_gb": 20,
                "gpu_spec_uuid": "spec-1",
                "image_uuid": "image-1",
                "cuda_v_from": 118,
                "data_center_list": ["dc-a"],
                "instance_name": "unit-run-1",
            },
            confirm=True,
        )
        self.assertTrue(result["executed"])

    def test_pro_ambiguous_create_reconciles_without_resending(self):
        client = Mock()
        client.pro_list_instances.side_effect = [
            {"list": [], "max_page": 1},
            {
                "list": [
                    {
                        "uuid": "pro-created",
                        "name": "unit-run-ambiguous",
                        "status": "running",
                    }
                ],
                "max_page": 1,
            },
        ]
        client.create_instance.side_effect = AutoDLError(
            code="InvalidResponse", msg="non-JSON success response", category="contract"
        )
        document = {
            "status": "selected",
            "admission": {"rent_admitted": True},
            "project": {"stop_policy": "manual_power_off_after_results"},
            "workload_admission": {
                "complete": True,
                "pro": {"compatible": True, "expand_system_disk_by_gb": 25},
            },
            "selected": {
                "kind": "rent",
                "provider": "autodl",
                "quote_is_current": True,
                "execution_ready": True,
                "autodl_create_payload": {
                    "req_gpu_amount": 1,
                    "expand_system_disk_by_gb": 25,
                    "gpu_spec_uuid": "spec-1",
                    "image_uuid": "image-1",
                    "cuda_v_from": 118,
                    "data_center_list": ["dc-a"],
                    "instance_name": "unit-run-ambiguous",
                },
            },
        }

        result = apply_plan(client, document, confirm=True)

        self.assertTrue(result["executed"])
        self.assertTrue(result["result"]["recovered_after_ambiguous_create"])
        self.assertEqual(client.create_instance.call_count, 1)

    def test_create_payload_cannot_override_selected_gpu_contract(self):
        client = Mock()
        document = {
            "status": "selected",
            "selected": {
                "kind": "rent",
                "provider": "autodl",
                "gpu_count": 2,
                "gpu_spec_uuid": "spec-approved",
                "autodl_create_payload": {
                    "req_gpu_amount": 2,
                    "expand_system_disk_by_gb": 20,
                    "gpu_spec_uuid": "spec-approved",
                    "image_uuid": "image-approved",
                    "cuda_v_from": 124,
                },
            },
        }

        with self.assertRaisesRegex(ValueError, "conflicts with the approved plan"):
            apply_plan(
                client,
                document,
                create_payload={"req_gpu_amount": 4, "gpu_spec_uuid": "different-spec"},
            )
        client.create_instance.assert_not_called()

    def test_preview_contains_bounded_approval_context(self):
        client = Mock()
        client.create_instance.return_value = {"preview": True}
        document = {
            "status": "selected",
            "currency": "CNY",
            "admission": {"rent_admitted": True},
            "project": {
                "budget": 100,
                "deadline_hours": 12,
                "deadline_at": "2026-08-30T18:00:00+08:00",
                "stop_policy": "manual_power_off_after_results",
            },
            "selected": {
                "kind": "rent",
                "provider": "autodl",
                "execution_ready": True,
                "quote_is_current": True,
                "gpu_model": "GPU",
                "gpu_count": 1,
                "gpu_spec_uuid": "spec-1",
                "expected_elapsed_hours": 8,
                "elapsed_hours": 10,
                "expected_cost": 40,
                "cost": 50,
                "hourly_price_per_gpu": 5,
                "quote_source": "fixture",
                "autodl_create_payload": {
                    "req_gpu_amount": 1,
                    "expand_system_disk_by_gb": 20,
                    "gpu_spec_uuid": "spec-1",
                    "image_uuid": "image-1",
                    "cuda_v_from": 124,
                    "data_center_list": ["dc-a"],
                },
            },
        }

        result = apply_plan(client, document)

        self.assertEqual(result["approval_context"]["gpu"]["spec_uuid"], "spec-1")
        self.assertEqual(
            result["approval_context"]["time"]["deadline_at"],
            "2026-08-30T18:00:00+08:00",
        )
        self.assertEqual(result["approval_context"]["execution"]["mode"], "manual_after_create")

    def test_confirm_is_blocked_for_non_current_quote(self):
        client = Mock()
        document = {
            "status": "selected",
            "admission": {"rent_admitted": True},
            "project": {"stop_policy": "manual_power_off_after_results"},
            "selected": {
                "kind": "rent",
                "provider": "autodl",
                "quote_is_current": False,
                "execution_ready": False,
                "needs_input": ["current_quote_confirmation"],
                "autodl_create_payload": {
                    "req_gpu_amount": 1,
                    "expand_system_disk_by_gb": 20,
                    "gpu_spec_uuid": "spec-1",
                    "image_uuid": "image-1",
                    "cuda_v_from": 124,
                    "data_center_list": ["dc-a"],
                },
            },
        }

        result = apply_plan(client, document, confirm=True)

        self.assertFalse(result["executed"])
        self.assertIn("current_quote_confirmation", result["blockers"])
        client.create_instance.assert_not_called()

    def test_apply_plan_rejects_out_of_range_pro_payload(self):
        client = Mock()
        document = {
            "status": "selected",
            "selected": {
                "kind": "rent",
                "provider": "autodl",
                "autodl_create_payload": {
                    "req_gpu_amount": 5,
                    "expand_system_disk_by_gb": 501,
                    "gpu_spec_uuid": "spec-1",
                    "image_uuid": "image-1",
                    "cuda_v_from": 124,
                },
            },
        }

        with self.assertRaisesRegex(ValueError, "req_gpu_amount"):
            apply_plan(client, document)
        client.create_instance.assert_not_called()

    def test_confirm_blocks_expired_absolute_deadline(self):
        document = self._ready_plan_with_deadline(
            datetime.now(timezone.utc) - timedelta(hours=1),
            elapsed_hours=0.5,
        )
        client = Mock()

        result = apply_plan(client, document, confirm=True)

        self.assertIn("deadline_no_longer_feasible", result["blockers"])
        client.create_instance.assert_not_called()

    def test_confirm_blocks_deadline_shorter_than_conservative_runtime(self):
        document = self._ready_plan_with_deadline(
            datetime.now(timezone.utc) + timedelta(hours=1),
            elapsed_hours=2.0,
        )
        client = Mock()

        result = apply_plan(client, document, confirm=True)

        self.assertIn("deadline_no_longer_feasible", result["blockers"])
        client.create_instance.assert_not_called()

    def test_confirm_blocks_stale_relative_deadline(self):
        document = self._ready_plan_with_deadline(
            datetime.now(timezone.utc) + timedelta(days=1),
            elapsed_hours=2.0,
        )
        document["project"].pop("deadline_at")
        document["project"]["planned_at"] = (
            datetime.now(timezone.utc) - timedelta(hours=3)
        ).isoformat()
        document["project"]["deadline_hours"] = 4
        client = Mock()

        result = apply_plan(client, document, confirm=True)

        self.assertIn("deadline_no_longer_feasible", result["blockers"])
        client.create_instance.assert_not_called()

    def test_confirm_uses_stricter_relative_deadline_when_absolute_is_later(self):
        document = self._ready_plan_with_deadline(
            datetime.now(timezone.utc) + timedelta(days=1),
            elapsed_hours=1.25,
        )
        document["project"]["planned_at"] = (
            datetime.now(timezone.utc) - timedelta(hours=2)
        ).isoformat()
        document["project"]["deadline_hours"] = 3
        client = Mock()

        result = apply_plan(client, document, confirm=True)

        self.assertIn("deadline_no_longer_feasible", result["blockers"])
        client.create_instance.assert_not_called()

    @staticmethod
    def _ready_plan_with_deadline(deadline: datetime, elapsed_hours: float):
        return {
            "status": "selected",
            "admission": {"rent_admitted": True},
            "project": {
                "deadline_at": deadline.isoformat(),
                "stop_policy": "human_power_off_after_results",
            },
            "selected": {
                "kind": "rent",
                "provider": "autodl",
                "quote_is_current": True,
                "execution_ready": True,
                "elapsed_hours": elapsed_hours,
                "autodl_create_payload": {
                    "req_gpu_amount": 1,
                    "expand_system_disk_by_gb": 20,
                    "gpu_spec_uuid": "spec-1",
                    "image_uuid": "image-1",
                    "cuda_v_from": 124,
                    "data_center_list": ["dc-a"],
                },
            },
        }

    def test_apply_plan_cli_accepts_json_override(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan_path = Path(temp_dir) / "plan.json"
            plan_path.write_text(
                json.dumps(
                    {
                        "status": "selected",
                        "admission": {"rent_admitted": True},
                        "project": {"stop_policy": "manual_power_off_after_results"},
                        "selected": {
                            "kind": "rent",
                            "provider": "autodl",
                            "quote_is_current": True,
                            "needs_input": [
                                "gpu_spec_uuid",
                                "image_uuid",
                                "cuda_v_from",
                                "expand_system_disk_by_gb",
                                "data_center_list",
                            ],
                            "execution_ready": False,
                            "offer_id": "offer-1",
                        },
                    }
                ),
                encoding="utf-8",
            )
            client = Mock()
            client.create_instance.return_value = {"preview": True}
            stdout = io.StringIO()
            with patch("autodl_research_pilot.cli.AutoDLClient", return_value=client):
                with redirect_stdout(stdout):
                    exit_code = cli.main(
                        [
                            "apply-plan",
                            "--plan",
                            str(plan_path),
                            "--create-payload",
                            (
                                '{"req_gpu_amount":1,"expand_system_disk_by_gb":20,'
                                '"gpu_spec_uuid":"spec-1","image_uuid":"image-1",'
                                '"cuda_v_from":118,"data_center_list":["dc-a"]}'
                            ),
                        ]
                    )

        self.assertEqual(exit_code, 0)
        client.create_instance.assert_called_once_with(
            {
                "req_gpu_amount": 1,
                "expand_system_disk_by_gb": 20,
                "gpu_spec_uuid": "spec-1",
                "image_uuid": "image-1",
                "cuda_v_from": 118,
                "data_center_list": ["dc-a"],
            },
            confirm=False,
        )
        self.assertFalse(json.loads(stdout.getvalue())["confirmed"])


class McpAdapterTests(unittest.TestCase):
    class FakeFastMCP:
        def __init__(self, name, instructions=None):
            self.name = name
            self.instructions = instructions
            self.tools = {}

        def tool(self):
            def register(function):
                self.tools[function.__name__] = function
                return function

            return register

    def test_mcp_registers_required_tools_and_mutations_preview(self):
        client = Mock()
        client.power_off.return_value = {"preview": True}
        with patch.object(mcp_server, "FastMCP", self.FakeFastMCP):
            server = mcp_server.create_server(lambda: client)

        self.assertEqual(
            set(server.tools),
            {
                "plan",
                "discover",
                "live_plan",
                "wallet",
                "instances",
                "images",
                "stock",
                "elastic_images",
                "deployments",
                "containers",
                "events",
                "status",
                "snapshot",
                "create_from_plan",
                "create_deployment_from_plan",
                "power_on",
                "power_off",
                "release",
                "save_image",
                "expand_pro_disk",
                "expand_pro_disk",
                "stop_deployment",
                "delete_deployment",
                "auth_status",
                "inspect_workload",
                "calibrate_audition",
                "portfolio_plan",
                "list_resources",
                "inspect_resource",
                "watch_resource",
                "preflight_run",
                "stop_container",
            },
        )
        result = server.tools["power_off"]("instance-4")
        client.power_off.assert_called_once_with("instance-4", confirm=False)
        self.assertTrue(result["preview"])
        server.tools["snapshot"]("instance-4")
        client.instance_snapshot.assert_called_once_with(
            "instance-4", reveal_secrets=False
        )
        with self.assertRaises(TypeError):
            server.tools["snapshot"]("instance-4", reveal_secrets=True)
        self.assertIs(
            inspect.signature(server.tools["preflight_run"]).parameters[
                "network"
            ].default,
            False,
        )


if __name__ == "__main__":
    unittest.main()
