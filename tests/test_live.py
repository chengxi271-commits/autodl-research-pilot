from __future__ import annotations

import copy
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from autodl_research_pilot.live import (
    apply_live_plan,
    discover_live_context,
    load_live_catalog,
    plan_live,
)
from autodl_research_pilot import live as live_module
from autodl_research_pilot.autodl_api import AutoDLError
from autodl_research_pilot.redaction import REDACTED


CATALOG = """
[elastic]
name = "elastic-research-run"
deployment_type = "Container"
dc_list = ["westDC2", "westDC3"]
image_uuid = "image-live"
image_source = "private"
cmd = "python train.py"
preflight_cmd = "bash /root/autodl-fs/live-unit-test/preflight.sh"
cuda_v_from = 118
cuda_v_to = 128
cpu_num_from = 4
cpu_num_to = 16
memory_size_from = 16
memory_size_to = 64
price_from_cny = 0.1
reuse_container = false
page_size = 2
setup_hours = 0.2
transfer_hours = 0.3

[[gpu_profiles]]
profile_id = "value"
gpu_name = "RTX 3090"
vram_gb = 24
performance_factor = 1.0
performance_confidence = 0.8
price_ceiling_cny = 2.0

[[gpu_profiles]]
profile_id = "fast"
gpu_name = "RTX 4090"
vram_gb = 24
performance_factor = 2.0
performance_confidence = 0.9
price_ceiling_cny = 3.5
"""


PROJECT = """
[project]
name = "live-unit-test"
reference_runtime_hours = 20
prediction_confidence = 0.9
min_vram_gb = 24
max_gpus = 1
budget_cny = 100
deadline_hours = 48
profile = "balanced"
stop_policy = "container_command_completion_or_human_stop"

[project.admission]
scientific_go = true
smoke_passed = true
data_ready = true
environment_ready = true
checkpoint_ready = true

[project.runtime]
mode = "batch"
phase = "full"
launch_policy = "embedded_preflight"
requires_jupyter = false
requires_restart = false

[project.capacity]
system_required_gb = 15
local_hot_required_gb = 20
cache_required_gb = 5
persistent_required_gb = 5
headroom_gb = 5
workspace_expected_inodes = 1000
persistent_expected_inodes = 500
min_cpu_cores = 4
min_ram_gb = 16
ram_working_set_gb = 12
min_gpu_count = 1

[project.storage]
workspace = "/root/autodl-tmp/live-unit-test"
cache = "/root/autodl-tmp/cache"
persistent_output = "/root/autodl-fs/live-unit-test"
prepared_regions = ["westDC2", "westDC3"]
file_storage_ready = true

[project.network]
download_gb = 0
sources = []
cache_ready = true
"""


class FakeClient:
    def __init__(self) -> None:
        self.wallet_calls = 0
        self.deployment_pages: list[int] = []
        self.image_pages: list[int] = []
        self.stock_calls: list[dict[str, object]] = []
        self.create_calls: list[tuple[dict[str, object], bool]] = []
        self.active_deployment_names: list[str] = []
        self.wallet = {"assets_cny": 200.0, "voucher_balance_cny": 0.0}
        self.deployment_access = True
        self.stock: dict[tuple[str, str], int] = {
            ("westDC2", "RTX 3090"): 1,
            ("westDC3", "RTX 3090"): 0,
            ("westDC2", "RTX 4090"): 1,
            ("westDC3", "RTX 4090"): 1,
        }

    def wallet_balance(self):
        self.wallet_calls += 1
        return {**self.wallet, "token": "wallet-secret"}

    def enterprise_list_deployments(
        self,
        page_index=1,
        page_size=10,
        name=None,
        status=None,
        deployment_uuid=None,
    ):
        if not self.deployment_access:
            raise AutoDLError(code="BadRequest", msg="no resource access", http_status=200)
        self.deployment_pages.append(page_index)
        if name is not None or status is not None or deployment_uuid is not None:
            return {
                "list": [
                    {"uuid": "deployment-active", "name": value, "status": "running"}
                    for value in self.active_deployment_names
                    if name is None or value == name
                ],
                "page_index": page_index,
                "page_size": page_size,
                "max_page": 1,
            }
        values = {
            1: [
                {
                    "uuid": "deployment-1",
                    "status": "stopped",
                    "root_password": "deployment-secret",
                }
            ],
            2: [{"uuid": "deployment-2", "status": "stopped"}],
        }
        return {
            "list": values[page_index],
            "page_index": page_index,
            "page_size": page_size,
            "max_page": 2,
        }

    def enterprise_list_private_images(self, page_index=1, page_size=10):
        self.image_pages.append(page_index)
        values = {
            1: [
                {
                    "image_uuid": "image-live",
                    "status": "finished",
                    "jupyter_token": "image-secret",
                }
            ],
            2: [{"image_uuid": "image-2", "status": "finished"}],
        }
        return {
            "list": values[page_index],
            "page_index": page_index,
            "page_size": page_size,
            "max_page": 2,
        }

    def enterprise_gpu_stock(self, payload):
        request = dict(payload)
        self.stock_calls.append(request)
        key = (request["region_sign"], request["gpu_name_set"][0])
        count = self.stock.get(key, 0)
        return {
            "list": [
                {
                    "gpu_name": key[1],
                    "idle_gpu_num": count,
                    "total_gpu_num": max(1, count),
                }
            ]
        }

    def enterprise_create_deployment(self, payload, *, confirm=False):
        self.create_calls.append((copy.deepcopy(dict(payload)), confirm))
        self.active_deployment_names.append(str(payload["name"]))
        return {"deployment_uuid": "deployment-1"}


class LiveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        directory = Path(self.temp.name)
        self.catalog_path = directory / "catalog.toml"
        self.project_path = directory / "project.toml"
        self.catalog_path.write_text(CATALOG, encoding="utf-8")
        self.project_path.write_text(PROJECT, encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_load_catalog_normalizes_price_and_enforces_single_gpu(self) -> None:
        catalog = load_live_catalog(self.catalog_path)

        self.assertEqual(catalog["elastic"]["price_from"], 100)
        self.assertEqual(catalog["gpu_profiles"][1]["price_to"], 3500)
        self.assertEqual(catalog["gpu_profiles"][0]["gpu_num"], 1)

        invalid = Path(self.temp.name) / "invalid.toml"
        invalid.write_text(CATALOG.replace('profile_id = "value"', 'gpu_num = 2\nprofile_id = "value"'), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "gpu_num=1"):
            load_live_catalog(invalid)

    def test_stock_parser_does_not_borrow_another_model_count(self) -> None:
        response = [
            {"RTX 3090": {"idle_gpu_num": 7, "total_gpu_num": 10}},
            {"RTX 4090": {"idle_gpu_num": 0, "total_gpu_num": 8}},
        ]

        self.assertEqual(live_module._available_count(response, "RTX 4090"), 0)
        self.assertEqual(live_module._available_count(response, "RTX 3090"), 7)

    def test_discovery_reads_every_page_and_redacts_context(self) -> None:
        client = FakeClient()
        context = discover_live_context(client, load_live_catalog(self.catalog_path))

        self.assertEqual(client.wallet_calls, 1)
        self.assertEqual(client.deployment_pages, [1, 2])
        self.assertEqual(client.image_pages, [1, 2])
        self.assertEqual(len(client.stock_calls), 4)
        self.assertEqual(
            [item["uuid"] for item in context["deployments"]],
            ["deployment-1", "deployment-2"],
        )
        self.assertEqual(context["deployments"][0]["root_password"], REDACTED)
        self.assertEqual(context["images"][0]["jupyter_token"], REDACTED)
        self.assertEqual(context["wallet"]["token"], REDACTED)
        self.assertIn("+00:00", context["observed_at"])

    def test_optional_deployment_read_permission_does_not_block_stock_plan(self) -> None:
        client = FakeClient()
        client.deployment_access = False

        context = discover_live_context(client, load_live_catalog(self.catalog_path))
        decision = plan_live(
            client, self.project_path, self.catalog_path, profile="time", context=context
        )

        self.assertFalse(context["access"]["deployments"]["ok"])
        self.assertEqual(context["deployments"], [])
        self.assertEqual(decision["status"], "selected")
        self.assertFalse(decision["selected"]["execution_ready"])
        self.assertIn(
            "enterprise_deployment_access", decision["selected"]["needs_input"]
        )

    def test_reused_context_must_match_the_requested_catalog(self) -> None:
        client = FakeClient()
        context = discover_live_context(client, load_live_catalog(self.catalog_path))
        changed_catalog = Path(self.temp.name) / "changed-catalog.toml"
        changed_catalog.write_text(
            CATALOG.replace('gpu_name = "RTX 4090"', 'gpu_name = "L40S"'),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "catalog does not match"):
            plan_live(
                client,
                self.project_path,
                changed_catalog,
                context=context,
            )

    def test_plan_builds_price_bounded_single_gpu_container_payload(self) -> None:
        client = FakeClient()
        context = discover_live_context(client, load_live_catalog(self.catalog_path))

        decision = plan_live(
            client,
            self.project_path,
            self.catalog_path,
            profile="time",
            context=context,
        )

        selected = decision["selected"]
        self.assertEqual(selected["live_profile_id"], "fast")
        self.assertEqual(selected["live_region"], "westDC2")
        self.assertEqual(selected["execution_backend"], "autodl_elastic")
        self.assertEqual(selected["hourly_price_per_gpu"], 3.5)
        self.assertTrue(selected["execution_ready"])
        payload = selected["autodl_elastic_payload"]
        self.assertEqual(payload["deployment_type"], "Container")
        self.assertEqual(payload["name"], "elastic-research-run")
        template = payload["container_template"]
        self.assertEqual(template["dc_list"], ["westDC2"])
        self.assertEqual(template["gpu_name_set"], ["RTX 4090"])
        self.assertEqual(template["gpu_num"], 1)
        self.assertEqual(template["price_from"], 100)
        self.assertEqual(template["price_to"], 3500)
        self.assertEqual(template["image_uuid"], "image-live")
        self.assertEqual(
            template["cmd"],
            "bash /root/autodl-fs/live-unit-test/preflight.sh && python train.py",
        )
        self.assertEqual(template["cpu_num_from"], 4)
        self.assertEqual(template["memory_size_to"], 64)

    def test_regions_are_separate_candidates_with_region_specific_transfer(self) -> None:
        catalog = Path(self.temp.name) / "regional.toml"
        catalog.write_text(
            CATALOG
            + """

[gpu_profiles.region_overrides.westDC2]
transfer_hours = 8

[gpu_profiles.region_overrides.westDC3]
transfer_hours = 0.05
""",
            encoding="utf-8",
        )
        decision = plan_live(FakeClient(), self.project_path, catalog, profile="time")

        self.assertEqual(decision["selected"]["live_region"], "westDC3")
        self.assertEqual(
            decision["selected"]["autodl_elastic_payload"]["container_template"]["dc_list"],
            ["westDC3"],
        )

    def test_unprepared_selected_region_is_not_execution_ready(self) -> None:
        project = Path(self.temp.name) / "one-region-project.toml"
        project.write_text(
            PROJECT.replace(
                'prepared_regions = ["westDC2", "westDC3"]',
                'prepared_regions = ["westDC2"]',
            ),
            encoding="utf-8",
        )
        catalog = Path(self.temp.name) / "regional.toml"
        catalog.write_text(
            CATALOG
            + """

[gpu_profiles.region_overrides.westDC2]
transfer_hours = 8

[gpu_profiles.region_overrides.westDC3]
transfer_hours = 0.05
""",
            encoding="utf-8",
        )
        decision = plan_live(FakeClient(), project, catalog, profile="time")

        self.assertEqual(decision["selected"]["live_region"], "westDC3")
        self.assertFalse(decision["selected"]["execution_ready"])
        self.assertIn(
            "selected_region_storage_not_prepared",
            decision["selected"]["needs_input"],
        )

    def test_missing_workload_contract_blocks_confirmed_elastic_creation(self) -> None:
        project = Path(self.temp.name) / "legacy-project.toml"
        project.write_text(PROJECT.split("\n[project.runtime]", 1)[0], encoding="utf-8")
        client = FakeClient()
        decision = plan_live(client, project, self.catalog_path, profile="time")

        self.assertFalse(decision["selected"]["execution_ready"])
        self.assertIn("workload_contract", decision["selected"]["needs_input"])
        result = apply_live_plan(client, decision, confirm=True)
        self.assertFalse(result["executed"])
        self.assertIn("workload_contract", result["blockers"])

    def test_elastic_cpu_and_memory_floors_must_cover_workload(self) -> None:
        project = Path(self.temp.name) / "large-host-project.toml"
        project.write_text(
            PROJECT.replace("min_cpu_cores = 4", "min_cpu_cores = 8").replace(
                "min_ram_gb = 16", "min_ram_gb = 32"
            ),
            encoding="utf-8",
        )
        decision = plan_live(FakeClient(), project, self.catalog_path, profile="time")

        self.assertFalse(decision["selected"]["execution_ready"])
        self.assertIn(
            "elastic_cpu_floor_below_workload", decision["selected"]["needs_input"]
        )
        self.assertIn(
            "elastic_memory_floor_below_workload", decision["selected"]["needs_input"]
        )

    def test_full_elastic_run_needs_regional_network_audition(self) -> None:
        project = Path(self.temp.name) / "network-project.toml"
        unmeasured = PROJECT.replace(
            "download_gb = 0\nsources = []\ncache_ready = true",
            'download_gb = 10\nsources = ["huggingface"]\n'
            'primary_download_source = "huggingface"\ncache_ready = false',
        )
        project.write_text(unmeasured, encoding="utf-8")
        full = plan_live(FakeClient(), project, self.catalog_path, profile="time")
        self.assertIn("network_audition_required", full["selected"]["needs_input"])

        project.write_text(
            unmeasured.replace('phase = "full"', 'phase = "audition"'),
            encoding="utf-8",
        )
        audition = plan_live(FakeClient(), project, self.catalog_path, profile="time")
        self.assertNotIn(
            "network_audition_required", audition["selected"]["needs_input"]
        )

    def test_private_image_must_be_visible_and_ready(self) -> None:
        client = FakeClient()
        context = discover_live_context(client, load_live_catalog(self.catalog_path))
        context["images"] = []

        decision = plan_live(client, self.project_path, self.catalog_path, context=context)

        self.assertEqual(decision["status"], "selected")
        self.assertFalse(decision["selected"]["execution_ready"])
        self.assertIn("private_image_not_found", decision["selected"]["needs_input"])

    def test_public_image_uses_the_documented_uuid_without_private_lookup(self) -> None:
        public_catalog = Path(self.temp.name) / "public-catalog.toml"
        public_catalog.write_text(
            CATALOG.replace('image_source = "private"', 'image_source = "public"'),
            encoding="utf-8",
        )
        client = FakeClient()
        context = discover_live_context(client, load_live_catalog(public_catalog))
        context["images"] = []
        context["access"]["images"] = {"ok": False}

        decision = plan_live(client, self.project_path, public_catalog, context=context)

        self.assertTrue(decision["selected"]["execution_ready"])
        self.assertEqual(
            decision["selected"]["autodl_elastic_image_source"], "public"
        )

    def test_plan_without_stock_is_explicit(self) -> None:
        client = FakeClient()
        client.stock = {}

        decision = plan_live(client, self.project_path, self.catalog_path)

        self.assertEqual(decision["status"], "no_live_stock")
        self.assertIsNone(decision["selected"])

    def test_wallet_capacity_is_a_live_budget_bound(self) -> None:
        client = FakeClient()
        client.wallet = {"assets_cny": 1.0, "voucher_balance_cny": 0.0}

        decision = plan_live(client, self.project_path, self.catalog_path)

        self.assertEqual(decision["status"], "no_feasible_candidate")
        self.assertEqual(decision["project"]["requested_budget"], 100.0)
        self.assertEqual(decision["project"]["effective_budget"], 1.0)
        self.assertEqual(decision["live_finance"]["wallet_capacity_cny"], 1.0)

    def test_preview_is_local_and_does_not_call_client(self) -> None:
        client = FakeClient()
        context = discover_live_context(client, load_live_catalog(self.catalog_path))
        decision = plan_live(
            client, self.project_path, self.catalog_path, profile="time", context=context
        )
        wallet_calls = client.wallet_calls
        stock_calls = len(client.stock_calls)

        result = apply_live_plan(client, decision)

        self.assertTrue(result["preview"])
        self.assertFalse(result["executed"])
        self.assertEqual(result["request_preview"]["path"], "/api/v1/dev/deployment")
        self.assertEqual(client.wallet_calls, wallet_calls)
        self.assertEqual(len(client.stock_calls), stock_calls)
        self.assertEqual(client.create_calls, [])

    def test_apply_rejects_stock_requests_not_bound_to_frozen_catalog(self) -> None:
        client = FakeClient()
        decision = plan_live(client, self.project_path, self.catalog_path, profile="time")
        decision = copy.deepcopy(decision)
        decision["live_context"]["stock_checks"][0]["request"]["gpu_name_set"] = [
            "L40S"
        ]

        with self.assertRaisesRegex(ValueError, "request does not match"):
            apply_live_plan(client, decision, confirm=True)

        self.assertEqual(client.create_calls, [])

    def test_confirm_refreshes_wallet_and_stock_before_create(self) -> None:
        client = FakeClient()
        context = discover_live_context(client, load_live_catalog(self.catalog_path))
        decision = plan_live(
            client, self.project_path, self.catalog_path, profile="time", context=context
        )
        client.wallet_calls = 0
        client.stock_calls.clear()

        result = apply_live_plan(client, decision, confirm=True)

        self.assertTrue(result["executed"])
        self.assertEqual(client.wallet_calls, 1)
        self.assertEqual(len(client.stock_calls), 4)
        self.assertEqual(len(client.create_calls), 1)
        payload, confirmed = client.create_calls[0]
        self.assertTrue(confirmed)
        self.assertEqual(payload["container_template"]["price_to"], 3500)

    def test_confirmed_plan_cannot_create_a_second_active_deployment(self) -> None:
        client = FakeClient()
        decision = plan_live(client, self.project_path, self.catalog_path, profile="time")

        first = apply_live_plan(client, decision, confirm=True)
        second = apply_live_plan(client, decision, confirm=True)

        self.assertTrue(first["executed"])
        self.assertFalse(second["executed"])
        self.assertIn("active_deployment_with_same_name", second["blockers"])
        self.assertEqual(len(client.create_calls), 1)

    def test_ambiguous_create_is_reconciled_by_unique_name_without_resend(self) -> None:
        client = FakeClient()
        decision = plan_live(client, self.project_path, self.catalog_path, profile="time")

        def ambiguous(payload, *, confirm=False):
            client.create_calls.append((copy.deepcopy(dict(payload)), confirm))
            client.active_deployment_names.append(str(payload["name"]))
            raise AutoDLError(
                code="TransportError", msg="connection reset", category="transient"
            )

        client.enterprise_create_deployment = ambiguous
        result = apply_live_plan(client, decision, confirm=True)

        self.assertTrue(result["executed"])
        self.assertTrue(result["result"]["recovered_after_ambiguous_create"])
        self.assertEqual(len(client.create_calls), 1)

    def test_ambiguous_create_without_reconciled_resource_is_not_resent(self) -> None:
        client = FakeClient()
        decision = plan_live(client, self.project_path, self.catalog_path, profile="time")

        def ambiguous(payload, *, confirm=False):
            client.create_calls.append((copy.deepcopy(dict(payload)), confirm))
            raise AutoDLError(
                code="TransportError", msg="connection reset", category="transient"
            )

        client.enterprise_create_deployment = ambiguous
        result = apply_live_plan(client, decision, confirm=True)

        self.assertFalse(result["executed"])
        self.assertTrue(result["outcome_unknown"])
        self.assertEqual(len(client.create_calls), 1)

    def test_confirm_requires_replan_when_another_profile_becomes_available(self) -> None:
        client = FakeClient()
        client.stock = {
            ("westDC2", "RTX 4090"): 1,
            ("westDC3", "RTX 4090"): 1,
        }
        decision = plan_live(client, self.project_path, self.catalog_path, profile="economy")
        client.stock[("westDC2", "RTX 3090")] = 1

        result = apply_live_plan(client, decision, confirm=True)

        self.assertFalse(result["executed"])
        self.assertIn("live_inventory_changed_replan_required", result["blockers"])
        self.assertEqual(client.create_calls, [])

    def test_equivalent_region_becoming_available_does_not_force_replan(self) -> None:
        client = FakeClient()
        client.stock = {("westDC2", "RTX 4090"): 1}
        decision = plan_live(client, self.project_path, self.catalog_path, profile="time")
        client.stock[("westDC3", "RTX 4090")] = 1

        result = apply_live_plan(client, decision, confirm=True)

        self.assertTrue(result["executed"])
        self.assertNotIn(
            "live_inventory_changed_replan_required", result.get("blockers", [])
        )

    def test_confirm_ignores_a_losing_profile_becoming_unavailable(self) -> None:
        client = FakeClient()
        decision = plan_live(client, self.project_path, self.catalog_path, profile="time")
        client.stock[("westDC2", "RTX 3090")] = 0
        client.stock[("westDC3", "RTX 3090")] = 0

        result = apply_live_plan(client, decision, confirm=True)

        self.assertTrue(result["executed"])
        self.assertNotIn(
            "live_inventory_changed_replan_required", result.get("blockers", [])
        )
        self.assertEqual(len(client.create_calls), 1)

    def test_confirm_blocks_when_stock_disappears(self) -> None:
        client = FakeClient()
        context = discover_live_context(client, load_live_catalog(self.catalog_path))
        decision = plan_live(
            client, self.project_path, self.catalog_path, profile="time", context=context
        )
        client.stock = {}
        client.stock_calls.clear()

        result = apply_live_plan(client, decision, confirm=True)

        self.assertFalse(result["executed"])
        self.assertIn("live_stock_unavailable", result["blockers"])
        self.assertEqual(client.create_calls, [])

    def test_confirm_blocks_when_wallet_falls_below_plan_cost(self) -> None:
        client = FakeClient()
        context = discover_live_context(client, load_live_catalog(self.catalog_path))
        decision = plan_live(
            client, self.project_path, self.catalog_path, profile="time", context=context
        )
        client.wallet = {"assets_cny": 0.5, "voucher_balance_cny": 0.0}

        result = apply_live_plan(client, decision, confirm=True)

        self.assertFalse(result["executed"])
        self.assertIn("wallet_below_conservative_cost", result["blockers"])
        self.assertEqual(client.create_calls, [])

    def test_confirm_rechecks_frozen_deadline(self) -> None:
        client = FakeClient()
        context = discover_live_context(client, load_live_catalog(self.catalog_path))
        decision = plan_live(
            client, self.project_path, self.catalog_path, profile="time", context=context
        )
        decision = copy.deepcopy(decision)
        decision["project"]["deadline_at"] = (
            datetime.now(timezone.utc) - timedelta(minutes=1)
        ).isoformat()
        decision["project"]["deadline_hours"] = None

        result = apply_live_plan(client, decision, confirm=True)

        self.assertFalse(result["executed"])
        self.assertIn("deadline_no_longer_feasible", result["blockers"])
        self.assertEqual(client.create_calls, [])


if __name__ == "__main__":
    unittest.main()
