"""Workload admission for AutoDL Pro and Elastic research runs.

The scheduler can compare GPUs only after the workload's runtime, capacity,
storage, and network requirements are explicit.  This module turns those four
small TOML tables into a product-aware admission result.  It performs no API,
filesystem mutation, or remote command.
"""

from __future__ import annotations

import math
import tomllib
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any


WorkloadSource = str | Path | Mapping[str, Any]

PRO_DEFAULT_SYSTEM_DISK_GB = 30.0
PRO_MAX_SYSTEM_DISK_EXPANSION_GB = 500
ELASTIC_LOCAL_DISK_GB = 50.0
FILE_STORAGE_INODE_LIMIT = 200_000
CONSERVATIVE_NETWORK_FACTOR = 0.70

_NETWORK_PROBE_URLS = {
    "huggingface": "https://huggingface.co/robots.txt",
    "huggingface.co": "https://huggingface.co/robots.txt",
    "hf": "https://huggingface.co/robots.txt",
    "hf-hub": "https://huggingface.co/robots.txt",
    "github": "https://github.com/robots.txt",
    "github.com": "https://github.com/robots.txt",
    "githubusercontent": "https://raw.githubusercontent.com/github/gitignore/main/Python.gitignore",
    "pypi": "https://pypi.org/simple/pip/",
    "pip": "https://pypi.org/simple/pip/",
    "conda": "https://repo.anaconda.com/",
    "anaconda": "https://repo.anaconda.com/",
}

_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "runtime": (
        "mode",
        "phase",
        "launch_policy",
        "requires_jupyter",
        "requires_restart",
    ),
    "capacity": (
        "system_required_gb",
        "local_hot_required_gb",
        "cache_required_gb",
        "persistent_required_gb",
        "headroom_gb",
        "workspace_expected_inodes",
        "persistent_expected_inodes",
        "min_cpu_cores",
        "min_ram_gb",
        "ram_working_set_gb",
        "min_gpu_count",
    ),
    "storage": (
        "workspace",
        "cache",
        "persistent_output",
        "prepared_regions",
        "file_storage_ready",
    ),
    "network": ("download_gb", "sources", "cache_ready"),
}


def _document(source: WorkloadSource) -> Mapping[str, Any]:
    if isinstance(source, Mapping):
        return source
    if isinstance(source, Path):
        with source.open("rb") as handle:
            return tomllib.load(handle)
    if not isinstance(source, str):
        raise TypeError("workload source must be a TOML path, TOML text, or mapping")
    # Raw TOML is useful to callers that already hold a generated contract.
    # Ordinary one-line strings remain paths so a typo raises FileNotFoundError.
    if "\n" in source or "\r" in source or source.lstrip().startswith("["):
        return tomllib.loads(source)
    with Path(source).open("rb") as handle:
        return tomllib.load(handle)


def _table(value: Any, field: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(f"{field} must be a TOML table")
    return value


def _strict_bool(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _number(value: Any, field: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must be finite")
    if positive and result <= 0:
        raise ValueError(f"{field} must be > 0")
    if not positive and result < 0:
        raise ValueError(f"{field} must be >= 0")
    return result


def _integer(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field} must be an integer >= 0")
    return value


def _remote_path(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty absolute POSIX path")
    result = value.strip()
    if "\x00" in result:
        raise ValueError(f"{field} must not contain NUL")
    path = PurePosixPath(result)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"{field} must be an absolute POSIX path without '..'")
    return path.as_posix()


def _string_list(value: Any, field: str, *, allow_empty: bool) -> list[str]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field} must be an array of strings")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{field} must contain non-empty strings")
        text = item.strip()
        if any(character.isspace() or ord(character) < 32 for character in text):
            raise ValueError(f"{field} entries must not contain whitespace or control characters")
        result.append(text)
    if not allow_empty and not result:
        raise ValueError(f"{field} must not be empty")
    if len(result) != len(set(result)):
        raise ValueError(f"{field} must not contain duplicates")
    return result


def _regions(value: Any) -> list[str]:
    field = "project.storage.prepared_regions"
    result = _string_list(value, field, allow_empty=True)
    if any(
        not all(character.isascii() and (character.isalnum() or character in "._-") for character in region)
        for region in result
    ):
        raise ValueError(
            f"{field} entries must be AutoDL region identifiers using letters, digits, '.', '_' or '-'"
        )
    return result


def _source_strategy(source: str) -> dict[str, Any]:
    """Return a command-scoped transport policy for one declared origin."""

    key = source.casefold().replace("_", "-")
    if key in {"huggingface", "huggingface.co", "hf", "hf-hub"}:
        return {
            "scope": "command",
            "turbo": "probe_then_use",
            "disable_xet": True,
            "resume": True,
            "preferred": "direct_or_turbo_http_lfs",
        }
    if key in {"github", "github.com", "githubusercontent"}:
        return {
            "scope": "command",
            "turbo": "probe_then_use",
            "resume": True,
            "preferred": "direct_or_turbo",
        }
    if key in {"pypi", "pip", "conda", "anaconda"}:
        return {
            "scope": "command",
            "turbo": False,
            "unset_proxy": True,
            "preferred": "domestic_package_index",
        }
    if key in {"oss", "autodl-fs", "file-storage", "file_storage"}:
        return {
            "scope": "command",
            "turbo": False,
            "preferred": "same_region_fs_or_oss",
            "resume": True,
        }
    return {
        "scope": "command",
        "turbo": False,
        "preferred": "direct_probe_then_resume",
        "resume": True,
    }


def _missing_result(
    missing: list[str],
    sections: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    return {
        "status": "missing",
        "complete": False,
        "missing_fields": missing,
        "workload": {name: dict(value) for name, value in sections.items()},
        "pro": None,
        "elastic": None,
        "recommended_backend": None,
        "compatible_backends": [],
        "requires_cost_time_comparison": None,
        "default_new_backend": None,
        "audition_required": None,
        "network_plan": None,
    }


def inspect_workload(source: WorkloadSource) -> dict[str, Any]:
    """Validate and inspect a product-aware AutoDL workload contract.

    Missing fields produce a structured ``status="missing"`` result.  Values
    that are present but malformed raise ``ValueError``: a malformed capacity
    or path is different from a researcher who has not measured it yet.
    """

    document = _document(source)
    project = _table(document.get("project", document), "project")
    sections = {
        name: _table(project.get(name), f"project.{name}")
        for name in _REQUIRED_FIELDS
    }

    # ``restart`` is accepted as a concise input alias, but all output and
    # missing-field reporting use the unambiguous canonical name.
    runtime_input = dict(sections["runtime"])
    if "requires_restart" not in runtime_input and "restart" in runtime_input:
        runtime_input["requires_restart"] = runtime_input["restart"]
    capacity_input = dict(sections["capacity"])
    if "expected_inodes" in capacity_input:
        capacity_input.setdefault(
            "workspace_expected_inodes", capacity_input["expected_inodes"]
        )
        capacity_input.setdefault(
            "persistent_expected_inodes", capacity_input["expected_inodes"]
        )
    sections = {
        **sections,
        "runtime": runtime_input,
        "capacity": capacity_input,
    }

    missing = ([] if "min_vram_gb" in project else ["project.min_vram_gb"]) + [
        f"project.{section}.{field}"
        for section, fields in _REQUIRED_FIELDS.items()
        for field in fields
        if field not in sections[section]
    ]
    network_for_missing = sections["network"]
    download_for_missing = network_for_missing.get("download_gb")
    if (
        isinstance(download_for_missing, (int, float))
        and not isinstance(download_for_missing, bool)
        and download_for_missing > 0
        and network_for_missing.get("cache_ready") is False
        and isinstance(network_for_missing.get("sources"), (list, tuple))
        and bool(network_for_missing.get("sources"))
        and "primary_download_source" not in network_for_missing
    ):
        missing.append("project.network.primary_download_source")
    if missing:
        return _missing_result(missing, sections)

    runtime_raw = sections["runtime"]
    mode = runtime_raw["mode"]
    if not isinstance(mode, str) or mode not in {"batch", "interactive", "service"}:
        raise ValueError("project.runtime.mode must be batch, interactive, or service")
    phase = runtime_raw["phase"]
    if not isinstance(phase, str) or phase not in {"audition", "full"}:
        raise ValueError("project.runtime.phase must be audition or full")
    launch_policy = runtime_raw["launch_policy"]
    if not isinstance(launch_policy, str) or launch_policy not in {
        "product_default",
        "manual_after_preflight",
        "embedded_preflight",
    }:
        raise ValueError(
            "project.runtime.launch_policy must be product_default, "
            "manual_after_preflight, or embedded_preflight"
        )
    vram_mode = project.get("vram_mode", "per_gpu")
    if vram_mode not in {"per_gpu", "aggregate"}:
        raise ValueError("project.vram_mode must be per_gpu or aggregate")
    runtime = {
        "mode": mode,
        "phase": phase,
        "launch_policy": launch_policy,
        "vram_mode": vram_mode,
        "requires_jupyter": _strict_bool(
            runtime_raw["requires_jupyter"], "project.runtime.requires_jupyter"
        ),
        "requires_restart": _strict_bool(
            runtime_raw["requires_restart"], "project.runtime.requires_restart"
        ),
    }

    capacity_raw = sections["capacity"]
    capacity = {
        "min_vram_gb": _number(
            project["min_vram_gb"], "project.min_vram_gb", positive=True
        ),
        "system_required_gb": _number(
            capacity_raw["system_required_gb"], "project.capacity.system_required_gb"
        ),
        "local_hot_required_gb": _number(
            capacity_raw["local_hot_required_gb"],
            "project.capacity.local_hot_required_gb",
        ),
        "cache_required_gb": _number(
            capacity_raw["cache_required_gb"],
            "project.capacity.cache_required_gb",
        ),
        "persistent_required_gb": _number(
            capacity_raw["persistent_required_gb"],
            "project.capacity.persistent_required_gb",
        ),
        "headroom_gb": _number(
            capacity_raw["headroom_gb"], "project.capacity.headroom_gb"
        ),
        "workspace_expected_inodes": _integer(
            capacity_raw["workspace_expected_inodes"],
            "project.capacity.workspace_expected_inodes",
        ),
        "persistent_expected_inodes": _integer(
            capacity_raw["persistent_expected_inodes"],
            "project.capacity.persistent_expected_inodes",
        ),
        "min_cpu_cores": _integer(
            capacity_raw["min_cpu_cores"], "project.capacity.min_cpu_cores"
        ),
        "min_ram_gb": _number(
            capacity_raw["min_ram_gb"], "project.capacity.min_ram_gb", positive=True
        ),
        "ram_working_set_gb": _number(
            capacity_raw["ram_working_set_gb"],
            "project.capacity.ram_working_set_gb",
            positive=True,
        ),
        "min_gpu_count": _integer(
            capacity_raw["min_gpu_count"], "project.capacity.min_gpu_count"
        ),
    }
    if capacity["min_cpu_cores"] < 1:
        raise ValueError("project.capacity.min_cpu_cores must be >= 1")
    if capacity["min_gpu_count"] < 1:
        raise ValueError("project.capacity.min_gpu_count must be >= 1")
    max_gpus = project.get("max_gpus", 1)
    if isinstance(max_gpus, bool) or not isinstance(max_gpus, int) or max_gpus < 1:
        raise ValueError("project.max_gpus must be an integer >= 1")
    if capacity["min_gpu_count"] > max_gpus:
        raise ValueError("project.capacity.min_gpu_count must be <= project.max_gpus")
    if capacity["ram_working_set_gb"] > capacity["min_ram_gb"]:
        raise ValueError("project.capacity.ram_working_set_gb must be <= min_ram_gb")

    storage_raw = sections["storage"]
    storage = {
        "workspace": _remote_path(storage_raw["workspace"], "project.storage.workspace"),
        "cache": _remote_path(storage_raw["cache"], "project.storage.cache"),
        "persistent_output": _remote_path(
            storage_raw["persistent_output"], "project.storage.persistent_output"
        ),
        "prepared_regions": _regions(storage_raw["prepared_regions"]),
        "file_storage_ready": _strict_bool(
            storage_raw["file_storage_ready"], "project.storage.file_storage_ready"
        ),
    }
    if storage["file_storage_ready"] and not storage["prepared_regions"]:
        raise ValueError(
            "project.storage.prepared_regions must not be empty when file_storage_ready=true"
        )

    network_raw = sections["network"]
    network = {
        "download_gb": _number(
            network_raw["download_gb"], "project.network.download_gb"
        ),
        "sources": _string_list(
            network_raw["sources"], "project.network.sources", allow_empty=True
        ),
        "cache_ready": _strict_bool(
            network_raw["cache_ready"], "project.network.cache_ready"
        ),
    }
    observed_by_region: dict[str, float] = {}
    raw_by_region = network_raw.get("observed_mbps_by_region", {})
    if not isinstance(raw_by_region, Mapping):
        raise ValueError("project.network.observed_mbps_by_region must be a TOML table")
    for raw_region, raw_rate in raw_by_region.items():
        checked = _regions([raw_region])[0]
        observed_by_region[checked] = _number(
            raw_rate,
            f"project.network.observed_mbps_by_region.{checked}",
            positive=True,
        )
    observed_mbps = None
    if "observed_mbps" in network_raw:
        observed_mbps = _number(
            network_raw["observed_mbps"],
            "project.network.observed_mbps",
            positive=True,
        )
        if len(storage["prepared_regions"]) != 1:
            raise ValueError(
                "project.network.observed_mbps is allowed only with one prepared region; "
                "use observed_mbps_by_region for multiple regions"
            )
        observed_by_region[storage["prepared_regions"][0]] = observed_mbps
        network["observed_mbps"] = observed_mbps
    network["observed_mbps_by_region"] = observed_by_region
    if network["download_gb"] > 0 and not network["sources"]:
        raise ValueError("project.network.sources must not be empty when download_gb > 0")
    primary_download_source = network_raw.get("primary_download_source")
    if primary_download_source is not None:
        primary_download_source = _string_list(
            [primary_download_source],
            "project.network.primary_download_source",
            allow_empty=False,
        )[0]
        if primary_download_source not in network["sources"]:
            raise ValueError(
                "project.network.primary_download_source must be one of project.network.sources"
            )
    if (
        network["download_gb"] > 0
        and not network["cache_ready"]
        and primary_download_source is None
    ):
        # The structured missing path above handles ordinary incomplete input;
        # retain a fail-closed guard for callers that construct unusual mappings.
        raise ValueError(
            "project.network.primary_download_source is required for an uncached download"
        )
    network["primary_download_source"] = primary_download_source

    def storage_role(path: str) -> str:
        if path == "/root/autodl-tmp" or path.startswith("/root/autodl-tmp/"):
            return "data"
        if any(
            path == prefix or path.startswith(prefix + "/")
            for prefix in ("/root/autodl-fs", "/root/autodl-nas")
        ):
            return "external"
        if path == "/root/autodl-pub" or path.startswith("/root/autodl-pub/"):
            return "readonly"
        return "system"

    role_requirements = {
        "system": capacity["system_required_gb"],
        "data": 0.0,
        "external": 0.0,
        "readonly": 0.0,
    }
    role_requirements[storage_role(storage["workspace"])] += capacity[
        "local_hot_required_gb"
    ]
    role_requirements[storage_role(storage["cache"])] += capacity[
        "cache_required_gb"
    ]
    role_requirements[storage_role(storage["persistent_output"])] += capacity[
        "persistent_required_gb"
    ]
    if role_requirements["readonly"] > 0:
        raise ValueError(
            "/root/autodl-pub is read-only and cannot be a workspace, cache, or persistent output"
        )
    required_system_total = role_requirements["system"] + capacity["headroom_gb"]
    required_expansion = max(
        0, math.ceil(required_system_total - PRO_DEFAULT_SYSTEM_DISK_GB)
    )
    pro_blockers: list[str] = []
    pro_launch_policy = (
        "manual_after_preflight"
        if runtime["launch_policy"] == "product_default"
        else runtime["launch_policy"]
    )
    if pro_launch_policy != "manual_after_preflight":
        pro_blockers.append("pro_embedded_preflight_not_reliable")
    if required_expansion > PRO_MAX_SYSTEM_DISK_EXPANSION_GB:
        pro_blockers.append("system_disk_expansion_exceeds_api_limit")
    if capacity["min_gpu_count"] > 4:
        pro_blockers.append("pro_gpu_count_exceeds_api_limit")
    tmp_required = role_requirements["data"]
    if tmp_required and tmp_required + capacity["headroom_gb"] > 50:
        pro_blockers.append("pro_data_disk_capacity_not_guaranteed_by_api")
    pro = {
        "compatible": not pro_blockers,
        "blockers": pro_blockers,
        "resolved_launch_policy": pro_launch_policy,
        "default_system_disk_gb": PRO_DEFAULT_SYSTEM_DISK_GB,
        "required_system_disk_gb": required_system_total,
        "required_expand_system_disk_by_gb": required_expansion,
        "expand_system_disk_by_gb": (
            required_expansion
            if required_expansion <= PRO_MAX_SYSTEM_DISK_EXPANSION_GB
            else None
        ),
        "max_expand_system_disk_by_gb": PRO_MAX_SYSTEM_DISK_EXPANSION_GB,
        "post_create_resource_floor": {
            "cpu_cores": capacity["min_cpu_cores"],
            "ram_gb": capacity["min_ram_gb"],
            "ram_working_set_gb": capacity["ram_working_set_gb"],
            "gpu_count": capacity["min_gpu_count"],
            "vram_gb": capacity["min_vram_gb"],
            "vram_mode": runtime["vram_mode"],
        },
        "post_create_data_disk_preflight_required": tmp_required > 0,
        "required_data_disk_gb": tmp_required + capacity["headroom_gb"] if tmp_required else 0.0,
        "data_disk_capacity_gb": None,
        "data_disk_contract": "post-create df required; Developer Pro create has no data-disk size field",
        "capacity_by_storage_role_gb": role_requirements,
    }

    elastic_blockers: list[str] = []
    elastic_launch_policy = (
        "embedded_preflight"
        if runtime["launch_policy"] == "product_default"
        else runtime["launch_policy"]
    )
    if runtime["mode"] == "interactive":
        elastic_blockers.append("interactive_runtime")
    if runtime["mode"] == "service":
        elastic_blockers.append("service_requires_replicaset_not_container")
    if runtime["requires_jupyter"]:
        elastic_blockers.append("jupyter_required")
    if runtime["requires_restart"]:
        elastic_blockers.append("restart_required")
    if elastic_launch_policy != "embedded_preflight":
        elastic_blockers.append("embedded_preflight_required")
    if capacity["min_gpu_count"] != 1:
        elastic_blockers.append("live_container_requires_one_gpu")
    if capacity["local_hot_required_gb"] > 0 and storage_role(storage["workspace"]) != "data":
        elastic_blockers.append("elastic_workspace_must_use_autodl_tmp")
    if capacity["cache_required_gb"] > 0 and storage_role(storage["cache"]) != "data":
        elastic_blockers.append("elastic_cache_must_use_autodl_tmp")
    if (
        capacity["persistent_required_gb"] > 0
        and storage_role(storage["persistent_output"]) != "external"
    ):
        elastic_blockers.append("elastic_persistent_output_must_use_durable_mount")
    required_local = tmp_required + capacity["headroom_gb"]
    if required_local > ELASTIC_LOCAL_DISK_GB:
        elastic_blockers.append("local_disk_capacity_exceeds_50_gb")
    if capacity["persistent_required_gb"] > 0 and (
        not storage["file_storage_ready"] or not storage["prepared_regions"]
    ):
        elastic_blockers.append("persistent_storage_not_ready")
    if (
        capacity["persistent_required_gb"] > 0
        and storage["file_storage_ready"]
        and capacity["persistent_expected_inodes"] > FILE_STORAGE_INODE_LIMIT
    ):
        elastic_blockers.append("file_storage_inode_limit_exceeded")
    elastic = {
        "compatible": not elastic_blockers,
        "blockers": elastic_blockers,
        "resolved_launch_policy": elastic_launch_policy,
        "fixed_local_disk_gb": ELASTIC_LOCAL_DISK_GB,
        "required_local_disk_gb": required_local,
        "prepared_regions": list(storage["prepared_regions"]),
    }

    audition_required = (
        network["download_gb"] > 0
        and not network["cache_ready"]
        and not observed_by_region
    )
    transfer_by_region: dict[str, float] = {}
    conservative_by_region: dict[str, float] = {}
    for region, rate in observed_by_region.items():
        conservative = rate * CONSERVATIVE_NETWORK_FACTOR
        conservative_by_region[region] = conservative
        transfer_by_region[region] = (
            0.0
            if network["cache_ready"] or network["download_gb"] == 0
            else network["download_gb"] * 8000 / conservative / 3600
        )
    if network["cache_ready"] or network["download_gb"] == 0:
        transfer_hours = 0.0
    elif len(transfer_by_region) == 1:
        transfer_hours = next(iter(transfer_by_region.values()))
    else:
        transfer_hours = None
    conservative_mbps = (
        next(iter(conservative_by_region.values()))
        if len(conservative_by_region) == 1
        else None
    )
    network_plan = {
        "audition_required": audition_required,
        "primary_download_source": primary_download_source,
        "throughput_binding": {
            "source": primary_download_source,
            "regions": sorted(observed_by_region),
        },
        "observed_mbps": observed_mbps,
        "conservative_mbps": conservative_mbps,
        "conservative_factor": CONSERVATIVE_NETWORK_FACTOR,
        "conservative_transfer_hours": transfer_hours,
        "conservative_transfer_hours_by_region": transfer_by_region,
        "observed_mbps_by_region": observed_by_region,
        "conservative_mbps_by_region": conservative_by_region,
        "command_scoped": {
            source: _source_strategy(source) for source in network["sources"]
        },
        "bulk_data": {
            "preferred": "same_region_file_storage_or_oss",
            "prepared_regions": list(storage["prepared_regions"]),
        },
    }

    compatible_backends = [
        name for name, view in (("pro", pro), ("elastic", elastic)) if view["compatible"]
    ]
    recommended_backend = (
        compatible_backends[0] if len(compatible_backends) == 1 else None
    )

    return {
        "status": "complete",
        "complete": True,
        "missing_fields": [],
        "workload": {
            "runtime": runtime,
            "capacity": capacity,
            "storage": storage,
            "network": network,
        },
        "pro": pro,
        "elastic": elastic,
        "recommended_backend": recommended_backend,
        "compatible_backends": compatible_backends,
        "requires_cost_time_comparison": len(compatible_backends) > 1,
        "default_new_backend": recommended_backend,
        "audition_required": audition_required,
        "conservative_transfer_hours": transfer_hours,
        "network_plan": network_plan,
    }


def network_admission_for_region(
    workload_admission: Mapping[str, Any], region: str
) -> dict[str, Any]:
    """Return whether one candidate region has enough transfer evidence."""

    workload = workload_admission.get("workload")
    network = workload.get("network") if isinstance(workload, Mapping) else None
    if not isinstance(network, Mapping):
        return {"ready": False, "transfer_hours": None}
    if network.get("cache_ready") is True or network.get("download_gb") == 0:
        return {"ready": True, "transfer_hours": 0.0}
    plan = workload_admission.get("network_plan")
    by_region = (
        plan.get("conservative_transfer_hours_by_region")
        if isinstance(plan, Mapping)
        else None
    )
    value = by_region.get(region) if isinstance(by_region, Mapping) else None
    return {
        "ready": isinstance(value, (int, float)) and not isinstance(value, bool),
        "transfer_hours": value,
    }


def apply_pro_network_transfer_floor(
    project: Any,
    offers: Any,
    workload_admission: Mapping[str, Any],
) -> tuple[Any, ...]:
    """Floor AutoDL Pro offer transfer time at the measured regional estimate.

    Pro creation can name several data centers and the provider may allocate any
    one of them, so a single plan uses the slowest measured transfer among the
    allowed regions.  Missing regional evidence remains a separate admission
    blocker; this helper never invents a rate.
    """

    values = tuple(offers)
    if workload_admission.get("complete") is not True:
        return values
    regions = getattr(project, "data_center_list", ())
    if not isinstance(regions, (tuple, list)) or not regions:
        return values
    observed_hours = [
        network_admission_for_region(workload_admission, str(region)).get(
            "transfer_hours"
        )
        for region in regions
    ]
    numeric_hours = [
        float(value)
        for value in observed_hours
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    ]
    if not numeric_hours:
        return values
    floor_hours = max(numeric_hours)
    adjusted: list[Any] = []
    for offer in values:
        kind = getattr(getattr(offer, "kind", None), "value", getattr(offer, "kind", None))
        provider = str(getattr(offer, "provider", "")).casefold()
        current = getattr(offer, "transfer_hours", None)
        if (
            kind == "rent"
            and provider in {"autodl", "autodl_pro"}
            and isinstance(current, (int, float))
            and not isinstance(current, bool)
            and float(current) < floor_hours
        ):
            metadata = dict(getattr(offer, "metadata", {}) or {})
            metadata["workload_transfer_floor"] = {
                "hours": floor_hours,
                "regions": [str(region) for region in regions],
                "basis": "primary_download_source_regional_observation",
            }
            offer = replace(
                offer,
                transfer_hours=floor_hours,
                metadata=metadata,
            )
        adjusted.append(offer)
    return tuple(adjusted)


def calibrate_audition(
    source: WorkloadSource,
    *,
    profile_id: str,
    region: str,
    work_fraction: float,
    observed_compute_seconds: float,
    observed_download_bytes: int | None = None,
    observed_download_seconds: float | None = None,
) -> dict[str, Any]:
    """Turn a comparable short run into scheduler inputs without editing files."""

    document = _document(source)
    admission = inspect_workload(document)
    if admission.get("complete") is not True:
        raise ValueError("workload contract must be complete before audition calibration")
    project = _table(document.get("project", document), "project")
    reference_hours = _number(
        project.get("reference_runtime_hours"), "project.reference_runtime_hours", positive=True
    )
    if not isinstance(profile_id, str) or not profile_id.strip():
        raise ValueError("profile_id must be a non-empty string")
    checked_region = _regions([region])[0]
    fraction = _number(work_fraction, "work_fraction", positive=True)
    if fraction > 1:
        raise ValueError("work_fraction must be <= 1")
    seconds = _number(
        observed_compute_seconds, "observed_compute_seconds", positive=True
    )
    projected_compute_hours = seconds / 3600 / fraction
    performance_factor = reference_hours / projected_compute_hours
    observed_mbps = None
    transfer_hours = None
    if observed_download_bytes is not None or observed_download_seconds is not None:
        if (
            isinstance(observed_download_bytes, bool)
            or not isinstance(observed_download_bytes, int)
            or observed_download_bytes <= 0
        ):
            raise ValueError("observed_download_bytes must be a positive integer")
        download_seconds = _number(
            observed_download_seconds,
            "observed_download_seconds",
            positive=True,
        )
        observed_mbps = observed_download_bytes * 8 / download_seconds / 1_000_000
        network = _table(project.get("network"), "project.network")
        download_gb = _number(
            network.get("download_gb"), "project.network.download_gb"
        )
        transfer_hours = (
            download_gb
            * 8000
            / (observed_mbps * CONSERVATIVE_NETWORK_FACTOR)
            / 3600
        )
    workload_view = admission.get("workload")
    normalized_network = (
        workload_view.get("network") if isinstance(workload_view, Mapping) else None
    )
    primary_download_source = (
        normalized_network.get("primary_download_source")
        if isinstance(normalized_network, Mapping)
        else None
    )
    if observed_mbps is not None and not isinstance(primary_download_source, str):
        raise ValueError(
            "a network audition requires project.network.primary_download_source"
        )
    region_override = {"performance_factor": performance_factor}
    if transfer_hours is not None:
        region_override["transfer_hours"] = transfer_hours
    return {
        "profile_id": profile_id.strip(),
        "region": checked_region,
        "work_fraction": fraction,
        "observed_compute_seconds": seconds,
        "projected_full_compute_hours": projected_compute_hours,
        "performance_factor": performance_factor,
        "primary_download_source": primary_download_source,
        "observed_mbps": observed_mbps,
        "conservative_transfer_hours": transfer_hours,
        "network_measurement": (
            {
                "source": primary_download_source,
                "region": checked_region,
                "observed_download_bytes": observed_download_bytes,
                "observed_download_seconds": observed_download_seconds,
                "observed_mbps": observed_mbps,
            }
            if observed_mbps is not None
            else None
        ),
        "catalog_region_override": region_override,
        "project_network_update": (
            {"observed_mbps_by_region": {checked_region: observed_mbps}}
            if observed_mbps is not None
            else None
        ),
        "next_action": (
            "verify that model, precision, batch semantics, data path, and work fraction "
            "match the planned run, then apply these values and rerun planning"
        ),
    }


def suggested_network_probe_urls(
    workload_admission: Mapping[str, Any],
) -> dict[str, str]:
    """Return credential-free probe URLs for every supported declared origin."""

    workload = workload_admission.get("workload")
    network = workload.get("network") if isinstance(workload, Mapping) else None
    sources = network.get("sources") if isinstance(network, Mapping) else None
    if not isinstance(sources, list):
        return {}
    return {
        value: _NETWORK_PROBE_URLS[value.casefold().replace("_", "-")]
        for value in sources
        if value.casefold().replace("_", "-") in _NETWORK_PROBE_URLS
    }


def suggested_network_probe_url(workload_admission: Mapping[str, Any]) -> str | None:
    """Return the primary probe URL while retaining the single-URL API."""

    workload = workload_admission.get("workload")
    network = workload.get("network") if isinstance(workload, Mapping) else None
    primary = (
        network.get("primary_download_source")
        if isinstance(network, Mapping)
        else None
    )
    targets = suggested_network_probe_urls(workload_admission)
    if isinstance(primary, str) and primary in targets:
        return targets[primary]
    return next(iter(targets.values()), None)


def merge_network_probe_urls(
    workload_admission: Mapping[str, Any],
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Merge explicit source URLs into the supported-source probe map."""

    targets = suggested_network_probe_urls(workload_admission)
    if overrides is None:
        return targets
    if not isinstance(overrides, Mapping):
        raise ValueError("network source URL overrides must be a mapping")
    workload = workload_admission.get("workload")
    network = workload.get("network") if isinstance(workload, Mapping) else None
    sources = network.get("sources") if isinstance(network, Mapping) else None
    declared = set(sources) if isinstance(sources, list) else set()
    for source, url in overrides.items():
        if not isinstance(source, str) or source not in declared:
            raise ValueError(
                "network source URL override must name a declared project.network.sources entry"
            )
        if not isinstance(url, str) or not url.strip():
            raise ValueError("network source URL override must be a non-empty URL string")
        targets[source] = url.strip()
    return targets


__all__ = [
    "CONSERVATIVE_NETWORK_FACTOR",
    "ELASTIC_LOCAL_DISK_GB",
    "FILE_STORAGE_INODE_LIMIT",
    "PRO_DEFAULT_SYSTEM_DISK_GB",
    "PRO_MAX_SYSTEM_DISK_EXPANSION_GB",
    "apply_pro_network_transfer_floor",
    "calibrate_audition",
    "inspect_workload",
    "merge_network_probe_urls",
    "network_admission_for_region",
    "suggested_network_probe_url",
    "suggested_network_probe_urls",
]
