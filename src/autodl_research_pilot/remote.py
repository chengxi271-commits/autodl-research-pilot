"""One-shot, agentless runtime inspection for an allocated AutoDL worker.

The provider control plane is used only to obtain an SSH connection snapshot in
memory.  Inspection then runs a fixed, bounded set of probes over SSH; this
module intentionally provides no generic remote-command or long-running watch
interface.
"""

from __future__ import annotations

import base64
import csv
import importlib
import json
import math
import os
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Any, Protocol
from urllib.parse import urlsplit

from .redaction import REDACTED, redact_text


DEFAULT_COMMAND_TIMEOUT_SECONDS = 20.0
DEFAULT_REMOTE_PATHS = (
    ("root", "/"),
    ("data", "/root/autodl-tmp"),
    ("shared_fs", "/root/autodl-fs"),
)
PYTHON_CANDIDATES = (
    "python3",
    "python",
    "/opt/conda/bin/python",
    "/root/miniconda3/bin/python",
    "/root/anaconda3/bin/python",
    "/usr/local/bin/python3",
    "/usr/bin/python3",
)


class RemoteInspectionError(RuntimeError):
    """A public, credential-safe connection or inspection failure."""


@dataclass(frozen=True, slots=True, repr=False)
class SSHConnection:
    """An in-memory SSH endpoint whose password is excluded from repr/output."""

    host: str
    port: int
    username: str = "root"
    password: str = field(default="", repr=False)
    source: str = "unknown"
    resource_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.host, str) or not self.host.strip():
            raise ValueError("SSH host must be a non-empty string")
        if isinstance(self.port, bool) or not isinstance(self.port, int) or not 1 <= self.port <= 65535:
            raise ValueError("SSH port must be an integer from 1 to 65535")
        if not isinstance(self.username, str) or not self.username.strip():
            raise ValueError("SSH username must be a non-empty string")
        if not isinstance(self.password, str) or not self.password:
            raise ValueError("SSH password must be a non-empty string")

    def __repr__(self) -> str:
        return (
            f"SSHConnection(host={self.host!r}, port={self.port!r}, "
            f"username={self.username!r}, password={REDACTED!r}, "
            f"source={self.source!r}, resource_id={self.resource_id!r})"
        )

    def public(self) -> dict[str, Any]:
        """Return connection identity without authentication material."""

        return {
            "host": self.host,
            "port": self.port,
            "username": self.username,
            "source": self.source,
            "resource_id": self.resource_id,
            "credentials_persisted": False,
        }


class RemoteSession(Protocol):
    def run(self, command: str, *, timeout: float | None = None) -> str: ...

    def close(self) -> None: ...


SessionFactory = Callable[[SSHConnection], RemoteSession]


def _mapping_password(value: Mapping[str, Any], inherited: str | None) -> str | None:
    for key in ("root_password", "ssh_password", "password"):
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate:
            return candidate
    return inherited


def _mapping_id(value: Mapping[str, Any], inherited: str | None) -> str | None:
    for key in (
        "container_uuid",
        "deployment_container_uuid",
        "instance_uuid",
        "uuid",
        "id",
    ):
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate:
            return candidate
    return inherited


def _walk_mappings(
    value: Any,
    *,
    password: str | None = None,
    resource_id: str | None = None,
) -> list[tuple[Mapping[str, Any], str | None, str | None]]:
    rows: list[tuple[Mapping[str, Any], str | None, str | None]] = []
    if isinstance(value, Mapping):
        current_password = _mapping_password(value, password)
        current_id = _mapping_id(value, resource_id)
        rows.append((value, current_password, current_id))
        for child in value.values():
            rows.extend(
                _walk_mappings(
                    child,
                    password=current_password,
                    resource_id=current_id,
                )
            )
    elif isinstance(value, (list, tuple)):
        for child in value:
            rows.extend(_walk_mappings(child, password=password, resource_id=resource_id))
    return rows


def _parse_ssh_command(command: str) -> tuple[str, int, str] | None:
    try:
        words = shlex.split(command, posix=True)
    except ValueError:
        return None
    if not words or PurePosixPath(words[0]).name not in {"ssh", "ssh.exe"}:
        return None
    port = 22
    target: str | None = None
    index = 1
    while index < len(words):
        word = words[index]
        if word == "-p" and index + 1 < len(words):
            try:
                port = int(words[index + 1])
            except ValueError:
                return None
            index += 2
            continue
        if word.startswith("-p") and len(word) > 2:
            try:
                port = int(word[2:])
            except ValueError:
                return None
            index += 1
            continue
        if word.startswith("-"):
            # Common SSH options with a separate value.  Their values are not
            # mistaken for the destination host.
            index += 2 if word in {"-i", "-l", "-o", "-F", "-J"} and index + 1 < len(words) else 1
            continue
        target = word
        index += 1
    if target is None or not 1 <= port <= 65535:
        return None
    username, separator, host = target.rpartition("@")
    if not separator:
        username, host = "root", target
    if not username or not host:
        return None
    return host, port, username


def _connection_candidates(payload: Any, *, source: str) -> list[SSHConnection]:
    candidates: list[SSHConnection] = []
    seen: set[tuple[str, int, str, str | None]] = set()
    for row, password, resource_id in _walk_mappings(payload):
        if not password:
            continue
        host: str | None = None
        port: int | None = None
        username = str(row.get("ssh_username") or row.get("username") or "root")
        for key in ("proxy_host", "ssh_host", "host", "domain"):
            value = row.get(key)
            if isinstance(value, str) and value.strip():
                host = value.strip()
                break
        for key in ("ssh_port", "proxy_port", "port"):
            value = row.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                port = value
                break
            if isinstance(value, str) and value.isdigit():
                port = int(value)
                break
        command = row.get("ssh_command")
        parsed = _parse_ssh_command(command) if isinstance(command, str) else None
        if parsed is not None:
            command_host, command_port, command_user = parsed
            host = host or command_host
            port = port or command_port
            if username == "root":
                username = command_user
        if host is None or port is None or not 1 <= port <= 65535:
            continue
        identity = (host, port, username, resource_id)
        if identity in seen:
            continue
        seen.add(identity)
        candidates.append(
            SSHConnection(
                host=host,
                port=port,
                username=username,
                password=password,
                source=source,
                resource_id=resource_id,
            )
        )
    return candidates


def connection_from_payload(
    payload: Any,
    *,
    source: str,
    resource_id: str | None = None,
) -> SSHConnection:
    """Extract exactly one password-backed SSH endpoint from a raw snapshot."""

    candidates = _connection_candidates(payload, source=source)
    if resource_id is not None:
        candidates = [candidate for candidate in candidates if candidate.resource_id == resource_id]
    if len(candidates) != 1:
        raise RemoteInspectionError(
            "provider response did not yield exactly one usable SSH endpoint"
        )
    return candidates[0]


def connection_from_developer_pro(client: Any, instance_uuid: str) -> SSHConnection:
    """Resolve a Pro snapshot through the selected control plane, in memory."""

    if not isinstance(instance_uuid, str) or not instance_uuid.strip():
        raise ValueError("instance_uuid must be a non-empty string")
    raw = client.pro_instance_snapshot(instance_uuid.strip(), reveal_secrets=True)
    backend = getattr(client, "last_backend", None) or "developer_api"
    try:
        connection = connection_from_payload(
            raw,
            source=f"{backend}:pro_snapshot",
        )
        if (
            connection.resource_id is not None
            and connection.resource_id != instance_uuid.strip()
        ):
            raise RemoteInspectionError(
                "Pro snapshot returned an SSH endpoint for another resource"
            )
        return replace(connection, resource_id=instance_uuid.strip())
    finally:
        del raw


def connection_from_elastic_containers(
    client: Any,
    payload: Mapping[str, Any],
    *,
    container_uuid: str | None = None,
) -> SSHConnection:
    """Resolve one Elastic container list row with in-memory credentials."""

    raw = client.enterprise_list_containers(dict(payload), reveal_secrets=True)
    try:
        return connection_from_payload(
            raw,
            source="elastic_container_list",
            resource_id=container_uuid,
        )
    finally:
        del raw


class ParamikoSession:
    """Paramiko-backed session; importing Paramiko is deferred until use."""

    def __init__(self, connection: SSHConnection, *, timeout: float = 20.0) -> None:
        if timeout <= 0:
            raise ValueError("SSH timeout must be positive")
        try:
            paramiko = importlib.import_module("paramiko")
        except ImportError:
            raise RemoteInspectionError(
                "Paramiko is required for live SSH inspection"
            ) from None
        client = paramiko.SSHClient()
        # AutoDL proxy endpoints are ephemeral.  This policy is in-memory and
        # Paramiko is not asked to write a known-hosts file.
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname=connection.host,
                port=connection.port,
                username=connection.username,
                password=connection.password,
                timeout=timeout,
                banner_timeout=timeout,
                auth_timeout=timeout,
                look_for_keys=False,
                allow_agent=False,
            )
        except Exception as exc:
            client.close()
            safe = redact_text(exc, secrets=(connection.password,))
            raise RemoteInspectionError(
                f"SSH connection failed ({type(exc).__name__}): {safe}"
            ) from None
        self._client = client
        self._password = connection.password

    def run(self, command: str, *, timeout: float | None = None) -> str:
        try:
            _stdin, stdout, stderr = self._client.exec_command(command, timeout=timeout)
            status = stdout.channel.recv_exit_status()
            output = stdout.read().decode("utf-8", errors="replace")
            error = stderr.read().decode("utf-8", errors="replace")
        except Exception as exc:
            safe = redact_text(exc, secrets=(self._password,))
            raise RemoteInspectionError(
                f"remote inspection transport failed ({type(exc).__name__}): {safe}"
            ) from None
        output = output.replace(self._password, REDACTED)
        error = error.replace(self._password, REDACTED)
        if status != 0:
            detail = (error.strip().splitlines() or output.strip().splitlines() or ["no diagnostic"])[-1]
            raise RemoteInspectionError(
                f"remote inspection command exited {status}: {detail[:300]}"
            )
        return output

    def close(self) -> None:
        self._password = ""
        self._client.close()


def default_session_factory(connection: SSHConnection) -> RemoteSession:
    return ParamikoSession(connection)


_PYTHON_DISCOVERY_COMMAND = (
    "for p in "
    + " ".join(shlex.quote(candidate) for candidate in PYTHON_CANDIDATES)
    + "; do if command -v \"$p\" >/dev/null 2>&1 && test -x \"$(command -v \"$p\")\"; "
    "then command -v \"$p\"; exit 0; fi; done; printf 'NONE\\n'"
)


_PYTHON_METRICS_SCRIPT = r'''
import base64,json,os,sys,urllib.request
spec=json.loads(base64.urlsafe_b64decode(sys.argv[1].encode()).decode())
def read(path):
 try: return open(path,encoding='ascii').read().strip()
 except Exception: return None
def number(value):
 try: return int(value)
 except Exception: return None
def cpu_limit():
 value=read('/sys/fs/cgroup/cpu.max')
 if value and value != 'max':
  parts=value.split()
  if len(parts)==2 and number(parts[0]) is not None and number(parts[1]): return number(parts[0])/number(parts[1])
 quota=number(read('/sys/fs/cgroup/cpu/cpu.cfs_quota_us')); period=number(read('/sys/fs/cgroup/cpu/cpu.cfs_period_us'))
 return quota/period if quota is not None and quota>0 and period else None
def memory_limit(host):
 for path in ('/sys/fs/cgroup/memory.max','/sys/fs/cgroup/memory/memory.limit_in_bytes'):
  value=read(path)
  if value and value != 'max':
   limit=number(value)
   if limit is not None and limit>0 and (host is None or limit < host*16): return limit
 return None
def memory_current():
 for path in ('/sys/fs/cgroup/memory.current','/sys/fs/cgroup/memory/memory.usage_in_bytes'):
  value=number(read(path))
  if value is not None and value>=0: return value
 return None
def meminfo():
 out={}
 try:
  for line in open('/proc/meminfo',encoding='ascii'):
   key,_,rest=line.partition(':')
   if key in {'MemTotal','MemAvailable'}:
    out[key]=int(rest.split()[0])*1024
 except Exception: pass
 return out
loads=[]
try: loads=list(os.getloadavg())
except Exception: pass
m=meminfo()
try: affinity=len(os.sched_getaffinity(0))
except Exception: affinity=None
logical=os.cpu_count(); host_cpu=min(logical,affinity) if logical and affinity else logical or affinity; cpu_cap=cpu_limit(); effective_cpu=min(float(host_cpu),cpu_cap) if host_cpu and cpu_cap else host_cpu or cpu_cap
host_mem=m.get('MemTotal'); host_available=m.get('MemAvailable'); mem_cap=memory_limit(host_mem); mem_current=memory_current(); effective_mem=min(host_mem,mem_cap) if host_mem and mem_cap else host_mem or mem_cap; cgroup_available=max(mem_cap-mem_current,0) if mem_cap is not None and mem_current is not None else None; effective_available=min(host_available,cgroup_available) if host_available is not None and cgroup_available is not None else host_available if cgroup_available is None else cgroup_available
payload={'cpu':{'logical_count':logical,'affinity_cores':affinity,'cgroup_limit_cores':cpu_cap,'effective_cores':effective_cpu},'load':{'one':loads[0] if len(loads)>0 else None,'five':loads[1] if len(loads)>1 else None,'fifteen':loads[2] if len(loads)>2 else None},'memory':{'host_total_bytes':host_mem,'cgroup_limit_bytes':mem_cap,'cgroup_current_bytes':mem_current,'total_bytes':effective_mem,'available_bytes':effective_available},'filesystems':[],'gpus':[],'autopanel':None}
for item in spec:
 p=item['path']; probe=p
 while not os.path.exists(probe) and probe != '/': probe=os.path.dirname(probe) or '/'
 row={'label':item['label'],'path':p,'exists':os.path.exists(p),'is_dir':os.path.isdir(p),'probe_path':probe}
 try:
  s=os.statvfs(probe); row.update(total_bytes=s.f_blocks*s.f_frsize,free_bytes=s.f_bavail*s.f_frsize,inodes_total=s.f_files,inodes_free=s.f_favail,device_id=os.stat(probe).st_dev)
 except Exception: pass
 payload['filesystems'].append(row)
try:
 with urllib.request.urlopen('http://127.0.0.1:2022/autopanel/v1/api/monitor/current',timeout=2) as response:
  body=json.loads(response.read().decode())
  data=body.get('data') if isinstance(body,dict) else None
  if isinstance(data,dict):
   payload['autopanel']={'cpu_usage_percent':data.get('cpu_usage'),'memory_usage_mib':data.get('memory_usage'),'gpu_list':data.get('gpu_list',[])}
   payload['cpu']['usage_percent']=data.get('cpu_usage')
except Exception: pass
try:
 import pynvml
 pynvml.nvmlInit()
 try:
  for i in range(pynvml.nvmlDeviceGetCount()):
   h=pynvml.nvmlDeviceGetHandleByIndex(i); mem=pynvml.nvmlDeviceGetMemoryInfo(h); util=pynvml.nvmlDeviceGetUtilizationRates(h)
   name=pynvml.nvmlDeviceGetName(h); name=name.decode(errors='replace') if isinstance(name,bytes) else str(name)
   row={'index':i,'name':name,'memory_total_bytes':int(mem.total),'memory_used_bytes':int(mem.used),'utilization_gpu_percent':float(util.gpu),'source':'pynvml'}
   try: row['power_watts']=pynvml.nvmlDeviceGetPowerUsage(h)/1000.0
   except Exception: row['power_watts']=None
   try: row['temperature_c']=float(pynvml.nvmlDeviceGetTemperature(h,pynvml.NVML_TEMPERATURE_GPU))
   except Exception: row['temperature_c']=None
   payload['gpus'].append(row)
 finally: pynvml.nvmlShutdown()
except Exception: pass
if not payload['gpus'] and isinstance(payload.get('autopanel'),dict):
 for gm in payload['autopanel'].get('gpu_list',[]):
  if isinstance(gm,dict): payload['gpus'].append({'index':gm.get('index'),'memory_used_bytes':int(gm.get('memory_used',0)*1024**2) if isinstance(gm.get('memory_used'),(int,float)) else None,'utilization_gpu_percent':gm.get('utilization'),'power_watts':None,'temperature_c':None,'source':'autopanel'})
print(json.dumps(payload,separators=(',',':')))
'''.strip()


def _clean_remote_path(value: str) -> str:
    if not isinstance(value, str) or not value.startswith("/"):
        raise ValueError("remote inspection paths must be absolute")
    if any(character in value for character in ("\x00", "\r", "\n")):
        raise ValueError("remote inspection path contains a forbidden character")
    if len(value) > 1024:
        raise ValueError("remote inspection path is too long")
    return value.rstrip("/") or "/"


def _path_spec(
    expected_workdir: str | None,
    extra_paths: Sequence[tuple[str, str]],
) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for label, path in (*DEFAULT_REMOTE_PATHS, *tuple(extra_paths)):
        clean = _clean_remote_path(path)
        if clean not in seen:
            items.append({"label": str(label), "path": clean})
            seen.add(clean)
    if expected_workdir is not None:
        clean = _clean_remote_path(expected_workdir)
        if clean not in seen:
            items.append({"label": "workdir", "path": clean})
    return items


def _python_metrics_command(python: str, paths: Sequence[Mapping[str, str]]) -> str:
    encoded = base64.urlsafe_b64encode(
        json.dumps(list(paths), separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    return f"{shlex.quote(python)} -c {shlex.quote(_PYTHON_METRICS_SCRIPT)} {shlex.quote(encoded)}"


def _parse_python_metrics(output: str) -> dict[str, Any]:
    try:
        value = json.loads(output.strip())
    except json.JSONDecodeError as exc:
        raise RemoteInspectionError("container Python metrics returned invalid JSON") from exc
    if not isinstance(value, Mapping):
        raise RemoteInspectionError("container Python metrics returned a non-object")
    return dict(value)


_SHELL_SYSTEM_COMMAND = (
    "LC_ALL=C; "
    "printf 'logical_count='; getconf _NPROCESSORS_ONLN 2>/dev/null || printf '0\\n'; "
    "printf 'affinity_cores='; nproc 2>/dev/null || printf '0\\n'; "
    "if test -r /sys/fs/cgroup/cpu.max; then read q p < /sys/fs/cgroup/cpu.max; "
    "printf 'cpu_quota=%s\\ncpu_period=%s\\n' \"$q\" \"$p\"; fi; "
    "if test -r /sys/fs/cgroup/cpu/cpu.cfs_quota_us; then "
    "printf 'cpu_quota_v1='; cat /sys/fs/cgroup/cpu/cpu.cfs_quota_us; "
    "printf 'cpu_period_v1='; cat /sys/fs/cgroup/cpu/cpu.cfs_period_us; fi; "
    "if test -r /sys/fs/cgroup/memory.max; then printf 'memory_limit='; "
    "cat /sys/fs/cgroup/memory.max; printf 'memory_current='; "
    "cat /sys/fs/cgroup/memory.current; fi; "
    "if test -r /sys/fs/cgroup/memory/memory.limit_in_bytes; then "
    "printf 'memory_limit_v1='; cat /sys/fs/cgroup/memory/memory.limit_in_bytes; "
    "printf 'memory_current_v1='; cat /sys/fs/cgroup/memory/memory.usage_in_bytes; fi; "
    "awk '{print \"load_one=\"$1\"\\nload_five=\"$2\"\\nload_fifteen=\"$3}' "
    "/proc/loadavg 2>/dev/null; "
    "awk '/^MemTotal:/ {printf \"host_memory_total_bytes=%.0f\\n\",$2*1024} "
    "/^MemAvailable:/ {printf \"host_memory_available_bytes=%.0f\\n\",$2*1024}' "
    "/proc/meminfo 2>/dev/null"
)


def _parse_key_values(output: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in output.splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip():
            values[key.strip()] = value.strip()
    return values


def _number(value: Any, *, integer: bool = False) -> int | float | None:
    if value is None:
        return None
    try:
        number = float(str(value).strip())
    except ValueError:
        return None
    if not math.isfinite(number):
        return None
    return int(number) if integer else number


def _shell_system_metrics(session: RemoteSession, timeout: float) -> dict[str, Any]:
    values = _parse_key_values(session.run(_SHELL_SYSTEM_COMMAND, timeout=timeout))
    logical = _number(values.get("logical_count"), integer=True)
    affinity = _number(values.get("affinity_cores"), integer=True)
    quota = _number(values.get("cpu_quota"))
    period = _number(values.get("cpu_period"))
    if quota is None or quota < 0 or not period:
        quota = _number(values.get("cpu_quota_v1"))
        period = _number(values.get("cpu_period_v1"))
    cpu_limit = quota / period if quota is not None and quota > 0 and period else None
    cpu_candidates = [
        float(value)
        for value in (logical, affinity, cpu_limit)
        if isinstance(value, (int, float)) and value > 0
    ]
    effective_cpu = min(cpu_candidates) if cpu_candidates else None
    host_total = _number(values.get("host_memory_total_bytes"), integer=True)
    host_available = _number(values.get("host_memory_available_bytes"), integer=True)
    memory_limit = _number(values.get("memory_limit"), integer=True)
    memory_current = _number(values.get("memory_current"), integer=True)
    if memory_limit is None or memory_limit <= 0:
        memory_limit = _number(values.get("memory_limit_v1"), integer=True)
        memory_current = _number(values.get("memory_current_v1"), integer=True)
    if memory_limit is not None and host_total is not None and memory_limit >= host_total * 16:
        memory_limit = None
        memory_current = None
    effective_total = (
        min(host_total, memory_limit)
        if host_total and memory_limit
        else host_total or memory_limit
    )
    cgroup_available = (
        max(0, memory_limit - memory_current)
        if memory_limit is not None and memory_current is not None
        else None
    )
    effective_available = (
        min(host_available, cgroup_available)
        if host_available is not None and cgroup_available is not None
        else host_available if cgroup_available is None else cgroup_available
    )
    return {
        "cpu": {
            "logical_count": logical,
            "affinity_cores": affinity,
            "cgroup_limit_cores": cpu_limit,
            "effective_cores": effective_cpu,
        },
        "load": {
            "one": _number(values.get("load_one")),
            "five": _number(values.get("load_five")),
            "fifteen": _number(values.get("load_fifteen")),
        },
        "memory": {
            "host_total_bytes": host_total,
            "cgroup_limit_bytes": memory_limit,
            "cgroup_current_bytes": memory_current,
            "total_bytes": effective_total,
            "available_bytes": effective_available,
        },
    }


def _shell_filesystem(
    session: RemoteSession,
    item: Mapping[str, str],
    timeout: float,
) -> dict[str, Any]:
    path = _clean_remote_path(item["path"])
    quoted = shlex.quote(path)
    command = (
        f"LC_ALL=C; target={quoted}; probe=$target; "
        "while ! test -e \"$probe\" && test \"$probe\" != /; do "
        "probe=$(dirname -- \"$probe\"); done; "
        "if test -d \"$target\"; then printf 'kind=directory\\n'; "
        "elif test -e \"$target\"; then printf 'kind=other\\n'; "
        "else printf 'kind=missing\\n'; fi; "
        "printf 'probe_path=%s\\n' \"$probe\"; "
        "printf 'device_id='; stat -c %d -- \"$probe\" 2>/dev/null || printf '\\n'; "
        "df -P -B1 -- \"$probe\" 2>/dev/null | tail -n 1 | "
        "awk '{print \"total_bytes=\"$2\"\\nfree_bytes=\"$4}'; "
        "df -P -i -- \"$probe\" 2>/dev/null | tail -n 1 | "
        "awk '{print \"inodes_total=\"$2\"\\ninodes_free=\"$4}'"
    )
    values = _parse_key_values(session.run(command, timeout=timeout))
    return {
        "label": item["label"],
        "path": path,
        "exists": values.get("kind") in {"directory", "other"},
        "is_dir": values.get("kind") == "directory",
        "probe_path": values.get("probe_path"),
        "device_id": _number(values.get("device_id"), integer=True),
        "total_bytes": _number(values.get("total_bytes"), integer=True),
        "free_bytes": _number(values.get("free_bytes"), integer=True),
        "inodes_total": _number(values.get("inodes_total"), integer=True),
        "inodes_free": _number(values.get("inodes_free"), integer=True),
    }


_NVIDIA_QUERY_FULL = (
    "nvidia-smi --query-gpu=index,name,memory.total,memory.used,utilization.gpu,"
    "power.draw,temperature.gpu --format=csv,noheader,nounits"
)
_NVIDIA_QUERY_BASIC = (
    "nvidia-smi --query-gpu=index,name,memory.total,memory.used,utilization.gpu "
    "--format=csv,noheader,nounits"
)


def _parse_gpu_csv(output: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for values in csv.reader(line for line in output.splitlines() if line.strip()):
        values = [value.strip() for value in values]
        if len(values) not in {5, 7}:
            continue
        index = _number(values[0], integer=True)
        total_mib = _number(values[2])
        used_mib = _number(values[3])
        utilization = _number(values[4])
        if index is None or total_mib is None or used_mib is None:
            continue
        row: dict[str, Any] = {
            "index": index,
            "name": values[1],
            "memory_total_bytes": int(total_mib * 1024**2),
            "memory_used_bytes": int(used_mib * 1024**2),
            "utilization_gpu_percent": utilization,
            "power_watts": _number(values[5]) if len(values) == 7 else None,
            "temperature_c": _number(values[6]) if len(values) == 7 else None,
            "source": "nvidia-smi",
        }
        rows.append(row)
    return rows


def _nvidia_metrics(session: RemoteSession, timeout: float) -> list[dict[str, Any]]:
    try:
        output = session.run(_NVIDIA_QUERY_FULL, timeout=timeout)
    except (RemoteInspectionError, RuntimeError):
        try:
            output = session.run(_NVIDIA_QUERY_BASIC, timeout=timeout)
        except (RemoteInspectionError, RuntimeError):
            return []
    return _parse_gpu_csv(output)


def _safe_network_url(url: str) -> tuple[str, str]:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("network probe URL must be credential-free HTTPS without query or fragment")
    public_origin = f"https://{parsed.hostname}"
    if parsed.port is not None:
        public_origin += f":{parsed.port}"
    return url, public_origin


def _network_probe(
    session: RemoteSession,
    url: str,
    *,
    timeout_seconds: int,
    turbo: bool = False,
) -> dict[str, Any]:
    target, public_origin = _safe_network_url(url)
    marker = "__AUTODL_PILOT_NETWORK__"
    curl_command = (
        "curl --fail --location --silent --show-error --connect-timeout 5 "
        f"--max-time {timeout_seconds} --max-filesize 1048576 "
        "--range 0-1048575 --output /dev/null "
        f"--write-out '{marker}%{{http_code}}\\t%{{size_download}}\\t"
        f"%{{speed_download}}\\t%{{time_total}}' -- {shlex.quote(target)}"
    )
    command = (
        "bash -lc "
        + shlex.quote(
            "source /etc/network_turbo >/dev/null 2>&1 && " + curl_command
        )
        if turbo
        else curl_command
    )
    route = "network_turbo" if turbo else "direct"
    try:
        output = session.run(command, timeout=timeout_seconds + 5)
    except (RemoteInspectionError, RuntimeError) as exc:
        return {
            "enabled": True,
            "ok": False,
            "origin": public_origin,
            "route": route,
            "error": type(exc).__name__,
        }
    _, separator, metrics = output.rpartition(marker)
    fields = metrics.strip().split("\t") if separator else []
    if len(fields) != 4:
        return {
            "enabled": True,
            "ok": False,
            "origin": public_origin,
            "route": route,
            "error": "invalid_metrics",
        }
    status = _number(fields[0], integer=True)
    downloaded = _number(fields[1], integer=True)
    speed = _number(fields[2])
    elapsed = _number(fields[3])
    return {
        "enabled": True,
        "ok": status in {200, 206} and bool(downloaded and downloaded > 0),
        "origin": public_origin,
        "route": route,
        "http_status": status,
        "bytes_received": downloaded,
        "bytes_per_second": speed,
        "elapsed_seconds": elapsed,
    }


def _network_routes(
    session: RemoteSession,
    url: str,
    *,
    timeout_seconds: int,
) -> dict[str, Any]:
    direct = _network_probe(session, url, timeout_seconds=timeout_seconds)
    hostname = urlsplit(url).hostname or ""
    routes = {"direct": direct}
    if (
        hostname == "huggingface.co"
        or hostname.endswith(".huggingface.co")
        or hostname in {"github.com", "raw.githubusercontent.com"}
    ):
        routes["network_turbo"] = _network_probe(
            session,
            url,
            timeout_seconds=timeout_seconds,
            turbo=True,
        )
    usable = [value for value in routes.values() if value.get("ok") is True]
    selected = max(
        usable,
        key=lambda value: float(value.get("bytes_per_second") or 0),
        default=direct,
    )
    return {
        **selected,
        "routes": routes,
        "selected_route": selected.get("route"),
        "scope": "one probe command; proxy variables are not persisted",
    }


def inspect_runtime(
    target: SSHConnection | Any,
    kind: str | None = None,
    resource_uuid: str | None = None,
    *,
    container_uuid: str | None = None,
    network: bool = False,
    expected_workdir: str | None = None,
    required_free_bytes: int | None = 0,
    extra_paths: Sequence[tuple[str, str]] = (),
    network_probe_url: str | None = None,
    network_probe_urls: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
    required_network_sources: Sequence[str] = (),
    network_probe_seconds: int = 10,
    session_factory: SessionFactory = default_session_factory,
    command_timeout_seconds: float = DEFAULT_COMMAND_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Run one bounded runtime inspection and return only sanitized metrics.

    Capacity admission uses the actual available bytes on the filesystem that
    contains ``expected_workdir`` (or ``/`` when no workdir is supplied).  A
    provider's nominal disk size is intentionally not consulted.
    """

    if not isinstance(network, bool):
        raise ValueError("network must be boolean")
    if required_free_bytes is None:
        required_free_bytes = 0
    if isinstance(required_free_bytes, bool) or not isinstance(required_free_bytes, int) or required_free_bytes < 0:
        raise ValueError("required_free_bytes must be a nonnegative integer")
    if not 1 <= network_probe_seconds <= 30:
        raise ValueError("network_probe_seconds must be from 1 to 30")
    if not 1 <= command_timeout_seconds <= 60:
        raise ValueError("command_timeout_seconds must be from 1 to 60")
    if isinstance(target, SSHConnection):
        if kind is not None or resource_uuid is not None or container_uuid is not None:
            raise ValueError("kind/resource identifiers are used only with a provider client")
        connection = target
    else:
        if not isinstance(kind, str) or not isinstance(resource_uuid, str) or not resource_uuid:
            raise ValueError("provider inspection requires kind and resource_uuid")
        normalized_kind = kind.strip().lower().replace("-", "_")
        if normalized_kind in {"pro", "pro_api", "instance"}:
            connection = connection_from_developer_pro(target, resource_uuid)
        elif normalized_kind in {"elastic", "elastic_container", "deployment"}:
            request: dict[str, Any] = {
                "deployment_uuid": resource_uuid,
                "released": False,
                "page_index": 1,
                "page_size": 100,
            }
            if container_uuid is not None:
                request["container_uuid"] = container_uuid
            connection = connection_from_elastic_containers(
                target,
                request,
                container_uuid=container_uuid,
            )
        else:
            raise ValueError("kind must be pro or elastic")

    paths = _path_spec(expected_workdir, extra_paths)
    if network_probe_url is not None and network_probe_urls is not None:
        raise ValueError("provide network_probe_url or network_probe_urls, not both")
    network_targets: dict[str, str] = {}
    multiple_network_targets = network_probe_urls is not None
    if network_probe_urls is not None:
        if isinstance(network_probe_urls, Mapping):
            raw_targets = list(network_probe_urls.items())
        elif isinstance(network_probe_urls, Sequence) and not isinstance(
            network_probe_urls, (str, bytes)
        ):
            raw_targets = list(network_probe_urls)
        else:
            raise ValueError("network_probe_urls must map source names to URLs")
        if len(raw_targets) > 8:
            raise ValueError("network_probe_urls supports at most 8 bounded source probes")
        for item in raw_targets:
            if not isinstance(item, Sequence) or isinstance(item, (str, bytes)) or len(item) != 2:
                raise ValueError("network_probe_urls entries must be (source, URL) pairs")
            source, url = item
            if not isinstance(source, str) or not source.strip():
                raise ValueError("network probe source names must be non-empty strings")
            if not isinstance(url, str):
                raise ValueError("network probe URLs must be strings")
            source = source.strip()
            if source in network_targets:
                raise ValueError("network probe source names must be unique")
            _safe_network_url(url)
            network_targets[source] = url
    elif network_probe_url is not None:
        _safe_network_url(network_probe_url)
        network_targets["default"] = network_probe_url
    if isinstance(required_network_sources, (str, bytes)):
        raise ValueError("required_network_sources must be a sequence of source names")
    checked_required_sources: list[str] = []
    for source in required_network_sources:
        if not isinstance(source, str) or not source.strip():
            raise ValueError("required network source names must be non-empty strings")
        checked_required_sources.append(source.strip())
    if len(checked_required_sources) != len(set(checked_required_sources)):
        raise ValueError("required network source names must be unique")
    missing_network_sources = [
        source for source in checked_required_sources if source not in network_targets
    ]

    session: RemoteSession | None = None
    try:
        session = session_factory(connection)
        python_output = session.run(_PYTHON_DISCOVERY_COMMAND, timeout=command_timeout_seconds).strip()
        python = None if not python_output or python_output.splitlines()[-1] == "NONE" else python_output.splitlines()[-1]
        metrics: dict[str, Any]
        python_metrics_ok = False
        if python is not None:
            try:
                metrics = _parse_python_metrics(
                    session.run(
                        _python_metrics_command(python, paths),
                        timeout=command_timeout_seconds,
                    )
                )
                python_metrics_ok = True
            except (RemoteInspectionError, RuntimeError, ValueError):
                metrics = _shell_system_metrics(session, command_timeout_seconds)
        else:
            metrics = _shell_system_metrics(session, command_timeout_seconds)

        if not python_metrics_ok:
            metrics["filesystems"] = [
                _shell_filesystem(session, item, command_timeout_seconds)
                for item in paths
            ]
            metrics["gpus"] = []
        gpu_rows = metrics.get("gpus")
        has_capacity = isinstance(gpu_rows, list) and any(
            isinstance(row, Mapping)
            and isinstance(row.get("memory_total_bytes"), int)
            and row["memory_total_bytes"] > 0
            for row in gpu_rows
        )
        if not has_capacity:
            nvidia_rows = _nvidia_metrics(session, command_timeout_seconds)
            if nvidia_rows:
                metrics["gpus"] = nvidia_rows
            elif not isinstance(gpu_rows, list):
                metrics["gpus"] = []
        filesystems = metrics.get("filesystems")
        if not isinstance(filesystems, list):
            filesystems = []

        expected_clean = _clean_remote_path(expected_workdir) if expected_workdir is not None else None
        capacity_path = expected_clean or "/"
        capacity_row = next(
            (
                row
                for row in filesystems
                if isinstance(row, Mapping) and row.get("path") == capacity_path
            ),
            None,
        )
        blockers: list[str] = []
        warnings: list[str] = []
        if expected_clean is not None and (
            not isinstance(capacity_row, Mapping)
            or not isinstance(capacity_row.get("free_bytes"), int)
        ):
            blockers.append("expected_workdir_filesystem_unknown")
        elif expected_clean is not None and capacity_row.get("is_dir") is not True:
            warnings.append("expected_workdir_will_be_created_on_probed_filesystem")
        actual_free = capacity_row.get("free_bytes") if isinstance(capacity_row, Mapping) else None
        if required_free_bytes and (
            not isinstance(actual_free, int) or actual_free < required_free_bytes
        ):
            blockers.append("actual_free_bytes_below_requirement")

        if not network_targets:
            network_result = {
                "enabled": False,
                "requested": network,
                "reason": "network_probe_url_required" if network else None,
            }
        elif not multiple_network_targets:
            # Preserve the original single-URL result shape for direct callers.
            network_result = _network_routes(
                session,
                network_targets["default"],
                timeout_seconds=network_probe_seconds,
            )
        else:
            source_results = {
                source: _network_routes(
                    session,
                    url,
                    timeout_seconds=network_probe_seconds,
                )
                for source, url in network_targets.items()
            }
            failed_sources = [
                source
                for source, result in source_results.items()
                if result.get("ok") is not True
            ]
            network_result = {
                "enabled": True,
                "requested": network,
                "ok": not failed_sources and not missing_network_sources,
                "probe_count": len(source_results),
                "sources": source_results,
                "failed_sources": failed_sources,
                "missing_sources": missing_network_sources,
                "scope": "one bounded direct/turbo probe set per supported source",
            }
        if network and (not network_targets or missing_network_sources):
            blockers.append("network_probe_url_required")
        elif network and network_result.get("ok") is not True:
            blockers.append("network_probe_failed")
        return {
            "ok": True,
            "preflight_ok": not blockers,
            "blockers": list(dict.fromkeys(blockers)),
            "warnings": warnings,
            "connection": connection.public(),
            "python": {
                "available": python is not None,
                "executable": python,
                "metrics_probe_used": python_metrics_ok,
            },
            "cpu": metrics.get("cpu", {}),
            "load": metrics.get("load", {}),
            "memory": metrics.get("memory", {}),
            "autopanel": metrics.get("autopanel"),
            "filesystems": filesystems,
            "gpus": metrics.get("gpus", []),
            "capacity": {
                "path": capacity_path,
                "actual_free_bytes": actual_free,
                "required_free_bytes": required_free_bytes,
                "uses_provider_nominal_total": False,
            },
            "network": network_result,
            "credentials_persisted": False,
        }
    except RemoteInspectionError:
        raise
    except Exception as exc:
        safe = redact_text(exc, secrets=(connection.password,))
        raise RemoteInspectionError(
            f"remote runtime inspection failed ({type(exc).__name__}): {safe}"
        ) from None
    finally:
        if session is not None:
            session.close()


def inspect_developer_pro(
    client: Any,
    instance_uuid: str,
    **inspection: Any,
) -> dict[str, Any]:
    """Resolve a Pro SSH snapshot in memory and inspect it once."""

    connection = connection_from_developer_pro(client, instance_uuid)
    return inspect_runtime(connection, **inspection)


def inspect_elastic_container(
    client: Any,
    payload: Mapping[str, Any],
    *,
    container_uuid: str | None = None,
    **inspection: Any,
) -> dict[str, Any]:
    """Resolve one Elastic container in memory and inspect it once."""

    connection = connection_from_elastic_containers(
        client,
        payload,
        container_uuid=container_uuid,
    )
    return inspect_runtime(connection, **inspection)


__all__ = [
    "DEFAULT_COMMAND_TIMEOUT_SECONDS",
    "DEFAULT_REMOTE_PATHS",
    "PYTHON_CANDIDATES",
    "ParamikoSession",
    "RemoteInspectionError",
    "RemoteSession",
    "SSHConnection",
    "SessionFactory",
    "connection_from_developer_pro",
    "connection_from_elastic_containers",
    "connection_from_payload",
    "default_session_factory",
    "inspect_developer_pro",
    "inspect_elastic_container",
    "inspect_runtime",
]
