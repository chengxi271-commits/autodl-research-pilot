from __future__ import annotations

import unittest

from autodl_research_pilot.portfolio import compare_plans


def plan(provider, candidates, selected_index=0):
    selected = dict(candidates[selected_index])
    selected["execution_ready"] = True
    return {
        "currency": "CNY",
        "project": {
            "name": "same-run",
            "budget": 100,
            "deadline_hours": 24,
            "deadline_at": None,
            "stop_policy": "stop after results",
            "reference_runtime_hours": 10,
            "min_vram_gb": 24,
        },
        "admission": {"rent_admitted": True},
        "workload_admission": {
            "workload": {"runtime": {"mode": "batch"}},
            "pro": {"compatible": True},
            "elastic": {"compatible": True},
        },
        "feasible_candidates": candidates,
        "selected": selected,
    }


class PortfolioTests(unittest.TestCase):
    def test_expensive_hourly_backend_can_win_on_total_cost_and_time(self):
        pro = {
            "candidate_id": "pro:fast",
            "provider": "autodl",
            "cost": 20,
            "elapsed_hours": 4,
        }
        elastic = {
            "candidate_id": "elastic:slow",
            "provider": "autodl_elastic",
            "cost": 30,
            "elapsed_hours": 12,
        }
        result = compare_plans([plan("pro", [pro]), plan("elastic", [elastic])])
        self.assertEqual(result["selected"]["candidate_id"], "pro:fast")

    def test_workload_contracts_must_match(self):
        first = plan("pro", [{"candidate_id": "a", "cost": 1, "elapsed_hours": 1}])
        second = plan("elastic", [{"candidate_id": "b", "cost": 2, "elapsed_hours": 2}])
        second["workload_admission"]["workload"]["runtime"]["mode"] = "interactive"
        with self.assertRaisesRegex(ValueError, "same workload"):
            compare_plans([first, second])

    def test_nonselected_source_candidate_requires_source_replan(self):
        candidates = [
            {"candidate_id": "slow", "cost": 1, "elapsed_hours": 10},
            {"candidate_id": "fast", "cost": 2, "elapsed_hours": 2},
        ]
        other = {"candidate_id": "other", "cost": 5, "elapsed_hours": 5}
        result = compare_plans(
            [plan("pro", candidates, selected_index=0), plan("elastic", [other])],
            profile="time",
        )
        self.assertEqual(result["selected"]["candidate_id"], "fast")
        self.assertTrue(result["selected"]["portfolio_replan_required"])

    def test_incompatible_elastic_candidate_is_excluded(self):
        pro = {"candidate_id": "pro", "provider": "autodl", "kind": "rent", "cost": 10, "elapsed_hours": 5}
        elastic = {"candidate_id": "elastic", "provider": "autodl_elastic", "kind": "rent", "cost": 1, "elapsed_hours": 1}
        pro_plan = plan("pro", [pro])
        elastic_plan = plan("elastic", [elastic])
        for document in (pro_plan, elastic_plan):
            document["workload_admission"]["elastic"] = {"compatible": False}

        result = compare_plans([pro_plan, elastic_plan])

        self.assertEqual(result["selected"]["candidate_id"], "pro")
        self.assertEqual(
            result["excluded_candidates"][0]["reason"],
            "workload_incompatible_with_elastic",
        )

    def test_currency_or_budget_mismatch_is_rejected(self):
        candidate = {"candidate_id": "a", "cost": 1, "elapsed_hours": 1}
        first = plan("pro", [candidate])
        second = plan("elastic", [{**candidate, "candidate_id": "b"}])
        second["currency"] = "USD"
        with self.assertRaisesRegex(ValueError, "currency, budget"):
            compare_plans([first, second])


if __name__ == "__main__":
    unittest.main()
