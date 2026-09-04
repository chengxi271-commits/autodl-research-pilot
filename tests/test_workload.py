from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

from autodl_research_pilot.models import GpuOffer, PolicyConfig, ProjectConfig
from autodl_research_pilot.scheduler import plan as schedule_plan
from autodl_research_pilot.workload import (
    apply_pro_network_transfer_floor,
    calibrate_audition,
    inspect_workload,
    merge_network_probe_urls,
    suggested_network_probe_url,
    suggested_network_probe_urls,
)


def workload_mapping(**overrides):
    document = {
        "project": {
            "reference_runtime_hours": 30,
            "min_vram_gb": 24,
            "runtime": {
                "mode": "batch",
                "phase": "full",
                "launch_policy": "product_default",
                "requires_jupyter": False,
                "requires_restart": False,
            },
            "capacity": {
                "system_required_gb": 20,
                "local_hot_required_gb": 30,
                "cache_required_gb": 5,
                "persistent_required_gb": 8,
                "headroom_gb": 10,
                "workspace_expected_inodes": 20_000,
                "persistent_expected_inodes": 10_000,
                "min_cpu_cores": 8,
                "min_ram_gb": 32,
                "ram_working_set_gb": 24,
                "min_gpu_count": 1,
            },
            "storage": {
                "workspace": "/root/autodl-tmp/run",
                "cache": "/root/autodl-tmp/cache",
                "persistent_output": "/root/autodl-fs/run",
                "prepared_regions": ["westDC2"],
                "file_storage_ready": True,
            },
            "network": {
                "download_gb": 0,
                "sources": [],
                "cache_ready": True,
            },
        }
    }
    for dotted, value in overrides.items():
        section, field = dotted.split("__", 1)
        document["project"][section][field] = value
    return document


class WorkloadAdmissionTests(unittest.TestCase):
    def test_pro_plan_uses_primary_source_regional_transfer_floor(self) -> None:
        admission = inspect_workload(
            workload_mapping(
                network__download_gb=80,
                network__sources=["huggingface", "pypi"],
                network__primary_download_source="huggingface",
                network__cache_ready=False,
                network__observed_mbps=10,
            )
        )
        project = ProjectConfig(
            name="network-bound",
            reference_runtime_hours=4,
            min_vram_gb=24,
            budget=100,
            deadline_hours=20,
            stop_policy="human_power_off_after_results",
            data_center_list=("westDC2",),
            admission={
                "scientific_go": True,
                "smoke_passed": True,
                "data_ready": True,
                "environment_ready": True,
                "checkpoint_ready": True,
            },
        )
        offer = GpuOffer(
            offer_id="pro-fast",
            name="Pro fast",
            kind="rent",
            provider="autodl",
            gpu_model="GPU_24G",
            gpu_spec_uuid="gpu-24g",
            vram_gb=24,
            available_gpus=1,
            price_per_gpu_hour=1,
            performance_factor=1,
            performance_confidence=1,
            transfer_hours=0.1,
            quote_is_current=True,
        )

        adjusted = apply_pro_network_transfer_floor(project, (offer,), admission)
        expected = 80 * 8000 / (10 * 0.70) / 3600
        self.assertTrue(
            math.isclose(adjusted[0].transfer_hours, expected, rel_tol=1e-12)
        )
        result = schedule_plan(project, adjusted, PolicyConfig())
        self.assertEqual(result["status"], "no_feasible_candidate")
        self.assertTrue(
            any(
                any(reason.startswith("deadline:") for reason in item["reasons"])
                for item in result["rejected_candidates"]
            )
        )

    def test_audition_calibrates_compute_and_network_without_editing_source(self) -> None:
        document = workload_mapping(
            network__download_gb=10,
            network__sources=["huggingface"],
            network__primary_download_source="huggingface",
            network__cache_ready=False,
        )
        result = calibrate_audition(
            document,
            profile_id="fast",
            region="westDC2",
            work_fraction=0.1,
            observed_compute_seconds=3600,
            observed_download_bytes=1_000_000_000,
            observed_download_seconds=100,
        )
        self.assertEqual(result["projected_full_compute_hours"], 10)
        self.assertEqual(result["performance_factor"], 3)
        self.assertEqual(result["observed_mbps"], 80)
        self.assertEqual(result["primary_download_source"], "huggingface")
        self.assertEqual(
            result["network_measurement"]["region"], "westDC2"
        )
        self.assertEqual(
            result["network_measurement"]["source"], "huggingface"
        )
        self.assertEqual(
            result["project_network_update"],
            {"observed_mbps_by_region": {"westDC2": 80}},
        )

    def test_45_gb_system_plus_10_gb_headroom_derives_25_gb_expansion(self):
        result = inspect_workload(
            workload_mapping(capacity__system_required_gb=45, capacity__headroom_gb=10)
        )

        self.assertEqual(result["status"], "complete")
        self.assertTrue(result["pro"]["compatible"])
        self.assertEqual(result["pro"]["expand_system_disk_by_gb"], 25)
        self.assertEqual(result["pro"]["required_system_disk_gb"], 55)

    def test_more_than_530_gb_total_system_requirement_blocks_pro(self):
        result = inspect_workload(
            workload_mapping(
                capacity__system_required_gb=521,
                capacity__headroom_gb=10,
                capacity__local_hot_required_gb=60,
            )
        )

        self.assertFalse(result["pro"]["compatible"])
        self.assertEqual(result["pro"]["required_expand_system_disk_by_gb"], 501)
        self.assertIsNone(result["pro"]["expand_system_disk_by_gb"])
        self.assertIn(
            "system_disk_expansion_exceeds_api_limit", result["pro"]["blockers"]
        )
        self.assertIsNone(result["recommended_backend"])

    def test_elastic_hot_storage_plus_headroom_over_50_gb_is_blocked(self):
        result = inspect_workload(
            workload_mapping(
                capacity__local_hot_required_gb=45,
                capacity__headroom_gb=6,
            )
        )

        self.assertFalse(result["elastic"]["compatible"])
        self.assertEqual(result["elastic"]["required_local_disk_gb"], 56)
        self.assertIn(
            "local_disk_capacity_exceeds_50_gb", result["elastic"]["blockers"]
        )
        self.assertIsNone(result["recommended_backend"])

    def test_interactive_or_jupyter_or_restart_selects_pro(self):
        result = inspect_workload(
            workload_mapping(
                runtime__mode="interactive",
                runtime__requires_jupyter=True,
                runtime__requires_restart=True,
            )
        )

        self.assertEqual(result["recommended_backend"], "pro")
        self.assertEqual(
            result["elastic"]["blockers"],
            ["interactive_runtime", "jupyter_required", "restart_required"],
        )

    def test_batch_with_prepared_file_storage_selects_elastic(self):
        result = inspect_workload(workload_mapping())

        self.assertTrue(result["elastic"]["compatible"])
        self.assertEqual(result["compatible_backends"], ["pro", "elastic"])
        self.assertIsNone(result["recommended_backend"])
        self.assertTrue(result["requires_cost_time_comparison"])
        self.assertIsNone(result["default_new_backend"])
        self.assertEqual(result["elastic"]["prepared_regions"], ["westDC2"])

    def test_persistent_output_without_prepared_storage_blocks_elastic(self):
        result = inspect_workload(
            workload_mapping(
                storage__file_storage_ready=False,
                storage__prepared_regions=[],
            )
        )

        self.assertFalse(result["elastic"]["compatible"])
        self.assertIn("persistent_storage_not_ready", result["elastic"]["blockers"])
        self.assertEqual(result["recommended_backend"], "pro")

    def test_file_storage_inode_limit_blocks_elastic(self):
        result = inspect_workload(
            workload_mapping(capacity__persistent_expected_inodes=200_001)
        )
        self.assertIn(
            "file_storage_inode_limit_exceeded", result["elastic"]["blockers"]
        )

    def test_download_without_cache_or_observation_requires_audition(self):
        result = inspect_workload(
            workload_mapping(
                network__download_gb=40,
                network__sources=["huggingface", "github", "pypi", "conda"],
                network__primary_download_source="huggingface",
                network__cache_ready=False,
            )
        )

        self.assertTrue(result["audition_required"])
        self.assertIsNone(result["conservative_transfer_hours"])
        policies = result["network_plan"]["command_scoped"]
        self.assertEqual(policies["huggingface"]["turbo"], "probe_then_use")
        self.assertTrue(policies["huggingface"]["disable_xet"])
        self.assertTrue(policies["huggingface"]["resume"])
        self.assertEqual(policies["github"]["turbo"], "probe_then_use")
        self.assertFalse(policies["pypi"]["turbo"])
        self.assertTrue(policies["pypi"]["unset_proxy"])
        self.assertEqual(policies["conda"]["preferred"], "domestic_package_index")
        self.assertEqual(
            result["network_plan"]["bulk_data"]["preferred"],
            "same_region_file_storage_or_oss",
        )

    def test_elastic_requires_embedded_preflight_before_immediate_cmd(self):
        result = inspect_workload(
            workload_mapping(runtime__launch_policy="manual_after_preflight")
        )
        self.assertIn("embedded_preflight_required", result["elastic"]["blockers"])

    def test_product_default_resolves_to_each_products_reliable_preflight(self):
        result = inspect_workload(workload_mapping())

        self.assertEqual(
            result["pro"]["resolved_launch_policy"], "manual_after_preflight"
        )
        self.assertEqual(
            result["elastic"]["resolved_launch_policy"], "embedded_preflight"
        )
        self.assertTrue(result["pro"]["compatible"])
        self.assertTrue(result["elastic"]["compatible"])

    def test_explicit_embedded_preflight_is_not_a_reliable_pro_gate(self):
        result = inspect_workload(
            workload_mapping(runtime__launch_policy="embedded_preflight")
        )

        self.assertFalse(result["pro"]["compatible"])
        self.assertIn(
            "pro_embedded_preflight_not_reliable", result["pro"]["blockers"]
        )
        self.assertTrue(result["elastic"]["compatible"])

    def test_pro_data_disk_demand_requires_post_create_df(self):
        result = inspect_workload(workload_mapping())

        self.assertTrue(result["pro"]["post_create_data_disk_preflight_required"])
        self.assertIsNone(result["pro"]["data_disk_capacity_gb"])
        self.assertEqual(result["pro"]["required_data_disk_gb"], 45)

    def test_audition_phase_is_explicit_when_network_is_unmeasured(self):
        result = inspect_workload(
            workload_mapping(
                runtime__phase="audition",
                network__download_gb=10,
                network__sources=["huggingface"],
                network__primary_download_source="huggingface",
                network__cache_ready=False,
            )
        )
        self.assertTrue(result["audition_required"])
        self.assertEqual(result["workload"]["runtime"]["phase"], "audition")

    def test_uncached_download_requires_primary_source_and_membership(self):
        missing = inspect_workload(
            workload_mapping(
                network__download_gb=1,
                network__sources=["huggingface", "pypi"],
                network__cache_ready=False,
            )
        )
        self.assertFalse(missing["complete"])
        self.assertIn(
            "project.network.primary_download_source", missing["missing_fields"]
        )

        with self.assertRaisesRegex(ValueError, "must be one of"):
            inspect_workload(
                workload_mapping(
                    network__download_gb=1,
                    network__sources=["huggingface"],
                    network__primary_download_source="pypi",
                    network__cache_ready=False,
                )
            )

    def test_observed_network_computes_conservative_transfer_hours(self):
        result = inspect_workload(
            workload_mapping(
                network__download_gb=10,
                network__sources=["huggingface"],
                network__primary_download_source="huggingface",
                network__cache_ready=False,
                network__observed_mbps=100,
            )
        )

        expected = 10 * 8000 / (100 * 0.70) / 3600
        self.assertFalse(result["audition_required"])
        self.assertTrue(
            math.isclose(result["conservative_transfer_hours"], expected, rel_tol=1e-12)
        )
        self.assertEqual(result["network_plan"]["conservative_mbps"], 70)

    def test_probe_url_uses_source_alias_and_never_defaults_unknown_to_hf(self):
        github = inspect_workload(
            workload_mapping(
                network__download_gb=1,
                network__sources=["github.com"],
                network__primary_download_source="github.com",
                network__cache_ready=False,
                network__observed_mbps=10,
            )
        )
        unknown = inspect_workload(
            workload_mapping(
                network__download_gb=1,
                network__sources=["private-object-store"],
                network__primary_download_source="private-object-store",
                network__cache_ready=False,
                network__observed_mbps=10,
            )
        )
        self.assertEqual(
            suggested_network_probe_url(github), "https://github.com/robots.txt"
        )
        self.assertEqual(
            suggested_network_probe_urls(github),
            {"github.com": "https://github.com/robots.txt"},
        )
        self.assertIsNone(suggested_network_probe_url(unknown))
        self.assertEqual(
            merge_network_probe_urls(
                unknown,
                {
                    "private-object-store": "https://data.example.test/probe.bin",
                },
            ),
            {"private-object-store": "https://data.example.test/probe.bin"},
        )
        with self.assertRaisesRegex(ValueError, "declared"):
            merge_network_probe_urls(
                github, {"pypi": "https://pypi.org/simple/pip/"}
            )

    def test_network_observation_is_bound_to_region(self):
        with self.assertRaisesRegex(ValueError, "observed_mbps_by_region"):
            inspect_workload(
                workload_mapping(
                    storage__prepared_regions=["westDC2", "westDC3"],
                    network__download_gb=10,
                    network__sources=["huggingface"],
                    network__primary_download_source="huggingface",
                    network__cache_ready=False,
                    network__observed_mbps=100,
                )
            )
        result = inspect_workload(
            workload_mapping(
                storage__prepared_regions=["westDC2", "westDC3"],
                network__download_gb=10,
                network__sources=["huggingface"],
                network__primary_download_source="huggingface",
                network__cache_ready=False,
                network__observed_mbps_by_region={"westDC2": 100},
            )
        )
        self.assertIn(
            "westDC2",
            result["network_plan"]["conservative_transfer_hours_by_region"],
        )
        self.assertNotIn(
            "westDC3",
            result["network_plan"]["conservative_transfer_hours_by_region"],
        )

    def test_missing_fields_are_explicit_and_do_not_produce_recommendation(self):
        result = inspect_workload(
            {
                "project": {
                    "runtime": {"mode": "batch"},
                    "capacity": {"system_required_gb": 20},
                }
            }
        )

        self.assertEqual(result["status"], "missing")
        self.assertFalse(result["complete"])
        self.assertIn(
            "project.runtime.requires_jupyter", result["missing_fields"]
        )
        self.assertIn("project.storage.workspace", result["missing_fields"])
        self.assertIn("project.network.download_gb", result["missing_fields"])
        self.assertIsNone(result["recommended_backend"])
        self.assertIsNone(result["pro"])
        self.assertIsNone(result["elastic"])

    def test_invalid_numbers_paths_regions_and_booleans_are_rejected(self):
        invalid_cases = (
            (workload_mapping(capacity__headroom_gb=float("nan")), "finite"),
            (workload_mapping(storage__workspace="relative/run"), "absolute POSIX"),
            (
                workload_mapping(storage__prepared_regions=["west DC2"]),
                "whitespace",
            ),
            (
                workload_mapping(storage__prepared_regions=["westDC2/path"]),
                "region identifiers",
            ),
            (workload_mapping(network__cache_ready="false"), "boolean"),
            (workload_mapping(network__observed_mbps=0), "> 0"),
            (
                workload_mapping(
                    network__download_gb=1,
                    network__sources=[],
                    network__cache_ready=False,
                ),
                "must not be empty",
            ),
        )
        for document, message in invalid_cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    inspect_workload(document)

    def test_reads_toml_path_and_restart_alias(self):
        text = """
[project]
min_vram_gb = 24

[project.runtime]
mode = "interactive"
phase = "full"
launch_policy = "manual_after_preflight"
requires_jupyter = false
restart = true

[project.capacity]
system_required_gb = 45
local_hot_required_gb = 20
cache_required_gb = 5
persistent_required_gb = 2
headroom_gb = 10
workspace_expected_inodes = 100
persistent_expected_inodes = 50
min_cpu_cores = 4
min_ram_gb = 16
ram_working_set_gb = 12
min_gpu_count = 1

[project.storage]
workspace = "/root/work"
cache = "/root/autodl-tmp/cache"
persistent_output = "/root/autodl-fs/run"
prepared_regions = ["westDC2"]
file_storage_ready = true

[project.network]
download_gb = 1
sources = ["oss"]
cache_ready = true
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workload.toml"
            path.write_text(text, encoding="utf-8")
            result = inspect_workload(path)

        self.assertTrue(result["workload"]["runtime"]["requires_restart"])
        self.assertEqual(result["pro"]["expand_system_disk_by_gb"], 45)
        self.assertEqual(result["recommended_backend"], "pro")

    def test_pro_example_includes_workspace_on_system_disk_in_expansion(self):
        project = Path(__file__).resolve().parents[1] / "examples" / "project.toml"
        result = inspect_workload(project)

        self.assertEqual(result["pro"]["required_system_disk_gb"], 85)
        self.assertEqual(result["pro"]["expand_system_disk_by_gb"], 55)


if __name__ == "__main__":
    unittest.main()
