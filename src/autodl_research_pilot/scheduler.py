"""Explainable, human-in-the-loop GPU scheduling decisions.

This module plans only.  It never calls AutoDL or creates an instance.  A
selected rental includes a reviewable create payload only when every required
payload field was explicitly configured.
"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any, Iterable, Mapping

from .models import (
    CandidateEstimate,
    CandidateKind,
    GpuOffer,
    PlannerConfig,
    PolicyConfig,
    ProjectConfig,
    RejectedCandidate,
    SchedulingProfile,
)


_PROFILE_WEIGHTS: dict[SchedulingProfile, tuple[float, float]] = {
    SchedulingProfile.ECONOMY: (1.00, 0.00),
    # The default balanced mode gives a small, explicit edge to completion
    # time, matching the preference for a pricier short run over a cheap long
    # occupancy when both remain on the Pareto frontier.
    SchedulingProfile.BALANCED: (0.45, 0.55),
    SchedulingProfile.TIME: (0.00, 1.00),
}


def _round_up(value: float, increment: float) -> float:
    # A tiny tolerance keeps 2.0000000000000004 from creating another billing
    # interval while retaining conservative upward rounding.
    return math.ceil((value - 1e-12) / increment) * increment


def _gate_names(project: ProjectConfig, policy: PolicyConfig) -> tuple[str, ...]:
    return project.required_gates or policy.rent_required_gates


def _calibration(project: ProjectConfig, offer: GpuOffer, policy: PolicyConfig) -> tuple[float, float]:
    confidence = min(project.prediction_confidence, offer.performance_confidence)
    uncertainty = 1 + (1 - confidence) * (policy.low_confidence_max_multiplier - 1)
    return confidence, policy.conservative_base_multiplier * uncertainty


def _estimate(
    project: ProjectConfig,
    offer: GpuOffer,
    gpu_count: int,
    policy: PolicyConfig,
) -> CandidateEstimate:
    confidence, calibration = _calibration(project, offer, policy)
    effective_speedup = 1 + (gpu_count - 1) * project.scaling_efficiency * offer.multi_gpu_efficiency
    raw_hours = project.reference_runtime_hours / (offer.performance_factor * effective_speedup)
    expected_elapsed = offer.queue_hours + offer.setup_hours + offer.transfer_hours + raw_hours
    expected_billed = _round_up(
        offer.setup_hours + offer.transfer_hours + raw_hours,
        offer.billing_increment_hours,
    )
    expected_usage_cost = expected_billed * offer.price_per_gpu_hour * gpu_count
    if expected_usage_cost > 0:
        expected_usage_cost = max(offer.minimum_charge, expected_usage_cost)
    expected_cost = offer.fixed_cost + expected_usage_cost
    duration = raw_hours * calibration
    elapsed = offer.queue_hours + offer.setup_hours + offer.transfer_hours + duration
    billed = _round_up(
        offer.setup_hours + offer.transfer_hours + duration,
        offer.billing_increment_hours,
    )
    usage_cost = billed * offer.price_per_gpu_hour * gpu_count
    if usage_cost > 0:
        usage_cost = max(offer.minimum_charge, usage_cost)
    cost = offer.fixed_cost + usage_cost
    slack = None if project.deadline_hours is None else project.deadline_hours - elapsed
    why = (
        (
            f"one-GPU relative performance {offer.performance_factor:g}; "
            f"{gpu_count} GPU effective speedup {effective_speedup:.3f}"
        ),
        (
            f"confidence {confidence:.2f} gives conservative multiplier "
            f"{calibration:.3f}"
        ),
        (
            f"{policy.currency} {cost:.2f} total, using {offer.quote_source}: "
            f"{offer.quote_source_note}"
        ),
    )
    return CandidateEstimate(
        candidate_id=f"{offer.offer_id}:{gpu_count}",
        offer_id=offer.offer_id,
        instance_id=offer.instance_id,
        name=offer.name,
        kind=offer.kind,
        gpu_model=offer.gpu_model,
        provider=offer.provider,
        gpu_spec_uuid=offer.gpu_spec_uuid,
        gpu_count=gpu_count,
        vram_gb_per_gpu=offer.vram_gb,
        total_vram_gb=offer.vram_gb * gpu_count,
        price_per_gpu_hour=offer.price_per_gpu_hour,
        quote_source=offer.quote_source,
        quote_source_note=offer.quote_source_note,
        quote_is_current=offer.quote_is_current,
        raw_execution_hours=raw_hours,
        transfer_hours=offer.transfer_hours,
        expected_elapsed_hours=expected_elapsed,
        expected_billed_hours=expected_billed,
        expected_cost=expected_cost,
        duration_hours=duration,
        elapsed_hours=elapsed,
        billed_hours=billed,
        cost=cost,
        performance_factor=offer.performance_factor,
        effective_speedup=effective_speedup,
        combined_confidence=confidence,
        calibration_multiplier=calibration,
        deadline_slack_hours=slack,
        why=why,
    )


def _hard_reasons(
    project: ProjectConfig,
    offer: GpuOffer,
    gpu_count: int,
    estimate: CandidateEstimate,
    policy: PolicyConfig,
) -> list[str]:
    reasons: list[str] = []
    if not offer.inventory_available:
        reasons.append("inventory_unavailable")
    if gpu_count > offer.available_gpus:
        reasons.append(f"inventory_gpu_count:{offer.available_gpus}<{gpu_count}")
    if gpu_count > 1 and not offer.supports_multi_gpu:
        reasons.append("multi_gpu_unsupported")
    if (
        offer.kind is CandidateKind.RENT
        and offer.provider.lower() == "autodl"
        and gpu_count > 4
    ):
        reasons.append(f"autodl_pro_gpu_count:{gpu_count}>4")
    available_vram = offer.vram_gb if project.vram_mode == "per_gpu" else offer.vram_gb * gpu_count
    if available_vram + policy.tie_tolerance < project.min_vram_gb:
        reasons.append(
            f"vram:{available_vram:g}<{project.min_vram_gb:g}:{project.vram_mode}"
        )
    if project.budget is not None and estimate.cost > project.budget + policy.tie_tolerance:
        reasons.append(f"budget:{estimate.cost:.6f}>{project.budget:.6f}")
    if (
        project.deadline_hours is not None
        and estimate.elapsed_hours > project.deadline_hours + policy.tie_tolerance
    ):
        reasons.append(f"deadline:{estimate.elapsed_hours:.6f}>{project.deadline_hours:.6f}")
    if offer.kind is CandidateKind.RENT:
        for gate in _gate_names(project, policy):
            if project.admission.get(gate) is not True:
                reasons.append(f"admission_gate:{gate}")
    return reasons


def pareto_frontier(
    candidates: Iterable[CandidateEstimate], tolerance: float = 1e-9
) -> tuple[CandidateEstimate, ...]:
    """Return candidates not dominated on conservative total cost and time."""

    values = tuple(candidates)
    frontier: list[CandidateEstimate] = []
    for candidate in values:
        dominated = False
        for other in values:
            if other.candidate_id == candidate.candidate_id:
                continue
            cost_no_worse = other.cost <= candidate.cost + tolerance
            time_no_worse = other.elapsed_hours <= candidate.elapsed_hours + tolerance
            strictly_better = (
                other.cost < candidate.cost - tolerance
                or other.elapsed_hours < candidate.elapsed_hours - tolerance
            )
            if cost_no_worse and time_no_worse and strictly_better:
                dominated = True
                break
        if not dominated:
            frontier.append(candidate)
    return tuple(frontier)


def _weights(
    profile: SchedulingProfile,
    project: ProjectConfig,
    policy: PolicyConfig,
) -> tuple[float, float]:
    if profile is not SchedulingProfile.CUSTOM:
        return _PROFILE_WEIGHTS[profile]
    raw: Mapping[str, float] = project.custom_weights or policy.custom_weights
    cost = float(raw.get("cost", raw.get("cost_weight", 0.0)))
    time = float(raw.get("time", raw.get("time_weight", 0.0)))
    if cost < 0 or time < 0 or cost + time <= 0:
        raise ValueError("custom profile needs non-negative cost/time weights with a positive sum")
    total = cost + time
    return cost / total, time / total


def _normalise(value: float, low: float, high: float) -> float:
    if math.isclose(low, high, rel_tol=0.0, abs_tol=1e-12):
        return 0.0
    return (value - low) / (high - low)


def _score_candidates(
    candidates: tuple[CandidateEstimate, ...],
    frontier: tuple[CandidateEstimate, ...],
    cost_weight: float,
    time_weight: float,
) -> tuple[tuple[CandidateEstimate, ...], tuple[CandidateEstimate, ...]]:
    # A dominated outlier must not alter the normalized regrets between the
    # non-dominated alternatives from which balanced/custom actually select.
    min_cost = min(item.cost for item in frontier)
    max_cost = max(item.cost for item in frontier)
    min_time = min(item.elapsed_hours for item in frontier)
    max_time = max(item.elapsed_hours for item in frontier)
    frontier_ids = {item.candidate_id for item in frontier}
    scored: list[CandidateEstimate] = []
    for item in candidates:
        score = cost_weight * _normalise(item.cost, min_cost, max_cost)
        score += time_weight * _normalise(item.elapsed_hours, min_time, max_time)
        scored.append(replace(item, score=score, pareto=item.candidate_id in frontier_ids))
    by_id = {item.candidate_id: item for item in scored}
    return tuple(scored), tuple(by_id[item.candidate_id] for item in frontier)


def _project_dict(project: ProjectConfig) -> dict[str, Any]:
    return {
        "name": project.name,
        "reference_runtime_hours": project.reference_runtime_hours,
        "min_vram_gb": project.min_vram_gb,
        "vram_mode": project.vram_mode,
        "max_gpus": project.max_gpus,
        "min_gpus": project.min_gpus,
        "scaling_efficiency": project.scaling_efficiency,
        "prediction_confidence": project.prediction_confidence,
        "budget": project.budget,
        "deadline_hours": project.deadline_hours,
        "deadline_at": project.deadline_at,
        "planned_at": project.planned_at,
        "stop_policy": project.stop_policy,
        "image_uuid": project.image_uuid,
        "cuda_v_from": project.cuda_v_from,
        "expand_system_disk_by_gb": project.expand_system_disk_by_gb,
        "data_center_list": list(project.data_center_list),
        "instance_name": project.instance_name,
        "start_command": project.start_command,
    }


def _autodl_payload(project: ProjectConfig, selected: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    required = {
        "gpu_spec_uuid": selected.get("gpu_spec_uuid"),
        "image_uuid": project.image_uuid,
        "cuda_v_from": project.cuda_v_from,
        "expand_system_disk_by_gb": project.expand_system_disk_by_gb,
    }
    missing = [key for key, value in required.items() if value is None or value == ""]
    if missing:
        return None, missing
    payload: dict[str, Any] = {
        "req_gpu_amount": selected["gpu_count"],
        **required,
    }
    if project.data_center_list:
        payload["data_center_list"] = list(project.data_center_list)
    if project.instance_name:
        payload["instance_name"] = project.instance_name
    if project.start_command:
        payload["start_command"] = project.start_command
    return payload, []


def _coerce_inputs(
    project: ProjectConfig | PlannerConfig | Mapping[str, Any],
    offers: Iterable[GpuOffer] | None,
    policy: PolicyConfig | Mapping[str, Any] | None,
) -> tuple[ProjectConfig, tuple[GpuOffer, ...], PolicyConfig]:
    if isinstance(project, PlannerConfig):
        if offers is not None:
            raise ValueError("offers must be omitted when passing PlannerConfig")
        selected_policy = project.policy if policy is None else policy
        if not isinstance(selected_policy, PolicyConfig):
            from .config import load_policy

            selected_policy = load_policy({"policy": selected_policy})
        return project.project, project.offers, selected_policy
    if isinstance(project, Mapping):
        from .config import load_project

        project = load_project(project)
    if not isinstance(project, ProjectConfig):
        raise TypeError("project must be ProjectConfig, PlannerConfig, or a mapping")
    if offers is None:
        raise ValueError("offers are required when project is not PlannerConfig")
    offer_values: list[GpuOffer] = []
    for index, value in enumerate(offers, start=1):
        if isinstance(value, GpuOffer):
            offer_values.append(value)
        elif isinstance(value, Mapping):
            from .config import load_offers

            mapping_value = dict(value)
            if "offer_id" not in mapping_value and "id" not in mapping_value:
                mapping_value["offer_id"] = f"offer-{index}"
            offer_values.extend(load_offers({"offers": [mapping_value]}))
        else:
            raise TypeError("each offer must be GpuOffer or a mapping")
    if not offer_values:
        raise ValueError("at least one offer is required")
    offer_ids = [value.offer_id for value in offer_values]
    duplicates = sorted({value for value in offer_ids if offer_ids.count(value) > 1})
    if duplicates:
        raise ValueError("duplicate offer_id: " + ", ".join(duplicates))
    if policy is None:
        policy_value = PolicyConfig()
    elif isinstance(policy, PolicyConfig):
        policy_value = policy
    elif isinstance(policy, Mapping):
        from .config import load_policy

        policy_value = load_policy({"policy": policy})
    else:
        raise TypeError("policy must be PolicyConfig, mapping, or None")
    return project, tuple(offer_values), policy_value


def plan(
    project: ProjectConfig | PlannerConfig | Mapping[str, Any],
    offers: Iterable[GpuOffer] | None = None,
    policy: PolicyConfig | Mapping[str, Any] | None = None,
    *,
    profile: SchedulingProfile | str | None = None,
) -> dict[str, Any]:
    """Plan the best feasible resource and return a JSON-ready decision.

    Hard constraints run before profile scoring.  Rental admission gates only
    suppress new rentals: a ready local GPU or an existing instance may still
    win while human approval is pending.
    """

    project, offers_tuple, policy = _coerce_inputs(project, offers, policy)
    chosen_profile = project.profile if profile is None else SchedulingProfile(profile)
    cost_weight, time_weight = _weights(chosen_profile, project, policy)
    feasible: list[CandidateEstimate] = []
    rejected: list[RejectedCandidate] = []
    admission_only_block = False
    required_gates = _gate_names(project, policy)
    missing_gates = [gate for gate in required_gates if project.admission.get(gate) is not True]

    for offer in offers_tuple:
        for gpu_count in range(project.min_gpus, project.max_gpus + 1):
            estimate = _estimate(project, offer, gpu_count, policy)
            reasons = _hard_reasons(project, offer, gpu_count, estimate, policy)
            if reasons:
                rejected.append(
                    RejectedCandidate(
                        offer_id=offer.offer_id,
                        instance_id=offer.instance_id,
                        kind=offer.kind,
                        gpu_count=gpu_count,
                        reasons=tuple(reasons),
                    )
                )
                if offer.kind is CandidateKind.RENT and all(
                    reason.startswith("admission_gate:") for reason in reasons
                ):
                    admission_only_block = True
            else:
                feasible.append(estimate)

    project_view = _project_dict(project)
    admission_view = {
        "required_for_rent": list(required_gates),
        "values": {gate: project.admission.get(gate) is True for gate in required_gates},
        "missing": missing_gates,
        "rent_admitted": not missing_gates,
    }
    if not feasible:
        status = "admission_blocked" if admission_only_block else "no_feasible_candidate"
        explanation = [
            "No candidate passed all hard filters.",
            "Rental admission is pending human/workflow gates."
            if status == "admission_blocked"
            else "Review the rejection reasons; profile weights cannot override hard constraints.",
        ]
        return {
            "status": status,
            "profile": chosen_profile.value,
            "currency": policy.currency,
            "project": project_view,
            "workload": project_view.copy(),
            "selected": None,
            "pareto_frontier": [],
            "feasible_candidates": [],
            "rejected_candidates": [item.to_dict() for item in rejected],
            "admission": admission_view,
            "explanation": explanation,
        }

    feasible_tuple = tuple(feasible)
    raw_frontier = pareto_frontier(feasible_tuple, policy.tie_tolerance)
    scored, scored_frontier = _score_candidates(
        feasible_tuple, raw_frontier, cost_weight, time_weight
    )
    kind_rank = {CandidateKind.LOCAL: 0, CandidateKind.EXISTING: 1, CandidateKind.RENT: 2}
    if chosen_profile is SchedulingProfile.ECONOMY:
        # Economy is lexicographic rather than a soft preference: a faster
        # machine wins only when total conservative cost ties.
        selection_key = lambda item: (
            item.cost,
            item.elapsed_hours,
            kind_rank[item.kind],
            item.gpu_count,
            item.candidate_id,
        )
    elif chosen_profile is SchedulingProfile.TIME:
        # Budget has already been enforced as a hard filter, so time can now be
        # minimised directly with cost as the tie-breaker.
        selection_key = lambda item: (
            item.elapsed_hours,
            item.cost,
            kind_rank[item.kind],
            item.gpu_count,
            item.candidate_id,
        )
    else:
        selection_key = lambda item: (
            item.score if item.score is not None else math.inf,
            kind_rank[item.kind],
            item.cost,
            item.elapsed_hours,
            item.gpu_count,
            item.candidate_id,
        )
    selected_estimate = min(scored_frontier, key=selection_key)
    selected = selected_estimate.to_dict()
    selected["profile_weights"] = {"cost": cost_weight, "time": time_weight}
    selected["needs_input"] = []
    selected["execution_ready"] = selected_estimate.kind is not CandidateKind.RENT
    if selected_estimate.kind is CandidateKind.RENT and selected_estimate.provider.lower() == "autodl":
        payload, missing = _autodl_payload(project, selected)
        if not project.data_center_list:
            missing.append("data_center_list")
        if not project.stop_policy:
            missing.append("stop_policy")
        if not selected_estimate.quote_is_current:
            missing.append("current_quote_confirmation")
        selected["autodl_create_payload"] = payload
        selected["needs_input"] = missing
        selected["execution_ready"] = payload is not None and not missing_gates
        selected["execution_ready"] = selected["execution_ready"] and not missing
        if missing:
            selected["why"].append(
                "Planning result only; confirmed AutoDL creation still needs: "
                + ", ".join(missing)
            )
        else:
            selected["why"].append("AutoDL create payload is complete and ready for human review.")

    explanation = [
        (
            f"Selected {selected_estimate.candidate_id} from the cost/time Pareto frontier "
            f"with {chosen_profile.value} weights cost={cost_weight:.2f}, time={time_weight:.2f}."
        ),
        (
            f"Expected estimate: {selected_estimate.expected_elapsed_hours:.2f} h elapsed, "
            f"{policy.currency} {selected_estimate.expected_cost:.2f} total."
        ),
        (
            f"Conservative estimate: {selected_estimate.elapsed_hours:.2f} h elapsed, "
            f"{policy.currency} {selected_estimate.cost:.2f} total."
        ),
        (
            f"Price provenance: {selected_estimate.quote_source}; "
            f"{selected_estimate.quote_source_note}."
        ),
    ]
    if missing_gates:
        explanation.append(
            "Rentals not selected above were filtered by pending gates: " + ", ".join(missing_gates)
        )
    return {
        "status": "selected",
        "profile": chosen_profile.value,
        "currency": policy.currency,
        "project": project_view,
        "workload": project_view.copy(),
        "selected": selected,
        "pareto_frontier": [item.to_dict() for item in sorted(scored_frontier, key=lambda x: (x.cost, x.elapsed_hours))],
        "feasible_candidates": [item.to_dict() for item in sorted(scored, key=lambda x: x.candidate_id)],
        "rejected_candidates": [item.to_dict() for item in rejected],
        "admission": admission_view,
        "explanation": explanation,
    }


__all__ = ["pareto_frontier", "plan"]
