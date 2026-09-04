"""Unified discovery and observation for AutoDL Pro and Elastic resources.

AutoDL exposes Pro instances and Enterprise Elastic deployments through separate
API families.  This module keeps that distinction visible while presenting one
inventory to a research supervisor.  Provider connection credentials are never
included in its public results.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .autodl_api import AutoDLError
from .redaction import redact_secrets


def _method(client: Any, *names: str) -> Callable[..., Any]:
    for name in names:
        candidate = getattr(client, name, None)
        if callable(candidate):
            return candidate
    raise AttributeError(f"AutoDL client has none of these methods: {', '.join(names)}")


def _page(value: Any) -> tuple[list[Any], int]:
    view = value.get("data") if isinstance(value, Mapping) and isinstance(value.get("data"), Mapping) else value
    if isinstance(view, list):
        return list(view), 1
    if not isinstance(view, Mapping):
        return [], 1
    items: list[Any] = []
    for key in ("list", "items", "records"):
        if isinstance(view.get(key), list):
            items = list(view[key])
            break
    maximum = view.get("max_page")
    if isinstance(maximum, int) and not isinstance(maximum, bool) and maximum >= 1:
        return items, maximum
    total = view.get("result_total", view.get("total"))
    size = view.get("page_size")
    if (
        isinstance(total, int)
        and not isinstance(total, bool)
        and isinstance(size, int)
        and not isinstance(size, bool)
        and size > 0
    ):
        return items, max(1, math.ceil(total / size))
    return items, 1


def _all_pages(method: Callable[..., Any], *, page_size: int = 100) -> list[Any]:
    result: list[Any] = []
    page_index = 1
    while True:
        value = method(page_index=page_index, page_size=page_size)
        items, maximum = _page(value)
        result.extend(items)
        if page_index >= maximum:
            return result
        page_index += 1
        if page_index > 100:
            raise ValueError("AutoDL pagination exceeded 100 pages")


def _all_container_pages(method: Callable[..., Any], deployment_uuid: str) -> list[Any]:
    result: list[Any] = []
    page_index = 1
    while True:
        value = method(
            {
                "deployment_uuid": deployment_uuid,
                "released": False,
                "page_index": page_index,
                "page_size": 100,
            }
        )
        items, maximum = _page(value)
        result.extend(items)
        if page_index >= maximum:
            return result
        page_index += 1
        if page_index > 100:
            raise ValueError("AutoDL container pagination exceeded 100 pages")


def _error_view(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, AutoDLError):
        return exc.as_dict()
    return {
        "code": type(exc).__name__,
        "msg": str(exc),
        "category": "client",
        "retryable": False,
    }


def _probe(call: Callable[[], Any], *, count_items: bool = False) -> dict[str, Any]:
    try:
        value = call()
    except Exception as exc:
        return {"ok": False, "error": _error_view(exc)}
    answer: dict[str, Any] = {"ok": True}
    if count_items:
        items, _ = _page(value)
        answer["count_on_first_page"] = len(items)
    return answer


def diagnose_capabilities(
    client: Any,
    *,
    stock_payload: Mapping[str, Any] | None = None,
    pro_instance_uuid: str | None = None,
) -> dict[str, Any]:
    """Probe product capabilities without treating token presence as API health."""

    wallet = _probe(lambda: _method(client, "wallet_balance")())
    probes: dict[str, Any] = {"wallet": wallet}
    wallet_error = wallet.get("error") if isinstance(wallet, Mapping) else None
    if isinstance(wallet_error, Mapping) and wallet_error.get("category") == "auth":
        for name in (
            "pro_instances",
            "pro_images",
            "pro_snapshot",
            "elastic_deployments",
            "elastic_images",
            "elastic_stock",
        ):
            probes[name] = {"ok": False, "skipped": "reauth_required"}
        console = getattr(client, "console", None)
        probes["console_pro"] = (
            _probe(
                lambda: console.pro_list_instances(page=1, size=1),
                count_items=True,
            )
            if console is not None and getattr(console, "enabled", False)
            else {"ok": None, "skipped": "console compatibility is not enabled"}
        )
        return {
            "api_ready": False,
            "developer_api_ready": False,
            "pro_control_ready": probes["console_pro"].get("ok") is True,
            "authentication": "reauth_required",
            "capabilities": probes,
            "next_action": (
                "replace the AutoDL developer token; existing Pro observation may continue "
                "through the explicitly enabled console compatibility or SSH data plane"
            ),
        }

    probes["pro_instances"] = _probe(
        lambda: _method(client, "pro_list_instances", "list_instances")(page_index=1, page_size=1),
        count_items=True,
    )
    probes["pro_images"] = _probe(
        lambda: _method(client, "pro_list_private_images", "list_private_images")(page_index=1, page_size=1),
        count_items=True,
    )
    probes["pro_snapshot"] = (
        _probe(lambda: _method(client, "pro_instance_snapshot", "instance_snapshot")(pro_instance_uuid))
        if pro_instance_uuid
        else {"ok": None, "skipped": "no instance UUID supplied"}
    )
    probes["elastic_deployments"] = _probe(
        lambda: _method(client, "enterprise_list_deployments")(page_index=1, page_size=1),
        count_items=True,
    )
    probes["elastic_images"] = _probe(
        lambda: _method(client, "enterprise_list_private_images")(page_index=1, page_size=1),
        count_items=True,
    )
    probes["elastic_stock"] = (
        _probe(lambda: _method(client, "enterprise_gpu_stock", "gpu_stock")(dict(stock_payload)))
        if stock_payload is not None
        else {"ok": None, "skipped": "no bounded stock payload supplied"}
    )
    usable = any(
        probes[name].get("ok") is True
        for name in ("pro_instances", "elastic_deployments", "elastic_stock")
    )
    return {
        "api_ready": wallet.get("ok") is True and usable,
        "developer_api_ready": wallet.get("ok") is True and usable,
        "pro_control_ready": probes["pro_instances"].get("ok") is True,
        "authentication": "ok" if wallet.get("ok") is True else "unavailable",
        "capabilities": probes,
        "next_action": None if usable else "inspect each capability error; permission failure is product-specific",
    }


def _first(value: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in value and value[key] is not None:
            return value[key]
    return None


def _pro_resource(row: Mapping[str, Any], *, backend: str) -> dict[str, Any]:
    resource_id = _first(row, "uuid", "instance_uuid", "id")
    return {
        "kind": "pro",
        "resource_id": resource_id,
        "name": _first(row, "name", "instance_name", "remark"),
        "state": _first(row, "status", "state"),
        "sub_state": _first(row, "sub_status", "sub_state"),
        "region": _first(row, "region_sign", "data_center", "region"),
        "gpu_model": _first(row, "gpu_name", "gpu_alias_name", "snapshot_gpu_alias_name"),
        "gpu_count": _first(row, "gpu_num", "gpu_amount", "req_gpu_amount"),
        "started_at": _first(row, "started_at", "start_at"),
        "stopped_at": _first(row, "stopped_at", "stop_at"),
        "control_plane_family": "pro",
        "observed_via": backend,
        "resource_surface": "pro_api",
        "capabilities": {
            "restartable": True,
            "jupyter": True,
            "system_disk_expand_at_create": True,
            "local_data_persists_after_power_off": True,
        },
    }


def _elastic_deployment(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "kind": "elastic_deployment",
        "resource_id": _first(row, "uuid", "deployment_uuid", "id"),
        "name": _first(row, "name", "deployment_name"),
        "state": _first(row, "status", "state"),
        "deployment_type": row.get("deployment_type"),
        "starting_count": _first(row, "starting_num", "starting_count"),
        "running_count": _first(row, "running_num", "running_count"),
        "finished_count": _first(row, "finished_num", "finished_count"),
        "created_at": row.get("created_at"),
        "stopped_at": row.get("stopped_at"),
        "control_plane": "developer_api:/api/v1/dev/deployment",
        "resource_surface": "elastic_deployment",
    }


def _elastic_container(row: Mapping[str, Any]) -> dict[str, Any]:
    price = row.get("price")
    memory = _first(row, "memory_size", "memory_bytes")
    return {
        "kind": "elastic_container",
        "resource_id": _first(row, "uuid", "container_uuid", "deployment_container_uuid"),
        "parent_deployment_id": row.get("deployment_uuid"),
        "state": row.get("status"),
        "region": _first(row, "data_center", "region_sign", "region"),
        "machine_id": row.get("machine_id"),
        "gpu_model": row.get("gpu_name"),
        "gpu_count": row.get("gpu_num"),
        "cpu_count": row.get("cpu_num"),
        "memory_gib": round(float(memory) / (1024**3), 6)
        if isinstance(memory, (int, float)) and not isinstance(memory, bool)
        else None,
        "price_cny_per_hour": round(float(price) / 1000, 6)
        if isinstance(price, (int, float)) and not isinstance(price, bool)
        else None,
        "started_at": row.get("started_at"),
        "stopped_at": row.get("stopped_at"),
        "ssh_available": isinstance(row.get("info"), Mapping)
        and bool(row["info"].get("ssh_command")),
        "control_plane": "developer_api:/api/v1/dev/deployment/container",
        "resource_surface": "elastic_deployment",
        "capabilities": {
            "restartable": False,
            "jupyter": False,
            "expandable_local_disk": False,
            "local_disk_gib": 50,
        },
    }


def list_resources(client: Any) -> dict[str, Any]:
    """Return one inventory spanning Pro and Elastic without hiding their type."""

    resources: list[dict[str, Any]] = []
    deployments: list[dict[str, Any]] = []
    errors: dict[str, Any] = {}
    try:
        pro_rows = _all_pages(_method(client, "pro_list_instances", "list_instances"))
    except Exception as exc:
        errors["pro"] = _error_view(exc)
    else:
        observed_via = getattr(client, "last_backend", None) or "developer_api"
        resources.extend(
            _pro_resource(row, backend=observed_via)
            for row in pro_rows
            if isinstance(row, Mapping)
        )

    try:
        elastic_rows = _all_pages(_method(client, "enterprise_list_deployments"))
    except Exception as exc:
        errors["elastic"] = _error_view(exc)
    else:
        container_method = _method(client, "enterprise_list_containers")
        for row in elastic_rows:
            if not isinstance(row, Mapping):
                continue
            deployment = _elastic_deployment(row)
            deployments.append(deployment)
            deployment_uuid = deployment.get("resource_id")
            if not isinstance(deployment_uuid, str) or not deployment_uuid:
                continue
            if str(deployment.get("state", "")).casefold() == "stopped":
                continue
            try:
                containers = _all_container_pages(container_method, deployment_uuid)
            except Exception as exc:
                errors[f"elastic:{deployment_uuid}"] = _error_view(exc)
                continue
            resources.extend(
                _elastic_container(item) for item in containers if isinstance(item, Mapping)
            )

    return {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "resources": resources,
        "deployments": deployments,
        "errors": errors,
        "counts": {
            "pro": sum(item["kind"] == "pro" for item in resources),
            "elastic_container": sum(item["kind"] == "elastic_container" for item in resources),
            "elastic_deployment": len(deployments),
        },
        "manual_market_instances": {
            "discovered": False,
            "reason": "the public Developer API does not document enumeration of ordinary marketplace instances",
        },
    }


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _disk(used: Any, total: Any) -> dict[str, Any] | None:
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in (used, total)):
        return None
    used_value, total_value = float(used), float(total)
    if used_value < 0 or total_value < 0:
        return None
    free = max(0.0, total_value - used_value)
    return {
        "used_bytes": int(used_value),
        "total_bytes": int(total_value),
        "free_bytes": int(free),
        "used_gib": round(used_value / (1024**3), 6),
        "total_gib": round(total_value / (1024**3), 6),
        "free_gib": round(free / (1024**3), 6),
    }


def normalise_pro_snapshot(snapshot: Any, *, stale_after_seconds: float = 300) -> dict[str, Any]:
    """Extract documented Pro usage fields while redacting connection secrets."""

    if not isinstance(snapshot, Mapping):
        return {"raw": redact_secrets(snapshot), "usage": None}
    usage = snapshot.get("usage_info")
    usage = usage if isinstance(usage, Mapping) else {}
    valid_at = _parse_time(usage.get("valid_at"))
    age = (
        max(0.0, (datetime.now(timezone.utc) - valid_at.astimezone(timezone.utc)).total_seconds())
        if valid_at is not None
        else None
    )
    normalised_usage = {
        "provider_valid": usage.get("valid") if type(usage.get("valid")) is bool else None,
        "valid_at": usage.get("valid_at"),
        "age_seconds": round(age, 3) if age is not None else None,
        "stale": age is None or age > stale_after_seconds,
        "cpu_usage_percent": usage.get("cpu_usage_percent"),
        "memory_usage_percent": usage.get("mem_usage_percent"),
        "memory_used_bytes": usage.get("mem_usage"),
        "memory_limit_bytes": usage.get("mem_limit"),
        "root_disk": _disk(usage.get("root_fs_used_size"), usage.get("root_fs_total_size")),
        "data_disk": _disk(usage.get("data_disk_used_size"), usage.get("data_disk_total_size")),
        "storage_fs_usage": usage.get("storage_fs_usage"),
        "pull_image_progress": usage.get("pull_image_progress"),
        "download_image_progress": usage.get("download_image_progress"),
    }
    return {
        "region": _first(snapshot, "region_sign", "region"),
        "gpu_model": _first(snapshot, "snapshot_gpu_alias_name", "gpu_name"),
        "price_raw": snapshot.get("payg_price"),
        "usage": normalised_usage,
        "runtime_gpu_metrics": "requires SSH nvidia-smi or the enterprise in-container metrics API",
        "connection": {
            "ssh_available": bool(snapshot.get("ssh_command") or snapshot.get("proxy_host")),
            "jupyter_available": bool(snapshot.get("jupyter_domain")),
        },
    }


def inspect_resource(
    client: Any,
    kind: str,
    resource_uuid: str,
    *,
    container_uuid: str | None = None,
    runtime: bool = False,
    network: bool = False,
    network_probe_url: str | None = None,
    network_probe_urls: Mapping[str, str] | None = None,
    required_network_sources: tuple[str, ...] = (),
    expected_workdir: str | None = None,
    required_free_bytes: int | None = None,
    extra_paths: tuple[tuple[str, str], ...] = (),
) -> dict[str, Any]:
    """Read one control-plane snapshot and optionally add bounded SSH telemetry."""

    label = kind.strip().lower().replace("-", "_")
    if label in {"pro", "pro_api", "instance"}:
        status = _method(client, "pro_instance_status", "instance_status")(resource_uuid)
        snapshot = _method(client, "pro_instance_snapshot", "instance_snapshot")(resource_uuid)
        result: dict[str, Any] = {
            "kind": "pro",
            "resource_id": resource_uuid,
            "state": status,
            "observed_via": getattr(client, "last_backend", None)
            or "developer_api",
            "control_plane": normalise_pro_snapshot(snapshot),
        }
    elif label in {"elastic", "elastic_container", "deployment"}:
        deployment_response = _method(client, "enterprise_list_deployments")(
            page_index=1,
            page_size=10,
            deployment_uuid=resource_uuid,
        )
        deployment_rows, _ = _page(deployment_response)
        payload: dict[str, Any] = {
            "deployment_uuid": resource_uuid,
            "released": False,
            "page_index": 1,
            "page_size": 100,
        }
        if container_uuid:
            payload["container_uuid"] = container_uuid
        container_response = _method(client, "enterprise_list_containers")(payload)
        container_rows, _ = _page(container_response)
        events = _method(client, "enterprise_list_container_events")(
            {
                "deployment_uuid": resource_uuid,
                "deployment_container_uuid": container_uuid or "",
                "page_index": 1,
                "page_size": 20,
                "offset": 0,
            }
        )
        result = {
            "kind": "elastic",
            "resource_id": resource_uuid,
            "container_id": container_uuid,
            "deployment": [
                _elastic_deployment(row) for row in deployment_rows if isinstance(row, Mapping)
            ],
            "containers": [
                _elastic_container(row) for row in container_rows if isinstance(row, Mapping)
            ],
            "events": redact_secrets(events),
            "runtime_gpu_metrics": "requires SSH or the in-container metrics API",
        }
    else:
        raise ValueError("kind must be pro or elastic")

    if runtime:
        from .remote import inspect_runtime

        result["runtime"] = inspect_runtime(
            client,
            label,
            resource_uuid,
            container_uuid=container_uuid,
            network=network,
            network_probe_url=network_probe_url,
            network_probe_urls=network_probe_urls,
            required_network_sources=required_network_sources,
            expected_workdir=expected_workdir,
            required_free_bytes=required_free_bytes,
            extra_paths=extra_paths,
        )
    return redact_secrets(result)


def approved_selection_for_runtime(
    plan_document: Mapping[str, Any],
    workload_admission: Mapping[str, Any],
    kind: str,
) -> dict[str, Any]:
    """Bind a runtime preflight to one execution-ready plan and workload."""

    label = kind.strip().lower().replace("-", "_")
    if label not in {"pro", "elastic"}:
        raise ValueError("kind must be pro or elastic")
    if plan_document.get("status") != "selected":
        raise ValueError("approved plan status must be selected")
    plan_admission = plan_document.get("workload_admission")
    plan_workload = (
        plan_admission.get("workload") if isinstance(plan_admission, Mapping) else None
    )
    current_workload = workload_admission.get("workload")
    if not isinstance(plan_workload, Mapping) or plan_workload != current_workload:
        raise ValueError("approved plan workload contract does not match the project")
    selected = plan_document.get("selected")
    if not isinstance(selected, Mapping) or selected.get("execution_ready") is not True:
        raise ValueError("approved plan selection must be execution-ready")
    provider = str(selected.get("provider", "")).casefold()
    execution_backend = str(selected.get("execution_backend", "")).casefold()
    selected_kind = str(selected.get("kind", "")).casefold()
    selected_backend = (
        "elastic"
        if provider == "autodl_elastic" or execution_backend == "autodl_elastic"
        else "pro"
        if provider in {"autodl", "autodl_pro"} and selected_kind == "rent"
        else None
    )
    if selected_backend != label:
        raise ValueError("approved plan backend does not match runtime kind")
    result = dict(selected)
    if label == "pro":
        payload = selected.get("autodl_create_payload")
        regions = payload.get("data_center_list") if isinstance(payload, Mapping) else None
        if not isinstance(regions, list):
            project = plan_document.get("project")
            regions = project.get("data_center_list") if isinstance(project, Mapping) else None
        if not isinstance(regions, list) or not regions:
            raise ValueError("approved Pro plan is missing its allowed data-center list")
        result["_runtime_approved_regions"] = list(regions)
    return result


def apply_workload_runtime_gate(
    observation: dict[str, Any],
    workload_admission: Mapping[str, Any],
    approved: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Add cgroup/provider, GPU, and per-filesystem workload gates."""

    runtime = observation.get("runtime")
    if not isinstance(runtime, dict):
        raise ValueError("resource observation is missing runtime telemetry")
    workload = workload_admission.get("workload")
    capacity = workload.get("capacity") if isinstance(workload, Mapping) else None
    storage = workload.get("storage") if isinstance(workload, Mapping) else None
    runtime_contract = workload.get("runtime") if isinstance(workload, Mapping) else None
    if not all(isinstance(value, Mapping) for value in (capacity, storage, runtime_contract)):
        raise ValueError("workload admission is missing capacity, storage, or runtime")
    blockers = list(runtime.get("blockers") or ())
    warnings: list[str] = list(runtime.get("warnings") or ())

    cpu = runtime.get("cpu")
    effective_cpu = cpu.get("effective_cores") if isinstance(cpu, Mapping) else None
    if not isinstance(effective_cpu, (int, float)):
        effective_cpu = cpu.get("logical_count") if isinstance(cpu, Mapping) else None
    elastic_rows = observation.get("containers")
    allocated_cpu = None
    allocated_memory = None
    if isinstance(elastic_rows, list) and len(elastic_rows) == 1:
        allocated_cpu = elastic_rows[0].get("cpu_count")
        memory_gib = elastic_rows[0].get("memory_gib")
        if isinstance(memory_gib, (int, float)):
            allocated_memory = float(memory_gib) * 1024**3
    if isinstance(allocated_cpu, (int, float)):
        effective_cpu = (
            min(float(effective_cpu), float(allocated_cpu))
            if isinstance(effective_cpu, (int, float))
            else float(allocated_cpu)
        )
    if not isinstance(effective_cpu, (int, float)) or effective_cpu < capacity["min_cpu_cores"]:
        blockers.append("actual_cpu_cores_below_requirement")
    load = runtime.get("load")
    if (
        isinstance(load, Mapping)
        and isinstance(load.get("one"), (int, float))
        and isinstance(effective_cpu, (int, float))
        and load["one"] > effective_cpu * 1.5
    ):
        warnings.append("host_load_is_high_recheck_before_launch")

    memory = runtime.get("memory")
    total_memory = memory.get("total_bytes") if isinstance(memory, Mapping) else None
    available_memory = memory.get("available_bytes") if isinstance(memory, Mapping) else None
    control = observation.get("control_plane")
    usage = control.get("usage") if isinstance(control, Mapping) else None
    provider_limit = usage.get("memory_limit_bytes") if isinstance(usage, Mapping) else None
    provider_used = usage.get("memory_used_bytes") if isinstance(usage, Mapping) else None
    for value in (allocated_memory, provider_limit):
        if isinstance(value, (int, float)) and value > 0:
            total_memory = (
                min(float(total_memory), float(value))
                if isinstance(total_memory, (int, float))
                else float(value)
            )
    if isinstance(provider_limit, (int, float)) and isinstance(provider_used, (int, float)):
        provider_available = max(0.0, float(provider_limit) - float(provider_used))
        available_memory = (
            min(float(available_memory), provider_available)
            if isinstance(available_memory, (int, float))
            else provider_available
        )
    if not isinstance(total_memory, (int, float)) or total_memory < float(capacity["min_ram_gb"]) * 1024**3:
        blockers.append("actual_ram_below_requirement")
    if not isinstance(available_memory, (int, float)) or available_memory < float(capacity["ram_working_set_gb"]) * 1024**3:
        blockers.append("available_ram_below_working_set")

    gpus = [item for item in runtime.get("gpus", []) if isinstance(item, Mapping)]
    required_gpu_count = int(capacity["min_gpu_count"])
    approved_count = approved.get("gpu_count") if isinstance(approved, Mapping) else None
    checked_gpu_count = (
        max(required_gpu_count, approved_count)
        if isinstance(approved_count, int) and approved_count > 0
        else required_gpu_count
    )
    if len(gpus) < required_gpu_count:
        blockers.append("actual_gpu_count_below_requirement")
    total_values = [
        int(item["memory_total_bytes"])
        for item in gpus
        if isinstance(item.get("memory_total_bytes"), int)
    ]
    free_values = [
        int(item["memory_total_bytes"]) - int(item["memory_used_bytes"])
        for item in gpus
        if isinstance(item.get("memory_total_bytes"), int)
        and isinstance(item.get("memory_used_bytes"), int)
    ]
    required_vram = float(capacity["min_vram_gb"]) * 1024**3
    if runtime_contract["vram_mode"] == "aggregate":
        if sum(total_values[:checked_gpu_count]) < required_vram:
            blockers.append("actual_vram_below_requirement")
        if sum(free_values[:checked_gpu_count]) < required_vram:
            blockers.append("available_vram_below_requirement")
    else:
        if len(total_values) < checked_gpu_count or any(
            value < required_vram for value in total_values[:checked_gpu_count]
        ):
            blockers.append("actual_vram_below_requirement")
        if len(free_values) < checked_gpu_count or any(
            value < required_vram for value in free_values[:checked_gpu_count]
        ):
            blockers.append("available_vram_below_requirement")

    if approved is not None:
        if isinstance(approved_count, int) and len(gpus) != approved_count:
            blockers.append("actual_gpu_count_differs_from_approved_plan")
        approved_model = approved.get("gpu_model")
        if isinstance(approved_model, str) and approved_model.strip():
            expected_name = "".join(character for character in approved_model.casefold() if character.isalnum())
            observed_names = [
                "".join(character for character in str(item.get("name", "")).casefold() if character.isalnum())
                for item in gpus
            ]
            if not observed_names or not all(
                expected_name in name or name in expected_name for name in observed_names
            ):
                blockers.append("actual_gpu_model_differs_from_approved_plan")
        approved_regions = approved.get("_runtime_approved_regions")
        if isinstance(approved_regions, list) and approved_regions:
            control_plane = observation.get("control_plane")
            observed_region = (
                control_plane.get("region")
                if isinstance(control_plane, Mapping)
                else None
            )
            if not isinstance(observed_region, str) or observed_region not in approved_regions:
                blockers.append("actual_region_differs_from_approved_plan")
        approved_region = approved.get("live_region")
        if isinstance(approved_region, str):
            observed_regions = {
                item.get("region")
                for item in observation.get("containers", [])
                if isinstance(item, Mapping)
            }
            if not observed_regions or observed_regions != {approved_region}:
                blockers.append("actual_region_differs_from_approved_plan")

    filesystems = [
        item for item in runtime.get("filesystems", []) if isinstance(item, Mapping)
    ]
    by_path = {item.get("path"): item for item in filesystems}
    requirements = [
        ("system", "/", float(capacity["system_required_gb"]), 0),
        (
            "hot",
            storage["workspace"],
            float(capacity["local_hot_required_gb"]),
            int(capacity["workspace_expected_inodes"]),
        ),
        (
            "cache",
            storage["cache"],
            float(capacity["cache_required_gb"]),
            0,
        ),
    ]
    if capacity["persistent_required_gb"] > 0 or capacity["persistent_expected_inodes"] > 0:
        requirements.append(
            (
                "persistent",
                storage["persistent_output"],
                float(capacity["persistent_required_gb"]),
                int(capacity["persistent_expected_inodes"]),
            )
        )
    groups: dict[Any, dict[str, Any]] = {}
    for label, path, required_gb, required_inodes in requirements:
        row = by_path.get(path)
        if not isinstance(row, Mapping) or not isinstance(row.get("free_bytes"), int):
            blockers.append(f"{label}_filesystem_missing")
            continue
        if row.get("is_dir") is not True:
            warnings.append(f"{label}_path_will_be_created_on_probed_filesystem")
        device = row.get("device_id")
        key = ("device", device) if device is not None else ("path", path)
        group = groups.setdefault(
            key,
            {
                "paths": [],
                "required_gb": 0.0,
                "required_inodes": 0,
                "free_bytes": row.get("free_bytes"),
                "inodes_free": row.get("inodes_free"),
            },
        )
        group["paths"].append(path)
        group["required_gb"] += required_gb
        group["required_inodes"] += required_inodes
        if isinstance(row.get("free_bytes"), int) and isinstance(group["free_bytes"], int):
            group["free_bytes"] = min(group["free_bytes"], row["free_bytes"])
        if isinstance(row.get("inodes_free"), int) and isinstance(group["inodes_free"], int):
            group["inodes_free"] = min(group["inodes_free"], row["inodes_free"])
    for group in groups.values():
        required_bytes = (group["required_gb"] + float(capacity["headroom_gb"])) * 1024**3
        group["required_bytes"] = math.ceil(required_bytes)
        if not isinstance(group["free_bytes"], int) or group["free_bytes"] < group["required_bytes"]:
            blockers.append("filesystem_free_bytes_below_combined_requirement")
        if (
            group["required_inodes"]
            and (
                not isinstance(group["inodes_free"], int)
                or group["inodes_free"] < group["required_inodes"]
            )
        ):
            blockers.append("filesystem_inodes_below_combined_requirement")
    if storage.get("file_storage_ready") and capacity["persistent_required_gb"] > 0:
        root_row = by_path.get("/")
        persistent_row = by_path.get(storage["persistent_output"])
        if (
            not isinstance(root_row, Mapping)
            or not isinstance(persistent_row, Mapping)
            or root_row.get("device_id") is None
            or persistent_row.get("device_id") is None
            or root_row.get("device_id") == persistent_row.get("device_id")
        ):
            blockers.append("persistent_storage_not_mounted")

    runtime["blockers"] = list(dict.fromkeys(blockers))
    runtime["warnings"] = list(dict.fromkeys(warnings))
    runtime["preflight_ok"] = not runtime["blockers"]
    runtime["filesystem_requirements"] = list(groups.values())
    runtime["required_resources"] = {
        "cpu_cores": capacity["min_cpu_cores"],
        "ram_gb": capacity["min_ram_gb"],
        "ram_working_set_gb": capacity["ram_working_set_gb"],
        "gpu_count": required_gpu_count,
        "vram_gb": capacity["min_vram_gb"],
        "vram_mode": runtime_contract["vram_mode"],
        "workspace_free_inodes": capacity["workspace_expected_inodes"],
        "persistent_free_inodes": capacity["persistent_expected_inodes"],
    }
    return observation


def watch_resource(
    client: Any,
    kind: str,
    resource_uuid: str,
    *,
    container_uuid: str | None = None,
    samples: int = 1,
    interval_seconds: float = 0,
    runtime: bool = False,
    network: bool = False,
    network_probe_url: str | None = None,
    budget_cny: float | None = None,
    hourly_price_cny: float | None = None,
    gpu_count: int = 1,
    billing_started_at: str | None = None,
    deadline_at: str | None = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Collect a bounded number of snapshots; MCP callers never wait forever."""

    if type(samples) is not int or not 1 <= samples <= 60:
        raise ValueError("samples must be an integer in [1, 60]")
    if not isinstance(interval_seconds, (int, float)) or isinstance(interval_seconds, bool) or not 0 <= interval_seconds <= 300:
        raise ValueError("interval_seconds must be in [0, 300]")
    for label, value in (("budget_cny", budget_cny), ("hourly_price_cny", hourly_price_cny)):
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            or float(value) < 0
        ):
            raise ValueError(f"{label} must be a finite nonnegative number")
    if type(gpu_count) is not int or gpu_count < 1:
        raise ValueError("gpu_count must be an integer >= 1")
    observations = []
    for index in range(samples):
        observations.append(
            inspect_resource(
                client,
                kind,
                resource_uuid,
                container_uuid=container_uuid,
                runtime=runtime,
                network=network,
                network_probe_url=network_probe_url,
            )
        )
        if index + 1 < samples and interval_seconds:
            sleeper(float(interval_seconds))
    now = datetime.now(timezone.utc)
    started = _parse_time(billing_started_at)
    deadline = _parse_time(deadline_at)
    if billing_started_at is not None and started is None:
        raise ValueError("billing_started_at must be an ISO 8601 timestamp with offset")
    if deadline_at is not None and deadline is None:
        raise ValueError("deadline_at must be an ISO 8601 timestamp with offset")
    elapsed_hours = (
        max(0.0, (now - started.astimezone(timezone.utc)).total_seconds() / 3600)
        if started is not None
        else None
    )
    accrued = (
        elapsed_hours * float(hourly_price_cny) * gpu_count
        if elapsed_hours is not None and hourly_price_cny is not None
        else None
    )
    alerts: list[str] = []
    if budget_cny is not None and accrued is not None and accrued >= float(budget_cny):
        alerts.append("compute_budget_reached_review_stop")
    if deadline is not None and now >= deadline.astimezone(timezone.utc):
        alerts.append("deadline_reached_review_stop")
    return {
        "samples": observations,
        "sample_count": len(observations),
        "supervision": {
            "observed_at": now.isoformat(),
            "billing_started_at": billing_started_at,
            "elapsed_hours": round(elapsed_hours, 6) if elapsed_hours is not None else None,
            "hourly_price_cny": hourly_price_cny,
            "hourly_price_basis": "per_gpu",
            "gpu_count": gpu_count,
            "estimated_compute_cost_cny": round(accrued, 6) if accrued is not None else None,
            "budget_cny": budget_cny,
            "deadline_at": deadline_at,
            "alerts": alerts,
            "automatic_stop": False,
        },
    }


def write_run_receipt(path: str | Path, receipt: Mapping[str, Any]) -> Path:
    """Persist non-secret resource identity so a later process can resume observation."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    safe = redact_secrets(dict(receipt))
    target.write_text(json.dumps(safe, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return target


__all__ = [
    "diagnose_capabilities",
    "apply_workload_runtime_gate",
    "inspect_resource",
    "approved_selection_for_runtime",
    "list_resources",
    "normalise_pro_snapshot",
    "watch_resource",
    "write_run_receipt",
]
