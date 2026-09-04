"""Domain models for the AutoDL research scheduler.

The models deliberately describe local GPUs, already-running instances, and
rentable offers with the same :class:`GpuOffer` type.  The scheduler can then
compare marginal cost and completion time without giving rental inventory a
special scoring advantage.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import math
from types import MappingProxyType
from typing import Any, Mapping


class CandidateKind(str, Enum):
    """Where a GPU candidate comes from."""

    LOCAL = "local"
    EXISTING = "existing"
    RENT = "rent"


class SchedulingProfile(str, Enum):
    """Built-in decision profiles."""

    ECONOMY = "economy"
    BALANCED = "balanced"
    TIME = "time"
    CUSTOM = "custom"


def _immutable_mapping(value: Mapping[str, Any] | None) -> Mapping[str, Any]:
    return MappingProxyType(dict(value or {}))


def _require_finite(name: str, *values: float | None) -> None:
    if any(value is not None and not math.isfinite(value) for value in values):
        raise ValueError(f"{name} must be finite")


def _normalise_cuda_code(value: int | str | None) -> int | None:
    """Normalise human CUDA versions to AutoDL's integer encoding.

    AutoDL uses values such as ``118`` and ``124`` rather than display strings
    such as ``"11.8"`` and ``"12.4"``.
    """

    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("project.cuda_v_from must be an AutoDL CUDA version code")
    if isinstance(value, int):
        if value <= 0:
            raise ValueError("project.cuda_v_from must be > 0")
        return value
    text = str(value).strip()
    if text.isdigit():
        code = int(text)
    else:
        parts = text.split(".")
        if len(parts) != 2 or not all(part.isdigit() for part in parts):
            raise ValueError("project.cuda_v_from must look like 124 or '12.4'")
        code = int(parts[0]) * 10 + int(parts[1])
    if code <= 0:
        raise ValueError("project.cuda_v_from must be > 0")
    return code


@dataclass(frozen=True, slots=True)
class ProjectConfig:
    """A bounded research workload to schedule.

    ``reference_runtime_hours`` is the measured or estimated runtime on one
    GPU whose ``performance_factor`` is 1.0.  Offer factors should come from a
    project-relevant benchmark when possible, rather than a generic GPU rank.
    """

    name: str
    reference_runtime_hours: float
    min_vram_gb: float
    min_gpus: int = 1
    max_gpus: int = 1
    scaling_efficiency: float = 0.85
    prediction_confidence: float = 0.7
    budget: float | None = None
    deadline_hours: float | None = None
    deadline_at: str | None = None
    planned_at: str | None = None
    stop_policy: str | None = None
    profile: SchedulingProfile = SchedulingProfile.BALANCED
    vram_mode: str = "per_gpu"
    admission: Mapping[str, bool] = field(default_factory=dict)
    required_gates: tuple[str, ...] = ()
    custom_weights: Mapping[str, float] = field(default_factory=dict)
    image_uuid: str | None = None
    cuda_v_from: int | str | None = None
    expand_system_disk_by_gb: int | None = None
    data_center_list: tuple[str, ...] = ()
    instance_name: str | None = None
    start_command: str | None = None

    def __post_init__(self) -> None:
        _require_finite(
            "project numeric values",
            self.reference_runtime_hours,
            self.min_vram_gb,
            self.scaling_efficiency,
            self.prediction_confidence,
            self.budget,
            self.deadline_hours,
        )
        if not self.name.strip():
            raise ValueError("project.name must not be empty")
        if self.reference_runtime_hours <= 0:
            raise ValueError("project.reference_runtime_hours must be > 0")
        if self.min_vram_gb <= 0:
            raise ValueError("project.min_vram_gb must be > 0")
        if self.max_gpus < 1:
            raise ValueError("project.max_gpus must be >= 1")
        if self.min_gpus < 1 or self.min_gpus > self.max_gpus:
            raise ValueError("project.min_gpus must be in [1, max_gpus]")
        if not 0 < self.scaling_efficiency <= 1:
            raise ValueError("project.scaling_efficiency must be in (0, 1]")
        if not 0 <= self.prediction_confidence <= 1:
            raise ValueError("project.prediction_confidence must be in [0, 1]")
        if self.budget is not None and self.budget < 0:
            raise ValueError("project.budget must be >= 0")
        if self.deadline_hours is not None and self.deadline_hours <= 0:
            raise ValueError("project.deadline_hours must be > 0")
        planning_time: datetime | None = None
        if self.planned_at is not None:
            try:
                planning_time = datetime.fromisoformat(
                    self.planned_at.strip().replace("Z", "+00:00")
                )
            except ValueError as exc:
                raise ValueError("project.planned_at must be an ISO 8601 timestamp") from exc
            if planning_time.tzinfo is None:
                raise ValueError("project.planned_at must include a UTC offset")
            object.__setattr__(self, "planned_at", planning_time.isoformat())
        if self.deadline_at is not None:
            deadline_text = self.deadline_at.strip()
            try:
                parsed_deadline = datetime.fromisoformat(deadline_text.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("project.deadline_at must be an ISO 8601 timestamp") from exc
            if parsed_deadline.tzinfo is None:
                raise ValueError("project.deadline_at must include a UTC offset")
            object.__setattr__(self, "deadline_at", deadline_text)
            planning_time = planning_time or datetime.now(timezone.utc)
            remaining_hours = (parsed_deadline - planning_time).total_seconds() / 3600
            if remaining_hours <= 0:
                raise ValueError("project.deadline_at must be later than planned_at")
            effective_deadline = (
                remaining_hours
                if self.deadline_hours is None
                else min(self.deadline_hours, remaining_hours)
            )
            object.__setattr__(self, "deadline_hours", effective_deadline)
            object.__setattr__(self, "planned_at", planning_time.isoformat())
        elif self.deadline_hours is not None:
            planning_time = planning_time or datetime.now(timezone.utc)
            object.__setattr__(self, "planned_at", planning_time.isoformat())
        if self.stop_policy is not None:
            stop_policy = self.stop_policy.strip()
            if not stop_policy:
                raise ValueError("project.stop_policy must not be empty")
            object.__setattr__(self, "stop_policy", stop_policy)
        if self.vram_mode not in {"per_gpu", "aggregate"}:
            raise ValueError("project.vram_mode must be 'per_gpu' or 'aggregate'")
        if self.expand_system_disk_by_gb is not None and not 0 <= self.expand_system_disk_by_gb <= 500:
            raise ValueError("project.expand_system_disk_by_gb must be in [0, 500]")
        object.__setattr__(self, "profile", SchedulingProfile(self.profile))
        object.__setattr__(self, "admission", _immutable_mapping(self.admission))
        if any(type(value) is not bool for value in self.admission.values()):
            raise ValueError("project.admission values must be booleans")
        object.__setattr__(self, "required_gates", tuple(self.required_gates))
        object.__setattr__(self, "custom_weights", _immutable_mapping(self.custom_weights))
        if any(
            not math.isfinite(value) or value < 0
            for value in self.custom_weights.values()
        ):
            raise ValueError("project.custom_weights values must be finite and >= 0")
        object.__setattr__(self, "data_center_list", tuple(self.data_center_list))
        object.__setattr__(self, "cuda_v_from", _normalise_cuda_code(self.cuda_v_from))


@dataclass(frozen=True, slots=True)
class PolicyConfig:
    """Scheduler-wide policy and conservative-estimation controls."""

    currency: str = "CNY"
    conservative_base_multiplier: float = 1.10
    low_confidence_max_multiplier: float = 1.50
    rent_required_gates: tuple[str, ...] = (
        "scientific_go",
        "smoke_passed",
        "data_ready",
        "environment_ready",
        "checkpoint_ready",
    )
    custom_weights: Mapping[str, float] = field(default_factory=dict)
    tie_tolerance: float = 1e-9

    def __post_init__(self) -> None:
        _require_finite(
            "policy numeric values",
            self.conservative_base_multiplier,
            self.low_confidence_max_multiplier,
            self.tie_tolerance,
        )
        if self.conservative_base_multiplier < 1:
            raise ValueError("policy.conservative_base_multiplier must be >= 1")
        if self.low_confidence_max_multiplier < 1:
            raise ValueError("policy.low_confidence_max_multiplier must be >= 1")
        if self.tie_tolerance < 0:
            raise ValueError("policy.tie_tolerance must be >= 0")
        object.__setattr__(self, "rent_required_gates", tuple(self.rent_required_gates))
        object.__setattr__(self, "custom_weights", _immutable_mapping(self.custom_weights))
        if any(
            not math.isfinite(value) or value < 0
            for value in self.custom_weights.values()
        ):
            raise ValueError("policy.custom_weights values must be finite and >= 0")


@dataclass(frozen=True, slots=True)
class GpuOffer:
    """A unified local, existing-instance, or rentable GPU offer."""

    offer_id: str
    name: str
    kind: CandidateKind
    gpu_model: str
    vram_gb: float
    available_gpus: int
    price_per_gpu_hour: float
    performance_factor: float
    instance_id: str | None = None
    provider: str = "configured"
    gpu_spec_uuid: str | None = None
    inventory_available: bool = True
    supports_multi_gpu: bool = True
    multi_gpu_efficiency: float = 0.90
    setup_hours: float = 0.0
    transfer_hours: float = 0.0
    queue_hours: float = 0.0
    billing_increment_hours: float = 1 / 3600
    minimum_charge: float = 0.01
    fixed_cost: float = 0.0
    performance_confidence: float = 0.8
    quote_source: str = "config"
    quote_source_note: str = "Configured offer"
    quote_is_current: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_finite(
            "offer numeric values",
            self.vram_gb,
            self.price_per_gpu_hour,
            self.performance_factor,
            self.multi_gpu_efficiency,
            self.setup_hours,
            self.transfer_hours,
            self.queue_hours,
            self.billing_increment_hours,
            self.minimum_charge,
            self.fixed_cost,
            self.performance_confidence,
        )
        if not self.offer_id.strip():
            raise ValueError("offer.offer_id must not be empty")
        if not self.name.strip():
            raise ValueError("offer.name must not be empty")
        if not self.gpu_model.strip():
            raise ValueError("offer.gpu_model must not be empty")
        if self.vram_gb <= 0:
            raise ValueError("offer.vram_gb must be > 0")
        if self.available_gpus < 0:
            raise ValueError("offer.available_gpus must be >= 0")
        if (
            type(self.inventory_available) is not bool
            or type(self.supports_multi_gpu) is not bool
            or type(self.quote_is_current) is not bool
        ):
            raise ValueError(
                "offer inventory_available/supports_multi_gpu/quote_is_current must be booleans"
            )
        if self.price_per_gpu_hour < 0:
            raise ValueError("offer.price_per_gpu_hour must be >= 0")
        if self.performance_factor <= 0:
            raise ValueError("offer.performance_factor must be > 0")
        if not 0 < self.multi_gpu_efficiency <= 1:
            raise ValueError("offer.multi_gpu_efficiency must be in (0, 1]")
        if self.setup_hours < 0 or self.transfer_hours < 0 or self.queue_hours < 0:
            raise ValueError("offer setup/transfer/queue hours must be >= 0")
        if self.billing_increment_hours <= 0:
            raise ValueError("offer.billing_increment_hours must be > 0")
        if self.minimum_charge < 0:
            raise ValueError("offer.minimum_charge must be >= 0")
        if self.fixed_cost < 0:
            raise ValueError("offer.fixed_cost must be >= 0")
        if not 0 <= self.performance_confidence <= 1:
            raise ValueError("offer.performance_confidence must be in [0, 1]")
        object.__setattr__(self, "kind", CandidateKind(self.kind))
        object.__setattr__(self, "metadata", _immutable_mapping(self.metadata))


@dataclass(frozen=True, slots=True)
class PlannerConfig:
    """Complete TOML-derived input for :func:`scheduler.plan`."""

    project: ProjectConfig
    policy: PolicyConfig
    offers: tuple[GpuOffer, ...]

    def __post_init__(self) -> None:
        offers = tuple(self.offers)
        if not offers:
            raise ValueError("at least one offer is required")
        ids = [offer.offer_id for offer in offers]
        duplicates = sorted({value for value in ids if ids.count(value) > 1})
        if duplicates:
            raise ValueError("duplicate offer_id: " + ", ".join(duplicates))
        object.__setattr__(self, "offers", offers)


@dataclass(frozen=True, slots=True)
class CandidateEstimate:
    """A conservative estimate for one offer and GPU-count combination."""

    candidate_id: str
    offer_id: str
    instance_id: str | None
    name: str
    kind: CandidateKind
    gpu_model: str
    provider: str
    gpu_spec_uuid: str | None
    gpu_count: int
    vram_gb_per_gpu: float
    total_vram_gb: float
    price_per_gpu_hour: float
    quote_source: str
    quote_source_note: str
    quote_is_current: bool
    raw_execution_hours: float
    transfer_hours: float
    expected_elapsed_hours: float
    expected_billed_hours: float
    expected_cost: float
    duration_hours: float
    elapsed_hours: float
    billed_hours: float
    cost: float
    performance_factor: float
    effective_speedup: float
    combined_confidence: float
    calibration_multiplier: float
    deadline_slack_hours: float | None
    score: float | None = None
    pareto: bool = False
    why: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable, explanation-friendly representation."""

        def rounded(value: float | None) -> float | None:
            return None if value is None else round(value, 6)

        return {
            "candidate_id": self.candidate_id,
            "offer_id": self.offer_id,
            "instance_id": self.instance_id,
            "name": self.name,
            "kind": self.kind.value,
            "gpu_model": self.gpu_model,
            "provider": self.provider,
            "gpu_spec_uuid": self.gpu_spec_uuid,
            "gpu_count": self.gpu_count,
            "vram_gb_per_gpu": rounded(self.vram_gb_per_gpu),
            "total_vram_gb": rounded(self.total_vram_gb),
            "hourly_price_per_gpu": rounded(self.price_per_gpu_hour),
            "quote_source": self.quote_source,
            "quote_source_note": self.quote_source_note,
            "quote_is_current": self.quote_is_current,
            "raw_execution_hours": rounded(self.raw_execution_hours),
            "transfer_hours": rounded(self.transfer_hours),
            "expected_elapsed_hours": rounded(self.expected_elapsed_hours),
            "expected_billed_hours": rounded(self.expected_billed_hours),
            "expected_cost": rounded(self.expected_cost),
            "duration_hours": rounded(self.duration_hours),
            "elapsed_hours": rounded(self.elapsed_hours),
            "billed_hours": rounded(self.billed_hours),
            "cost": rounded(self.cost),
            "performance_factor": rounded(self.performance_factor),
            "effective_speedup": rounded(self.effective_speedup),
            "combined_confidence": rounded(self.combined_confidence),
            "calibration_multiplier": rounded(self.calibration_multiplier),
            "deadline_slack_hours": rounded(self.deadline_slack_hours),
            "score": rounded(self.score),
            "pareto": self.pareto,
            "why": list(self.why),
            # Nested views make downstream CLI/MCP consumers explicit without
            # forcing them to reconstruct an instance from flat fields.
            "offer": {
                "id": self.offer_id,
                "name": self.name,
                "kind": self.kind.value,
                "gpu_model": self.gpu_model,
                "provider": self.provider,
                "gpu_spec_uuid": self.gpu_spec_uuid,
                "quote_source": self.quote_source,
            },
            "instance": {"id": self.instance_id, "gpu_count": self.gpu_count},
        }


@dataclass(frozen=True, slots=True)
class RejectedCandidate:
    """One rejected offer/count pair and every applicable hard reason."""

    offer_id: str
    instance_id: str | None
    kind: CandidateKind
    gpu_count: int
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": f"{self.offer_id}:{self.gpu_count}",
            "offer_id": self.offer_id,
            "instance_id": self.instance_id,
            "kind": self.kind.value,
            "gpu_count": self.gpu_count,
            "reasons": list(self.reasons),
        }
