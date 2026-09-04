"""TOML configuration loading for the research GPU scheduler."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Mapping

from .models import (
    CandidateKind,
    GpuOffer,
    PlannerConfig,
    PolicyConfig,
    ProjectConfig,
    SchedulingProfile,
)


ConfigSource = str | os.PathLike[str] | Mapping[str, Any]


def _document(source: ConfigSource) -> Mapping[str, Any]:
    if isinstance(source, Mapping):
        return source
    path = Path(source)
    with path.open("rb") as handle:
        return tomllib.load(handle)


def _pick(data: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in data:
            return data[key]
    return default


def _required(data: Mapping[str, Any], *keys: str) -> Any:
    value = _pick(data, *keys)
    if value is None:
        raise ValueError(f"missing required TOML key: {' or '.join(keys)}")
    return value


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a TOML table")
    return value


def load_project(source: ConfigSource) -> ProjectConfig:
    """Load ``[project]`` from TOML or a mapping.

    A mapping may either be the complete document or the project table itself.
    Execution fields are retained so a selected rental can be converted into a
    reviewable AutoDL create-instance payload without inventing values.
    """

    document = _document(source)
    raw = _mapping(document.get("project", document), "project")
    top_admission = document.get("admission", document.get("gates", {}))
    admission = _mapping(raw.get("admission", top_admission), "project.admission")
    custom = _mapping(raw.get("custom_weights", {}), "project.custom_weights")
    capacity = _mapping(raw.get("capacity", {}), "project.capacity")
    data_centers = _pick(raw, "data_center_list", "data_centers", default=())
    if isinstance(data_centers, str):
        data_centers = (data_centers,)

    return ProjectConfig(
        name=str(_pick(raw, "name", default="research-workload")),
        reference_runtime_hours=float(
            _required(raw, "reference_runtime_hours", "estimated_runtime_hours", "runtime_hours")
        ),
        min_vram_gb=float(_required(raw, "min_vram_gb", "vram_gb", "required_vram_gb")),
        min_gpus=int(_pick(raw, "min_gpus", default=capacity.get("min_gpu_count", 1))),
        max_gpus=int(_pick(raw, "max_gpus", default=1)),
        scaling_efficiency=float(_pick(raw, "scaling_efficiency", default=0.85)),
        prediction_confidence=float(_pick(raw, "prediction_confidence", "confidence", default=0.7)),
        budget=(None if _pick(raw, "budget", "budget_cny") is None else float(_pick(raw, "budget", "budget_cny"))),
        deadline_hours=(
            None
            if _pick(raw, "deadline_hours", "max_elapsed_hours") is None
            else float(_pick(raw, "deadline_hours", "max_elapsed_hours"))
        ),
        deadline_at=_optional_text(_pick(raw, "deadline_at")),
        planned_at=_optional_text(_pick(raw, "planned_at")),
        stop_policy=_optional_text(_pick(raw, "stop_policy")),
        profile=SchedulingProfile(str(_pick(raw, "profile", default="balanced"))),
        vram_mode=str(_pick(raw, "vram_mode", default="per_gpu")),
        admission={
            str(key): _strict_bool(value, f"project.admission.{key}")
            for key, value in admission.items()
        },
        required_gates=tuple(str(value) for value in _pick(raw, "required_gates", default=())),
        custom_weights={str(key): float(value) for key, value in custom.items()},
        image_uuid=_optional_text(_pick(raw, "image_uuid")),
        cuda_v_from=_optional_text(_pick(raw, "cuda_v_from", "cuda_version")),
        expand_system_disk_by_gb=(
            None
            if _pick(raw, "expand_system_disk_by_gb") is None
            else int(_pick(raw, "expand_system_disk_by_gb"))
        ),
        data_center_list=tuple(str(item) for item in data_centers),
        instance_name=_optional_text(_pick(raw, "instance_name")),
        start_command=_optional_text(_pick(raw, "start_command")),
    )


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _strict_bool(value: Any, label: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{label} must be a TOML boolean")
    return value


def _parse_offer(raw: Mapping[str, Any], index: int) -> GpuOffer:
    kind = CandidateKind(str(_pick(raw, "kind", "type", default="rent")))
    offer_id = str(_pick(raw, "offer_id", "id", default=f"offer-{index}"))
    quote_source = _pick(raw, "quote_source")
    quote_note = _pick(raw, "quote_source_note", "quote_note")
    if quote_source is None:
        quote_source = "personal_autodl_config" if kind is CandidateKind.RENT else "configured_resource"
    if quote_note is None:
        quote_note = (
            "User-supplied pre-rental AutoDL quote from TOML configuration"
            if kind is CandidateKind.RENT
            else "Marginal resource cost supplied in TOML configuration"
        )
    provider = _pick(raw, "provider")
    if provider is None:
        provider = "autodl" if kind is CandidateKind.RENT else "configured"

    return GpuOffer(
        offer_id=offer_id,
        name=str(_pick(raw, "name", default=offer_id)),
        kind=kind,
        gpu_model=str(_required(raw, "gpu_model", "gpu", "model")),
        vram_gb=float(_required(raw, "vram_gb", "vram")),
        available_gpus=int(_pick(raw, "available_gpus", "gpu_count", "max_gpus", default=1)),
        price_per_gpu_hour=float(_pick(raw, "price_per_gpu_hour", "hourly_price", "price", default=0.0)),
        performance_factor=float(_pick(raw, "performance_factor", "relative_speed", "speed", default=1.0)),
        instance_id=_optional_text(_pick(raw, "instance_id")),
        provider=str(provider),
        gpu_spec_uuid=_optional_text(_pick(raw, "gpu_spec_uuid", "spec_uuid")),
        inventory_available=_strict_bool(
            _pick(raw, "inventory_available", "in_stock", "available", default=True),
            f"offers[{index}].inventory_available",
        ),
        supports_multi_gpu=_strict_bool(
            _pick(raw, "supports_multi_gpu", default=True),
            f"offers[{index}].supports_multi_gpu",
        ),
        multi_gpu_efficiency=float(_pick(raw, "multi_gpu_efficiency", default=0.90)),
        setup_hours=float(_pick(raw, "setup_hours", default=0.0)),
        transfer_hours=float(_pick(raw, "transfer_hours", default=0.0)),
        queue_hours=float(_pick(raw, "queue_hours", default=0.0)),
        billing_increment_hours=float(_pick(raw, "billing_increment_hours", default=1 / 3600)),
        minimum_charge=float(_pick(raw, "minimum_charge", default=0.01)),
        fixed_cost=float(_pick(raw, "fixed_cost", default=0.0)),
        performance_confidence=float(_pick(raw, "performance_confidence", "confidence", default=0.8)),
        quote_source=str(quote_source),
        quote_source_note=str(quote_note),
        quote_is_current=_strict_bool(
            _pick(raw, "quote_is_current", default=False),
            f"offers[{index}].quote_is_current",
        ),
        metadata=_mapping(raw.get("metadata", {}), f"offers[{index}].metadata"),
    )


def load_offers(source: ConfigSource) -> tuple[GpuOffer, ...]:
    """Load ``[[offers]]`` entries, preserving all three candidate kinds."""

    document = _document(source)
    raw_offers: Any
    if "offers" in document:
        raw_offers = document["offers"]
    elif "offer" in document:
        raw_offers = document["offer"]
    elif isinstance(document, Mapping) and all(isinstance(value, Mapping) for value in document.values()):
        # Convenient programmatic form: {offer_id: {fields...}}.
        raw_offers = [dict(value, offer_id=key) for key, value in document.items()]
    else:
        raw_offers = document

    if isinstance(raw_offers, Mapping):
        raw_offers = [raw_offers]
    if not isinstance(raw_offers, (list, tuple)):
        raise ValueError("offers must be an array of TOML tables ([[offers]])")
    offers: list[GpuOffer] = []
    seen: set[str] = set()
    for index, value in enumerate(raw_offers, start=1):
        raw = _mapping(value, f"offers[{index}]")
        offer = _parse_offer(raw, index)
        if offer.offer_id in seen:
            raise ValueError(f"duplicate offer_id: {offer.offer_id}")
        seen.add(offer.offer_id)
        offers.append(offer)
    if not offers:
        raise ValueError("at least one offer is required")
    return tuple(offers)


def load_policy(source: ConfigSource) -> PolicyConfig:
    """Load optional ``[policy]`` values."""

    document = _document(source)
    raw = _mapping(document.get("policy", {}), "policy")
    custom = _mapping(raw.get("custom_weights", {}), "policy.custom_weights")
    defaults = PolicyConfig()
    return PolicyConfig(
        currency=str(_pick(raw, "currency", default=defaults.currency)),
        conservative_base_multiplier=float(
            _pick(raw, "conservative_base_multiplier", default=defaults.conservative_base_multiplier)
        ),
        low_confidence_max_multiplier=float(
            _pick(raw, "low_confidence_max_multiplier", default=defaults.low_confidence_max_multiplier)
        ),
        rent_required_gates=tuple(
            str(value)
            for value in _pick(raw, "rent_required_gates", default=defaults.rent_required_gates)
        ),
        custom_weights={str(key): float(value) for key, value in custom.items()},
        tie_tolerance=float(_pick(raw, "tie_tolerance", default=defaults.tie_tolerance)),
    )


def load_config(source: ConfigSource) -> PlannerConfig:
    """Load the complete scheduler input from one TOML document."""

    document = _document(source)
    return PlannerConfig(
        project=load_project(document),
        policy=load_policy(document),
        offers=load_offers(document),
    )


__all__ = ["load_config", "load_offers", "load_policy", "load_project"]
