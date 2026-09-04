"""API-first planning for AutoDL enterprise Elastic deployments.

The ordinary scheduler remains the single decision engine.  This module only
turns a small, explicit Elastic catalog plus live API observations into
single-GPU :class:`~autodl_research_pilot.models.GpuOffer` values, and keeps
the deployment mutation behind a fresh stock/deadline check.
"""

from __future__ import annotations

import json
import math
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .autodl_api import AutoDLError
from .config import load_policy, load_project
from .models import CandidateKind, GpuOffer, SchedulingProfile
from .redaction import redact_secrets
from .scheduler import plan as schedule_plan
from .workload import inspect_workload, network_admission_for_region


CatalogSource = str | Path | Mapping[str, Any]
PlanSource = str | Path | Mapping[str, Any]

_CREATE_PATH = "/api/v1/dev/deployment"
_STOCK_COUNT_KEYS = (
    "idle_gpu_num",
    "idle_gpu_count",
    "gpu_idle_num",
    "available_gpu_num",
    "available_num",
    "idle_num",
    "idle",
    "stock",
)
_GPU_NAME_KEYS = ("gpu_name", "gpu_model", "name")


def _method(client: Any, *names: str) -> Callable[..., Any]:
    for name in names:
        candidate = getattr(client, name, None)
        if callable(candidate):
            return candidate
    raise AttributeError(f"AutoDL client has none of these methods: {', '.join(names)}")


def _table(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a TOML table")
    return value


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def _number(value: Any, label: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{label} must be finite")
    if minimum is not None and result < minimum:
        raise ValueError(f"{label} must be >= {minimum:g}")
    return result


def _integer(value: Any, label: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    if value < minimum:
        raise ValueError(f"{label} must be >= {minimum}")
    return value


def _strings(value: Any, label: str) -> list[str]:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(f"{label} must be a non-empty array of strings")
    result = [_text(item, label) for item in value]
    if len(set(result)) != len(result):
        raise ValueError(f"{label} must not contain duplicates")
    return result


def _pick(raw: Mapping[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in raw:
            return raw[name]
    return default


def _milli_cny(value: float) -> int:
    # AutoDL Elastic price filters use CNY * 1000 integer units.
    return int(round(value * 1000))


def _normalise_catalog(document: Mapping[str, Any]) -> dict[str, Any]:
    elastic_raw = _table(document.get("elastic"), "elastic")
    deployment_type = _text(
        elastic_raw.get("deployment_type", "Container"),
        "elastic.deployment_type",
    )
    if deployment_type != "Container":
        raise ValueError("elastic.deployment_type must be Container")

    gpu_num = _integer(elastic_raw.get("gpu_num", 1), "elastic.gpu_num", minimum=1)
    if gpu_num != 1:
        raise ValueError("live Elastic planning currently supports gpu_num=1 only")

    dc_list = _strings(
        _pick(elastic_raw, "dc_list", "regions", "data_center_list"),
        "elastic.dc_list",
    )
    cuda_from = _integer(
        _pick(elastic_raw, "cuda_v_from", "cuda_from"),
        "elastic.cuda_v_from",
        minimum=1,
    )
    cuda_to = _integer(
        _pick(elastic_raw, "cuda_v_to", "cuda_to"),
        "elastic.cuda_v_to",
        minimum=1,
    )
    cpu_from = _integer(
        _pick(elastic_raw, "cpu_num_from", "cpu_from"),
        "elastic.cpu_num_from",
        minimum=1,
    )
    cpu_to = _integer(
        _pick(elastic_raw, "cpu_num_to", "cpu_to"),
        "elastic.cpu_num_to",
        minimum=1,
    )
    memory_from = _integer(
        _pick(elastic_raw, "memory_size_from", "memory_gb_from"),
        "elastic.memory_size_from",
        minimum=1,
    )
    memory_to = _integer(
        _pick(elastic_raw, "memory_size_to", "memory_gb_to"),
        "elastic.memory_size_to",
        minimum=1,
    )
    if cuda_from > cuda_to:
        raise ValueError("elastic CUDA range is reversed")
    if cpu_from > cpu_to:
        raise ValueError("elastic CPU range is reversed")
    if memory_from > memory_to:
        raise ValueError("elastic memory range is reversed")

    price_from_cny = _number(
        elastic_raw.get("price_from_cny", 0),
        "elastic.price_from_cny",
        minimum=0,
    )
    image_source = _text(
        elastic_raw.get("image_source", "private"),
        "elastic.image_source",
    ).lower()
    if image_source not in {"private", "public"}:
        raise ValueError("elastic.image_source must be private or public")
    page_size = _integer(elastic_raw.get("page_size", 10), "elastic.page_size", minimum=1)
    reuse_container = elastic_raw.get("reuse_container", False)
    if type(reuse_container) is not bool:
        raise ValueError("elastic.reuse_container must be a boolean")

    elastic: dict[str, Any] = {
        "deployment_type": "Container",
        "gpu_num": 1,
        "dc_list": dc_list,
        "cuda_v_from": cuda_from,
        "cuda_v_to": cuda_to,
        "cpu_num_from": cpu_from,
        "cpu_num_to": cpu_to,
        "memory_size_from": memory_from,
        "memory_size_to": memory_to,
        "price_from_cny": price_from_cny,
        "price_from": _milli_cny(price_from_cny),
        "image_uuid": _text(elastic_raw.get("image_uuid"), "elastic.image_uuid"),
        "image_source": image_source,
        "cmd": _text(_pick(elastic_raw, "cmd", "command"), "elastic.cmd"),
        "reuse_container": reuse_container,
        "page_size": page_size,
        "setup_hours": _number(
            elastic_raw.get("setup_hours", 0), "elastic.setup_hours", minimum=0
        ),
        "transfer_hours": _number(
            elastic_raw.get("transfer_hours", 0),
            "elastic.transfer_hours",
            minimum=0,
        ),
        "queue_hours": _number(
            elastic_raw.get("queue_hours", 0), "elastic.queue_hours", minimum=0
        ),
        "fixed_cost": _number(
            elastic_raw.get("fixed_cost", 0), "elastic.fixed_cost", minimum=0
        ),
    }
    if _pick(elastic_raw, "name", "deployment_name") is not None:
        elastic["name"] = _text(
            _pick(elastic_raw, "name", "deployment_name"), "elastic.name"
        )
    for optional in (
        "preflight_cmd",
        "cmd_before_shutdown",
        "reuse_container_scope",
        "service_6006_port_protocol",
        "service_6008_port_protocol",
    ):
        if elastic_raw.get(optional) is not None:
            elastic[optional] = _text(elastic_raw[optional], f"elastic.{optional}")

    profiles_raw = document.get("gpu_profiles")
    if not isinstance(profiles_raw, list) or not profiles_raw:
        raise ValueError("gpu_profiles must contain at least one [[gpu_profiles]] table")

    profiles: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, value in enumerate(profiles_raw, start=1):
        raw = _table(value, f"gpu_profiles[{index}]")
        profile_id = _text(raw.get("profile_id"), f"gpu_profiles[{index}].profile_id")
        if "@" in profile_id:
            raise ValueError("gpu profile_id must not contain '@'")
        if profile_id in seen:
            raise ValueError(f"duplicate gpu profile_id: {profile_id}")
        seen.add(profile_id)
        profile_gpu_num = _integer(
            raw.get("gpu_num", 1), f"gpu_profiles[{index}].gpu_num", minimum=1
        )
        if profile_gpu_num != 1:
            raise ValueError("live Elastic planning currently supports gpu_num=1 only")
        confidence = _number(
            raw.get("performance_confidence"),
            f"gpu_profiles[{index}].performance_confidence",
            minimum=0,
        )
        if confidence > 1:
            raise ValueError("gpu profile performance_confidence must be <= 1")
        ceiling = _number(
            raw.get("price_ceiling_cny"),
            f"gpu_profiles[{index}].price_ceiling_cny",
            minimum=0,
        )
        if ceiling <= 0:
            raise ValueError("gpu profile price_ceiling_cny must be > 0")
        if ceiling < price_from_cny:
            raise ValueError("gpu profile price ceiling is below elastic.price_from_cny")

        regions_value = raw.get("dc_list", raw.get("regions", dc_list))
        regions = _strings(regions_value, f"gpu_profiles[{index}].dc_list")
        if any("@" in region for region in regions):
            raise ValueError("gpu profile region identifiers must not contain '@'")
        unknown_regions = [region for region in regions if region not in dc_list]
        if unknown_regions:
            raise ValueError(
                f"gpu profile {profile_id} uses regions outside elastic.dc_list: "
                + ", ".join(unknown_regions)
            )

        profile = {
            "profile_id": profile_id,
            "gpu_name": _text(raw.get("gpu_name"), f"gpu_profiles[{index}].gpu_name"),
            "gpu_num": 1,
            "vram_gb": _number(
                raw.get("vram_gb"), f"gpu_profiles[{index}].vram_gb", minimum=0
            ),
            "performance_factor": _number(
                raw.get("performance_factor"),
                f"gpu_profiles[{index}].performance_factor",
                minimum=0,
            ),
            "performance_confidence": confidence,
            "price_ceiling_cny": ceiling,
            "price_to": _milli_cny(ceiling),
            "dc_list": regions,
            "setup_hours": _number(
                raw.get("setup_hours", elastic["setup_hours"]),
                f"gpu_profiles[{index}].setup_hours",
                minimum=0,
            ),
            "transfer_hours": _number(
                raw.get("transfer_hours", elastic["transfer_hours"]),
                f"gpu_profiles[{index}].transfer_hours",
                minimum=0,
            ),
            "queue_hours": _number(
                raw.get("queue_hours", elastic["queue_hours"]),
                f"gpu_profiles[{index}].queue_hours",
                minimum=0,
            ),
            "fixed_cost": _number(
                raw.get("fixed_cost", elastic["fixed_cost"]),
                f"gpu_profiles[{index}].fixed_cost",
                minimum=0,
            ),
        }
        overrides_raw = raw.get("region_overrides", {})
        if not isinstance(overrides_raw, Mapping):
            raise ValueError(
                f"gpu_profiles[{index}].region_overrides must be a TOML table"
            )
        overrides: dict[str, dict[str, float]] = {}
        allowed_override_fields = {
            "performance_factor",
            "performance_confidence",
            "price_ceiling_cny",
            "setup_hours",
            "transfer_hours",
            "queue_hours",
            "fixed_cost",
        }
        for region, raw_override in overrides_raw.items():
            if region not in regions:
                raise ValueError(
                    f"gpu profile {profile_id} has an override outside its dc_list: {region}"
                )
            override_table = _table(
                raw_override,
                f"gpu_profiles[{index}].region_overrides.{region}",
            )
            unknown = sorted(set(override_table) - allowed_override_fields)
            if unknown:
                raise ValueError(
                    f"unsupported region override fields for {profile_id}/{region}: "
                    + ", ".join(unknown)
                )
            override: dict[str, float] = {}
            for field, raw_value in override_table.items():
                value_number = _number(
                    raw_value,
                    f"gpu_profiles[{index}].region_overrides.{region}.{field}",
                    minimum=0,
                )
                if field in {"performance_factor", "price_ceiling_cny"} and value_number <= 0:
                    raise ValueError(f"region override {field} must be > 0")
                if field == "performance_confidence" and value_number > 1:
                    raise ValueError("region override performance_confidence must be <= 1")
                if field == "price_ceiling_cny" and value_number < price_from_cny:
                    raise ValueError("region price ceiling is below elastic.price_from_cny")
                override[field] = value_number
            overrides[region] = override
        profile["region_overrides"] = overrides
        if profile["vram_gb"] <= 0:
            raise ValueError("gpu profile vram_gb must be > 0")
        if profile["performance_factor"] <= 0:
            raise ValueError("gpu profile performance_factor must be > 0")
        profiles.append(profile)

    return {"elastic": elastic, "gpu_profiles": profiles}


def _profile_for_region(profile: Mapping[str, Any], region: str) -> dict[str, Any]:
    """Apply one region's measured timing/price overrides to a GPU profile."""

    result = dict(profile)
    raw_overrides = profile.get("region_overrides")
    if isinstance(raw_overrides, Mapping) and isinstance(raw_overrides.get(region), Mapping):
        result.update(raw_overrides[region])
    result["dc_list"] = [region]
    result["price_to"] = _milli_cny(float(result["price_ceiling_cny"]))
    return result


def _candidate_signature(catalog: Mapping[str, Any], key: str) -> tuple[Any, ...]:
    profile_id, separator, region = key.rpartition("@")
    if not separator:
        return (key,)
    profile = next(
        (
            value
            for value in catalog["gpu_profiles"]
            if value["profile_id"] == profile_id
        ),
        None,
    )
    if profile is None:
        return (key,)
    effective = _profile_for_region(profile, region)
    return tuple(
        effective.get(field)
        for field in (
            "gpu_name",
            "vram_gb",
            "performance_factor",
            "performance_confidence",
            "price_ceiling_cny",
            "setup_hours",
            "transfer_hours",
            "queue_hours",
            "fixed_cost",
        )
    )


def load_live_catalog(path: str | Path) -> dict[str, Any]:
    """Load and validate an enterprise Elastic catalog from TOML."""

    with Path(path).open("rb") as handle:
        document = tomllib.load(handle)
    return _normalise_catalog(document)


def _catalog(source: CatalogSource) -> dict[str, Any]:
    if isinstance(source, Mapping):
        return _normalise_catalog(source)
    return load_live_catalog(source)


def _page_data(response: Any) -> tuple[list[Any], int | None]:
    view = response
    if isinstance(view, Mapping) and isinstance(view.get("data"), Mapping):
        view = view["data"]
    if isinstance(view, list):
        return list(view), 1
    if not isinstance(view, Mapping):
        return [], 1
    items: list[Any] = []
    for key in ("list", "items", "records"):
        value = view.get(key)
        if isinstance(value, list):
            items = list(value)
            break
    raw_max = view.get("max_page")
    if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max >= 1:
        return items, raw_max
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


def _all_pages(method: Callable[..., Any], page_size: int) -> tuple[list[Any], list[Any]]:
    items: list[Any] = []
    pages: list[Any] = []
    page_index = 1
    while True:
        response = method(page_index=page_index, page_size=page_size)
        page_items, max_page = _page_data(response)
        pages.append(response)
        items.extend(page_items)
        if max_page is None or page_index >= max_page:
            break
        page_index += 1
    return items, pages


def _optional_pages(
    method: Callable[..., Any], page_size: int
) -> tuple[list[Any], list[Any], dict[str, Any]]:
    """Read optional account context without blocking stock-based planning."""

    try:
        items, pages = _all_pages(method, page_size)
    except AutoDLError as exc:
        return [], [], {
            "ok": False,
            "code": exc.code,
            "message": exc.msg,
            "http_status": exc.http_status,
        }
    return items, pages, {"ok": True}


def _stock_request(
    elastic: Mapping[str, Any], profile: Mapping[str, Any], region: str
) -> dict[str, Any]:
    return {
        "region_sign": region,
        "cuda_v_from": elastic["cuda_v_from"],
        "cuda_v_to": elastic["cuda_v_to"],
        "gpu_name_set": [profile["gpu_name"]],
        "memory_size_from": elastic["memory_size_from"],
        "memory_size_to": elastic["memory_size_to"],
        "cpu_num_from": elastic["cpu_num_from"],
        "cpu_num_to": elastic["cpu_num_to"],
        "price_from": elastic["price_from"],
        "price_to": profile["price_to"],
    }


def _expected_stock_requests(
    catalog: Mapping[str, Any],
) -> dict[tuple[str, str], tuple[Mapping[str, Any], dict[str, Any]]]:
    elastic = _table(catalog.get("elastic"), "catalog.elastic")
    profiles = catalog.get("gpu_profiles")
    if not isinstance(profiles, list):
        raise ValueError("catalog.gpu_profiles must be a list")
    expected: dict[
        tuple[str, str], tuple[Mapping[str, Any], dict[str, Any]]
    ] = {}
    for value in profiles:
        profile = _table(value, "catalog.gpu_profiles[]")
        profile_id = _text(profile.get("profile_id"), "gpu profile_id")
        for region in _strings(profile.get("dc_list"), f"{profile_id}.dc_list"):
            expected[(profile_id, region)] = (
                profile,
                _stock_request(elastic, profile, region),
            )
    return expected


def _bound_stock_checks(catalog: Mapping[str, Any], checks: Any) -> list[dict[str, Any]]:
    """Bind a saved stock snapshot to the exact catalog filters that produced it."""

    if not isinstance(checks, list):
        raise ValueError("live context stock_checks must be a list")
    supplied: dict[tuple[str, str], Mapping[str, Any]] = {}
    for value in checks:
        if not isinstance(value, Mapping):
            raise ValueError("live context stock check must be an object")
        profile_id = value.get("profile_id")
        region = value.get("region")
        if not isinstance(profile_id, str) or not isinstance(region, str):
            raise ValueError("live context stock check needs profile_id and region")
        key = (profile_id, region)
        if key in supplied:
            raise ValueError("live context contains a duplicate stock check")
        supplied[key] = value

    expected = _expected_stock_requests(catalog)
    if supplied.keys() != expected.keys():
        raise ValueError("live context stock coverage does not match the catalog")

    result: list[dict[str, Any]] = []
    for key, (profile, request) in expected.items():
        value = supplied[key]
        if value.get("request") != request:
            raise ValueError("live context stock request does not match the catalog")
        if "response" not in value:
            raise ValueError("live context stock check is missing its response")
        response = value["response"]
        count = _available_count(response, str(profile["gpu_name"]))
        result.append(
            {
                "profile_id": key[0],
                "gpu_name": profile["gpu_name"],
                "region": key[1],
                "request": request,
                "response": response,
                "available_count": count,
                "available": count >= 1,
            }
        )
    return result


def _numeric_count(value: Any) -> float | None:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return max(0.0, float(value))
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
        if math.isfinite(number):
            return max(0.0, number)
    return None


def _available_count(response: Any, gpu_name: str) -> float:
    """Extract a conservative idle/available count from common stock shapes."""

    counts: list[float] = []

    def collect(row: Mapping[str, Any]) -> None:
        for key in ("available", "inventory_available", "in_stock"):
            if isinstance(row.get(key), bool):
                counts.append(1.0 if row[key] else 0.0)
        for key in _STOCK_COUNT_KEYS:
            if key in row:
                count = _numeric_count(row[key])
                if count is not None:
                    counts.append(count)

    def visit(value: Any) -> None:
        if isinstance(value, Mapping):
            named = next(
                (
                    value[key]
                    for key in _GPU_NAME_KEYS
                    if isinstance(value.get(key), str)
                ),
                None,
            )
            if named is not None:
                if str(named).casefold() == gpu_name.casefold():
                    collect(value)
                return

            direct_match = False
            for key, child in value.items():
                if isinstance(key, str) and key.casefold() == gpu_name.casefold():
                    direct_match = True
                    count = _numeric_count(child)
                    if count is not None:
                        counts.append(count)
                    elif isinstance(child, Mapping):
                        collect(child)
            if direct_match:
                return

            # Recurse through response-envelope keys only.  Arbitrary mapping
            # keys may be other GPU model names and must not count for target.
            for key in ("data", "list", "items", "records", "result", "gpus", "stock"):
                child = value.get(key)
                if isinstance(child, (Mapping, list, tuple)):
                    visit(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                visit(child)

    visit(response)
    return max(counts, default=0.0)


def _wallet_capacity_cny(wallet: Any) -> float | None:
    """Return documented cash plus voucher balance when the fields are present."""

    if not isinstance(wallet, Mapping):
        return None
    values: list[float] = []
    for cny_key, raw_key in (
        ("assets_cny", "assets"),
        ("voucher_balance_cny", "voucher_balance"),
    ):
        value = wallet.get(cny_key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value)
        else:
            raw = wallet.get(raw_key)
            if not isinstance(raw, (int, float)) or isinstance(raw, bool):
                continue
            number = float(raw) / 1000
        if math.isfinite(number) and number >= 0:
            values.append(number)
    return sum(values) if values else None


def _private_image_state(images: Any, image_uuid: str) -> str:
    """Return missing, pending, or ready for one private Elastic image."""

    if not isinstance(images, list):
        return "missing"
    for value in images:
        if not isinstance(value, Mapping):
            continue
        candidate = value.get("image_uuid", value.get("uuid"))
        if not isinstance(candidate, str) or candidate != image_uuid:
            continue
        status = value.get("status")
        if status is None or str(status).casefold() in {"finished", "ready"}:
            return "ready"
        return "pending"
    return "missing"


def discover_live_context(client: Any, catalog: CatalogSource) -> dict[str, Any]:
    """Read a redacted enterprise wallet/deployment/image/stock snapshot."""

    normalized = _catalog(catalog)
    elastic = normalized["elastic"]
    page_size = elastic["page_size"]
    wallet = _method(client, "wallet_balance")()
    deployments, deployment_pages, deployment_access = _optional_pages(
        _method(client, "enterprise_list_deployments"), page_size
    )
    images, image_pages, image_access = _optional_pages(
        _method(client, "enterprise_list_private_images"), page_size
    )
    stock = _method(client, "enterprise_gpu_stock", "gpu_stock")
    stock_checks: list[dict[str, Any]] = []
    for profile in normalized["gpu_profiles"]:
        for region in profile["dc_list"]:
            request = _stock_request(elastic, profile, region)
            response = stock(request)
            count = _available_count(response, profile["gpu_name"])
            stock_checks.append(
                {
                    "profile_id": profile["profile_id"],
                    "gpu_name": profile["gpu_name"],
                    "region": region,
                    "request": request,
                    "response": response,
                    "available_count": count,
                    "available": count >= 1,
                }
            )

    context = {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "wallet": wallet,
        "deployments": deployments,
        "images": images,
        "deployment_pages": deployment_pages,
        "image_pages": image_pages,
        "access": {
            "deployments": deployment_access,
            "images": image_access,
        },
        "stock_checks": stock_checks,
        "catalog": normalized,
    }
    return redact_secrets(context)


def _available_regions(context: Mapping[str, Any], profile_id: str) -> list[str]:
    checks = context.get("stock_checks")
    if not isinstance(checks, list):
        return []
    regions: list[str] = []
    for value in checks:
        if not isinstance(value, Mapping):
            continue
        if value.get("profile_id") != profile_id or value.get("available") is not True:
            continue
        region = value.get("region")
        if isinstance(region, str) and region not in regions:
            regions.append(region)
    return regions


def _elastic_payload(
    project_name: str,
    elastic: Mapping[str, Any],
    profile: Mapping[str, Any],
    regions: list[str],
) -> dict[str, Any]:
    template: dict[str, Any] = {
        "dc_list": list(regions),
        "gpu_name_set": [profile["gpu_name"]],
        "gpu_num": 1,
        "cuda_v_from": elastic["cuda_v_from"],
        "cuda_v_to": elastic["cuda_v_to"],
        "cpu_num_from": elastic["cpu_num_from"],
        "cpu_num_to": elastic["cpu_num_to"],
        "memory_size_from": elastic["memory_size_from"],
        "memory_size_to": elastic["memory_size_to"],
        "price_from": elastic["price_from"],
        "price_to": profile["price_to"],
        "image_uuid": elastic["image_uuid"],
        "cmd": (
            f"{elastic['preflight_cmd']} && {elastic['cmd']}"
            if elastic.get("preflight_cmd")
            else elastic["cmd"]
        ),
    }
    for optional in (
        "cmd_before_shutdown",
        "service_6006_port_protocol",
        "service_6008_port_protocol",
    ):
        if optional in elastic:
            template[optional] = elastic[optional]
    payload: dict[str, Any] = {
        "name": elastic.get("name") or project_name,
        "deployment_type": "Container",
        "reuse_container": elastic["reuse_container"],
        "container_template": template,
    }
    if "reuse_container_scope" in elastic:
        payload["reuse_container_scope"] = elastic["reuse_container_scope"]
    return payload


def _project_view(project: Any) -> dict[str, Any]:
    return {
        "name": project.name,
        "reference_runtime_hours": project.reference_runtime_hours,
        "min_vram_gb": project.min_vram_gb,
        "max_gpus": project.max_gpus,
        "budget": project.budget,
        "deadline_hours": project.deadline_hours,
        "deadline_at": project.deadline_at,
        "planned_at": project.planned_at,
        "stop_policy": project.stop_policy,
    }


def plan_live(
    client: Any,
    project_path: str | Path,
    catalog_path: str | Path,
    profile: str | None = None,
    context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Plan against currently stocked, price-bounded Elastic profiles."""

    catalog = load_live_catalog(catalog_path)
    observed = (
        redact_secrets(dict(context))
        if context is not None
        else discover_live_context(client, catalog)
    )
    observed_catalog_raw = observed.get("catalog")
    if not isinstance(observed_catalog_raw, Mapping):
        raise ValueError("live context is missing its catalog")
    observed_catalog = _catalog(observed_catalog_raw)
    if observed_catalog != catalog:
        raise ValueError("live context catalog does not match the requested catalog")
    observed["catalog"] = observed_catalog
    observed["stock_checks"] = _bound_stock_checks(
        catalog, observed.get("stock_checks")
    )
    project = load_project(project_path)
    workload = inspect_workload(project_path)
    policy = load_policy(project_path)
    requested_budget = project.budget
    wallet_capacity = _wallet_capacity_cny(observed.get("wallet"))
    if wallet_capacity is not None:
        effective_budget = (
            wallet_capacity
            if requested_budget is None
            else min(requested_budget, wallet_capacity)
        )
        project = replace(project, budget=effective_budget)
    profile_by_id = {item["profile_id"]: item for item in catalog["gpu_profiles"]}
    available_by_id = {
        profile_id: _available_regions(observed, profile_id) for profile_id in profile_by_id
    }

    offers: list[GpuOffer] = []
    offer_binding: dict[str, tuple[str, str, dict[str, Any]]] = {}
    for profile_id, regions in available_by_id.items():
        base_item = profile_by_id[profile_id]
        for region in regions:
            item = _profile_for_region(base_item, region)
            offer_id = f"elastic:{profile_id}@{region}"
            transfer_hours = item["transfer_hours"]
            measured_transfer = network_admission_for_region(
                workload, region
            ).get("transfer_hours")
            if isinstance(measured_transfer, (int, float)) and not isinstance(
                measured_transfer, bool
            ):
                transfer_hours = max(float(transfer_hours), float(measured_transfer))
            offer_binding[offer_id] = (profile_id, region, item)
            offers.append(
                GpuOffer(
                    offer_id=offer_id,
                    name=f"AutoDL Elastic {item['gpu_name']} ({profile_id}, {region})",
                    kind=CandidateKind.RENT,
                    provider="autodl_elastic",
                    gpu_model=item["gpu_name"],
                    vram_gb=item["vram_gb"],
                    available_gpus=1,
                    price_per_gpu_hour=item["price_ceiling_cny"],
                    performance_factor=item["performance_factor"],
                    performance_confidence=item["performance_confidence"],
                    supports_multi_gpu=False,
                    setup_hours=item["setup_hours"],
                    transfer_hours=transfer_hours,
                    queue_hours=item["queue_hours"],
                    fixed_cost=item["fixed_cost"],
                    quote_source="enterprise_elastic_price_ceiling",
                    quote_source_note=(
                        f"Executable price_to ceiling observed with stock at "
                        f"{observed.get('observed_at')} in {region}"
                    ),
                    quote_is_current=True,
                    metadata={"profile_id": profile_id, "region": region},
                )
            )

    selected_profile = (
        str(profile)
        if profile is not None
        else project.profile.value
        if isinstance(project.profile, SchedulingProfile)
        else str(project.profile)
    )
    if not offers:
        required = list(project.required_gates or policy.rent_required_gates)
        missing = [gate for gate in required if project.admission.get(gate) is not True]
        project_view = _project_view(project)
        project_view.update(
            {
                "requested_budget": requested_budget,
                "wallet_capacity_cny": wallet_capacity,
                "effective_budget": project.budget,
            }
        )
        return {
            "status": "no_live_stock",
            "profile": selected_profile,
            "currency": policy.currency,
            "project": project_view,
            "selected": None,
            "pareto_frontier": [],
            "feasible_candidates": [],
            "rejected_candidates": [],
            "admission": {
                "required_for_rent": required,
                "missing": missing,
                "rent_admitted": not missing,
            },
            "live_context": observed,
            "workload_admission": workload,
            "live_finance": {
                "wallet_capacity_cny": wallet_capacity,
                "requested_budget": requested_budget,
                "effective_budget": project.budget,
                "rule": "minimum of project budget and documented cash plus voucher balance",
            },
            "explanation": ["No catalog profile had live stock in an allowed region."],
        }

    result = schedule_plan(project, offers, policy, profile=profile)
    if isinstance(result.get("project"), dict):
        result["project"]["requested_budget"] = requested_budget
        result["project"]["wallet_capacity_cny"] = wallet_capacity
        result["project"]["effective_budget"] = project.budget
    result["live_finance"] = {
        "wallet_capacity_cny": wallet_capacity,
        "requested_budget": requested_budget,
        "effective_budget": project.budget,
        "rule": "minimum of project budget and documented cash plus voucher balance",
    }
    result["live_context"] = observed
    result["workload_admission"] = workload
    selected = result.get("selected")
    if isinstance(selected, dict):
        binding = offer_binding.get(str(selected["offer_id"]))
        if binding is None:
            raise ValueError("selected Elastic offer is not bound to a profile and region")
        profile_id, region, item = binding
        payload = _elastic_payload(project.name, catalog["elastic"], item, [region])
        execution_needs = list(result.get("admission", {}).get("missing") or ())
        deployment_name = catalog["elastic"].get("name")
        if not isinstance(deployment_name, str) or "RUN_ID" in deployment_name:
            execution_needs.append("unique_run_name")
        if not project.stop_policy:
            execution_needs.append("stop_policy")
        access = observed.get("access")
        deployment_access = (
            access.get("deployments") if isinstance(access, Mapping) else None
        )
        if (
            not isinstance(deployment_access, Mapping)
            or deployment_access.get("ok") is not True
        ):
            execution_needs.append("enterprise_deployment_access")
        image_source = catalog["elastic"]["image_source"]
        if image_source == "private":
            image_access = access.get("images") if isinstance(access, Mapping) else None
            if (
                not isinstance(image_access, Mapping)
                or image_access.get("ok") is not True
            ):
                execution_needs.append("private_image_access")
            else:
                image_state = _private_image_state(
                    observed.get("images"), catalog["elastic"]["image_uuid"]
                )
                if image_state == "missing":
                    execution_needs.append("private_image_not_found")
                elif image_state == "pending":
                    execution_needs.append("private_image_not_ready")
        if workload.get("complete") is not True:
            execution_needs.append("workload_contract")
        else:
            elastic_admission = workload.get("elastic")
            if not isinstance(elastic_admission, Mapping) or elastic_admission.get(
                "compatible"
            ) is not True:
                execution_needs.append("workload_requires_pro_or_other_storage")
                if isinstance(elastic_admission, Mapping):
                    execution_needs.extend(
                        f"elastic:{value}"
                        for value in elastic_admission.get("blockers", [])
                    )
            workload_view = workload.get("workload")
            runtime_view = (
                workload_view.get("runtime")
                if isinstance(workload_view, Mapping)
                else None
            )
            if (
                isinstance(runtime_view, Mapping)
                and runtime_view.get("phase") == "full"
                and network_admission_for_region(workload, region).get("ready")
                is not True
            ):
                execution_needs.append("network_audition_required")
            if (
                isinstance(elastic_admission, Mapping)
                and elastic_admission.get("resolved_launch_policy")
                == "embedded_preflight"
                and not catalog["elastic"].get("preflight_cmd")
            ):
                execution_needs.append("elastic_preflight_command_missing")
            storage_view = (
                workload_view.get("storage")
                if isinstance(workload_view, Mapping)
                else None
            )
            capacity_view = (
                workload_view.get("capacity")
                if isinstance(workload_view, Mapping)
                else None
            )
            persistent_required = (
                capacity_view.get("persistent_required_gb")
                if isinstance(capacity_view, Mapping)
                else 0
            )
            prepared_regions = (
                storage_view.get("prepared_regions")
                if isinstance(storage_view, Mapping)
                else []
            )
            if (
                isinstance(persistent_required, (int, float))
                and persistent_required > 0
                and region not in prepared_regions
            ):
                execution_needs.append("selected_region_storage_not_prepared")
            if isinstance(capacity_view, Mapping):
                min_cpu = capacity_view.get("min_cpu_cores")
                min_ram = capacity_view.get("min_ram_gb")
                if (
                    isinstance(min_cpu, int)
                    and catalog["elastic"]["cpu_num_from"] < min_cpu
                ):
                    execution_needs.append("elastic_cpu_floor_below_workload")
                if (
                    isinstance(min_ram, (int, float))
                    and catalog["elastic"]["memory_size_from"] < min_ram
                ):
                    execution_needs.append("elastic_memory_floor_below_workload")
        selected["execution_backend"] = "autodl_elastic"
        selected["live_profile_id"] = profile_id
        selected["live_region"] = region
        selected["autodl_elastic_payload"] = payload
        selected["autodl_elastic_image_source"] = image_source
        selected["execution_ready"] = not execution_needs
        selected["needs_input"] = list(dict.fromkeys(execution_needs))
        selected["why"].append(
            "Elastic Container payload is bound to one GPU, one observed region, "
            "and that region's catalog price_to ceiling."
        )
    return result


def _load_plan(source: PlanSource) -> dict[str, Any]:
    if isinstance(source, Mapping):
        return dict(source)
    value = json.loads(Path(source).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("live plan must be a JSON object")
    return value


def _validate_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise ValueError("autodl_elastic_payload must be an object")
    body = dict(payload)
    if body.get("deployment_type") != "Container":
        raise ValueError("Elastic deployment_type must be Container")
    _text(body.get("name"), "autodl_elastic_payload.name")
    template = _table(body.get("container_template"), "container_template")
    required = (
        "dc_list",
        "gpu_name_set",
        "gpu_num",
        "cuda_v_from",
        "cuda_v_to",
        "cpu_num_from",
        "cpu_num_to",
        "memory_size_from",
        "memory_size_to",
        "price_from",
        "price_to",
        "image_uuid",
        "cmd",
    )
    missing = [key for key in required if template.get(key) is None]
    if missing:
        raise ValueError("Elastic container_template is missing: " + ", ".join(missing))
    if template.get("gpu_num") != 1:
        raise ValueError("Elastic live plans currently require gpu_num=1")
    _strings(template.get("dc_list"), "container_template.dc_list")
    gpu_names = _strings(template.get("gpu_name_set"), "container_template.gpu_name_set")
    if len(gpu_names) != 1:
        raise ValueError("container_template.gpu_name_set must contain one GPU")
    return body


def _profile_availability(checks: Any) -> dict[str, bool]:
    result: dict[str, bool] = {}
    if not isinstance(checks, list):
        return result
    for value in checks:
        if not isinstance(value, Mapping):
            continue
        profile_id = value.get("profile_id")
        region = value.get("region")
        if not isinstance(profile_id, str) or not isinstance(region, str):
            continue
        result[f"{profile_id}@{region}"] = value.get("available") is True
    return result


def _deadline_blockers(document: Mapping[str, Any]) -> list[str]:
    project = document.get("project")
    selected = document.get("selected")
    if not isinstance(project, Mapping) or not isinstance(selected, Mapping):
        return ["deadline_estimate_missing"]
    elapsed = selected.get("elapsed_hours")
    if (
        isinstance(elapsed, bool)
        or not isinstance(elapsed, (int, float))
        or not math.isfinite(float(elapsed))
        or float(elapsed) < 0
    ):
        return ["deadline_estimate_missing"]

    bounds: list[datetime] = []
    deadline_at = project.get("deadline_at")
    if deadline_at is not None:
        try:
            parsed = datetime.fromisoformat(str(deadline_at).replace("Z", "+00:00"))
        except ValueError:
            return ["deadline_invalid"]
        if parsed.tzinfo is None:
            return ["deadline_invalid"]
        bounds.append(parsed)
    deadline_hours = project.get("deadline_hours")
    if deadline_hours is not None:
        try:
            planned = datetime.fromisoformat(
                str(project.get("planned_at") or "").replace("Z", "+00:00")
            )
            hours = float(deadline_hours)
        except (TypeError, ValueError):
            return ["deadline_anchor_missing"]
        if planned.tzinfo is None or not math.isfinite(hours) or hours <= 0:
            return ["deadline_anchor_missing"]
        bounds.append(planned + timedelta(hours=hours))
    if not bounds:
        return []
    finish = datetime.now(timezone.utc) + timedelta(hours=float(elapsed))
    return ["deadline_no_longer_feasible"] if any(finish > bound for bound in bounds) else []


def apply_live_plan(client: Any, source: PlanSource, confirm: bool = False) -> dict[str, Any]:
    """Preview or confirm one frozen Elastic plan.

    Preview is entirely local.  Confirmation refreshes wallet, deployment
    name, image readiness, and every catalog stock filter, then rechecks the
    frozen deadline immediately before sending the deployment mutation.
    """

    document = _load_plan(source)
    selected = document.get("selected")
    if not isinstance(selected, Mapping):
        return {
            "action": "none",
            "confirmed": False,
            "executed": False,
            "reason": "plan has no selected candidate",
        }
    payload = _validate_payload(selected.get("autodl_elastic_payload"))
    template = _table(payload["container_template"], "container_template")
    blockers: list[str] = []
    project = document.get("project")
    if not isinstance(project, Mapping):
        raise ValueError("live plan project must be an object")
    live_context = document.get("live_context")
    if not isinstance(live_context, Mapping):
        raise ValueError("live plan is missing live_context")
    frozen_catalog_raw = live_context.get("catalog")
    if not isinstance(frozen_catalog_raw, Mapping):
        raise ValueError("live plan is missing its frozen catalog")
    frozen_catalog = _catalog(frozen_catalog_raw)
    original_stock_checks = _bound_stock_checks(
        frozen_catalog, live_context.get("stock_checks")
    )
    selected_profile_id = selected.get("live_profile_id")
    selected_region = selected.get("live_region")
    frozen_profile = next(
        (
            value
            for value in frozen_catalog["gpu_profiles"]
            if value["profile_id"] == selected_profile_id
        ),
        None,
    )
    if frozen_profile is None:
        raise ValueError("selected live profile is absent from the frozen catalog")
    if (
        not isinstance(selected_region, str)
        or selected_region not in frozen_profile["dc_list"]
    ):
        raise ValueError("selected live region is absent from the frozen profile")
    effective_profile = _profile_for_region(frozen_profile, selected_region)
    expected_payload = _elastic_payload(
        _text(project.get("name"), "project.name"),
        frozen_catalog["elastic"],
        effective_profile,
        [selected_region],
    )
    if payload != expected_payload:
        blockers.append("frozen_catalog_payload_mismatch")
    if (
        selected.get("autodl_elastic_image_source")
        != frozen_catalog["elastic"]["image_source"]
    ):
        blockers.append("image_source_mismatch")
    frozen_name = frozen_catalog["elastic"].get("name")
    if not isinstance(frozen_name, str) or "RUN_ID" in frozen_name:
        blockers.append("unique_run_name")
    if not project.get("stop_policy"):
        blockers.append("stop_policy")
    if document.get("status") != "selected":
        blockers.append("plan_status_not_selected")
    if selected.get("execution_backend") != "autodl_elastic":
        blockers.append("execution_backend")
    if selected.get("execution_ready") is not True:
        blockers.append("execution_ready")
    workload_admission = document.get("workload_admission")
    if not isinstance(workload_admission, Mapping) or workload_admission.get(
        "complete"
    ) is not True:
        blockers.append("workload_contract")
    else:
        elastic_admission = workload_admission.get("elastic")
        if not isinstance(elastic_admission, Mapping) or elastic_admission.get(
            "compatible"
        ) is not True:
            blockers.append("workload_requires_pro_or_other_storage")
        workload_view = workload_admission.get("workload")
        runtime_view = (
            workload_view.get("runtime")
            if isinstance(workload_view, Mapping)
            else None
        )
        if (
            isinstance(runtime_view, Mapping)
            and runtime_view.get("phase") == "full"
            and network_admission_for_region(
                workload_admission, str(selected_region)
            ).get("ready")
            is not True
        ):
            blockers.append("network_audition_required")
        if (
            isinstance(elastic_admission, Mapping)
            and elastic_admission.get("resolved_launch_policy")
            == "embedded_preflight"
            and not frozen_catalog["elastic"].get("preflight_cmd")
        ):
            blockers.append("elastic_preflight_command_missing")
        capacity_view = (
            workload_view.get("capacity")
            if isinstance(workload_view, Mapping)
            else None
        )
        storage_view = (
            workload_view.get("storage")
            if isinstance(workload_view, Mapping)
            else None
        )
        persistent_required = (
            capacity_view.get("persistent_required_gb")
            if isinstance(capacity_view, Mapping)
            else 0
        )
        prepared_regions = (
            storage_view.get("prepared_regions")
            if isinstance(storage_view, Mapping)
            else []
        )
        if (
            isinstance(persistent_required, (int, float))
            and persistent_required > 0
            and selected_region not in prepared_regions
        ):
            blockers.append("selected_region_storage_not_prepared")
        if isinstance(capacity_view, Mapping):
            min_cpu = capacity_view.get("min_cpu_cores")
            min_ram = capacity_view.get("min_ram_gb")
            if (
                isinstance(min_cpu, int)
                and frozen_catalog["elastic"]["cpu_num_from"] < min_cpu
            ):
                blockers.append("elastic_cpu_floor_below_workload")
            if (
                isinstance(min_ram, (int, float))
                and frozen_catalog["elastic"]["memory_size_from"] < min_ram
            ):
                blockers.append("elastic_memory_floor_below_workload")
    admission = document.get("admission")
    if not isinstance(admission, Mapping) or admission.get("rent_admitted") is not True:
        blockers.append("rental_admission_not_proven")
    if selected.get("gpu_count") != 1:
        blockers.append("selected_gpu_count_mismatch")
    if not any(
        value["profile_id"] == selected_profile_id
        and value["region"] == selected_region
        and value["available"]
        for value in original_stock_checks
    ):
        blockers.append("selected_region_was_not_available")
    selected_gpu = selected.get("gpu_model")
    payload_gpu = template.get("gpu_name_set")
    if (
        not isinstance(selected_gpu, str)
        or not isinstance(payload_gpu, list)
        or len(payload_gpu) != 1
        or not isinstance(payload_gpu[0], str)
        or selected_gpu.casefold() != payload_gpu[0].casefold()
    ):
        blockers.append("selected_gpu_model_mismatch")
    selected_price = selected.get("hourly_price_per_gpu")
    if (
        not isinstance(selected_price, (int, float))
        or isinstance(selected_price, bool)
        or not math.isclose(
            float(selected_price),
            float(template["price_to"]) / 1000,
            rel_tol=0,
            abs_tol=0.0005,
        )
    ):
        blockers.append("selected_price_ceiling_mismatch")
    budget = project.get("budget")
    cost = selected.get("cost")
    if (
        isinstance(budget, (int, float))
        and not isinstance(budget, bool)
        and isinstance(cost, (int, float))
        and not isinstance(cost, bool)
        and float(cost) > float(budget)
    ):
        blockers.append("selected_cost_exceeds_effective_budget")
    blockers.extend(_deadline_blockers(document))

    request_preview = {
        "method": "POST",
        "path": _CREATE_PATH,
        "body": redact_secrets(payload),
    }
    if not confirm:
        return {
            "action": "create_elastic_deployment",
            "confirmed": False,
            "executed": False,
            "preview": True,
            "confirmation_required": True,
            "request_preview": request_preview,
            "selected": dict(selected),
            "execution_blockers": sorted(set(blockers)),
        }
    if blockers:
        return {
            "action": "create_elastic_deployment",
            "confirmed": False,
            "executed": False,
            "reason": "confirmed creation is blocked until the plan is execution-ready",
            "blockers": sorted(set(blockers)),
            "request_preview": request_preview,
            "selected": dict(selected),
        }

    wallet = _method(client, "wallet_balance")()
    wallet_capacity = _wallet_capacity_cny(wallet)
    conservative_cost = selected.get("cost")
    if (
        wallet_capacity is not None
        and isinstance(conservative_cost, (int, float))
        and not isinstance(conservative_cost, bool)
        and math.isfinite(float(conservative_cost))
        and float(conservative_cost) > wallet_capacity
    ):
        blockers.append("wallet_below_conservative_cost")

    deployment_check: dict[str, Any]
    try:
        deployment_method = _method(client, "enterprise_list_deployments")
        same_name_items, _ = _all_pages(
            lambda *, page_index, page_size: deployment_method(
                page_index=page_index,
                page_size=page_size,
                name=str(payload["name"]),
            ),
            10,
        )
    except AutoDLError as exc:
        blockers.append("enterprise_deployment_access")
        deployment_check = {"ok": False, "error": exc.as_dict()}
    else:
        active_items = [
            item
            for item in same_name_items
            if not isinstance(item, Mapping)
            or str(item.get("status", "")).casefold() != "stopped"
        ]
        deployment_check = {
            "ok": True,
            "name": payload["name"],
            "active_count": len(active_items),
        }
        if active_items:
            blockers.append("active_deployment_with_same_name")

    image_check: dict[str, Any] = {
        "source": selected.get("autodl_elastic_image_source"),
        "image_uuid": template["image_uuid"],
    }
    if selected.get("autodl_elastic_image_source") == "private":
        page_size = frozen_catalog["elastic"].get("page_size", 10)
        if not isinstance(page_size, int) or isinstance(page_size, bool) or page_size < 1:
            page_size = 10
        images, _, image_access = _optional_pages(
            _method(client, "enterprise_list_private_images"), page_size
        )
        image_check["access"] = image_access
        if image_access.get("ok") is not True:
            blockers.append("private_image_access")
        else:
            image_state = _private_image_state(images, str(template["image_uuid"]))
            image_check["state"] = image_state
            if image_state == "missing":
                blockers.append("private_image_not_found")
            elif image_state == "pending":
                blockers.append("private_image_not_ready")
    elif selected.get("autodl_elastic_image_source") != "public":
        blockers.append("image_source_missing")

    stock_method = _method(client, "enterprise_gpu_stock", "gpu_stock")
    stock_checks: list[dict[str, Any]] = []
    for value in original_stock_checks:
        request = value["request"]
        response = stock_method(dict(request))
        gpu_name = str(value["gpu_name"])
        count = _available_count(response, gpu_name)
        stock_checks.append(
            {
                "profile_id": value["profile_id"],
                "gpu_name": gpu_name,
                "region": value["region"],
                "request": dict(request),
                "response": response,
                "available_count": count,
                "available": count >= 1,
            }
        )

    original_availability = _profile_availability(original_stock_checks)
    current_availability = _profile_availability(stock_checks)
    original_signatures = {
        _candidate_signature(frozen_catalog, key)
        for key, available in original_availability.items()
        if available
    }
    newly_material_candidates = [
        key
        for key, current in current_availability.items()
        if current
        and not original_availability.get(key, False)
        and _candidate_signature(frozen_catalog, key) not in original_signatures
    ]
    if newly_material_candidates:
        blockers.append("live_inventory_changed_replan_required")
    if not any(
        item.get("profile_id") == selected_profile_id
        and item.get("region") == selected_region
        and item.get("available") is True
        for item in stock_checks
    ):
        blockers.append("live_stock_unavailable")
    blockers.extend(_deadline_blockers(document))
    verification = redact_secrets(
        {
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "wallet": wallet,
            "deployment_check": deployment_check,
            "image_check": image_check,
            "stock_checks": stock_checks,
        }
    )
    if blockers:
        return {
            "action": "create_elastic_deployment",
            "confirmed": False,
            "executed": False,
            "reason": "live confirmation checks did not preserve the approved plan",
            "blockers": sorted(set(blockers)),
            "verification": verification,
            "request_preview": request_preview,
            "selected": dict(selected),
        }

    create = _method(client, "enterprise_create_deployment")
    try:
        result = create(payload, confirm=True)
    except AutoDLError as exc:
        if exc.category not in {"transient", "contract"}:
            raise
        try:
            reconciliation_items, _ = _all_pages(
                lambda *, page_index, page_size: _method(
                    client, "enterprise_list_deployments"
                )(
                    page_index=page_index,
                    page_size=page_size,
                    name=str(payload["name"]),
                ),
                10,
            )
        except Exception as reconcile_error:
            return {
                "action": "create_elastic_deployment",
                "confirmed": True,
                "executed": False,
                "outcome_unknown": True,
                "reason": "the create response was ambiguous and deployment reconciliation failed",
                "error": exc.as_dict(),
                "reconciliation_error": (
                    reconcile_error.as_dict()
                    if isinstance(reconcile_error, AutoDLError)
                    else {
                        "type": type(reconcile_error).__name__,
                        "message": str(reconcile_error),
                    }
                ),
                "verification": verification,
                "request_preview": request_preview,
                "selected": dict(selected),
            }
        active_matches = [
            item
            for item in reconciliation_items
            if isinstance(item, Mapping)
            and item.get("name") == payload["name"]
            and str(item.get("status", "")).casefold() != "stopped"
        ]
        if len(active_matches) == 1:
            item = active_matches[0]
            result = {
                "recovered_after_ambiguous_create": True,
                "deployment_uuid": item.get("deployment_uuid", item.get("uuid")),
                "name": item.get("name"),
                "status": item.get("status"),
                "original_error": exc.as_dict(),
            }
        else:
            return {
                "action": "create_elastic_deployment",
                "confirmed": True,
                "executed": False,
                "outcome_unknown": True,
                "reason": "the create response was ambiguous; no unique active deployment was found, so the request was not resent",
                "matching_count": len(active_matches),
                "error": exc.as_dict(),
                "verification": verification,
                "request_preview": request_preview,
                "selected": dict(selected),
            }
    return {
        "action": "create_elastic_deployment",
        "confirmed": True,
        "executed": True,
        "result": result,
        "verification": verification,
        "request_preview": request_preview,
        "selected": dict(selected),
    }


__all__ = [
    "apply_live_plan",
    "discover_live_context",
    "load_live_catalog",
    "plan_live",
]
