"""Command line interface for the human-in-the-loop AutoDL research pilot."""

from __future__ import annotations

import argparse
import dataclasses
import getpass
import importlib.util
import json
import math
import os
import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .autodl_api import AutoDLClient
from .console_session import AutoDLConsoleSessionClient, ConsoleSessionError
from .config import load_offers, load_policy, load_project
from .control import ProControlPlane
from .credentials import (
    delete_console_credentials,
    delete_keyring_token,
    keyring_token_provider,
    inspect_token_metadata,
    load_console_app_version,
    load_console_authorization,
    load_keyring_token,
    store_console_credentials,
    store_keyring_token,
)
from .live import apply_live_plan, discover_live_context, plan_live
from .plans import apply_plan, attach_workload_admission, load_payload
from .portfolio import compare_plans
from .resources import (
    approved_selection_for_runtime,
    apply_workload_runtime_gate,
    diagnose_capabilities,
    inspect_resource,
    list_resources,
    watch_resource,
    write_run_receipt,
)
from .scheduler import plan as schedule_plan
from .workload import (
    apply_pro_network_transfer_floor,
    calibrate_audition,
    inspect_workload,
    merge_network_probe_urls,
)


class CliUsageError(ValueError):
    """Invalid CLI syntax that should still be reported as JSON."""


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliUsageError(message)


def _json_default(value: Any) -> Any:
    if dataclasses.is_dataclass(value):
        return dataclasses.asdict(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (Decimal, Path)):
        return str(value)
    if isinstance(value, set):
        return sorted(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "to_dict"):
        return value.to_dict()
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def render_json(value: Any) -> str:
    """Render deterministic, human-readable JSON."""

    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        indent=2,
        default=_json_default,
    )


def emit_json(value: Any, *, stream: Any = None) -> None:
    print(render_json(value), file=stream or sys.stdout)


def _developer_client(args: argparse.Namespace) -> AutoDLClient:
    kwargs: dict[str, Any] = {}
    for name in ("token", "base_url", "timeout"):
        value = getattr(args, name, None)
        if value is not None:
            kwargs[name] = value
    if (
        kwargs.get("token") is None
        and not os.getenv("AUTODL_TOKEN")
        and importlib.util.find_spec("keyring") is not None
    ):
        kwargs["token_provider"] = keyring_token_provider
    return AutoDLClient(**kwargs)


def _console_provider(environment_name: str, keyring_loader: Callable[[], str | None]) -> Callable[[], str | None]:
    return lambda: os.getenv(environment_name) or keyring_loader()


def _client(args: argparse.Namespace) -> Any:
    developer = _developer_client(args)
    mode = getattr(args, "pro_control_plane", "developer")
    if mode == "developer":
        return developer
    raw_sub_user = os.getenv("AUTODL_CONSOLE_SUB_USER", "0")
    if raw_sub_user not in {"0", "1"}:
        raise ValueError("AUTODL_CONSOLE_SUB_USER must be 0 or 1")
    console = AutoDLConsoleSessionClient(
        authorization_provider=_console_provider(
            "AUTODL_CONSOLE_AUTHORIZATION", load_console_authorization
        ),
        app_version_provider=_console_provider(
            "AUTODL_CONSOLE_APP_VERSION", load_console_app_version
        ),
        sub_user=raw_sub_user == "1",
        enabled=True,
    )
    return ProControlPlane(developer, console=console, mode=mode)


def _method(client: Any, *names: str) -> Callable[..., Any]:
    for name in names:
        candidate = getattr(client, name, None)
        if callable(candidate):
            return candidate
    raise AttributeError(f"AutoDL client has none of these methods: {', '.join(names)}")


def _run_scheduler(
    project: Any, offers: Any, profile: str | None = None, policy: Any = None
) -> dict[str, Any]:
    """Call the pure scheduler with the policy loaded from project TOML."""

    return schedule_plan(project, offers, policy, profile=profile)


def command_plan(args: argparse.Namespace) -> Any:
    project = load_project(args.project)
    policy = load_policy(args.project)
    workload_admission = inspect_workload(args.project)
    offers = apply_pro_network_transfer_floor(
        project,
        load_offers(args.offers),
        workload_admission,
    )
    result = _run_scheduler(project, offers, args.profile, policy)
    attach_workload_admission(result, workload_admission)
    if args.output:
        Path(args.output).write_text(render_json(result) + "\n", encoding="utf-8")
    return result


def _write_output(value: Any, output: str | None) -> None:
    if output:
        Path(output).write_text(render_json(value) + "\n", encoding="utf-8")


def _provider_id(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if not isinstance(value, Mapping):
        return None
    for key in ("deployment_uuid", "instance_uuid", "uuid", "resource_id"):
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    for key in ("instance", "deployment", "data", "result"):
        candidate = _provider_id(value.get(key))
        if candidate:
            return candidate
    return None


def _write_receipt_from_result(
    result: dict[str, Any], path: str | None, kind: str
) -> None:
    if not path or result.get("executed") is not True:
        return
    provider_id = _provider_id(result.get("result"))
    if not provider_id:
        return
    selected = result.get("selected")
    selected = selected if isinstance(selected, Mapping) else {}
    payload = selected.get("autodl_elastic_payload")
    payload = payload if isinstance(payload, Mapping) else {}
    approval = result.get("approval_context")
    approval = approval if isinstance(approval, Mapping) else {}
    execution = approval.get("execution")
    execution = execution if isinstance(execution, Mapping) else {}
    receipt = {
        "schema_version": "autodl-research-pilot-run-receipt-v1",
        "kind": kind,
        "provider_id": provider_id,
        "run_name": payload.get("name") or execution.get("instance_name"),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "stop_policy": execution.get("stop_policy"),
        "selected": {
            key: selected.get(key)
            for key in (
                "gpu_model",
                "gpu_count",
                "live_profile_id",
                "live_region",
                "hourly_price_per_gpu",
            )
        },
    }
    target = write_run_receipt(path, receipt)
    result["receipt_path"] = str(target)


def command_discover(args: argparse.Namespace) -> Any:
    result = discover_live_context(_client(args), args.catalog)
    _write_output(result, args.output)
    return result


def command_live_plan(args: argparse.Namespace) -> Any:
    context = load_payload(args.context) if args.context else None
    result = plan_live(
        _client(args),
        args.project,
        args.catalog,
        profile=args.profile,
        context=context,
    )
    _write_output(result, args.output)
    return result


def command_apply_live_plan(args: argparse.Namespace) -> Any:
    result = apply_live_plan(_client(args), args.plan, confirm=args.confirm)
    _write_receipt_from_result(result, args.receipt, "elastic")
    return result


def _keyring_status(loader: Callable[[], str | None]) -> tuple[bool, bool]:
    if importlib.util.find_spec("keyring") is None:
        return False, False
    try:
        return True, bool(loader())
    except Exception:
        return True, False


def command_auth(args: argparse.Namespace) -> Any:
    if args.auth_command == "status":
        keyring_available, developer_saved = _keyring_status(load_keyring_token)
        _, console_authorization_saved = _keyring_status(load_console_authorization)
        _, console_version_saved = _keyring_status(load_console_app_version)
        environment_configured = bool(os.getenv("AUTODL_TOKEN"))
        active_developer_source = (
            "environment"
            if environment_configured
            else "os_keyring"
            if developer_saved
            else "missing"
        )
        result: dict[str, Any] = {
            "developer": {
                "environment": environment_configured,
                "keyring": developer_saved,
                "active_source": active_developer_source,
                "keyring_shadowed_by_environment": (
                    environment_configured and developer_saved
                ),
            },
            "console_compatibility": {
                "enabled_by_default": False,
                "contract": "undocumented_console_compatibility",
                "environment_authorization": bool(
                    os.getenv("AUTODL_CONSOLE_AUTHORIZATION")
                ),
                "environment_app_version": bool(
                    os.getenv("AUTODL_CONSOLE_APP_VERSION")
                ),
                "keyring_authorization": console_authorization_saved,
                "keyring_app_version": console_version_saved,
            },
            "keyring_package_available": keyring_available,
        }
        token_metadata_source = os.getenv("AUTODL_TOKEN")
        if not token_metadata_source and developer_saved:
            token_metadata_source = load_keyring_token()
        result["developer"]["metadata"] = inspect_token_metadata(
            token_metadata_source
        )
        token_metadata_source = None
        if args.live:
            result["live"] = diagnose_capabilities(
                _client(args),
                stock_payload=(
                    load_payload(args.stock_payload) if args.stock_payload else None
                ),
                pro_instance_uuid=args.instance_uuid,
            )
        return result
    if args.auth_command == "login":
        token = getpass.getpass("AutoDL developer token: ")
        try:
            store_keyring_token(token)
        finally:
            token = ""
        environment_configured = bool(os.getenv("AUTODL_TOKEN"))
        return {
            "stored": True,
            "backend": "os_keyring",
            "credential": "developer_token",
            "active_source": "environment" if environment_configured else "os_keyring",
            "next_action": (
                "unset AUTODL_TOKEN to use the newly saved keyring token"
                if environment_configured
                else None
            ),
        }
    if args.auth_command == "logout":
        delete_keyring_token()
        return {"deleted": True, "backend": "os_keyring", "credential": "developer_token"}
    if args.auth_command == "console-login":
        authorization = getpass.getpass("AutoDL console Authorization: ")
        try:
            store_console_credentials(authorization, args.app_version)
        finally:
            authorization = ""
        return {
            "stored": True,
            "backend": "os_keyring",
            "credential": "console_compatibility",
            "contract": "undocumented_console_compatibility",
        }
    if args.auth_command == "console-logout":
        delete_console_credentials()
        return {
            "deleted": True,
            "backend": "os_keyring",
            "credential": "console_compatibility",
        }
    raise ValueError(f"unknown auth command: {args.auth_command}")


def command_doctor(args: argparse.Namespace) -> Any:
    keyring_available, keyring_configured = _keyring_status(load_keyring_token)
    token_configured = bool(os.getenv("AUTODL_TOKEN")) or keyring_configured
    _, console_authorization = _keyring_status(load_console_authorization)
    _, console_version = _keyring_status(load_console_app_version)
    console_configured = (
        getattr(args, "pro_control_plane", "developer") in {"console", "auto"}
        and (bool(os.getenv("AUTODL_CONSOLE_AUTHORIZATION")) or console_authorization)
        and (bool(os.getenv("AUTODL_CONSOLE_APP_VERSION")) or console_version)
    )
    result: dict[str, Any] = {
        "checks": {
            "autodl_token": {
                "ok": token_configured,
                "source": (
                    "environment"
                    if os.getenv("AUTODL_TOKEN")
                    else "os_keyring"
                    if keyring_configured
                    else "missing"
                ),
            },
            "mcp_extra": {
                "ok": importlib.util.find_spec("mcp") is not None,
                "required_for": "autodl-pilot-mcp only",
            },
            "python": {
                "ok": sys.version_info >= (3, 11),
                "version": ".".join(map(str, sys.version_info[:3])),
            },
        },
        "ok": sys.version_info >= (3, 11),
        "api_ready": token_configured,
        "keyring_package_available": keyring_available,
    }
    if args.live:
        if not token_configured and not console_configured:
            result["live"] = {"ok": False, "reason": "AUTODL_TOKEN is missing"}
            result["api_ready"] = False
        else:
            result["live"] = diagnose_capabilities(
                _client(args),
                stock_payload=(
                    load_payload(args.stock_payload) if args.stock_payload else None
                ),
                pro_instance_uuid=args.instance_uuid,
            )
            result["api_ready"] = result["live"]["api_ready"]
            result["pro_control_ready"] = result["live"].get(
                "pro_control_ready", False
            )
    return result


def command_workload_inspect(args: argparse.Namespace) -> Any:
    return inspect_workload(args.project)


def command_audition_calibrate(args: argparse.Namespace) -> Any:
    return calibrate_audition(
        args.project,
        profile_id=args.profile_id,
        region=args.region,
        work_fraction=args.work_fraction,
        observed_compute_seconds=args.compute_seconds,
        observed_download_bytes=args.download_bytes,
        observed_download_seconds=args.download_seconds,
    )


def command_portfolio_plan(args: argparse.Namespace) -> Any:
    result = compare_plans(
        args.plans,
        profile=args.profile,
        cost_weight=args.cost_weight,
        time_weight=args.time_weight,
    )
    _write_output(result, args.output)
    return result


def command_resources(args: argparse.Namespace) -> Any:
    return list_resources(_client(args))


def command_resource_inspect(args: argparse.Namespace) -> Any:
    return inspect_resource(
        _client(args),
        args.kind,
        args.resource_uuid,
        container_uuid=args.container_uuid,
        runtime=args.runtime,
        network=args.network,
        network_probe_url=args.network_url if args.network else None,
        expected_workdir=args.workdir,
        required_free_bytes=args.required_free_bytes,
    )


def command_resource_watch(args: argparse.Namespace) -> Any:
    return watch_resource(
        _client(args),
        args.kind,
        args.resource_uuid,
        container_uuid=args.container_uuid,
        samples=args.samples,
        interval_seconds=args.interval,
        runtime=args.runtime,
        network=args.network,
        network_probe_url=args.network_url if args.network else None,
        budget_cny=args.budget_cny,
        hourly_price_cny=args.hourly_price_cny,
        gpu_count=args.gpu_count,
        billing_started_at=args.billing_started_at,
        deadline_at=args.deadline_at,
    )


def command_runtime_preflight(args: argparse.Namespace) -> Any:
    workload = inspect_workload(args.project)
    if workload.get("complete") is not True:
        return {"preflight_ok": False, "blockers": ["workload_contract"], "workload": workload}
    view = workload["workload"]
    workspace = view["storage"]["workspace"]
    source_url_overrides: dict[str, str] = {}
    for raw in args.network_source_urls:
        source, separator, url = raw.partition("=")
        if not separator or not source.strip() or not url.strip():
            raise ValueError("network-source-url must use SOURCE=HTTPS_URL")
        source = source.strip()
        if source in source_url_overrides:
            raise ValueError("network-source-url source names must be unique")
        source_url_overrides[source] = url.strip()
    if source_url_overrides and not args.network:
        raise ValueError("network-source-url requires --network")
    network_probe_urls = (
        merge_network_probe_urls(workload, source_url_overrides)
        if args.network
        else None
    )
    required_network_sources = (
        tuple(view["network"].get("sources", ())) if args.network else ()
    )
    approved = None
    if args.plan:
        plan_document = load_payload(args.plan)
        if not isinstance(plan_document, Mapping):
            raise ValueError("approved plan must be a JSON object")
        approved = approved_selection_for_runtime(plan_document, workload, args.kind)
    observation = inspect_resource(
        _client(args),
        args.kind,
        args.resource_uuid,
        container_uuid=args.container_uuid,
        runtime=True,
        network=args.network,
        network_probe_urls=network_probe_urls,
        required_network_sources=required_network_sources,
        expected_workdir=workspace,
        required_free_bytes=0,
        extra_paths=(
            ("cache", view["storage"]["cache"]),
            ("persistent_output", view["storage"]["persistent_output"]),
        ),
    )
    apply_workload_runtime_gate(observation, workload, approved=approved)
    return {"workload": workload, "observation": observation}


def command_api(args: argparse.Namespace) -> Any:
    client = _client(args)
    if args.api_command == "wallet":
        return _method(client, "wallet_balance")()
    if args.api_command == "instances":
        return _method(client, "list_instances", "pro_list_instances")(
            page_index=args.page_index, page_size=args.page_size
        )
    if args.api_command == "images":
        return _method(client, "list_private_images", "pro_list_private_images")(
            page_index=args.page_index, page_size=args.page_size
        )
    if args.api_command == "stock":
        payload = load_payload(args.payload) or {}
        return _method(client, "gpu_stock", "enterprise_gpu_stock")(payload)
    if args.api_command == "elastic-images":
        return _method(client, "enterprise_list_private_images")(
            page_index=args.page_index,
            page_size=args.page_size,
        )
    if args.api_command == "deployments":
        return _method(client, "enterprise_list_deployments")(
            page_index=args.page_index,
            page_size=args.page_size,
            name=args.name,
            status=args.status,
            deployment_uuid=args.deployment_uuid,
        )
    if args.api_command == "containers":
        payload = load_payload(args.payload) or {}
        return _method(client, "enterprise_list_containers")(payload)
    if args.api_command == "events":
        payload = load_payload(args.payload) or {}
        return _method(client, "enterprise_list_container_events")(payload)
    if args.api_command == "status":
        return _method(client, "instance_status", "pro_instance_status")(
            args.instance_uuid
        )
    if args.api_command == "snapshot":
        return _method(client, "instance_snapshot", "pro_instance_snapshot")(
            args.instance_uuid, reveal_secrets=False
        )
    raise ValueError(f"unknown api command: {args.api_command}")


def command_apply_plan(args: argparse.Namespace) -> Any:
    payload = load_payload(args.create_payload) if args.create_payload else None
    plan_file = args.plan_option or args.plan_file
    if not plan_file:
        raise ValueError("apply-plan requires --plan PLAN.json")
    result = apply_plan(
        _client(args),
        plan_file,
        create_payload=payload,
        confirm=args.confirm,
    )
    _write_receipt_from_result(result, args.receipt, "pro")
    return result


def command_power_on(args: argparse.Namespace) -> Any:
    result = _method(_client(args), "power_on", "pro_power_on")(
        args.instance_uuid,
        start_command=args.start_command,
        confirm=args.confirm,
    )
    return {
        "action": "power_on",
        "confirmed": args.confirm,
        "instance_uuid": args.instance_uuid,
        "result": result,
    }


def command_deployment_stop(args: argparse.Namespace) -> Any:
    result = _method(_client(args), "enterprise_stop_deployment")(
        args.deployment_uuid,
        confirm=args.confirm,
    )
    return {
        "action": "stop_elastic_deployment",
        "confirmed": args.confirm,
        "deployment_uuid": args.deployment_uuid,
        "result": result,
    }


def command_container_stop(args: argparse.Namespace) -> Any:
    result = _method(_client(args), "enterprise_stop_container")(
        args.container_uuid,
        decrease_one_replica_num=args.decrease_one_replica_num,
        no_cache=args.no_cache,
        cmd_before_shutdown=args.cmd_before_shutdown,
        confirm=args.confirm,
    )
    return {
        "action": "stop_elastic_container",
        "confirmed": args.confirm,
        "container_uuid": args.container_uuid,
        "result": result,
    }


def command_deployment_delete(args: argparse.Namespace) -> Any:
    result = _method(_client(args), "enterprise_delete_deployment")(
        args.deployment_uuid,
        confirm=args.confirm,
    )
    return {
        "action": "delete_elastic_deployment",
        "confirmed": args.confirm,
        "deployment_uuid": args.deployment_uuid,
        "result": result,
    }


def command_power_off(args: argparse.Namespace) -> Any:
    result = _method(_client(args), "power_off", "pro_power_off")(
        args.instance_uuid, confirm=args.confirm
    )
    return {
        "action": "power_off",
        "confirmed": args.confirm,
        "instance_uuid": args.instance_uuid,
        "result": result,
    }


def command_release(args: argparse.Namespace) -> Any:
    result = _method(_client(args), "release_instance", "pro_release_instance")(
        args.instance_uuid, confirm=args.confirm
    )
    return {
        "action": "release_instance",
        "confirmed": args.confirm,
        "instance_uuid": args.instance_uuid,
        "result": result,
    }


def command_image_save(args: argparse.Namespace) -> Any:
    result = _method(_client(args), "save_image", "pro_save_image")(
        args.instance_uuid,
        args.image_name,
        confirm=args.confirm,
    )
    return {
        "action": "save_pro_image",
        "confirmed": args.confirm,
        "instance_uuid": args.instance_uuid,
        "image_name": args.image_name,
        "result": result,
    }


def command_pro_disk_expand(args: argparse.Namespace) -> Any:
    if not math.isfinite(args.required_free_gib) or args.required_free_gib <= 0:
        raise ValueError("required-free-gib must be finite and > 0")
    client = _client(args)
    current_free_gib = args.current_free_gib
    if current_free_gib is None:
        snapshot = _method(client, "pro_instance_snapshot", "instance_snapshot")(
            args.instance_uuid
        )
        usage = snapshot.get("usage_info") if isinstance(snapshot, Mapping) else None
        if not isinstance(usage, Mapping):
            hardware = getattr(client, "pro_hardware_snapshot", None)
            if callable(hardware):
                snapshot = hardware(args.instance_uuid)
                usage = (
                    snapshot.get("usage_info")
                    if isinstance(snapshot, Mapping)
                    else None
                )
        used = usage.get("root_fs_used_size") if isinstance(usage, Mapping) else None
        total = usage.get("root_fs_total_size") if isinstance(usage, Mapping) else None
        if not all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and value >= 0
            for value in (used, total)
        ):
            raise ValueError(
                "snapshot lacks root filesystem usage; pass --current-free-gib from runtime-preflight"
            )
        current_free_gib = max(0.0, (float(total) - float(used)) / 1024**3)
    if not math.isfinite(current_free_gib) or current_free_gib < 0:
        raise ValueError("current-free-gib must be finite and >= 0")
    change_size_gib = max(0, math.ceil(args.required_free_gib - current_free_gib))
    if change_size_gib == 0:
        return {
            "action": "expand_pro_system_disk",
            "executed": False,
            "reason": "current root filesystem already meets required free space",
            "current_free_gib": current_free_gib,
            "required_free_gib": args.required_free_gib,
        }
    preview = _method(client, "pro_system_disk_expand_preview")(
        args.instance_uuid, change_size_gib=change_size_gib
    )
    try:
        result = _method(client, "pro_system_disk_expand")(
            args.instance_uuid,
            change_size_gib=change_size_gib,
            confirm=args.confirm,
        )
    except ConsoleSessionError as exc:
        if not args.confirm:
            raise
        return {
            "action": "expand_pro_system_disk",
            "confirmed": True,
            "executed": False,
            "outcome_unknown": True,
            "reason": str(exc),
            "next_action": "inspect the Pro snapshot and root filesystem before another preview",
            "current_free_gib": current_free_gib,
            "required_free_gib": args.required_free_gib,
            "incremental_change_size_gib": change_size_gib,
            "price_and_eligibility_preview": preview,
        }
    return {
        "action": "expand_pro_system_disk",
        "contract": "undocumented_console_compatibility",
        "confirmed": args.confirm,
        "instance_uuid": args.instance_uuid,
        "current_free_gib": current_free_gib,
        "required_free_gib": args.required_free_gib,
        "incremental_change_size_gib": change_size_gib,
        "price_and_eligibility_preview": preview,
        "result": result,
    }


def _add_connection_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--base-url",
        default=None,
        help="Override AutoDL API base URL (normally leave unset)",
    )
    parser.add_argument("--timeout", type=float, default=None, help="HTTP timeout in seconds")


def _add_confirmation(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="execute the mutation; omission returns a zero-mutation preview",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = JsonArgumentParser(
        prog="autodl-pilot",
        description="Plan and review AutoDL GPU rentals for research workflows.",
    )
    _add_connection_options(parser)
    parser.add_argument(
        "--pro-control-plane",
        choices=("developer", "console", "auto"),
        default="developer",
        help=(
            "Pro control plane; console/auto are explicit compatibility modes "
            "using a current browser session credential"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    plan_parser = sub.add_parser("plan", help="select a feasible compute candidate")
    plan_parser.add_argument("--project", required=True, help="project TOML file")
    plan_parser.add_argument("--offers", required=True, help="candidate offers TOML file")
    plan_parser.add_argument(
        "--profile",
        default=None,
        help="scheduler profile, for example economy, balanced, or time",
    )
    plan_parser.add_argument("--output", default=None, help="also write the plan JSON here")
    plan_parser.set_defaults(handler=command_plan)

    discover = sub.add_parser(
        "discover",
        help="read enterprise wallet, deployments, images, and filtered GPU stock",
    )
    discover.add_argument("--catalog", required=True, help="Elastic GPU catalog TOML")
    discover.add_argument("--output", default=None, help="also write live context JSON here")
    discover.set_defaults(handler=command_discover)

    live_plan = sub.add_parser(
        "live-plan",
        help="discover live Elastic stock and select a price-bounded deployment",
    )
    live_plan.add_argument("--project", required=True, help="project TOML file")
    live_plan.add_argument("--catalog", required=True, help="Elastic GPU catalog TOML")
    live_plan.add_argument(
        "--context",
        default=None,
        help="optional discover JSON to reuse instead of making fresh read calls",
    )
    live_plan.add_argument(
        "--profile",
        default=None,
        help="scheduler profile: economy, balanced, time, or custom",
    )
    live_plan.add_argument("--output", default=None, help="also write the plan JSON here")
    live_plan.set_defaults(handler=command_live_plan)

    apply_live = sub.add_parser(
        "apply-live-plan",
        help="preview or create the selected Elastic deployment",
    )
    apply_live.add_argument("--plan", required=True, metavar="PLAN.json")
    apply_live.add_argument(
        "--receipt", default=None, help="write a non-secret run receipt after creation"
    )
    _add_confirmation(apply_live)
    apply_live.set_defaults(handler=command_apply_live_plan)

    doctor = sub.add_parser("doctor", help="check local configuration")
    doctor.add_argument(
        "--live",
        action="store_true",
        help="also make the read-only wallet request",
    )
    doctor.add_argument(
        "--instance-uuid",
        default=None,
        help="also probe one Pro snapshot capability",
    )
    doctor.add_argument(
        "--stock-payload",
        default=None,
        help="also probe one bounded Elastic stock request from JSON or a file",
    )
    doctor.set_defaults(handler=command_doctor)

    auth = sub.add_parser("auth", help="manage or diagnose process/keyring credentials")
    auth_sub = auth.add_subparsers(dest="auth_command", required=True)
    auth_status = auth_sub.add_parser("status", help="show credential sources without values")
    auth_status.add_argument("--live", action="store_true", help="probe API capabilities")
    auth_status.add_argument("--instance-uuid", default=None)
    auth_status.add_argument("--stock-payload", default=None)
    auth_sub.add_parser("login", help="read a developer token from the terminal into OS keyring")
    auth_sub.add_parser("logout", help="delete the developer token from OS keyring")
    console_login = auth_sub.add_parser(
        "console-login",
        help="store an opt-in browser-session fallback in OS keyring",
    )
    console_login.add_argument("--app-version", required=True)
    auth_sub.add_parser(
        "console-logout", help="delete console compatibility credentials from OS keyring"
    )
    auth.set_defaults(handler=command_auth)

    workload_inspect = sub.add_parser(
        "workload-inspect",
        help="validate disk, runtime, storage, region, and network admission",
    )
    workload_inspect.add_argument("--project", required=True)
    workload_inspect.set_defaults(handler=command_workload_inspect)

    audition = sub.add_parser(
        "audition-calibrate",
        help="turn a comparable short run into regional scheduler inputs",
    )
    audition.add_argument("--project", required=True)
    audition.add_argument("--profile-id", required=True)
    audition.add_argument("--region", required=True)
    audition.add_argument("--work-fraction", type=float, required=True)
    audition.add_argument("--compute-seconds", type=float, required=True)
    audition.add_argument("--download-bytes", type=int, default=None)
    audition.add_argument("--download-seconds", type=float, default=None)
    audition.set_defaults(handler=command_audition_calibrate)

    portfolio = sub.add_parser(
        "portfolio-plan",
        help="compare feasible local/Pro and Elastic candidates under one contract",
    )
    portfolio.add_argument("--plan", dest="plans", action="append", required=True)
    portfolio.add_argument(
        "--profile", choices=("economy", "balanced", "time", "custom"), default="balanced"
    )
    portfolio.add_argument("--cost-weight", type=float, default=0.45)
    portfolio.add_argument("--time-weight", type=float, default=0.55)
    portfolio.add_argument("--output", default=None)
    portfolio.set_defaults(handler=command_portfolio_plan)

    resources = sub.add_parser(
        "resources", help="list Pro and Elastic resources in one typed inventory"
    )
    resources.set_defaults(handler=command_resources)

    resource_inspect = sub.add_parser(
        "resource-inspect", help="inspect one Pro instance or Elastic deployment"
    )
    resource_inspect.add_argument("kind", choices=("pro", "elastic"))
    resource_inspect.add_argument("resource_uuid")
    resource_inspect.add_argument("--container-uuid", default=None)
    resource_inspect.add_argument("--runtime", action="store_true")
    resource_inspect.add_argument("--network", action="store_true")
    resource_inspect.add_argument(
        "--network-url",
        default=None,
        help="credential-free HTTPS URL for the bounded network probe",
    )
    resource_inspect.add_argument("--workdir", default=None)
    resource_inspect.add_argument("--required-free-bytes", type=int, default=None)
    resource_inspect.set_defaults(handler=command_resource_inspect)

    resource_watch = sub.add_parser(
        "resource-watch", help="collect a bounded sequence of resource snapshots"
    )
    resource_watch.add_argument("kind", choices=("pro", "elastic"))
    resource_watch.add_argument("resource_uuid")
    resource_watch.add_argument("--container-uuid", default=None)
    resource_watch.add_argument("--samples", type=int, default=1)
    resource_watch.add_argument("--interval", type=float, default=0)
    resource_watch.add_argument("--runtime", action="store_true")
    resource_watch.add_argument("--network", action="store_true")
    resource_watch.add_argument("--network-url", default=None)
    resource_watch.add_argument("--budget-cny", type=float, default=None)
    resource_watch.add_argument("--hourly-price-cny", type=float, default=None)
    resource_watch.add_argument("--gpu-count", type=int, default=1)
    resource_watch.add_argument("--billing-started-at", default=None)
    resource_watch.add_argument("--deadline-at", default=None)
    resource_watch.set_defaults(handler=command_resource_watch)

    runtime_preflight = sub.add_parser(
        "runtime-preflight",
        help="compare live remote filesystem/metrics with the workload contract",
    )
    runtime_preflight.add_argument("kind", choices=("pro", "elastic"))
    runtime_preflight.add_argument("resource_uuid")
    runtime_preflight.add_argument("--container-uuid", default=None)
    runtime_preflight.add_argument("--project", required=True)
    runtime_preflight.add_argument(
        "--plan", default=None, help="optional approved plan for GPU/region binding"
    )
    runtime_preflight.add_argument("--network", action="store_true")
    runtime_preflight.add_argument(
        "--network-source-url",
        dest="network_source_urls",
        action="append",
        default=[],
        metavar="SOURCE=HTTPS_URL",
        help="bind or override one declared source with a credential-free bounded probe URL; repeat per source",
    )
    runtime_preflight.set_defaults(handler=command_runtime_preflight)

    api = sub.add_parser("api", help="read AutoDL account and stock data")
    api_sub = api.add_subparsers(dest="api_command", required=True)
    api_sub.add_parser("wallet", help="show wallet balance")
    instances = api_sub.add_parser("instances", help="list instances")
    instances.add_argument("--page-index", type=int, default=1)
    instances.add_argument("--page-size", type=int, default=10)
    images = api_sub.add_parser("images", help="list private images")
    images.add_argument("--page-index", type=int, default=1)
    images.add_argument("--page-size", type=int, default=10)
    stock = api_sub.add_parser("stock", help="query enterprise GPU stock")
    stock.add_argument(
        "--payload",
        required=True,
        help="JSON object or path to a JSON request payload",
    )
    elastic_images = api_sub.add_parser(
        "elastic-images", help="list enterprise Elastic private images"
    )
    elastic_images.add_argument("--page-index", type=int, default=1)
    elastic_images.add_argument("--page-size", type=int, default=10)
    deployments = api_sub.add_parser("deployments", help="list Elastic deployments")
    deployments.add_argument("--page-index", type=int, default=1)
    deployments.add_argument("--page-size", type=int, default=10)
    deployments.add_argument("--name", default=None)
    deployments.add_argument("--status", default=None)
    deployments.add_argument("--deployment-uuid", default=None)
    containers = api_sub.add_parser("containers", help="list Elastic containers")
    containers.add_argument(
        "--payload",
        required=True,
        help="JSON object or path with deployment_uuid and paging filters",
    )
    events = api_sub.add_parser("events", help="list Elastic container events")
    events.add_argument(
        "--payload",
        required=True,
        help="JSON object or path with deployment_uuid, paging, and optional offset",
    )
    status = api_sub.add_parser("status", help="get one instance's current status")
    status.add_argument("instance_uuid")
    snapshot = api_sub.add_parser("snapshot", help="get one instance's connection snapshot")
    snapshot.add_argument("instance_uuid")
    api.set_defaults(handler=command_api)

    apply_parser = sub.add_parser("apply-plan", help="preview or create the selected rental")
    apply_parser.add_argument("plan_file", nargs="?", help=argparse.SUPPRESS)
    apply_parser.add_argument(
        "--plan",
        dest="plan_option",
        default=None,
        metavar="PLAN.json",
        help="scheduler plan JSON",
    )
    apply_parser.add_argument(
        "--receipt", default=None, help="write a non-secret run receipt after creation"
    )
    apply_parser.add_argument(
        "--create-payload",
        default=None,
        help="JSON object or file with account-specific create parameters",
    )
    _add_confirmation(apply_parser)
    apply_parser.set_defaults(handler=command_apply_plan)

    power_on = sub.add_parser("power-on", help="preview or power on an instance")
    power_on.add_argument("instance_uuid")
    power_on.add_argument("--start-command", default=None)
    _add_confirmation(power_on)
    power_on.set_defaults(handler=command_power_on)

    power_off = sub.add_parser("power-off", help="preview or power off an instance")
    power_off.add_argument("instance_uuid")
    _add_confirmation(power_off)
    power_off.set_defaults(handler=command_power_off)

    release = sub.add_parser("release", help="preview or release an instance")
    release.add_argument("instance_uuid")
    _add_confirmation(release)
    release.set_defaults(handler=command_release)

    image_save = sub.add_parser(
        "image-save", help="preview or save a stopped Pro instance system disk as an image"
    )
    image_save.add_argument("instance_uuid")
    image_save.add_argument("--name", dest="image_name", required=True)
    _add_confirmation(image_save)
    image_save.set_defaults(handler=command_image_save)

    disk_expand = sub.add_parser(
        "pro-disk-expand",
        help="preview or apply the opt-in console compatibility system-disk expansion",
    )
    disk_expand.add_argument("instance_uuid")
    disk_expand.add_argument("--required-free-gib", type=float, required=True)
    disk_expand.add_argument("--current-free-gib", type=float, default=None)
    _add_confirmation(disk_expand)
    disk_expand.set_defaults(handler=command_pro_disk_expand)

    deployment_stop = sub.add_parser(
        "deployment-stop", help="preview or stop an Elastic deployment"
    )
    deployment_stop.add_argument("deployment_uuid")
    _add_confirmation(deployment_stop)
    deployment_stop.set_defaults(handler=command_deployment_stop)

    container_stop = sub.add_parser(
        "container-stop", help="preview or stop one Elastic container"
    )
    container_stop.add_argument("container_uuid")
    container_stop.add_argument(
        "--decrease-one-replica-num", action=argparse.BooleanOptionalAction, default=None
    )
    container_stop.add_argument(
        "--no-cache", action="store_true", default=None
    )
    container_stop.add_argument("--cmd-before-shutdown", default=None)
    _add_confirmation(container_stop)
    container_stop.set_defaults(handler=command_container_stop)

    deployment_delete = sub.add_parser(
        "deployment-delete", help="preview or delete an Elastic deployment"
    )
    deployment_delete.add_argument("deployment_uuid")
    _add_confirmation(deployment_delete)
    deployment_delete.set_defaults(handler=command_deployment_delete)

    return parser


def run(argv: Sequence[str] | None = None) -> Any:
    args = build_parser().parse_args(argv)
    return args.handler(args)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        result = run(argv)
        emit_json(result)
        return 0
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception as exc:
        payload: dict[str, Any] = {
            "error": {
                "message": str(exc),
                "type": type(exc).__name__,
            },
            "ok": False,
        }
        for field in ("code", "request_id", "status"):
            value = getattr(exc, field, None)
            if value is not None:
                payload["error"][field] = value
        as_dict = getattr(exc, "as_dict", None)
        if callable(as_dict):
            details = as_dict()
            if isinstance(details, Mapping):
                for field in (
                    "category",
                    "retryable",
                    "suggested_action",
                    "attempts",
                    "http_status",
                ):
                    if details.get(field) is not None:
                        payload["error"][field] = details[field]
        emit_json(payload, stream=sys.stderr)
        return 2 if isinstance(exc, CliUsageError) else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
