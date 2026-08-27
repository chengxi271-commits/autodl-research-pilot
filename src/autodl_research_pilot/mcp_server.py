"""Optional MCP server exposing the same safe AutoDL operations as the CLI.

The MCP dependency is an extra so importing the base package remains lightweight.
Mutation tools default to previews and require ``confirm=true`` to execute.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping

from .autodl_api import AutoDLClient
from .config import load_offers, load_policy, load_project
from .live import apply_live_plan, discover_live_context, plan_live as schedule_live_plan
from .plans import apply_plan
from .scheduler import plan as schedule_plan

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
    offers = load_offers(offers_path)
    return schedule_plan(project, offers, policy, profile=profile)


def create_server(client_factory: Callable[[], Any] = AutoDLClient) -> Any:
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
    def snapshot(instance_uuid: str, reveal_secrets: bool = False) -> Any:
        """Read an instance connection snapshot, redacted unless explicitly revealed."""

        return _method(client_factory(), "instance_snapshot", "pro_instance_snapshot")(
            instance_uuid, reveal_secrets=reveal_secrets
        )

    @server.tool()
    def create_from_plan(
        plan_document: dict[str, Any] | None = None,
        plan_path: str | None = None,
        create_payload: dict[str, Any] | None = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Preview or create the rental in a plan; confirm defaults to false."""

        if plan_document is None and plan_path is None:
            raise ValueError("provide plan_document or plan_path")
        source: Mapping[str, Any] | str = (
            plan_document if plan_document is not None else str(Path(plan_path or ""))
        )
        return apply_plan(
            client_factory(),
            source,
            create_payload=create_payload,
            confirm=confirm,
        )

    @server.tool()
    def create_deployment_from_plan(
        plan_document: dict[str, Any] | None = None,
        plan_path: str | None = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Preview or create a frozen Elastic plan; confirm defaults to false."""

        if plan_document is None and plan_path is None:
            raise ValueError("provide plan_document or plan_path")
        source: Mapping[str, Any] | str = (
            plan_document if plan_document is not None else str(Path(plan_path or ""))
        )
        return apply_live_plan(client_factory(), source, confirm=confirm)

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
    def stop_deployment(deployment_uuid: str, confirm: bool = False) -> Any:
        """Preview or stop one Elastic deployment; confirm defaults to false."""

        return _method(client_factory(), "enterprise_stop_deployment")(
            deployment_uuid,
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
