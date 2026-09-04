from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from autodl_research_pilot.config import load_config
from autodl_research_pilot.models import (
    CandidateKind,
    GpuOffer,
    PlannerConfig,
    PolicyConfig,
    ProjectConfig,
)
from autodl_research_pilot.scheduler import plan


READY = {
    "scientific_go": True,
    "smoke_passed": True,
    "data_ready": True,
    "environment_ready": True,
    "checkpoint_ready": True,
}


def project(**overrides: object) -> ProjectConfig:
    values: dict[str, object] = {
        "name": "unit-test",
        "reference_runtime_hours": 10.0,
        "min_vram_gb": 16.0,
        "max_gpus": 1,
        "prediction_confidence": 1.0,
        "admission": READY,
    }
    values.update(overrides)
    return ProjectConfig(**values)  # type: ignore[arg-type]


def offer(offer_id: str, **overrides: object) -> GpuOffer:
    values: dict[str, object] = {
        "offer_id": offer_id,
        "name": offer_id,
        "kind": CandidateKind.RENT,
        "provider": "autodl",
        "gpu_model": "fixture-gpu",
        "vram_gb": 24.0,
        "available_gpus": 1,
        "price_per_gpu_hour": 1.0,
        "performance_factor": 1.0,
        "performance_confidence": 1.0,
        "quote_source": "personal_autodl_config",
        "quote_source_note": "fixture TOML quote",
        "quote_is_current": True,
    }
    values.update(overrides)
    return GpuOffer(**values)  # type: ignore[arg-type]


class SchedulerTests(unittest.TestCase):
    def test_minimum_gpu_count_excludes_smaller_allocations(self) -> None:
        decision = plan(
            project(min_gpus=2, max_gpus=2),
            [offer("two-card", available_gpus=2)],
        )
        self.assertEqual(
            [item["gpu_count"] for item in decision["feasible_candidates"]], [2]
        )

    def test_expensive_hourly_gpu_can_be_cheaper_in_total(self) -> None:
        slow = offer("slow-cheap", price_per_gpu_hour=1.0, performance_factor=1.0)
        fast = offer("fast-premium", price_per_gpu_hour=4.0, performance_factor=8.0)

        decision = plan(project(reference_runtime_hours=20.0), [slow, fast], profile="economy")

        self.assertEqual(decision["selected"]["offer_id"], "fast-premium")
        costs = {item["offer_id"]: item["cost"] for item in decision["feasible_candidates"]}
        self.assertLess(costs["fast-premium"], costs["slow-cheap"])

    def test_economy_and_time_profiles_choose_different_tiers(self) -> None:
        economy_tier = offer("economy", price_per_gpu_hour=1.0, performance_factor=1.0)
        time_tier = offer("time", price_per_gpu_hour=5.0, performance_factor=4.0)

        economical = plan(project(), [economy_tier, time_tier], profile="economy")
        quickest = plan(project(), [economy_tier, time_tier], profile="time")
        balanced = plan(project(), [economy_tier, time_tier], profile="balanced")

        self.assertEqual(economical["selected"]["offer_id"], "economy")
        self.assertEqual(quickest["selected"]["offer_id"], "time")
        self.assertEqual(balanced["selected"]["offer_id"], "time")
        self.assertEqual(economical["selected"]["profile_weights"], {"cost": 1.0, "time": 0.0})
        self.assertEqual(quickest["selected"]["profile_weights"], {"cost": 0.0, "time": 1.0})
        self.assertEqual(balanced["selected"]["profile_weights"], {"cost": 0.45, "time": 0.55})

    def test_vram_budget_deadline_and_inventory_are_hard_filters(self) -> None:
        options = [
            offer("vram", vram_gb=8.0),
            offer("stock", inventory_available=False),
            offer("budget", price_per_gpu_hour=100.0),
            offer("deadline", performance_factor=0.1),
        ]
        decision = plan(project(budget=20.0, deadline_hours=5.0), options)

        self.assertEqual(decision["status"], "no_feasible_candidate")
        reasons = {
            item["offer_id"]: " ".join(item["reasons"])
            for item in decision["rejected_candidates"]
        }
        self.assertIn("vram:", reasons["vram"])
        self.assertIn("inventory_unavailable", reasons["stock"])
        self.assertIn("budget:", reasons["budget"])
        self.assertIn("deadline:", reasons["deadline"])

    def test_low_confidence_increases_conservative_time_and_cost(self) -> None:
        gpu = offer("same-gpu", price_per_gpu_hour=2.0)
        policy = PolicyConfig(conservative_base_multiplier=1.0, low_confidence_max_multiplier=1.5)

        high = plan(project(prediction_confidence=1.0), [gpu], policy)
        low = plan(project(prediction_confidence=0.2), [gpu], policy)

        self.assertGreater(low["selected"]["calibration_multiplier"], high["selected"]["calibration_multiplier"])
        self.assertGreater(low["selected"]["duration_hours"], high["selected"]["duration_hours"])
        self.assertGreater(low["selected"]["cost"], high["selected"]["cost"])

    def test_transfer_time_is_billable_and_can_fail_deadline(self) -> None:
        without_transfer = plan(
            project(deadline_hours=12.0),
            [offer("gpu", setup_hours=1.0, transfer_hours=0.0)],
        )
        with_transfer = plan(
            project(deadline_hours=12.0),
            [offer("gpu", setup_hours=1.0, transfer_hours=2.0)],
        )

        self.assertEqual(without_transfer["status"], "selected")
        self.assertEqual(with_transfer["status"], "no_feasible_candidate")
        reasons = " ".join(with_transfer["rejected_candidates"][0]["reasons"])
        self.assertIn("deadline:", reasons)

    def test_expected_and_conservative_estimates_are_both_reported(self) -> None:
        decision = plan(
            project(prediction_confidence=0.5),
            [offer("gpu", setup_hours=0.5, transfer_hours=1.0)],
        )

        selected = decision["selected"]
        self.assertEqual(selected["transfer_hours"], 1.0)
        self.assertLess(selected["expected_elapsed_hours"], selected["elapsed_hours"])
        self.assertLess(selected["expected_cost"], selected["cost"])

    def test_balanced_choice_is_unchanged_by_dominated_outlier(self) -> None:
        cheap = offer("cheap", price_per_gpu_hour=1.0, performance_factor=1.0)
        fast = offer("fast", price_per_gpu_hour=2.8, performance_factor=4.0)
        dominated = offer("dominated", price_per_gpu_hour=100.0, performance_factor=0.1)

        baseline = plan(project(), [cheap, fast], profile="balanced")
        with_outlier = plan(project(), [cheap, fast, dominated], profile="balanced")

        self.assertEqual(
            baseline["selected"]["candidate_id"],
            with_outlier["selected"]["candidate_id"],
        )

    def test_autodl_pro_rejects_more_than_four_gpus(self) -> None:
        decision = plan(
            project(max_gpus=5),
            [offer("many", available_gpus=5)],
            profile="time",
        )

        five = next(
            item for item in decision["rejected_candidates"] if item["gpu_count"] == 5
        )
        self.assertIn("autodl_pro_gpu_count:5>4", five["reasons"])

    def test_toml_string_false_does_not_pass_admission(self) -> None:
        with self.assertRaisesRegex(ValueError, "must be a TOML boolean"):
            load_config(
                {
                    "project": {
                        "reference_runtime_hours": 1,
                        "min_vram_gb": 16,
                        "admission": {"scientific_go": "false"},
                    },
                    "offers": [
                        {
                            "gpu_model": "GPU",
                            "vram_gb": 24,
                            "price_per_gpu_hour": 1,
                            "performance_factor": 1,
                        }
                    ],
                }
            )

    def test_non_finite_budget_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "must be finite"):
            project(budget=float("nan"))

    def test_autodl_second_billing_and_minimum_charge(self) -> None:
        decision = plan(
            project(reference_runtime_hours=1 / 3600),
            [offer("short", price_per_gpu_hour=1.0)],
            PolicyConfig(conservative_base_multiplier=1.0),
        )

        self.assertAlmostEqual(decision["selected"]["billed_hours"], 1 / 3600, places=6)
        self.assertEqual(decision["selected"]["cost"], 0.01)

    def test_mapping_offers_without_ids_get_distinct_stable_ids(self) -> None:
        values = [
            {
                "name": "fast",
                "kind": "rent",
                "provider": "autodl",
                "gpu_model": "GPU",
                "vram_gb": 24,
                "available_gpus": 1,
                "price_per_gpu_hour": 2,
                "performance_factor": 10,
                "quote_is_current": True,
            },
            {
                "name": "slow",
                "kind": "rent",
                "provider": "autodl",
                "gpu_model": "GPU",
                "vram_gb": 24,
                "available_gpus": 1,
                "price_per_gpu_hour": 1,
                "performance_factor": 1,
                "quote_is_current": True,
            },
        ]

        decision = plan(project(), values, profile="time")

        self.assertEqual(decision["selected"]["offer_id"], "offer-1")
        self.assertEqual(
            {item["offer_id"] for item in decision["feasible_candidates"]},
            {"offer-1", "offer-2"},
        )

    def test_planner_config_rejects_duplicate_offer_ids(self) -> None:
        with self.assertRaisesRegex(ValueError, "duplicate offer_id"):
            PlannerConfig(
                project=project(),
                policy=PolicyConfig(),
                offers=(
                    offer("same", performance_factor=10),
                    offer("same", performance_factor=1),
                ),
            )

    def test_ready_local_gpu_can_win_over_rental(self) -> None:
        local = offer(
            "desk-gpu",
            kind=CandidateKind.LOCAL,
            provider="local",
            price_per_gpu_hour=0.0,
            performance_factor=1.0,
            quote_source="configured_resource",
        )
        rental = offer("rental", price_per_gpu_hour=1.0, performance_factor=5.0)

        decision = plan(project(profile="economy"), [local, rental])

        self.assertEqual(decision["selected"]["kind"], "local")
        self.assertEqual(decision["selected"]["offer_id"], "desk-gpu")

    def test_missing_admission_gate_prevents_rental(self) -> None:
        blocked_project = project(admission={**READY, "scientific_go": False})

        decision = plan(blocked_project, [offer("rent-me")])

        self.assertEqual(decision["status"], "admission_blocked")
        self.assertIsNone(decision["selected"])
        self.assertIn("scientific_go", decision["admission"]["missing"])
        self.assertIn(
            "admission_gate:scientific_go",
            decision["rejected_candidates"][0]["reasons"],
        )

    def test_multi_gpu_efficiency_is_used_for_one_through_max_gpus(self) -> None:
        multi = offer(
            "multi",
            available_gpus=4,
            multi_gpu_efficiency=0.8,
            price_per_gpu_hour=1.0,
        )

        decision = plan(project(max_gpus=4, scaling_efficiency=0.75), [multi], profile="time")

        self.assertEqual(decision["selected"]["gpu_count"], 4)
        counts = {item["gpu_count"] for item in decision["feasible_candidates"]}
        self.assertEqual(counts, {1, 2, 3, 4})
        self.assertGreater(decision["selected"]["effective_speedup"], 1.0)

    def test_toml_quote_provenance_and_reviewable_autodl_payload(self) -> None:
        text = """
[project]
name = "payload"
reference_runtime_hours = 4
min_vram_gb = 16
max_gpus = 2
prediction_confidence = 1
deadline_hours = 30
deadline_at = "2026-08-30T18:00:00+08:00"
planned_at = "2026-08-28T12:00:00+08:00"
stop_policy = "manual_power_off_after_results"
image_uuid = "IMAGE"
cuda_v_from = "12.4"
expand_system_disk_by_gb = 20
data_center_list = ["dc-a"]
instance_name = "run-a"
start_command = "python train.py"

[project.admission]
scientific_go = true
smoke_passed = true
data_ready = true
environment_ready = true
checkpoint_ready = true

[[offers]]
id = "quoted"
kind = "rent"
provider = "autodl"
gpu_model = "GPU"
gpu_spec_uuid = "SPEC"
vram_gb = 24
available_gpus = 2
price_per_gpu_hour = 2.5
performance_factor = 2
performance_confidence = 1
transfer_hours = 0.5
quote_is_current = true
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "pilot.toml")
            path.write_text(text, encoding="utf-8")
            config = load_config(path)

        decision = plan(config, profile="time")
        selected = decision["selected"]
        self.assertEqual(selected["quote_source"], "personal_autodl_config")
        self.assertEqual(selected["autodl_create_payload"]["gpu_spec_uuid"], "SPEC")
        self.assertEqual(selected["autodl_create_payload"]["image_uuid"], "IMAGE")
        self.assertEqual(selected["autodl_create_payload"]["cuda_v_from"], 124)
        self.assertEqual(selected["autodl_create_payload"]["req_gpu_amount"], 2)
        self.assertEqual(selected["needs_input"], [])
        self.assertTrue(selected["execution_ready"])
        self.assertEqual(decision["project"]["deadline_at"], "2026-08-30T18:00:00+08:00")
        self.assertEqual(decision["project"]["stop_policy"], "manual_power_off_after_results")

    def test_missing_payload_fields_are_reported_not_guessed(self) -> None:
        decision = plan(project(), [offer("incomplete")])

        selected = decision["selected"]
        self.assertIsNone(selected["autodl_create_payload"])
        self.assertCountEqual(
            selected["needs_input"],
            [
                "gpu_spec_uuid",
                "image_uuid",
                "cuda_v_from",
                "expand_system_disk_by_gb",
                "data_center_list",
                "stop_policy",
            ],
        )
        self.assertFalse(selected["execution_ready"])


if __name__ == "__main__":
    unittest.main()
