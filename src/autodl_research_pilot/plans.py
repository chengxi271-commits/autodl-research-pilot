"""Helpers for turning a scheduler decision into an AutoDL API action.

Planning and execution are intentionally separate.  The scheduler can decide that
renting is appropriate without knowing account-specific values such as an image
UUID.  Those values live in ``create_payload`` and are only sent to AutoDL after a
human passes ``confirm=True``.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping


JSONMapping = Mapping[str, Any]
REQUIRED_CREATE_FIELDS = (
    "req_gpu_amount",
    "expand_system_disk_by_gb",
    "gpu_spec_uuid",
    "image_uuid",
    "cuda_v_from",
)


def load_plan(source: str | Path | JSONMapping) -> dict[str, Any]:
    """Load a plan from a mapping or a UTF-8 JSON file."""

    if isinstance(source, Mapping):
        return dict(source)
    path = Path(source)
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"plan must be a JSON object: {path}")
    return value


def load_payload(source: str | Path | JSONMapping | None) -> dict[str, Any] | None:
    """Load an optional API payload from a mapping, JSON text, or JSON file."""

    if source is None:
        return None
    if isinstance(source, Mapping):
        return dict(source)
    text = str(source)
    path = Path(text)
    if path.is_file():
        value = json.loads(path.read_text(encoding="utf-8"))
    else:
        value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("create payload must be a JSON object")
    return value


def selected_candidate(plan_document: JSONMapping) -> dict[str, Any] | None:
    """Return the selected candidate, if the scheduler admitted one."""

    selected = plan_document.get("selected")
    return dict(selected) if isinstance(selected, Mapping) else None


def resolve_create_payload(
    plan_document: JSONMapping,
    override: str | Path | JSONMapping | None = None,
) -> dict[str, Any] | None:
    """Resolve account-specific create parameters without guessing them.

    An explicit override may fill missing values but cannot change a value already
    frozen by the plan.  The function accepts the conventional
    ``autodl_create_payload``, ``create_payload``, ``api_payload`` or
    ``autodl_payload`` key, either on the selected candidate or at the document
    root.  This lets projects keep the scheduling model generic while still
    producing directly applicable plans.
    """

    selected = selected_candidate(plan_document) or {}
    planned_payload: dict[str, Any] | None = None
    for container in (selected, plan_document):
        for key in (
            "autodl_create_payload",
            "create_payload",
            "api_payload",
            "autodl_payload",
        ):
            value = container.get(key)
            if isinstance(value, Mapping):
                planned_payload = dict(value)
                break
        if planned_payload is not None:
            break

    # The official pro/create endpoint has five required fields. Assemble only
    # explicit values; there are no guessed image, CUDA, data-centre, or disk
    # defaults.
    project = plan_document.get("project")
    project = project if isinstance(project, Mapping) else {}
    workload = project.get("workload")
    workload = workload if isinstance(workload, Mapping) else {}
    root_workload = plan_document.get("workload")
    root_workload = root_workload if isinstance(root_workload, Mapping) else {}
    containers = (selected, workload, project, root_workload, plan_document)

    def first(*keys: str) -> Any:
        for container in containers:
            for key in keys:
                if key in container and container[key] is not None:
                    return container[key]
        return None

    assembled: dict[str, Any] = {
        "req_gpu_amount": first("req_gpu_amount", "gpu_count"),
        "expand_system_disk_by_gb": first("expand_system_disk_by_gb"),
        "gpu_spec_uuid": first("gpu_spec_uuid"),
        "image_uuid": first("image_uuid"),
        "cuda_v_from": first("cuda_v_from"),
    }
    for key in ("data_center_list", "instance_name", "start_command"):
        value = first(key)
        if value is not None:
            assembled[key] = value

    def merge_frozen(values: Mapping[str, Any], label: str) -> None:
        conflicts = [
            key
            for key, value in values.items()
            if assembled.get(key) is not None and assembled[key] != value
        ]
        if conflicts:
            raise ValueError(
                f"{label} conflicts with the approved plan fields: "
                + ", ".join(sorted(conflicts))
            )
        assembled.update(values)

    if planned_payload is not None:
        merge_frozen(planned_payload, "plan payload")

    override_payload = load_payload(override)
    if override_payload is not None:
        merge_frozen(override_payload, "create_payload")

    if all(assembled.get(field) is not None for field in REQUIRED_CREATE_FIELDS):
        return assembled
    return None


def approval_context(plan_document: JSONMapping, payload: JSONMapping) -> dict[str, Any]:
    """Return the bounded facts a human needs immediately beside a mutation preview."""

    selected = selected_candidate(plan_document) or {}
    project = plan_document.get("project")
    project = project if isinstance(project, Mapping) else {}
    return {
        "gpu": {
            "model": selected.get("gpu_model"),
            "spec_uuid": payload.get("gpu_spec_uuid"),
            "count": payload.get("req_gpu_amount"),
            "regions": payload.get("data_center_list", []),
            "image_uuid": payload.get("image_uuid"),
        },
        "time": {
            "expected_elapsed_hours": selected.get("expected_elapsed_hours"),
            "conservative_elapsed_hours": selected.get("elapsed_hours"),
            "deadline_hours": project.get("deadline_hours"),
            "deadline_at": project.get("deadline_at"),
        },
        "cost": {
            "currency": plan_document.get("currency"),
            "hourly_price_per_gpu": selected.get("hourly_price_per_gpu"),
            "expected_total": selected.get("expected_cost"),
            "conservative_total": selected.get("cost"),
            "budget_ceiling": project.get("budget"),
            "quote_source": selected.get("quote_source"),
        },
        "execution": {
            "start_command": payload.get("start_command"),
            "mode": "start_command" if payload.get("start_command") else "manual_after_create",
            "stop_policy": project.get("stop_policy"),
        },
    }


def validate_create_payload(payload: JSONMapping) -> None:
    """Fail fast on the public AutoDL Pro create schema used by this project."""

    amount = payload["req_gpu_amount"]
    disk = payload["expand_system_disk_by_gb"]
    if type(amount) is not int or not 1 <= amount <= 4:
        raise ValueError("req_gpu_amount must be an integer in [1, 4] for AutoDL Pro")
    if type(disk) is not int or not 0 <= disk <= 500:
        raise ValueError("expand_system_disk_by_gb must be an integer in [0, 500]")
    for field in ("gpu_spec_uuid", "image_uuid"):
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise ValueError(f"{field} must be a non-empty string")
    cuda = payload["cuda_v_from"]
    if type(cuda) is not int or cuda <= 0:
        raise ValueError("cuda_v_from must be a positive AutoDL integer code")
    if "data_center_list" in payload:
        regions = payload["data_center_list"]
        if (
            not isinstance(regions, list)
            or not regions
            or any(not isinstance(value, str) or not value.strip() for value in regions)
        ):
            raise ValueError("data_center_list must be a non-empty list of strings")
    for field in ("instance_name", "start_command"):
        if field in payload and (
            not isinstance(payload[field], str) or not payload[field].strip()
        ):
            raise ValueError(f"{field} must be a non-empty string when supplied")


def apply_plan(
    client: Any,
    source: str | Path | JSONMapping,
    *,
    create_payload: str | Path | JSONMapping | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Preview or create the rental selected by a scheduler plan.

    ``confirm`` deliberately defaults to ``False``.  In preview mode the client
    itself is called with ``confirm=False`` so its exact HTTP request preview is
    available to the human reviewer while no network mutation occurs.
    """

    document = load_plan(source)
    selected = selected_candidate(document)
    if selected is None:
        return {
            "action": "none",
            "executed": False,
            "plan_status": document.get("status"),
            "reason": "plan has no selected candidate",
        }

    kind = str(selected.get("kind") or "")
    if kind != "rent":
        return {
            "action": "none",
            "executed": False,
            "plan_status": document.get("status"),
            "reason": f"selected candidate kind is {kind}",
            "selected": selected,
        }

    provider = str(selected.get("provider") or "")
    if provider.lower() != "autodl":
        return {
            "action": "none",
            "executed": False,
            "plan_status": document.get("status"),
            "reason": "selected rental provider is not autodl",
            "selected": selected,
        }

    payload = resolve_create_payload(document, create_payload)
    if payload is None:
        return {
            "action": "create_instance",
            "executed": False,
            "needs_input": True,
            "reason": "create_payload is required for a rental candidate",
            "required": ["create_payload"],
            "selected": selected,
        }

    missing = [
        field
        for field in REQUIRED_CREATE_FIELDS
        if field not in payload or payload[field] is None or payload[field] == ""
    ]
    if missing:
        return {
            "action": "create_instance",
            "executed": False,
            "needs_input": True,
            "reason": "create_payload is incomplete",
            "required": list(REQUIRED_CREATE_FIELDS),
            "missing": missing,
            "create_payload": payload,
            "selected": selected,
        }

    validate_create_payload(payload)

    project = document.get("project")
    project = project if isinstance(project, Mapping) else {}
    admission = document.get("admission")
    admission = admission if isinstance(admission, Mapping) else {}
    blockers: list[str] = []
    if document.get("status") != "selected":
        blockers.append("plan_status_not_selected")
    if admission.get("rent_admitted") is not True:
        blockers.append("rental_admission_not_proven")
    if selected.get("quote_is_current") is not True:
        blockers.append("current_quote_confirmation")
    if not project.get("stop_policy"):
        blockers.append("stop_policy")
    if not payload.get("data_center_list"):
        blockers.append("data_center_list")
    if selected.get("execution_ready") is False:
        unresolved = set(selected.get("needs_input") or ())
        resolved_names = set(payload)
        if selected.get("quote_is_current") is True:
            resolved_names.add("current_quote_confirmation")
        if project.get("stop_policy"):
            resolved_names.add("stop_policy")
        unresolved -= resolved_names
        blockers.extend(sorted(unresolved))
        if not selected.get("needs_input"):
            blockers.append("execution_ready")
    deadline_text = project.get("deadline_at")
    if deadline_text:
        try:
            deadline = datetime.fromisoformat(str(deadline_text).replace("Z", "+00:00"))
        except ValueError:
            blockers.append("deadline_invalid")
        else:
            elapsed = selected.get("elapsed_hours")
            if deadline.tzinfo is None:
                blockers.append("deadline_invalid")
            elif (
                not isinstance(elapsed, (int, float))
                or isinstance(elapsed, bool)
                or not math.isfinite(elapsed)
                or elapsed < 0
            ):
                blockers.append("deadline_estimate_missing")
            elif datetime.now(timezone.utc) + timedelta(hours=elapsed) > deadline:
                blockers.append("deadline_no_longer_feasible")
    if project.get("deadline_hours") is not None:
        try:
            planned = datetime.fromisoformat(
                str(project.get("planned_at") or "").replace("Z", "+00:00")
            )
            deadline_hours = float(project["deadline_hours"])
        except (TypeError, ValueError):
            blockers.append("deadline_anchor_missing")
        else:
            elapsed = selected.get("elapsed_hours")
            if planned.tzinfo is None:
                blockers.append("deadline_anchor_missing")
            elif (
                not isinstance(elapsed, (int, float))
                or isinstance(elapsed, bool)
                or not math.isfinite(elapsed)
                or elapsed < 0
                or not math.isfinite(deadline_hours)
                or deadline_hours <= 0
            ):
                blockers.append("deadline_estimate_missing")
            elif datetime.now(timezone.utc) + timedelta(hours=elapsed) > (
                planned + timedelta(hours=deadline_hours)
            ):
                blockers.append("deadline_no_longer_feasible")

    context = approval_context(document, payload)
    if confirm and blockers:
        return {
            "action": "create_instance",
            "confirmed": False,
            "executed": False,
            "needs_input": True,
            "reason": "confirmed creation is blocked until the plan is execution-ready",
            "blockers": sorted(set(blockers)),
            "create_payload": payload,
            "selected": selected,
            "approval_context": context,
        }

    create = getattr(client, "create_instance", None) or getattr(
        client, "pro_create_instance"
    )
    result = create(payload, confirm=confirm)
    return {
        "action": "create_instance",
        "confirmed": bool(confirm),
        "executed": bool(confirm),
        "result": result,
        "selected": selected,
        "approval_context": context,
        "execution_blockers": sorted(set(blockers)),
    }


__all__ = [
    "REQUIRED_CREATE_FIELDS",
    "apply_plan",
    "approval_context",
    "load_payload",
    "load_plan",
    "resolve_create_payload",
    "selected_candidate",
    "validate_create_payload",
]
