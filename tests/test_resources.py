from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from autodl_research_pilot.autodl_api import AutoDLError
from autodl_research_pilot.resources import (
    approved_selection_for_runtime,
    apply_workload_runtime_gate,
    diagnose_capabilities,
    inspect_resource,
    list_resources,
    normalise_pro_snapshot,
    watch_resource,
    write_run_receipt,
)
from autodl_research_pilot.workload import inspect_workload


class FakeFleetClient:
    def pro_list_instances(self, page_index=1, page_size=100):
        return {
            "list": [
                {
                    "uuid": "pro-1",
                    "name": "interactive-run",
                    "status": "running",
                    "region_sign": "westDC2",
                    "gpu_num": 1,
                }
            ],
            "max_page": 1,
        }

    def enterprise_list_deployments(
        self, page_index=1, page_size=100, name=None, status=None, deployment_uuid=None
    ):
        return {
            "list": [
                {
                    "deployment_uuid": deployment_uuid or "dep-1",
                    "name": "batch-run",
                    "status": "running",
                    "deployment_type": "Container",
                    "running_num": 1,
                }
            ],
            "max_page": 1,
        }

    def enterprise_list_containers(self, payload, reveal_secrets=False):
        return {
            "list": [
                {
                    "uuid": payload.get("container_uuid") or "ctr-1",
                    "deployment_uuid": payload["deployment_uuid"],
                    "status": "running",
                    "data_center": "westDC2",
                    "gpu_name": "RTX 4090",
                    "gpu_num": 1,
                    "cpu_num": 16,
                    "memory_size": 64 * 1024**3,
                    "price": 2500,
                    "info": {
                        "ssh_command": "ssh -p 1234 root@HOST",
                        "root_password": "do-not-return",
                    },
                }
            ],
            "max_page": 1,
        }

    def enterprise_list_container_events(self, payload):
        return {"list": [{"status": "running"}], "max_page": 1}

    def pro_instance_status(self, instance_uuid):
        return "running"

    def pro_instance_snapshot(self, instance_uuid):
        return {
            "region_sign": "westDC2",
            "snapshot_gpu_alias_name": "RTX 5090",
            "payg_price": 3000,
            "root_password": "do-not-return",
            "ssh_command": "ssh -p 1234 root@HOST",
            "usage_info": {
                "valid_at": datetime.now(timezone.utc).isoformat(),
                "valid": True,
                "cpu_usage_percent": 12.5,
                "mem_usage_percent": 25,
                "mem_usage": 2 * 1024**3,
                "mem_limit": 8 * 1024**3,
                "root_fs_used_size": 10 * 1024**3,
                "root_fs_total_size": 30 * 1024**3,
                "data_disk_used_size": 20 * 1024**3,
                "data_disk_total_size": 50 * 1024**3,
            },
        }


class ResourceTests(unittest.TestCase):
    def test_auth_failure_opens_capability_circuit(self):
        class Client:
            def __init__(self):
                self.other_calls = 0

            def wallet_balance(self):
                raise AutoDLError(code="AuthorizeFailed", msg="token invalid", category="auth")

            def pro_list_instances(self, **kwargs):
                self.other_calls += 1

        client = Client()
        result = diagnose_capabilities(client)
        self.assertFalse(result["api_ready"])
        self.assertEqual(result["authentication"], "reauth_required")
        self.assertEqual(client.other_calls, 0)

    def test_permission_failure_is_capability_local(self):
        class Client(FakeFleetClient):
            def wallet_balance(self):
                return {"assets": 1}

            def pro_list_private_images(self, **kwargs):
                return {"list": []}

            def enterprise_list_private_images(self, **kwargs):
                return {"list": []}

            def enterprise_list_deployments(self, **kwargs):
                raise AutoDLError(
                    code="BadRequest",
                    msg="无当前资源访问权限",
                    http_status=400,
                )

        result = diagnose_capabilities(Client())
        self.assertTrue(result["api_ready"])
        self.assertTrue(result["capabilities"]["pro_instances"]["ok"])
        error = result["capabilities"]["elastic_deployments"]["error"]
        self.assertEqual(error["category"], "permission")

    def test_inventory_contains_pro_and_elastic_with_explicit_surfaces(self):
        result = list_resources(FakeFleetClient())
        self.assertEqual(result["counts"], {"pro": 1, "elastic_container": 1, "elastic_deployment": 1})
        by_kind = {item["kind"]: item for item in result["resources"]}
        self.assertEqual(by_kind["pro"]["resource_surface"], "pro_api")
        self.assertEqual(by_kind["elastic_container"]["resource_surface"], "elastic_deployment")
        self.assertEqual(by_kind["elastic_container"]["price_cny_per_hour"], 2.5)
        self.assertNotIn("root_password", json.dumps(result))

    def test_inventory_records_console_observation_provenance(self):
        client = FakeFleetClient()
        client.last_backend = "console_compatibility"
        result = list_resources(client)
        pro = next(item for item in result["resources"] if item["kind"] == "pro")
        self.assertEqual(pro["control_plane_family"], "pro")
        self.assertEqual(pro["observed_via"], "console_compatibility")

    def test_pro_snapshot_normalises_documented_usage(self):
        snapshot = FakeFleetClient().pro_instance_snapshot("pro-1")
        result = normalise_pro_snapshot(snapshot)
        self.assertEqual(result["usage"]["root_disk"]["free_gib"], 20)
        self.assertEqual(result["usage"]["data_disk"]["free_gib"], 30)
        self.assertFalse(result["usage"]["stale"])
        self.assertNotIn("do-not-return", json.dumps(result))

    def test_elastic_inspection_uses_deployment_container_and_events(self):
        result = inspect_resource(
            FakeFleetClient(), "elastic", "dep-1", container_uuid="ctr-1"
        )
        self.assertEqual(result["containers"][0]["resource_id"], "ctr-1")
        self.assertEqual(result["containers"][0]["cpu_count"], 16)
        self.assertNotIn("do-not-return", json.dumps(result))

    def test_watch_is_bounded(self):
        result = watch_resource(
            FakeFleetClient(), "pro", "pro-1", samples=2, interval_seconds=0
        )
        self.assertEqual(result["sample_count"], 2)
        with self.assertRaisesRegex(ValueError, r"\[1, 60\]"):
            watch_resource(FakeFleetClient(), "pro", "pro-1", samples=61)

    def test_watch_reports_budget_and_deadline_without_automatic_stop(self):
        result = watch_resource(
            FakeFleetClient(),
            "pro",
            "pro-1",
            budget_cny=1,
            hourly_price_cny=2,
            billing_started_at="2020-01-01T00:00:00+00:00",
            deadline_at="2020-01-01T01:00:00+00:00",
        )
        supervision = result["supervision"]
        self.assertIn("compute_budget_reached_review_stop", supervision["alerts"])
        self.assertIn("deadline_reached_review_stop", supervision["alerts"])
        self.assertFalse(supervision["automatic_stop"])

    def test_receipt_is_redacted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receipt.json"
            write_run_receipt(path, {"resource_id": "pro-1", "root_password": "secret"})
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["root_password"], "[REDACTED]")

    def test_runtime_gate_checks_actual_cpu_ram_vram_and_inodes(self):
        observation = {
            "runtime": {
                "blockers": [],
                "cpu": {"logical_count": 64, "effective_cores": 4},
                "memory": {
                    "total_bytes": 8 * 1024**3,
                    "available_bytes": 4 * 1024**3,
                },
                "gpus": [
                    {
                        "memory_total_bytes": 16 * 1024**3,
                        "memory_used_bytes": 2 * 1024**3,
                    }
                ],
                "capacity": {"path": "/workspace"},
                "filesystems": [
                    {
                        "path": "/",
                        "is_dir": True,
                        "device_id": 1,
                        "free_bytes": 100 * 1024**3,
                        "inodes_free": 1000,
                    },
                    {
                        "path": "/workspace",
                        "is_dir": True,
                        "device_id": 2,
                        "free_bytes": 100 * 1024**3,
                        "inodes_free": 50,
                    },
                    {
                        "path": "/cache",
                        "is_dir": True,
                        "device_id": 2,
                        "free_bytes": 100 * 1024**3,
                        "inodes_free": 50,
                    },
                ],
            }
        }
        workload = {
            "workload": {
                "runtime": {"vram_mode": "per_gpu"},
                "capacity": {
                    "system_required_gb": 1,
                    "local_hot_required_gb": 1,
                    "cache_required_gb": 1,
                    "persistent_required_gb": 0,
                    "headroom_gb": 1,
                    "min_cpu_cores": 8,
                    "min_ram_gb": 16,
                    "ram_working_set_gb": 8,
                    "min_vram_gb": 24,
                    "min_gpu_count": 1,
                    "workspace_expected_inodes": 100,
                    "persistent_expected_inodes": 0,
                },
                "storage": {
                    "workspace": "/workspace",
                    "cache": "/cache",
                    "persistent_output": "/results",
                    "file_storage_ready": False,
                },
            }
        }
        apply_workload_runtime_gate(observation, workload)

        runtime = observation["runtime"]
        self.assertFalse(runtime["preflight_ok"])
        self.assertEqual(
            set(runtime["blockers"]),
            {
                "actual_cpu_cores_below_requirement",
                "actual_ram_below_requirement",
                "available_ram_below_working_set",
                "actual_vram_below_requirement",
                "available_vram_below_requirement",
                "filesystem_inodes_below_combined_requirement",
            },
        )

    def test_example_runtime_gate_checks_each_filesystem_and_mount(self):
        project = Path(__file__).resolve().parents[1] / "examples" / "elastic.project.toml"
        workload = inspect_workload(project)

        def observation(persistent_device):
            return {
                "runtime": {
                    "blockers": [],
                    "warnings": [],
                    "cpu": {"effective_cores": 8},
                    "load": {"one": 1},
                    "memory": {
                        "total_bytes": 32 * 1024**3,
                        "available_bytes": 24 * 1024**3,
                    },
                    "gpus": [
                        {
                            "name": "RTX 4090",
                            "memory_total_bytes": 24 * 1024**3,
                            "memory_used_bytes": 0,
                        }
                    ],
                    "capacity": {"path": "/root/autodl-tmp/paper-ablation"},
                    "filesystems": [
                        {"path": "/", "is_dir": True, "device_id": 1, "free_bytes": 100 * 1024**3, "inodes_free": 500_000},
                        {"path": "/root/autodl-tmp/paper-ablation", "is_dir": True, "device_id": 2, "free_bytes": 100 * 1024**3, "inodes_free": 500_000},
                        {"path": "/root/autodl-tmp/cache", "is_dir": True, "device_id": 2, "free_bytes": 100 * 1024**3, "inodes_free": 500_000},
                        {"path": "/root/autodl-fs/paper-ablation", "is_dir": True, "device_id": persistent_device, "free_bytes": 100 * 1024**3, "inodes_free": 500_000},
                    ],
                }
            }

        healthy = observation(3)
        apply_workload_runtime_gate(healthy, workload)
        self.assertTrue(healthy["runtime"]["preflight_ok"])

        unmounted = observation(1)
        apply_workload_runtime_gate(unmounted, workload)
        self.assertIn(
            "persistent_storage_not_mounted", unmounted["runtime"]["blockers"]
        )

        low_vram = observation(3)
        low_vram["runtime"]["gpus"][0]["memory_total_bytes"] = 16 * 1024**3
        apply_workload_runtime_gate(
            low_vram,
            workload,
            approved={"gpu_count": 1, "gpu_model": "RTX 4090"},
        )
        self.assertIn("actual_vram_below_requirement", low_vram["runtime"]["blockers"])

    def test_approved_plan_must_match_workload_and_backend(self):
        workload = {"workload": {"runtime": {"mode": "batch"}}}
        pro_plan = {
            "status": "selected",
            "workload_admission": workload,
            "project": {"data_center_list": ["westDC2"]},
            "selected": {
                "kind": "rent",
                "provider": "autodl",
                "execution_ready": True,
                "gpu_count": 1,
            },
        }

        selected = approved_selection_for_runtime(pro_plan, workload, "pro")
        self.assertEqual(selected["_runtime_approved_regions"], ["westDC2"])
        with self.assertRaisesRegex(ValueError, "backend"):
            approved_selection_for_runtime(pro_plan, workload, "elastic")
        with self.assertRaisesRegex(ValueError, "workload contract"):
            approved_selection_for_runtime(
                pro_plan,
                {"workload": {"runtime": {"mode": "interactive"}}},
                "pro",
            )

    def test_pro_runtime_region_must_be_in_approved_data_centers(self):
        observation = {
            "control_plane": {"region": "westDC3"},
            "runtime": {
                "blockers": [],
                "cpu": {"effective_cores": 1},
                "memory": {
                    "total_bytes": 2 * 1024**3,
                    "available_bytes": 2 * 1024**3,
                },
                "gpus": [
                    {
                        "name": "RTX 4090",
                        "memory_total_bytes": 24 * 1024**3,
                        "memory_used_bytes": 0,
                    }
                ],
                "filesystems": [
                    {
                        "path": "/",
                        "is_dir": True,
                        "device_id": 1,
                        "free_bytes": 10 * 1024**3,
                        "inodes_free": 100,
                    }
                ],
            },
        }
        workload = {
            "workload": {
                "runtime": {"vram_mode": "per_gpu"},
                "capacity": {
                    "system_required_gb": 1,
                    "local_hot_required_gb": 0,
                    "cache_required_gb": 0,
                    "persistent_required_gb": 0,
                    "headroom_gb": 1,
                    "min_cpu_cores": 1,
                    "min_ram_gb": 1,
                    "ram_working_set_gb": 1,
                    "min_vram_gb": 8,
                    "min_gpu_count": 1,
                    "workspace_expected_inodes": 0,
                    "persistent_expected_inodes": 0,
                },
                "storage": {
                    "workspace": "/",
                    "cache": "/",
                    "persistent_output": "/",
                    "file_storage_ready": False,
                },
            }
        }
        apply_workload_runtime_gate(
            observation,
            workload,
            approved={
                "gpu_count": 1,
                "gpu_model": "RTX 4090",
                "_runtime_approved_regions": ["westDC2"],
            },
        )

        self.assertIn(
            "actual_region_differs_from_approved_plan",
            observation["runtime"]["blockers"],
        )


if __name__ == "__main__":
    unittest.main()
