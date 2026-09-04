"""Optional MCP server exposing the same safe AutoDL operations as the CLI.

The MCP dependency is an extra so importing the base package remains lightweight.
Mutation tools default to previews and require ``confirm=true`` to execute.
"""

from __future__ import annotations

import importlib.util
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .autodl_api import AutoDLClient
from .console_session import AutoDLConsoleSessionClient, ConsoleSessionError
from .config import load_offers, load_policy, load_project
from .control import ProControlPlane
from .credentials import (
    keyring_token_provider,
    inspect_token_metadata,
    load_console_app_version,
    load_console_authorization,
    load_keyring_token,
)
from .live import apply_live_plan, discover_live_context, plan_live as schedule_live_plan
from .plans import apply_plan, attach_workload_admission
from .portfolio import compare_plans as compare_plan_portfolio
from .resources import (
    approved_selection_for_runtime,
    apply_workload_runtime_gate,
    diagnose_capabilities,
    inspect_resource as inspect_resource_state,
    list_resources as list_all_resources,
    watch_resource as watch_resource_state,
    write_run_receipt,
)
from .scheduler import plan as schedule_plan
from .workload import apply_pro_network_transfer_floor
from .workload import calibrate_audition as calibrate_audition_result
from .workload import inspect_workload as inspect_workload_contract
from .workload import merge_network_probe_urls

try:  # pragma: no cover - availability depends on the installed project extra
    from mcp.server.fastmcp import FastMCP
except ImportError as exc:  # pragma: no cover
    FastMCP = None  # type: ignore[assignment,misc]
    _MCP_IMPORT_ERROR: ImportError | None = exc
else:
    _MCP_IMPORT_ERROR = None


MCP_INSTALL_HINT = (
    "MCP support is not installed. Install the project MCP extra with: "
    "pip install -e '.[mcp]'"
)


def _method(client: Any, *names: str) -> Callable[..., Any]:
    for name in names:
        method = getattr(client, name, None)
        if callable(method):
            return method
    raise AttributeError(f"AutoDL client has none of these methods: {', '.join(names)}")


def _schedule(project_path: str, offers_path: str, profile: str | None) -> dict[str, Any]:
    project = load_project(project_path)
    policy = load_policy(project_path)
    workload_admission = inspect_workload_contract(project_path)
    offers = apply_pro_network_transfer_floor(
        project,
        load_offers(offers_path),
        workload_admission,
    )
    result = schedule_plan(project, offers, policy, profile=profile)
    return attach_workload_admission(result, workload_admission)


def _optional_keyring(loader: Callable[[], str | None]) -> str | None:
    if importlib.util.find_spec("keyring") is None:
        return None
    try:
        return loader()
    except Exception:
        return None


def default_client_factory() -> Any:
    kwargs: dict[str, Any] = {}
    if not os.getenv("AUTODL_TOKEN") and importlib.util.find_spec("keyring") is not None:
        kwargs["token_provider"] = keyring_token_provider
    developer = AutoDLClient(**kwargs)
    mode = os.getenv("AUTODL_PRO_CONTROL_PLANE", "developer")
    if mode == "developer":
        return developer
    if mode not in {"console", "auto"}:
        raise ValueError("AUTODL_PRO_CONTROL_PLANE must be developer, console, or auto")
    raw_sub_user = os.getenv("AUTODL_CONSOLE_SUB_USER", "0")
    if raw_sub_user not in {"0", "1"}:
        raise ValueError("AUTODL_CONSOLE_SUB_USER must be 0 or 1")
    console = AutoDLConsoleSessionClient(
        authorization_provider=lambda: os.getenv("AUTODL_CONSOLE_AUTHORIZATION")
        or _optional_keyring(load_console_authorization),
        app_version_provider=lambda: os.getenv("AUTODL_CONSOLE_APP_VERSION")
        or _optional_keyring(load_console_app_version),
        sub_user=raw_sub_user == "1",
        enabled=True,
    )
    return ProControlPlane(developer, console=console, mode=mode)


def _result_provider_id(value: Any) -> str | None:
    if isinstance(value, str) and value:
        return value
    if not isinstance(value, Mapping):
        return None
    for key in ("deployment_uuid", "instance_uuid", "uuid", "provider_id"):
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate:
            return candidate
    for key in ("instance", "deployment", "data", "result"):
        candidate = _result_provider_id(value.get(key))
        if candidate:
            return candidate
    return None


def _persist_tool_receipt(
    result: dict[str, Any], receipt_path: str | None, kind: str
) -> dict[str, Any]:
    if receipt_path is None or result.get("executed") is not True:
        return result
    provider_id = _result_provider_id(result.get("result"))
    if provider_id is None:
        return result
    selected = result.get("selected")
    selected = selected if isinstance(selected, Mapping) else {}
    target = write_run_receipt(
        receipt_path,
        {
            "schema_version": "autodl-research-pilot-run-receipt-v1",
            "kind": kind,
            "provider_id": provider_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "selected": dict(selected),
        },
    )
    result["receipt_path"] = str(target)
    return result


def create_server(client_factory: Callable[[], Any] = default_client_factory) -> Any:
    """Create a FastMCP server; useful for both the entry point and tests."""

    if FastMCP is None:
        raise RuntimeError(MCP_INSTALL_HINT) from _MCP_IMPORT_ERROR

    server = FastMCP(
        "autodl-research-pilot",
        instructions=(
            "Plan research GPU usage and operate AutoDL. Mutating tools are previews "
            "unless the human explicitly supplies confirm=true."
        ),
    )

    @server.tool()
    def plan(
        project_path: str,
        offers_path: str,
        profile: str | None = None,
    ) -> dict[str, Any]:
        """Select a feasible compute candidate from project needs and current offers."""

        return _schedule(project_path, offers_path, profile)

    @server.tool()
    def auth_status(
        live: bool = False,
        pro_instance_uuid: str | None = None,
        stock_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Show configured credential sources and optionally probe API capabilities."""

        developer_keyring = bool(_optional_keyring(load_keyring_token))
        token_metadata_source = os.getenv("AUTODL_TOKEN") or _optional_keyring(
            load_keyring_token
        )
        result: dict[str, Any] = {
            "developer_environment": bool(os.getenv("AUTODL_TOKEN")),
            "developer_keyring": developer_keyring,
            "developer_metadata": inspect_token_metadata(token_metadata_source),
            "console_compatibility": {
                "enabled": os.getenv("AUTODL_PRO_CONTROL_PLANE") in {"console", "auto"},
                "contract": "undocumented_console_compatibility",
                "authorization_configured": bool(
                    os.getenv("AUTODL_CONSOLE_AUTHORIZATION")
                    or _optional_keyring(load_console_authorization)
                ),
                "app_version_configured": bool(
                    os.getenv("AUTODL_CONSOLE_APP_VERSION")
                    or _optional_keyring(load_console_app_version)
                ),
            },
        }
        token_metadata_source = None
        if live:
            result["live"] = diagnose_capabilities(
                client_factory(),
                pro_instance_uuid=pro_instance_uuid,
                stock_payload=stock_payload,
            )
        return result

    @server.tool()
    def inspect_workload(project_path: str) -> dict[str, Any]:
        """Validate product, disk, region, persistence, and network admission."""

        return inspect_workload_contract(project_path)

    @server.tool()
    def calibrate_audition(
        project_path: str,
        profile_id: str,
        region: str,
        work_fraction: float,
        observed_compute_seconds: float,
        observed_download_bytes: int | None = None,
        observed_download_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Convert one comparable audition into regional performance inputs."""

        return calibrate_audition_result(
            project_path,
            profile_id=profile_id,
            region=region,
            work_fraction=work_fraction,
            observed_compute_seconds=observed_compute_seconds,
            observed_download_bytes=observed_download_bytes,
            observed_download_seconds=observed_download_seconds,
        )

    @server.tool()
    def portfolio_plan(
        plans: list[dict[str, Any]],
        profile: str = "balanced",
        cost_weight: float = 0.45,
        time_weight: float = 0.55,
    ) -> dict[str, Any]:
        """Compare feasible local/Pro and Elastic candidates under one contract."""

        return compare_plan_portfolio(
            plans,
            profile=profile,
            cost_weight=cost_weight,
            time_weight=time_weight,
        )

    @server.tool()
    def list_resources() -> dict[str, Any]:
        """List Pro and Elastic resources in one typed inventory."""

        return list_all_resources(client_factory())

    @server.tool()
    def inspect_resource(
        kind: str,
        resource_uuid: str,
        container_uuid: str | None = None,
        runtime: bool = False,
        network: bool = False,
        network_probe_url: str | None = None,
        expected_workdir: str | None = None,
        required_free_bytes: int | None = None,
    ) -> dict[str, Any]:
        """Read one control-plane snapshot and optional bounded SSH telemetry."""

        return inspect_resource_state(
            client_factory(),
            kind,
            resource_uuid,
            container_uuid=container_uuid,
            runtime=runtime,
            network=network,
            network_probe_url=network_probe_url,
            expected_workdir=expected_workdir,
            required_free_bytes=required_free_bytes,
        )

    @server.tool()
    def watch_resource(
        kind: str,
        resource_uuid: str,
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
    ) -> dict[str, Any]:
        """Collect at most 60 resource snapshots; the call never watches forever."""

        return watch_resource_state(
            client_factory(),
            kind,
            resource_uuid,
            container_uuid=container_uuid,
            samples=samples,
            interval_seconds=interval_seconds,
            runtime=runtime,
            network=network,
            network_probe_url=network_probe_url,
            budget_cny=budget_cny,
            hourly_price_cny=hourly_price_cny,
            gpu_count=gpu_count,
            billing_started_at=billing_started_at,
            deadline_at=deadline_at,
        )

    @server.tool()
    def preflight_run(
        project_path: str,
        kind: str,
        resource_uuid: str,
        container_uuid: str | None = None,
        network: bool = False,
        network_source_urls: dict[str, str] | None = None,
        approved_plan: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Compare the actual worker filesystem and metrics with its workload contract."""

        workload = inspect_workload_contract(project_path)
        if workload.get("complete") is not True:
            return {
                "preflight_ok": False,
                "blockers": ["workload_contract"],
                "workload": workload,
            }
        view = workload["workload"]
        workspace = view["storage"]["workspace"]
        if network_source_urls and not network:
            raise ValueError("network_source_urls requires network=true")
        network_probe_urls = (
            merge_network_probe_urls(workload, network_source_urls)
            if network
            else None
        )
        selected = None
        if approved_plan is not None:
            if not isinstance(approved_plan, Mapping):
                raise ValueError("approved_plan must be a JSON object")
            selected = approved_selection_for_runtime(
                approved_plan, workload, kind
            )
        observation = inspect_resource_state(
            client_factory(),
            kind,
            resource_uuid,
            container_uuid=container_uuid,
            runtime=True,
            network=network,
            network_probe_urls=network_probe_urls,
            required_network_sources=(
                tuple(view["network"].get("sources", ())) if network else ()
            ),
            expected_workdir=workspace,
            required_free_bytes=0,
            extra_paths=(
                ("cache", view["storage"]["cache"]),
                ("persistent_output", view["storage"]["persistent_output"]),
            ),
        )
        apply_workload_runtime_gate(
            observation,
            workload,
            approved=selected if isinstance(selected, Mapping) else None,
        )
        return {"workload": workload, "observation": observation}

    @server.tool()
    def discover(catalog_path: str) -> dict[str, Any]:
        """Read enterprise wallet, deployments, images, and price-filtered stock."""

        return discover_live_context(client_factory(), catalog_path)

    @server.tool()
    def live_plan(
        project_path: str,
        catalog_path: str,
        profile: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Discover and choose a live, price-bounded Elastic Container plan."""

        return schedule_live_plan(
            client_factory(),
            project_path,
            catalog_path,
            profile=profile,
            context=context,
        )

    @server.tool()
    def wallet() -> Any:
        """Read the current AutoDL wallet balance."""

        return _method(client_factory(), "wallet_balance")()

    @server.tool()
    def instances(page_index: int = 1, page_size: int = 10) -> Any:
        """List current AutoDL instances."""

        return _method(client_factory(), "list_instances", "pro_list_instances")(
            page_index=page_index, page_size=page_size
        )

    @server.tool()
    def images(page_index: int = 1, page_size: int = 10) -> Any:
        """List private AutoDL images that can supply image_uuid."""

        return _method(client_factory(), "list_private_images", "pro_list_private_images")(
            page_index=page_index, page_size=page_size
        )

    @server.tool()
    def stock(payload: dict[str, Any]) -> Any:
        """Query enterprise GPU stock using an official API request body."""

        return _method(client_factory(), "gpu_stock", "enterprise_gpu_stock")(payload)

    @server.tool()
    def elastic_images(page_index: int = 1, page_size: int = 10) -> Any:
        """List private images available to Enterprise Elastic deployments."""

        return _method(client_factory(), "enterprise_list_private_images")(
            page_index=page_index,
            page_size=page_size,
        )

    @server.tool()
    def deployments(
        page_index: int = 1,
        page_size: int = 10,
        name: str | None = None,
        status: str | None = None,
        deployment_uuid: str | None = None,
    ) -> Any:
        """List Enterprise Elastic deployments."""

        return _method(client_factory(), "enterprise_list_deployments")(
            page_index=page_index,
            page_size=page_size,
            name=name,
            status=status,
            deployment_uuid=deployment_uuid,
        )

    @server.tool()
    def containers(payload: dict[str, Any]) -> Any:
        """List containers for an Elastic deployment using official filters."""

        return _method(client_factory(), "enterprise_list_containers")(payload)

    @server.tool()
    def events(payload: dict[str, Any]) -> Any:
        """List lifecycle events for containers in an Elastic deployment."""

        return _method(client_factory(), "enterprise_list_container_events")(payload)

    @server.tool()
    def status(instance_uuid: str) -> Any:
        """Read the current state of one instance."""

        return _method(client_factory(), "instance_status", "pro_instance_status")(
            instance_uuid
        )

    @server.tool()
    def snapshot(instance_uuid: str) -> Any:
        """Read a redacted instance connection snapshot."""

        return _method(client_factory(), "instance_snapshot", "pro_instance_snapshot")(
            instance_uuid, reveal_secrets=False
        )

    @server.tool()
    def create_from_plan(
        plan_document: dict[str, Any] | None = None,
        plan_path: str | None = None,
        create_payload: dict[str, Any] | None = None,
        receipt_path: str | None = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Preview or create the rental in a plan; confirm defaults to false."""

        if plan_document is None and plan_path is None:
            raise ValueError("provide plan_document or plan_path")
        source: Mapping[str, Any] | str = (
            plan_document if plan_document is not None else str(Path(plan_path or ""))
        )
        result = apply_plan(
            client_factory(),
            source,
            create_payload=create_payload,
            confirm=confirm,
        )
        return _persist_tool_receipt(result, receipt_path, "pro")

    @server.tool()
    def create_deployment_from_plan(
        plan_document: dict[str, Any] | None = None,
        plan_path: str | None = None,
        receipt_path: str | None = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Preview or create a frozen Elastic plan; confirm defaults to false."""

        if plan_document is None and plan_path is None:
            raise ValueError("provide plan_document or plan_path")
        source: Mapping[str, Any] | str = (
            plan_document if plan_document is not None else str(Path(plan_path or ""))
        )
        result = apply_live_plan(client_factory(), source, confirm=confirm)
        return _persist_tool_receipt(result, receipt_path, "elastic")

    @server.tool()
    def power_on(
        instance_uuid: str,
        start_command: str | None = None,
        confirm: bool = False,
    ) -> Any:
        """Preview or power on one Pro instance; confirm defaults to false."""

        return _method(client_factory(), "power_on", "pro_power_on")(
            instance_uuid,
            start_command=start_command,
            confirm=confirm,
        )

    @server.tool()
    def power_off(instance_uuid: str, confirm: bool = False) -> Any:
        """Preview or power off one instance; confirm defaults to false."""

        return _method(client_factory(), "power_off", "pro_power_off")(
            instance_uuid, confirm=confirm
        )

    @server.tool()
    def release(instance_uuid: str, confirm: bool = False) -> Any:
        """Preview or release one instance; confirm defaults to false."""

        return _method(client_factory(), "release_instance", "pro_release_instance")(
            instance_uuid, confirm=confirm
        )

    @server.tool()
    def save_image(
        instance_uuid: str,
        image_name: str,
        confirm: bool = False,
    ) -> Any:
        """Preview or save a stopped Pro system disk as a private image."""

        return _method(client_factory(), "save_image", "pro_save_image")(
            instance_uuid,
            image_name,
            confirm=confirm,
        )

    @server.tool()
    def expand_pro_disk(
        instance_uuid: str,
        required_free_gib: float,
        current_free_gib: float | None = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Preview price/eligibility, then preview or apply console-compatible Pro expansion."""

        client = client_factory()
        if not math.isfinite(required_free_gib) or required_free_gib <= 0:
            raise ValueError("required_free_gib must be finite and > 0")
        if current_free_gib is None:
            snapshot = _method(client, "pro_instance_snapshot", "instance_snapshot")(
                instance_uuid
            )
            usage = snapshot.get("usage_info") if isinstance(snapshot, Mapping) else None
            if not isinstance(usage, Mapping):
                hardware = getattr(client, "pro_hardware_snapshot", None)
                if callable(hardware):
                    snapshot = hardware(instance_uuid)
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
                    "snapshot lacks root filesystem usage; supply current_free_gib from preflight"
                )
            current_free_gib = max(0.0, (float(total) - float(used)) / 1024**3)
        if not math.isfinite(current_free_gib) or current_free_gib < 0:
            raise ValueError("current_free_gib must be finite and >= 0")
        change_size_gib = max(0, math.ceil(required_free_gib - current_free_gib))
        if change_size_gib == 0:
            return {
                "executed": False,
                "reason": "current root filesystem already meets required free space",
                "current_free_gib": current_free_gib,
                "required_free_gib": required_free_gib,
            }
        quote = _method(client, "pro_system_disk_expand_preview")(
            instance_uuid, change_size_gib=change_size_gib
        )
        try:
            result = _method(client, "pro_system_disk_expand")(
                instance_uuid,
                change_size_gib=change_size_gib,
                confirm=confirm,
            )
        except ConsoleSessionError as exc:
            if not confirm:
                raise
            return {
                "contract": "undocumented_console_compatibility",
                "confirmed": True,
                "executed": False,
                "outcome_unknown": True,
                "reason": str(exc),
                "next_action": "inspect the Pro snapshot before another preview",
                "price_and_eligibility_preview": quote,
                "current_free_gib": current_free_gib,
                "required_free_gib": required_free_gib,
                "incremental_change_size_gib": change_size_gib,
            }
        return {
            "contract": "undocumented_console_compatibility",
            "price_and_eligibility_preview": quote,
            "result": result,
            "confirmed": confirm,
            "current_free_gib": current_free_gib,
            "required_free_gib": required_free_gib,
            "incremental_change_size_gib": change_size_gib,
        }

    @server.tool()
    def stop_deployment(deployment_uuid: str, confirm: bool = False) -> Any:
        """Preview or stop one Elastic deployment; confirm defaults to false."""

        return _method(client_factory(), "enterprise_stop_deployment")(
            deployment_uuid,
            confirm=confirm,
        )

    @server.tool()
    def stop_container(
        container_uuid: str,
        decrease_one_replica_num: bool | None = None,
        no_cache: bool | None = None,
        cmd_before_shutdown: str | None = None,
        confirm: bool = False,
    ) -> Any:
        """Preview or stop one Elastic container; confirm defaults to false."""

        return _method(client_factory(), "enterprise_stop_container")(
            container_uuid,
            decrease_one_replica_num=decrease_one_replica_num,
            no_cache=no_cache,
            cmd_before_shutdown=cmd_before_shutdown,
            confirm=confirm,
        )

    @server.tool()
    def delete_deployment(deployment_uuid: str, confirm: bool = False) -> Any:
        """Preview or permanently delete an Elastic deployment."""

        return _method(client_factory(), "enterprise_delete_deployment")(
            deployment_uuid,
            confirm=confirm,
        )

    return server


# Some MCP hosts import ``mcp_server:mcp`` directly.  Keep that convention while
# preserving a clear lazy failure for installations that did not request the extra.
mcp = create_server() if FastMCP is not None else None


def main() -> None:
    if mcp is None:
        raise SystemExit(MCP_INSTALL_HINT)
    mcp.run()


if __name__ == "__main__":  # pragma: no cover
    main()


__all__ = ["MCP_INSTALL_HINT", "create_server", "main", "mcp"]
