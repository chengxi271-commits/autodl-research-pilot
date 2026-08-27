"""Command line interface for the human-in-the-loop AutoDL research pilot."""

from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import json
import os
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .autodl_api import AutoDLClient
from .config import load_offers, load_policy, load_project
from .live import apply_live_plan, discover_live_context, plan_live
from .plans import apply_plan, load_payload
from .scheduler import plan as schedule_plan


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


def _client(args: argparse.Namespace) -> AutoDLClient:
    kwargs: dict[str, Any] = {}
    for name in ("token", "base_url", "timeout"):
        value = getattr(args, name, None)
        if value is not None:
            kwargs[name] = value
    return AutoDLClient(**kwargs)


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
    offers = load_offers(args.offers)
    result = _run_scheduler(project, offers, args.profile, policy)
    if args.output:
        Path(args.output).write_text(render_json(result) + "\n", encoding="utf-8")
    return result


def _write_output(value: Any, output: str | None) -> None:
    if output:
        Path(output).write_text(render_json(value) + "\n", encoding="utf-8")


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
    return apply_live_plan(_client(args), args.plan, confirm=args.confirm)


def command_doctor(args: argparse.Namespace) -> Any:
    token_configured = bool(os.getenv("AUTODL_TOKEN"))
    result: dict[str, Any] = {
        "checks": {
            "autodl_token": {
                "ok": token_configured,
                "source": "environment" if token_configured else "missing",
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
    }
    if args.live:
        if not token_configured:
            result["live"] = {"ok": False, "reason": "AUTODL_TOKEN is missing"}
        else:
            wallet = _method(_client(args), "wallet_balance")()
            result["live"] = {"ok": True, "wallet": wallet}
    return result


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
            args.instance_uuid, reveal_secrets=args.reveal_secrets
        )
    raise ValueError(f"unknown api command: {args.api_command}")


def command_apply_plan(args: argparse.Namespace) -> Any:
    payload = load_payload(args.create_payload) if args.create_payload else None
    plan_file = args.plan_option or args.plan_file
    if not plan_file:
        raise ValueError("apply-plan requires --plan PLAN.json")
    return apply_plan(
        _client(args),
        plan_file,
        create_payload=payload,
        confirm=args.confirm,
    )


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
    _add_confirmation(apply_live)
    apply_live.set_defaults(handler=command_apply_live_plan)

    doctor = sub.add_parser("doctor", help="check local configuration")
    doctor.add_argument(
        "--live",
        action="store_true",
        help="also make the read-only wallet request",
    )
    doctor.set_defaults(handler=command_doctor)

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
    snapshot.add_argument(
        "--reveal-secrets",
        action="store_true",
        help="include secret connection fields in output",
    )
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

    deployment_stop = sub.add_parser(
        "deployment-stop", help="preview or stop an Elastic deployment"
    )
    deployment_stop.add_argument("deployment_uuid")
    _add_confirmation(deployment_stop)
    deployment_stop.set_defaults(handler=command_deployment_stop)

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
        emit_json(payload, stream=sys.stderr)
        return 2 if isinstance(exc, CliUsageError) else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
