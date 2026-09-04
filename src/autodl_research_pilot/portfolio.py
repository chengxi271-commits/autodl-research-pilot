"""Compare already-feasible candidates across Pro/local and Elastic plans."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


PlanSource = str | Path | Mapping[str, Any]


def _load(source: PlanSource) -> dict[str, Any]:
    if isinstance(source, Mapping):
        return dict(source)
    value = json.loads(Path(source).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("portfolio plan inputs must be JSON objects")
    return value


def _metric(candidate: Mapping[str, Any], key: str) -> float:
    value = candidate.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"portfolio candidate is missing finite {key}")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"portfolio candidate has invalid {key}")
    return result


def _pareto(candidates: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for candidate in candidates:
        cost = _metric(candidate, "cost")
        elapsed = _metric(candidate, "elapsed_hours")
        dominated = any(
            _metric(other, "cost") <= cost
            and _metric(other, "elapsed_hours") <= elapsed
            and (
                _metric(other, "cost") < cost
                or _metric(other, "elapsed_hours") < elapsed
            )
            for other in candidates
            if other is not candidate
        )
        if not dominated:
            result.append(candidate)
    return result


def _portfolio_contract(plan: Mapping[str, Any]) -> dict[str, Any]:
    project = plan.get("project")
    project = project if isinstance(project, Mapping) else {}
    admission = plan.get("admission")
    admission = admission if isinstance(admission, Mapping) else {}
    return {
        "currency": plan.get("currency"),
        "name": project.get("name"),
        "budget": project.get("requested_budget", project.get("budget")),
        "deadline_at": project.get("deadline_at"),
        "deadline_hours": project.get("deadline_hours"),
        "stop_policy": project.get("stop_policy"),
        "reference_runtime_hours": project.get("reference_runtime_hours"),
        "min_vram_gb": project.get("min_vram_gb"),
        "rent_admitted": admission.get("rent_admitted"),
    }


def compare_plans(
    sources: Sequence[PlanSource],
    *,
    profile: str = "balanced",
    cost_weight: float = 0.45,
    time_weight: float = 0.55,
) -> dict[str, Any]:
    """Select from the union of feasible candidates under one workload contract."""

    if len(sources) < 2:
        raise ValueError("portfolio comparison needs at least two plans")
    plans = [_load(source) for source in sources]
    contracts = [plan.get("workload_admission", {}).get("workload") for plan in plans]
    if not isinstance(contracts[0], Mapping) or any(value != contracts[0] for value in contracts[1:]):
        raise ValueError("portfolio plans do not share the same workload contract")
    portfolio_contracts = [_portfolio_contract(plan) for plan in plans]
    if any(value != portfolio_contracts[0] for value in portfolio_contracts[1:]):
        raise ValueError(
            "portfolio plans differ in currency, budget, deadline, stop policy, or admission contract"
        )
    if profile not in {"economy", "balanced", "time", "custom"}:
        raise ValueError("profile must be economy, balanced, time, or custom")
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) < 0
        for value in (cost_weight, time_weight)
    ) or cost_weight + time_weight <= 0:
        raise ValueError("portfolio weights must be finite, nonnegative, and not both zero")
    total_weight = float(cost_weight + time_weight)
    cost_weight, time_weight = float(cost_weight) / total_weight, float(time_weight) / total_weight

    candidates: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for index, plan in enumerate(plans):
        selected = plan.get("selected")
        selected_id = selected.get("candidate_id") if isinstance(selected, Mapping) else None
        values = plan.get("feasible_candidates")
        if not isinstance(values, list):
            continue
        for raw in values:
            if not isinstance(raw, Mapping):
                continue
            candidate = dict(raw)
            provider = str(candidate.get("provider", "")).lower()
            kind = str(candidate.get("kind", ""))
            admission = plan.get("workload_admission")
            admission = admission if isinstance(admission, Mapping) else {}
            product = "elastic" if provider == "autodl_elastic" else "pro"
            product_view = admission.get(product)
            product_required = kind == "rent" and provider in {
                "autodl",
                "autodl_elastic",
            }
            if product_required and (
                not isinstance(product_view, Mapping)
                or product_view.get("compatible") is not True
            ):
                excluded.append(
                    {
                        "candidate_id": candidate.get("candidate_id"),
                        "source_plan_index": index,
                        "reason": f"workload_incompatible_with_{product}",
                    }
                )
                continue
            candidate["source_plan_index"] = index
            candidate["source_backend"] = (
                "elastic"
                if str(candidate.get("provider", "")).lower() == "autodl_elastic"
                else "pro_or_existing"
            )
            if candidate.get("candidate_id") == selected_id and isinstance(selected, Mapping):
                candidate.update(selected)
                candidate["portfolio_replan_required"] = (
                    selected.get("execution_ready") is not True
                )
            else:
                candidate["execution_ready"] = False
                candidate["portfolio_replan_required"] = True
            candidates.append(candidate)
    if not candidates:
        return {
            "status": "no_feasible_candidate",
            "selected": None,
            "candidates": [],
            "excluded_candidates": excluded,
        }
    frontier = _pareto(candidates)
    if profile == "economy":
        selected = min(frontier, key=lambda item: (_metric(item, "cost"), _metric(item, "elapsed_hours")))
    elif profile == "time":
        selected = min(frontier, key=lambda item: (_metric(item, "elapsed_hours"), _metric(item, "cost")))
    else:
        costs = [_metric(item, "cost") for item in frontier]
        times = [_metric(item, "elapsed_hours") for item in frontier]
        cost_span = max(costs) - min(costs)
        time_span = max(times) - min(times)

        def score(item: Mapping[str, Any]) -> tuple[float, float, float]:
            cost_regret = 0.0 if cost_span == 0 else (_metric(item, "cost") - min(costs)) / cost_span
            time_regret = 0.0 if time_span == 0 else (_metric(item, "elapsed_hours") - min(times)) / time_span
            return (
                cost_weight * cost_regret + time_weight * time_regret,
                _metric(item, "cost"),
                _metric(item, "elapsed_hours"),
            )

        selected = min(frontier, key=score)
    return {
        "status": "selected",
        "profile": profile,
        "weights": {"cost": cost_weight, "time": time_weight},
        "selected": selected,
        "pareto_frontier": frontier,
        "candidates": candidates,
        "excluded_candidates": excluded,
        "source_plan_count": len(plans),
        "portfolio_contract": portfolio_contracts[0],
        "next_action": (
            "apply the selected source plan"
            if selected.get("portfolio_replan_required") is False
            else "rerun the selected source planner for this candidate before applying"
        ),
    }


__all__ = ["compare_plans"]
