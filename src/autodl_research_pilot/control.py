"""Explicit Pro control-plane selection with an opt-in console fallback."""

from __future__ import annotations

from typing import Any

from .autodl_api import AutoDLError
from .console_session import AutoDLConsoleSessionClient


class ProControlPlane:
    """Delegate Pro reads/lifecycle calls to Developer API or console compatibility.

    ``mode="auto"`` is still an explicit opt-in: a console client must be supplied
    with ``enabled=True``.  Elastic calls and unsupported Pro operations continue
    to use the documented Developer API through ``__getattr__``.
    """

    def __init__(
        self,
        developer: Any,
        *,
        console: AutoDLConsoleSessionClient | None = None,
        mode: str = "developer",
    ) -> None:
        if mode not in {"developer", "console", "auto"}:
            raise ValueError("control-plane mode must be developer, console, or auto")
        if mode in {"console", "auto"} and (
            console is None or console.enabled is not True
        ):
            raise ValueError("console and auto modes require an explicitly enabled console client")
        self.developer = developer
        self.console = console
        self.mode = mode
        self.last_backend: str | None = None
        self.last_fallback_reason: dict[str, Any] | None = None

    def __repr__(self) -> str:
        return (
            f"ProControlPlane(mode={self.mode!r}, console_enabled="
            f"{bool(self.console and self.console.enabled)!r})"
        )

    def __getattr__(self, name: str) -> Any:
        return getattr(self.developer, name)

    def _call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        if self.mode == "console":
            self.last_backend = "console_compatibility"
            return getattr(self.console, name)(*args, **kwargs)
        try:
            result = getattr(self.developer, name)(*args, **kwargs)
        except AutoDLError as exc:
            if self.mode != "auto" or exc.category not in {
                "auth",
                "permission",
                "contract",
                "request-shape",
            }:
                raise
            self.last_fallback_reason = exc.as_dict()
            self.last_backend = "console_compatibility"
            return getattr(self.console, name)(*args, **kwargs)
        self.last_backend = "developer_api"
        self.last_fallback_reason = None
        return result

    def pro_list_instances(self, page_index: int = 1, page_size: int = 10) -> Any:
        if self.mode == "developer":
            return self._call(
                "pro_list_instances", page_index=page_index, page_size=page_size
            )
        if self.mode == "console":
            self.last_backend = "console_compatibility"
            return self.console.pro_list_instances(page=page_index, size=page_size)
        try:
            result = self.developer.pro_list_instances(
                page_index=page_index, page_size=page_size
            )
        except AutoDLError as exc:
            if exc.category not in {"auth", "permission", "contract", "request-shape"}:
                raise
            self.last_fallback_reason = exc.as_dict()
            self.last_backend = "console_compatibility"
            return self.console.pro_list_instances(page=page_index, size=page_size)
        self.last_backend = "developer_api"
        self.last_fallback_reason = None
        return result

    list_instances = pro_list_instances

    def pro_instance_snapshot(
        self,
        instance_uuid: str,
        *,
        reveal_secrets: bool = False,
        include_credentials: bool | None = None,
    ) -> Any:
        if include_credentials is not None:
            reveal_secrets = include_credentials
        return self._call(
            "pro_instance_snapshot",
            instance_uuid,
            reveal_secrets=reveal_secrets,
        )

    instance_snapshot = pro_instance_snapshot

    def pro_instance_status(self, instance_uuid: str) -> Any:
        if self.mode == "console":
            snapshot = self.pro_instance_snapshot(instance_uuid)
            return snapshot.get("status") if isinstance(snapshot, dict) else None
        if self.mode == "auto":
            try:
                result = self.developer.pro_instance_status(instance_uuid)
            except AutoDLError as exc:
                if exc.category not in {"auth", "permission", "contract", "request-shape"}:
                    raise
                self.last_fallback_reason = exc.as_dict()
                self.last_backend = "console_compatibility"
                snapshot = self.console.pro_instance_snapshot(instance_uuid)
                return snapshot.get("status") if isinstance(snapshot, dict) else None
            self.last_backend = "developer_api"
            self.last_fallback_reason = None
            return result
        return self._call("pro_instance_status", instance_uuid)

    instance_status = pro_instance_status

    def pro_power_on(
        self,
        instance_uuid: str,
        *,
        start_command: str | None = None,
        confirm: bool = False,
    ) -> Any:
        if self.mode == "developer":
            self.last_backend = "developer_api"
            self.last_fallback_reason = None
            return self.developer.pro_power_on(
                instance_uuid, start_command=start_command, confirm=confirm
            )
        if self.mode == "console" and start_command is not None:
            raise ValueError("console compatibility power-on cannot set start_command")
        if self.mode == "console":
            return self._call("pro_power_on", instance_uuid, confirm=confirm)
        # A confirmed lifecycle request may have reached the provider even when
        # its response is lost or malformed.  Auto mode never sends a second
        # mutation through another control plane; inspect state first, then let
        # the human explicitly select console mode if another action is needed.
        self.last_backend = "developer_api"
        self.last_fallback_reason = None
        result = self.developer.pro_power_on(
            instance_uuid,
            start_command=start_command,
            confirm=confirm,
        )
        self.last_backend = "developer_api"
        self.last_fallback_reason = None
        return result

    power_on = pro_power_on

    def pro_power_off(self, instance_uuid: str, *, confirm: bool = False) -> Any:
        if self.mode == "console":
            self.last_backend = "console_compatibility"
            return self.console.pro_power_off(instance_uuid, confirm=confirm)
        self.last_backend = "developer_api"
        self.last_fallback_reason = None
        return self.developer.pro_power_off(instance_uuid, confirm=confirm)

    power_off = pro_power_off

    def _console_only(self) -> AutoDLConsoleSessionClient:
        if self.console is None or self.console.enabled is not True:
            raise ValueError(
                "this operation requires the explicitly enabled console compatibility control plane"
            )
        return self.console

    def pro_system_disk_expand_preview(
        self, instance_uuid: str, *, change_size_gib: int
    ) -> Any:
        self.last_backend = "console_compatibility"
        return self._console_only().pro_system_disk_expand_preview(
            instance_uuid, change_size_gib=change_size_gib
        )

    def pro_hardware_snapshot(self, instance_uuid: str) -> Any:
        self.last_backend = "console_compatibility"
        return self._console_only().pro_hardware_snapshot(instance_uuid)

    def pro_system_disk_expand(
        self,
        instance_uuid: str,
        *,
        change_size_gib: int,
        confirm: bool = False,
    ) -> Any:
        self.last_backend = "console_compatibility"
        return self._console_only().pro_system_disk_expand(
            instance_uuid,
            change_size_gib=change_size_gib,
            confirm=confirm,
        )

    def health(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "last_backend": self.last_backend,
            "last_fallback_reason": self.last_fallback_reason,
            "console_contract": (
                self.console.contract if self.console is not None else None
            ),
        }


__all__ = ["ProControlPlane"]
